"""Les rappels push de la cuisine (spec § 11.3 et § 16 ; plan commun § 5 ; S9c).

Un minuteur en cours est en file pour chaque cuisinier présent avec compte : à sa fin, puis dix minutes
après ; « Sorti », « + 5 min » et l'annulation d'un « Fait » retirent ce qui n'est pas encore parti. Un
minuteur arrêté à son terme ou après (fin de la cuisine, « Sorti » en retard) a sonné : seul le rappel
« oublié » est retiré.
« C'est parti ! » prévient les autres cuisiniers, la fin de la cuisine rappelle de ranger une heure après.
Les heures sont celles de l'horloge réelle : la file refuse une ligne déjà échue. Données inventées ; un
foyer neuf par cas.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _fabrique import Fabrique, Personne
from test_kitchen_cards import NOW, launched, step, timer
from test_plan_current_http import household_of, pose
from test_plan_worker import kitchen
from test_push_file import abonne
from test_step_done import call, done
from test_step_undone import undo

pytestmark = pytest.mark.integration

GESTURE = "select public.cuisiner_geste_de_minuteur(%s, %s, %s, %s)"
END_OF_COOKING = "select private.cuisiner_finit_la_cuisson(%s, %s)"
START = "select public.cuisiner_lance_la_session(%s, %s, %s)"
HOUR = timedelta(hours=1)


def clock() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def members(fabrique: Fabrique, session: UUID) -> tuple[Personne, Personne]:
    """Les cuisiniers 1 et 2 deviennent deux membres abonnés ; les autres restent sans compte."""
    household = household_of(fabrique, session)
    first, second = fabrique.personne(household), fabrique.personne(household)
    for rank, person in ((1, first), (2, second)):
        fabrique.admin.execute(
            "update public.cook_session_cook set person_id = %s, display_name = null"
            " where session_id = %s and rank = %s",
            (person.id, session, rank),
        )
        abonne(fabrique, person)
    return first, second


def crew(fabrique: Fabrique) -> tuple[UUID, Personne, Personne]:
    """En cuisine à trois, dont un sans compte. Hacher (cuisinier 1) lance la cuisson de 10 min ; sortir le
    plat libère le dressage du cuisinier 2."""
    session = launched(fabrique, cooks=3)
    first, second = members(fabrique, session)
    step(fabrique, session, "chop", 1, 1)
    step(fabrique, session, "bake", 2, None, nature="alone", appliance="four", depends_on=("chop",))
    step(fabrique, session, "bake:exit", 3, 1, label_code="exit_take_out", depends_on=("bake",))
    step(fabrique, session, "plate", 4, 2, depends_on=("bake:exit",))
    return session, first, second


def baking(
    fabrique: Fabrique, at: datetime, key: UUID | None = None
) -> tuple[UUID, Personne, Personne, UUID]:
    """Hacher est fait à `at` : la cuisson tourne jusqu'à `at` + 10 min. Rend aussi son minuteur."""
    session, first, second = crew(fabrique)
    assert done(fabrique, first.id, session, "chop", key=key, now=at)["status"] == "ok"
    row = fabrique.admin.execute(
        "select id from public.cook_timer where session_id = %s and step_id = 'bake'", (session,)
    ).fetchone()
    assert row is not None
    return session, first, second, row[0]


def resting(fabrique: Fabrique, at: datetime) -> tuple[UUID, Personne, Personne, UUID]:
    """En cuisine à trois, dont un sans compte. La dernière étape est un repos de 10 min, lancé par Hacher
    fait à `at`. Rend aussi son minuteur."""
    session = launched(fabrique, cooks=3)
    first, second = members(fabrique, session)
    step(fabrique, session, "chop", 1, 1)
    step(fabrique, session, "rest", 2, None, nature="alone", depends_on=("chop",))
    assert done(fabrique, first.id, session, "chop", now=at)["status"] == "ok"
    row = fabrique.admin.execute(
        "select id from public.cook_timer where session_id = %s and step_id = 'rest'", (session,)
    ).fetchone()
    assert row is not None
    return session, first, second, row[0]


def gesture(
    fabrique: Fabrique, person: Personne, session: UUID, kind: str, timer_id: UUID, at: datetime
) -> None:
    result = call(fabrique.admin, person.id, GESTURE, session, uuid4(), kind, timer_id, now=at)
    assert result["status"] == "ok", result


def outbox(fabrique: Fabrique, *people: Personne) -> set[tuple[Any, ...]]:
    rows = fabrique.admin.execute(
        "select person_id, kind, dedupe_key, state, send_at, deadline_at, ended_at is not null"
        " from public.push_outbox where person_id = any(%s)",
        ([person.id for person in people],),
    ).fetchall()
    return set(rows)


def rings(
    person: Personne, timer_id: UUID, generation: int, ends_at: datetime, state: str = "queued"
) -> set[Any]:
    key = f"timer:{timer_id}:{generation}"
    later = ends_at + timedelta(minutes=10)
    ended = state != "queued"
    return {
        (person.id, "cook_timer_rang", key, state, ends_at, ends_at + HOUR, ended),
        (person.id, "cook_timer_forgotten", f"{key}:forgot", state, later, later + HOUR, ended),
    }


def rang_kept(person: Personne, timer_id: UUID, ends_at: datetime) -> set[Any]:
    """Le minuteur est allé à son terme : « Un minuteur a sonné. » reste en file, le rappel « oublié » non."""
    return {row for row in rings(person, timer_id, 1, ends_at) if row[1] == "cook_timer_rang"} | {
        row for row in rings(person, timer_id, 1, ends_at, "dropped") if row[1] == "cook_timer_forgotten"
    }


class TestTimers:
    def test_a_timer_rings_then_insists_on_every_phone_of_a_cook_with_an_account(
        self, fabrique: Fabrique
    ) -> None:
        at = clock()
        _, first, second, bake = baking(fabrique, at)

        ends_at = at + timedelta(minutes=10)
        assert outbox(fabrique, first, second) == rings(first, bake, 1, ends_at) | rings(
            second, bake, 1, ends_at
        )

    @pytest.mark.parametrize(
        ("present", "departed_at"), [(False, None), (True, NOW)], ids=["unchecked", "gone"]
    )
    def test_a_cook_who_is_not_there_is_not_called(
        self, fabrique: Fabrique, present: bool, departed_at: datetime | None
    ) -> None:
        session, first, second = crew(fabrique)
        fabrique.admin.execute(
            "update public.cook_session_cook set present = %s, departed_at = %s"
            " where session_id = %s and rank = 2",
            (present, departed_at, session),
        )

        assert done(fabrique, first.id, session, "chop", now=clock())["status"] == "ok"

        assert {row[0] for row in outbox(fabrique, first, second)} == {first.id}

    def test_a_cook_who_left_the_household_is_not_called(self, fabrique: Fabrique) -> None:
        session, first, second = crew(fabrique)
        fabrique.admin.execute(
            "update public.user_profile set household_id = %s where id = %s", (fabrique.foyer(), second.id)
        )

        assert done(fabrique, first.id, session, "chop", now=clock())["status"] == "ok"

        assert {row[0] for row in outbox(fabrique, first, second)} == {first.id}

    def test_a_timer_replayed_late_still_rings_unless_it_ended_over_an_hour_ago(
        self, fabrique: Fabrique
    ) -> None:
        session, first, second = crew(fabrique)
        late = clock() - timedelta(minutes=30)

        timer(fabrique, session, None, clock() - 2 * HOUR)
        recent = timer(fabrique, session, None, late)

        assert outbox(fabrique, first, second) == rings(first, recent, 1, late) | rings(
            second, recent, 1, late
        )

    def test_a_kitchen_replayed_from_the_past_queues_nothing(self, fabrique: Fabrique) -> None:
        session, first, second = crew(fabrique)

        assert done(fabrique, first.id, session, "chop", now=NOW)["status"] == "ok"

        assert outbox(fabrique, first, second) == set()


class TestCancellation:
    def test_out_takes_back_what_has_not_left_yet_on_every_phone(self, fabrique: Fabrique) -> None:
        at = clock()
        session, first, second, bake = baking(fabrique, at)

        gesture(fabrique, second, session, "out", bake, at + timedelta(minutes=1))

        ends_at = at + timedelta(minutes=10)
        assert outbox(fabrique, first, second) == rings(first, bake, 1, ends_at, "dropped") | rings(
            second, bake, 1, ends_at, "dropped"
        )

    def test_the_last_rest_still_rings_when_its_end_closes_the_kitchen(self, fabrique: Fabrique) -> None:
        at = clock() - timedelta(minutes=11)
        session, first, second, rest = resting(fabrique, at)

        assert fabrique.admin.execute(END_OF_COOKING, (session, clock())).fetchone() != (None,)

        ends_at = at + timedelta(minutes=10)
        timers = {row for row in outbox(fabrique, first, second) if row[1] != "cook_to_store"}
        assert timers == rang_kept(first, rest, ends_at) | rang_kept(second, rest, ends_at)

    def test_out_after_the_end_keeps_the_ring_and_takes_back_the_reminder(self, fabrique: Fabrique) -> None:
        at = clock() - timedelta(minutes=11)
        session, first, second, bake = baking(fabrique, at)

        gesture(fabrique, second, session, "out", bake, clock())

        ends_at = at + timedelta(minutes=10)
        assert outbox(fabrique, first, second) == rang_kept(first, bake, ends_at) | rang_kept(
            second, bake, ends_at
        )

    def test_two_plus_five_in_a_row_leave_one_live_line_per_phone_and_kind(self, fabrique: Fabrique) -> None:
        at = clock()
        session, first, second, bake = baking(fabrique, at)

        gesture(fabrique, first, session, "plus5", bake, at + timedelta(minutes=1))
        gesture(fabrique, second, session, "plus5", bake, at + timedelta(minutes=2))

        ends_at = at + timedelta(minutes=10)
        expected = set()
        for person in (first, second):
            expected |= rings(person, bake, 1, ends_at, "dropped")
            expected |= rings(person, bake, 2, ends_at + timedelta(minutes=5), "dropped")
            expected |= rings(person, bake, 3, ends_at + timedelta(minutes=10))
        assert outbox(fabrique, first, second) == expected

    def test_undoing_the_done_takes_back_the_timers_it_started(self, fabrique: Fabrique) -> None:
        at = clock()
        key = uuid4()
        session, first, second, bake = baking(fabrique, at, key)

        assert undo(fabrique, first.id, session, key, now=at + timedelta(minutes=1))["status"] == "ok"

        ends_at = at + timedelta(minutes=10)
        assert outbox(fabrique, first, second) == rings(first, bake, 1, ends_at, "dropped") | rings(
            second, bake, 1, ends_at, "dropped"
        )

    def test_a_line_already_sent_is_not_taken_back(self, fabrique: Fabrique) -> None:
        at = clock()
        session, first, second, bake = baking(fabrique, at)
        fabrique.admin.execute(
            "update public.push_outbox set state = 'sent', sent_at = now(), ended_at = now()"
            " where person_id = %s and kind = 'cook_timer_rang'",
            (first.id,),
        )

        gesture(fabrique, second, session, "out", bake, at + timedelta(minutes=1))

        states = {(person, kind): state for person, kind, _, state, *_ in outbox(fabrique, first, second)}
        assert states == {
            (first.id, "cook_timer_rang"): "sent",
            (first.id, "cook_timer_forgotten"): "dropped",
            (second.id, "cook_timer_rang"): "dropped",
            (second.id, "cook_timer_forgotten"): "dropped",
        }


class TestSession:
    def test_the_other_cooks_with_an_account_learn_that_the_session_starts(self, fabrique: Fabrique) -> None:
        session = kitchen(fabrique, cooks=3)
        first, second = members(fabrique, session)
        version = pose(fabrique, session)["version"]
        at = clock()

        result = call(fabrique.admin, first.id, START, session, version, version, now=at)

        assert result["status"] == "ok", result
        started = {row for row in outbox(fabrique, first, second) if row[1] == "cook_started"}
        assert started == {
            (second.id, "cook_started", f"start:{session}", "queued", at, at + timedelta(minutes=15), False)
        }

    def test_the_cooks_are_reminded_to_store_an_hour_after_the_end_until_it_is_stored(
        self, fabrique: Fabrique
    ) -> None:
        session = launched(fabrique)
        first, second = members(fabrique, session)
        step(fabrique, session, "plate", 1, 1)
        at = clock()

        assert done(fabrique, first.id, session, "plate", now=at)["finished"] is not None
        reminder = (f"store:{session}", at + HOUR, at + 2 * HOUR)
        assert outbox(fabrique, first, second) == {
            (person.id, "cook_to_store", reminder[0], "queued", reminder[1], reminder[2], False)
            for person in (first, second)
        }

        fabrique.admin.execute("update public.cook_session set state = 'stored' where id = %s", (session,))

        assert {row[3:] for row in outbox(fabrique, first, second)} == {
            ("dropped", reminder[1], reminder[2], True)
        }

    def test_a_session_ended_without_its_instant_is_reminded_from_the_change(
        self, fabrique: Fabrique
    ) -> None:
        """L'état admet `to_store` sans `ended_at` : le rappel part alors de l'instant du changement, et la
        mise à jour n'échoue pas pour un rappel."""
        session = launched(fabrique)
        first, second = members(fabrique, session)

        with fabrique.admin.transaction():
            fabrique.admin.execute(
                "update public.cook_session set state = 'to_store' where id = %s", (session,)
            )
            row = fabrique.admin.execute("select now()").fetchone()
        assert row is not None
        at = row[0]

        assert outbox(fabrique, first, second) == {
            (person.id, "cook_to_store", f"store:{session}", "queued", at + HOUR, at + 2 * HOUR, False)
            for person in (first, second)
        }
