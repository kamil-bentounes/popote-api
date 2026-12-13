"""La fin de la cuisine (spec § 11.6 ; S12a1) : la dernière étape finie passe la session à ranger.

« C'est cuit ! » vient du dernier « Fait », ou de `pg_cron` quand la dernière étape est un repos que son
minuteur finit sans geste. Le bilan rend la durée réelle, pauses exclues, et l'écart au plan. Données
inventées ; un foyer neuf par cas.
"""

import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import one, wait_until_blocked
from test_kitchen_cards import STARTED_AT, launched, step, timer
from test_plan_current_http import household_of
from test_step_done import DONE, call, done

pytestmark = pytest.mark.integration

PLANNED_MIN = 100
END = STARTED_AT + timedelta(minutes=112)
FINISH = "select private.cuisiner_finit_les_cuissons(%s)"


def last_card(fabrique: Fabrique) -> tuple[UUID, UUID]:
    """Une session prévue en 1 h 40 où il ne reste au membre, le cuisinier 1, que « Dresser »."""
    session = launched(fabrique)
    member = fabrique.personne(household_of(fabrique, session)).id
    fabrique.admin.execute(
        "update public.cook_session_cook set person_id = %s, display_name = null"
        " where session_id = %s and rank = 1",
        (member, session),
    )
    fabrique.admin.execute(
        "update public.cook_plan p set finish_min = %s from public.cook_session s"
        " where s.id = %s and p.id = s.current_plan_id",
        (PLANNED_MIN, session),
    )
    step(fabrique, session, "chop", 1, 1, state="done")
    step(fabrique, session, "plate", 2, 1, depends_on=("chop",))
    return session, member


def session_row(fabrique: Fabrique, session: UUID) -> tuple[str, datetime | None]:
    row = fabrique.admin.execute(
        "select state, ended_at from public.cook_session where id = %s", (session,)
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def finish_by_cron(fabrique: Fabrique, now: datetime) -> int:
    ended: int = one(fabrique, f"{FINISH} as ended", now)["ended"]
    return ended


def bilan(real_min: int, planned_min: int = PLANNED_MIN) -> dict[str, object]:
    return {
        "real_min": real_min,
        "planned_min": planned_min,
        "delta_min": real_min - planned_min,
        "proposals": [],
    }


class TestTheLastDone:
    def test_the_session_is_to_store_with_its_bilan(self, fabrique: Fabrique) -> None:
        session, member = last_card(fabrique)

        result = done(fabrique, member, session, "plate", now=END)

        assert result == {
            "status": "ok", "step_id": "plate", "done_at": END.isoformat(), "finished": bilan(112)
        }  # fmt: skip
        assert session_row(fabrique, session) == ("to_store", END)

    def test_pauses_are_not_cooking_time(self, fabrique: Fabrique) -> None:
        # Une pause close compte pour sa durée ; une pause d'avant le départ ne compte pas.
        session, member = last_card(fabrique)
        fabrique.admin.execute(
            "insert into public.cook_pause (session_id, from_at, to_at)"
            " values (%s, %s, %s), (%s, %s, %s)",
            (
                session, STARTED_AT + timedelta(minutes=30), STARTED_AT + timedelta(minutes=45),
                session, STARTED_AT - timedelta(minutes=20), STARTED_AT + timedelta(minutes=5),
            ),
        )  # fmt: skip

        result = done(fabrique, member, session, "plate", now=END)

        assert result["finished"] == bilan(112 - 15 - 5)

    def test_an_end_ahead_of_the_plan_is_a_negative_gap(self, fabrique: Fabrique) -> None:
        session, member = last_card(fabrique)

        result = done(fabrique, member, session, "plate", now=STARTED_AT + timedelta(minutes=93, seconds=20))

        assert result["finished"] == bilan(93)

    def test_a_step_still_to_do_keeps_the_session_cooking(self, fabrique: Fabrique) -> None:
        session, member = last_card(fabrique)
        step(fabrique, session, "wash", 3, 2)

        result = done(fabrique, member, session, "plate", now=END)

        assert "finished" not in result
        assert session_row(fabrique, session) == ("cooking", None)

    def test_a_skipped_step_is_still_to_do(self, fabrique: Fabrique) -> None:
        # « Passer » remet l'étape à plus tard ; finir sans elle, c'est « Terminer quand même ».
        session, member = last_card(fabrique)
        step(fabrique, session, "wash", 3, 2, state="skipped")

        result = done(fabrique, member, session, "plate", now=END)

        assert "finished" not in result
        assert session_row(fabrique, session) == ("cooking", None)

    def test_a_dropped_step_does_not_hold_the_end(self, fabrique: Fabrique) -> None:
        session, member = last_card(fabrique)
        step(fabrique, session, "wash", 3, 2, state="dropped")

        result = done(fabrique, member, session, "plate", now=END)

        assert result["finished"] == bilan(112)

    def test_a_dish_in_the_oven_waits_for_its_exit(self, fabrique: Fabrique) -> None:
        # Son minuteur a sonné, mais le plat n'est pas sorti : ce n'est pas fini.
        session, member = last_card(fabrique)
        step(fabrique, session, "bake", 3, None, nature="alone", appliance="four")
        timer(fabrique, session, "bake", END - timedelta(minutes=5))

        result = done(fabrique, member, session, "plate", now=END)

        assert "finished" not in result
        assert session_row(fabrique, session) == ("cooking", None)

    def test_a_rest_already_over_ends_with_the_done(self, fabrique: Fabrique) -> None:
        # Le repos fini par son minuteur devient fait à cette heure-là, sans auteur ; son minuteur se ferme.
        session, member = last_card(fabrique)
        step(fabrique, session, "rest", 3, None, nature="alone")
        rest_ended = END - timedelta(minutes=5)
        rest_timer = timer(fabrique, session, "rest", rest_ended)

        result = done(fabrique, member, session, "plate", now=END)

        assert result["finished"] == bilan(112)
        assert step_row(fabrique, session, "rest") == ("done", rest_ended, None)
        assert timer_row(fabrique, rest_timer) == ("done", rest_ended)

    def test_a_timer_of_the_cook_keeps_running(self, fabrique: Fabrique) -> None:
        # Un minuteur à la demande n'est pas une étape : il sonne encore pour le café.
        session, member = last_card(fabrique)
        coffee = timer(fabrique, session, None, END + timedelta(minutes=4))

        done(fabrique, member, session, "plate", now=END)

        assert timer_row(fabrique, coffee) == ("running", None)

    def test_each_recipe_says_whether_it_was_cooked(self, fabrique: Fabrique) -> None:
        session, member = last_card(fabrique)
        assert cooked(fabrique, session) == [None]

        done(fabrique, member, session, "plate", now=END)

        assert cooked(fabrique, session) == [True]

    def test_a_dropped_recipe_is_not_cooked(self, fabrique: Fabrique) -> None:
        session, member = last_card(fabrique)
        fabrique.admin.execute(
            "update public.cook_session_recipe set dropped_at = %s where session_id = %s",
            (STARTED_AT + timedelta(minutes=20), session),
        )

        done(fabrique, member, session, "plate", now=END)

        assert cooked(fabrique, session) == [False]

    def test_the_same_key_sent_again_answers_the_bilan(self, fabrique: Fabrique) -> None:
        session, member = last_card(fabrique)
        key = uuid4()
        first = done(fabrique, member, session, "plate", key=key, now=END)

        again = done(fabrique, member, session, "plate", key=key, now=END + timedelta(minutes=1))

        assert again == first

    def test_a_done_after_the_end_is_refused(self, fabrique: Fabrique) -> None:
        session, member = last_card(fabrique)
        done(fabrique, member, session, "plate", now=END)

        assert done(fabrique, member, session, "chop", now=END) == {
            "status": "session_etat_incompatible",
            "state": "to_store",
        }

    def test_two_last_dones_at_once_end_the_cooking_once(self, fabrique: Fabrique) -> None:
        # Les deux gestes s'écrivent l'un après l'autre : seul le second trouve tout fini.
        session, member = last_card(fabrique)
        step(fabrique, session, "wash", 3, 2)
        fabrique.admin.execute(
            "update public.cook_session_cook set added_by = %s where session_id = %s and rank = 2",
            (member, session),
        )
        guest = one(
            fabrique, "select id from public.cook_session_cook where session_id = %s and rank = 2", session
        )["id"]
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (session,))
            phones = [
                press_elsewhere(results, "plate", member, session, None),
                press_elsewhere(results, "wash", member, session, guest),
            ]
            wait_until_blocked(fabrique, "cuisiner_fait", connections=2)
        for phone in phones:
            phone.join(10)

        assert {name: result["status"] for name, result in results.items()} == {"plate": "ok", "wash": "ok"}
        assert sum("finished" in result for result in results.values()) == 1
        assert session_row(fabrique, session)[0] == "to_store"


class TestTheKitchen:
    def test_the_kitchen_shows_the_bilan_once_cooked(self, fabrique: Fabrique) -> None:
        session, member = last_card(fabrique)
        before = kitchen(fabrique, member, session)
        done(fabrique, member, session, "plate", now=END)

        after = kitchen(fabrique, member, session)

        assert before["finished"] is None
        assert after["session_state"] == "to_store"
        assert after["finished"] == bilan(112)


class TestTheCron:
    def test_a_last_rest_ends_the_cooking_when_its_timer_ends(self, fabrique: Fabrique) -> None:
        session, member = last_card(fabrique)
        step(fabrique, session, "rest", 3, None, nature="alone", depends_on=("plate",))
        done(fabrique, member, session, "plate", now=END - timedelta(minutes=10))
        rest_timer = one(
            fabrique, "select id from public.cook_timer where session_id = %s and step_id = 'rest'", session
        )["id"]

        finish_by_cron(fabrique, END - timedelta(seconds=1))
        assert session_row(fabrique, session) == ("cooking", None)
        finish_by_cron(fabrique, END + timedelta(minutes=3))

        assert session_row(fabrique, session) == ("to_store", END)
        assert step_row(fabrique, session, "rest") == ("done", END, None)
        assert timer_row(fabrique, rest_timer) == ("done", END)
        assert cooked(fabrique, session) == [True]
        assert kitchen(fabrique, member, session)["finished"] == bilan(112)

    def test_a_paused_session_is_left_as_it_is(self, fabrique: Fabrique) -> None:
        session = rested(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))

        finish_by_cron(fabrique, END + timedelta(minutes=1))

        assert session_row(fabrique, session) == ("paused", None)

    def test_a_session_held_elsewhere_is_ended_at_the_next_pass(self, fabrique: Fabrique) -> None:
        # La passe n'attend jamais : la session tenue par un geste est reprise la minute suivante.
        session = rested(fabrique)

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (session,))
            finish_by_cron(fabrique, END + timedelta(minutes=1))
        assert session_row(fabrique, session) == ("cooking", None)
        finish_by_cron(fabrique, END + timedelta(minutes=2))

        assert session_row(fabrique, session) == ("to_store", END)

    def test_the_pass_runs_every_minute(self, fabrique: Fabrique) -> None:
        row = fabrique.admin.execute(
            "select schedule, command from cron.job where jobname = 'cuisiner-fin-des-cuissons'"
        ).fetchone()
        assert row == ("* * * * *", "select private.cuisiner_finit_les_cuissons(public.maintenant())")


def rested(fabrique: Fabrique) -> UUID:
    """Tout est fait sauf un repos, dont le minuteur finit à `END`."""
    session, _ = last_card(fabrique)
    fabrique.admin.execute(
        "update public.cook_step_state set state = 'done', done_at = %s"
        " where session_id = %s and step_id = 'plate'",
        (END - timedelta(minutes=10), session),
    )
    step(fabrique, session, "rest", 3, None, nature="alone", depends_on=("plate",))
    timer(fabrique, session, "rest", END)
    return session


def press_elsewhere(
    results: dict[str, Any], step_id: str, person: UUID, session: UUID, cook: UUID | None
) -> threading.Thread:
    def run() -> None:
        with connecte(DSN_ADMIN) as connection:
            results[step_id] = call(connection, person, DONE, session, uuid4(), cook, step_id, now=END)

    phone = threading.Thread(target=run)
    phone.start()
    return phone


def kitchen(fabrique: Fabrique, person: UUID, session: UUID) -> dict[str, Any]:
    result: dict[str, Any] = call(
        fabrique.admin, person, "select public.cuisiner_cuisine(%s, null)", session, now=END
    )
    assert result["status"] == "ok", result
    kitchen_state: dict[str, Any] = result["kitchen"]
    return kitchen_state


def step_row(fabrique: Fabrique, session: UUID, step_id: str) -> tuple[str, datetime | None, UUID | None]:
    row = fabrique.admin.execute(
        "select state, done_at, done_by from public.cook_step_state where session_id = %s and step_id = %s",
        (session, step_id),
    ).fetchone()
    assert row is not None
    return row[0], row[1], row[2]


def timer_row(fabrique: Fabrique, timer_id: UUID) -> tuple[str, datetime | None]:
    row = fabrique.admin.execute(
        "select state, done_at from public.cook_timer where id = %s", (timer_id,)
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def cooked(fabrique: Fabrique, session: UUID) -> list[bool | None]:
    rows = fabrique.admin.execute(
        "select cooked from public.cook_session_recipe where session_id = %s order by position", (session,)
    ).fetchall()
    return [row[0] for row in rows]
