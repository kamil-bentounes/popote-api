"""« Sorti », « + 5 min » et le minuteur à la demande (spec § 11.3 ; S9b).

« Sorti » finit le minuteur, son étape et son geste de sortie, à l'heure du geste ; un seul « Sorti » l'arrête
sur tous les téléphones, et celui qui arrive après rend `already_done`. « + 5 min » relance le minuteur, d'une
génération de plus. Un minuteur à la demande n'a pas d'étape. En SQL, puis de bout en bout par
`POST /api/v1/cooking-sessions/{id}/gestures` et `…/timers`. Données inventées ; un foyer neuf par cas.
"""

import threading
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import one, wait_until_blocked
from test_cooking_end import session_row, step_row, timer_row
from test_kitchen_cards import NOW, launched, read, step, timer
from test_plan_current_http import household_of
from test_plan_jobs_http import WRITE
from test_step_done import DONE, call, done

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

GESTURE = "select public.cuisiner_geste_de_minuteur(%s, %s, %s, %s)"
CUSTOM = "select public.cuisiner_lance_un_minuteur(%s, %s, %s, %s)"
RANG = NOW - timedelta(minutes=2)


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def oven(fabrique: Fabrique) -> tuple[UUID, UUID, UUID]:
    """Le membre, cuisinier 1, a enfourné : le minuteur de la cuisson sonne depuis 2 min. Sortie, elle repose,
    puis le membre dresse. Rend la session, le membre et le minuteur."""
    session = launched(fabrique)
    member = fabrique.personne(household_of(fabrique, session)).id
    fabrique.admin.execute(
        "update public.cook_session_cook set person_id = %s, display_name = null"
        " where session_id = %s and rank = 1",
        (member, session),
    )
    step(fabrique, session, "chop", 1, 1, state="done")
    step(fabrique, session, "bake", 2, None, nature="alone", appliance="four", depends_on=("chop",))
    step(fabrique, session, "bake:exit", 3, 1, label_code="exit_take_out", depends_on=("bake",))
    step(fabrique, session, "rest", 4, None, nature="alone", depends_on=("bake:exit",))
    step(fabrique, session, "plate", 5, 1, depends_on=("rest",))
    return session, member, timer(fabrique, session, "bake", RANG)


def gesture(
    fabrique: Fabrique,
    person: UUID,
    session: UUID,
    kind: str,
    timer_id: UUID,
    *,
    key: UUID | None = None,
    now: datetime = NOW,
) -> dict[str, Any]:
    result: dict[str, Any] = call(
        fabrique.admin, person, GESTURE, session, key or uuid4(), kind, timer_id, now=now
    )
    return result


def custom(
    fabrique: Fabrique,
    person: UUID,
    session: UUID,
    *,
    timer_id: UUID | None = None,
    minutes: int = 8,
    label_code: str | None = "eggs",
) -> dict[str, Any]:
    result: dict[str, Any] = call(
        fabrique.admin, person, CUSTOM, session, timer_id or uuid4(), minutes, label_code, now=NOW
    )
    return result


def timer_of(fabrique: Fabrique, timer_id: UUID) -> dict[str, Any]:
    row: dict[str, Any] = one(
        fabrique,
        "select session_id, step_id, kind, label_code, minutes, started_at, ends_at, generation, state,"
        " done_at, recipe_ids, created_by from public.cook_timer where id = %s",
        timer_id,
    )
    return row


def epoch(fabrique: Fabrique, session: UUID) -> tuple[int, datetime | None]:
    row = one(
        fabrique, "select inputs_epoch, last_gesture_at from public.cook_session where id = %s", session
    )
    return row["inputs_epoch"], row["last_gesture_at"]


def gestures(fabrique: Fabrique, session: UUID) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select key, person_id, kind, target_id, at, offline, result from public.cook_gesture"
        " where session_id = %s order by created_at, key",
        (session,),
    ).fetchall()


def written(fabrique: Fabrique, session: UUID) -> list[Any]:
    """Tout ce qu'un geste sur un minuteur écrit : étapes, minuteurs, gestes et session."""
    return [
        fabrique.admin.execute(
            "select step_id, state, done_at, done_by from public.cook_step_state where session_id = %s"
            " order by step_id",
            (session,),
        ).fetchall(),
        fabrique.admin.execute(
            "select id, ends_at, generation, state, done_at from public.cook_timer where session_id = %s"
            " order by id",
            (session,),
        ).fetchall(),
        gestures(fabrique, session),
        one(
            fabrique,
            "select state, inputs_epoch, last_gesture_at from public.cook_session where id = %s",
            session,
        ),
    ]


class TestOut:
    def test_the_timer_its_step_and_its_exit_are_finished_at_the_gesture(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        key = uuid4()
        before = epoch(fabrique, session)[0]

        result = gesture(fabrique, member, session, "out", bake, key=key)

        expected = {
            "status": "ok",
            "outcome": "applied",
            "timer_id": str(bake),
            "step_id": "bake",
            "done_at": NOW.isoformat(),
        }
        assert result == expected
        assert timer_row(fabrique, bake) == ("done", NOW)
        assert step_row(fabrique, session, "bake") == ("done", NOW, member)
        assert step_row(fabrique, session, "bake:exit") == ("done", NOW, member)
        assert epoch(fabrique, session) == (before + 1, NOW)
        assert gestures(fabrique, session) == [(key, member, "out", str(bake), NOW, False, expected)]

    def test_what_it_frees_starts_its_timer_and_comes_next(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)

        gesture(fabrique, member, session, "out", bake)

        rest = one(
            fabrique,
            "select started_at, ends_at, created_by from public.cook_timer where step_id = 'rest'"
            " and session_id = %s",
            session,
        )
        assert rest == {"started_at": NOW, "ends_at": NOW + timedelta(minutes=10), "created_by": member}
        assert read(fabrique, session, 1, now=NOW + timedelta(minutes=10))["current"]["step_id"] == "plate"

    def test_a_dish_taken_out_before_the_ring_is_out_at_the_gesture(self, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)
        fabrique.admin.execute(
            "update public.cook_timer set state = 'cancelled' where session_id = %s", (session,)
        )
        early = timer(fabrique, session, "bake", NOW + timedelta(minutes=5))

        gesture(fabrique, member, session, "out", early)

        assert (timer_row(fabrique, early), step_row(fabrique, session, "bake")) == (
            ("done", NOW),
            ("done", NOW, member),
        )

    def test_a_rest_its_timer_ended_is_finished_at_its_end(self, fabrique: Fabrique) -> None:
        # Le repos était fini à son minuteur ; l'arrêter plus tard ne recule pas ce qui en dépend.
        session, member, _ = oven(fabrique)
        step(fabrique, session, "soak", 6, None, nature="alone", depends_on=("chop",))
        soak = timer(fabrique, session, "soak", NOW - timedelta(minutes=5))

        gesture(fabrique, member, session, "out", soak)

        ended = NOW - timedelta(minutes=5)
        assert (timer_row(fabrique, soak), step_row(fabrique, session, "soak")) == (
            ("done", ended),
            ("done", ended, member),
        )

    def test_an_exit_that_waits_for_another_step_too_stays_to_do(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        step(fabrique, session, "sauce", 6, 1)
        fabrique.admin.execute(
            "update public.cook_step_state set depends_on = '{bake,sauce}'"
            " where session_id = %s and step_id = 'bake:exit'",
            (session,),
        )

        gesture(fabrique, member, session, "out", bake)

        assert step_row(fabrique, session, "bake:exit") == ("todo", None, None)

    def test_a_recipe_step_after_the_cooking_is_not_its_exit(self, fabrique: Fabrique) -> None:
        # « Égoutte » se fait à la main : seul le geste de sortie que le plan ajoute part avec « Sorti ».
        session, member, bake = oven(fabrique)
        step(fabrique, session, "drain", 6, 1, depends_on=("bake",))

        gesture(fabrique, member, session, "out", bake)

        assert step_row(fabrique, session, "drain") == ("todo", None, None)

    def test_the_last_out_ends_the_cooking(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        fabrique.admin.execute(
            "delete from public.cook_step_state where session_id = %s and step_id in ('rest', 'plate')",
            (session,),
        )

        result = gesture(fabrique, member, session, "out", bake)

        assert set(result["finished"]) == {"real_min", "planned_min", "delta_min", "proposals"}
        assert session_row(fabrique, session) == ("to_store", NOW)

    def test_a_dish_is_taken_out_during_a_pause(self, fabrique: Fabrique) -> None:
        # Les minuteurs continuent et sonnent pendant la pause ; la session reste en pause.
        session, member, bake = oven(fabrique)
        fabrique.admin.execute(
            "delete from public.cook_step_state where session_id = %s and step_id in ('rest', 'plate')",
            (session,),
        )
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))

        result = gesture(fabrique, member, session, "out", bake)

        assert (result["outcome"], "finished" in result) == ("applied", False)
        assert step_row(fabrique, session, "bake") == ("done", NOW, member)
        assert session_row(fabrique, session) == ("paused", None)

    def test_a_custom_timer_finishes_only_itself(self, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)
        eggs = timer(fabrique, session, None, RANG)
        before = written(fabrique, session)

        result = gesture(fabrique, member, session, "out", eggs)

        assert result == {
            "status": "ok",
            "outcome": "applied",
            "timer_id": str(eggs),
            "step_id": None,
            "done_at": NOW.isoformat(),
        }
        after = written(fabrique, session)
        assert after[0] == before[0]
        assert after[3] == before[3] | {"last_gesture_at": NOW}

    @pytest.mark.parametrize("state", ["to_store", "stopped"])
    def test_a_custom_timer_outlives_the_cooking(self, fabrique: Fabrique, state: str) -> None:
        session, member, _ = oven(fabrique)
        eggs = timer(fabrique, session, None, RANG)
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (state, session))

        assert gesture(fabrique, member, session, "out", eggs)["outcome"] == "applied"
        assert timer_row(fabrique, eggs) == ("done", NOW)

    @pytest.mark.parametrize("state", ["to_store", "stopped"])
    def test_a_step_timer_is_only_stopped_while_cooking(self, fabrique: Fabrique, state: str) -> None:
        session, member, bake = oven(fabrique)
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (state, session))
        before = written(fabrique, session)

        result = gesture(fabrique, member, session, "out", bake)

        assert result == {"status": "session_etat_incompatible", "state": state}
        assert written(fabrique, session) == before


class TestPlusFive:
    def test_a_ringing_timer_ends_five_minutes_from_now(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        before = epoch(fabrique, session)[0]

        result = gesture(fabrique, member, session, "plus5", bake)

        ends_at = NOW + timedelta(minutes=5)
        assert result == {
            "status": "ok",
            "outcome": "applied",
            "timer_id": str(bake),
            "ends_at": ends_at.isoformat(),
        }
        assert (timer_of(fabrique, bake)["ends_at"], timer_of(fabrique, bake)["generation"]) == (ends_at, 2)
        assert timer_row(fabrique, bake) == ("running", None)
        assert step_row(fabrique, session, "bake") == ("todo", None, None)
        assert epoch(fabrique, session) == (before + 1, NOW)

    def test_a_timer_still_running_gets_five_more_minutes(self, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)
        fabrique.admin.execute(
            "update public.cook_timer set state = 'cancelled' where session_id = %s", (session,)
        )
        running = timer(fabrique, session, "bake", NOW + timedelta(minutes=3))

        gesture(fabrique, member, session, "plus5", running)

        assert timer_of(fabrique, running)["ends_at"] == NOW + timedelta(minutes=8)

    def test_a_custom_timer_is_extended_without_touching_the_plan(self, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)
        eggs = timer(fabrique, session, None, RANG)
        before = epoch(fabrique, session)[0]

        assert (
            gesture(fabrique, member, session, "plus5", eggs)["ends_at"]
            == (NOW + timedelta(minutes=5)).isoformat()
        )
        assert epoch(fabrique, session) == (before, NOW)

    def test_a_rest_its_timer_ended_is_already_done(self, fabrique: Fabrique) -> None:
        # Ce qui le suit a peut-être commencé : le repos fini ne redevient pas en cours.
        session, member, _ = oven(fabrique)
        step(fabrique, session, "soak", 6, None, nature="alone", depends_on=("chop",))
        soak = timer(fabrique, session, "soak", NOW - timedelta(minutes=1))
        before = written(fabrique, session)

        result = gesture(fabrique, member, session, "plus5", soak)

        assert result == {"status": "ok", "outcome": "already_done", "timer_id": str(soak)}
        assert written(fabrique, session)[:2] == before[:2]

    def test_a_rest_still_running_is_extended(self, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)
        step(fabrique, session, "soak", 6, None, nature="alone", depends_on=("chop",))
        soak = timer(fabrique, session, "soak", NOW + timedelta(minutes=1))

        assert gesture(fabrique, member, session, "plus5", soak)["outcome"] == "applied"
        assert timer_of(fabrique, soak)["ends_at"] == NOW + timedelta(minutes=6)

    def test_two_phones_pressing_together_extend_once(self, fabrique: Fabrique) -> None:
        # Le minuteur sonne chez les deux : chacun touche « + 5 min » pour le même rallongement.
        session, member, bake = oven(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        gesture(fabrique, member, session, "plus5", bake)

        result = gesture(fabrique, other, session, "plus5", bake, now=NOW + timedelta(seconds=9))

        ends_at = NOW + timedelta(minutes=5)
        assert result == {
            "status": "ok",
            "outcome": "already_done",
            "timer_id": str(bake),
            "ends_at": ends_at.isoformat(),
        }
        assert (timer_of(fabrique, bake)["ends_at"], timer_of(fabrique, bake)["generation"]) == (ends_at, 2)
        assert [row[2] for row in gestures(fabrique, session)] == ["plus5", "plus5"]

    def test_the_same_phone_pressing_twice_extends_twice(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        gesture(fabrique, member, session, "plus5", bake)

        result = gesture(fabrique, member, session, "plus5", bake, now=NOW + timedelta(seconds=2))

        assert result["outcome"] == "applied"
        assert timer_of(fabrique, bake)["ends_at"] == NOW + timedelta(minutes=10)

    def test_another_member_pressing_after_seeing_the_new_end_extends_again(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        gesture(fabrique, member, session, "plus5", bake)

        result = gesture(fabrique, other, session, "plus5", bake, now=NOW + timedelta(seconds=10))

        assert result["outcome"] == "applied"
        assert timer_of(fabrique, bake)["ends_at"] == NOW + timedelta(minutes=10)


class TestAlreadyDone:
    @pytest.mark.parametrize("kind", ["out", "plus5"])
    @pytest.mark.parametrize("state", ["done", "cancelled"])
    def test_a_stopped_timer_answers_already_done(self, fabrique: Fabrique, kind: str, state: str) -> None:
        session, member, _ = oven(fabrique)
        fabrique.admin.execute(
            "update public.cook_timer set state = 'cancelled' where session_id = %s", (session,)
        )
        stopped = timer(fabrique, session, "bake", RANG, state=state)
        before = written(fabrique, session)
        key = uuid4()

        result = gesture(fabrique, member, session, kind, stopped, key=key)

        assert result == {"status": "ok", "outcome": "already_done", "timer_id": str(stopped)}
        after = written(fabrique, session)
        assert after[:2] == before[:2]
        assert after[2] == [(key, member, kind, str(stopped), NOW, False, result)]

    def test_the_second_phone_is_told_the_dish_is_already_out(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        gesture(fabrique, member, session, "out", bake)

        result = gesture(fabrique, other, session, "out", bake, now=NOW + timedelta(seconds=20))

        assert result["outcome"] == "already_done"
        assert step_row(fabrique, session, "bake") == ("done", NOW, member)


class TestTheKey:
    def test_the_same_key_again_answers_the_same_without_a_second_effect(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        key = uuid4()
        first = gesture(fabrique, member, session, "plus5", bake, key=key)

        again = gesture(fabrique, member, session, "plus5", bake, key=key, now=NOW + timedelta(minutes=1))

        assert again == first
        assert timer_of(fabrique, bake)["generation"] == 2

    def test_the_key_of_another_person_is_refused(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        key = uuid4()
        gesture(fabrique, member, session, "out", bake, key=key)
        other = fabrique.personne(household_of(fabrique, session)).id

        assert gesture(fabrique, other, session, "out", bake, key=key) == {
            "status": "geste_d_un_autre_compte"
        }

    @pytest.mark.parametrize(("first", "then"), [("out", "plus5"), ("done", "out")])
    def test_the_key_of_another_gesture_is_taken(self, fabrique: Fabrique, first: str, then: str) -> None:
        session, member, bake = oven(fabrique)
        key = uuid4()
        if first == "done":
            fabrique.admin.execute(
                "update public.cook_step_state set state = 'todo', done_at = null"
                " where session_id = %s and step_id = 'chop'",
                (session,),
            )
            assert done(fabrique, member, session, "chop", key=key)["status"] == "ok"
        else:
            gesture(fabrique, member, session, first, bake, key=key)

        assert gesture(fabrique, member, session, then, bake, key=key) == {"status": "identifiant_pris"}

    def test_a_done_cannot_replay_the_key_of_an_out(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        key = uuid4()
        gesture(fabrique, member, session, "out", bake, key=key)

        result = call(fabrique.admin, member, DONE, session, key, None, "bake:exit")

        assert result == {"status": "identifiant_pris"}

    def test_the_same_key_on_another_timer_is_taken(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        eggs = timer(fabrique, session, None, RANG)
        key = uuid4()
        gesture(fabrique, member, session, "out", bake, key=key)

        assert gesture(fabrique, member, session, "out", eggs, key=key) == {"status": "identifiant_pris"}


class TestRefusals:
    def test_a_timer_of_another_session_is_not_found(self, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)
        _, _, theirs = oven(fabrique)

        assert gesture(fabrique, member, session, "out", theirs) == {"status": "minuteur_introuvable"}
        assert gesture(fabrique, member, session, "out", uuid4()) == {"status": "minuteur_introuvable"}
        assert timer_row(fabrique, theirs) == ("running", None)
        assert gestures(fabrique, session) == []

    def test_a_session_of_another_household_is_not_found(self, fabrique: Fabrique) -> None:
        session, _, bake = oven(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        assert gesture(fabrique, stranger, session, "out", bake) == {"status": "session_introuvable"}
        assert timer_row(fabrique, bake) == ("running", None)

    def test_an_account_without_household_is_refused(self, fabrique: Fabrique) -> None:
        session, _, bake = oven(fabrique)

        assert gesture(fabrique, fabrique.compte(), session, "out", bake) == {"status": "aucun_foyer"}

    @pytest.mark.parametrize("kind", ["done", "skip", "pause", "OUT", None])
    def test_another_kind_is_an_invalid_parameter(self, fabrique: Fabrique, kind: str | None) -> None:
        session, member, bake = oven(fabrique)

        result = call(fabrique.admin, member, GESTURE, session, uuid4(), kind, bake)

        assert result == {"status": "parametre_invalide"}

    @pytest.mark.parametrize("missing", ["session", "key", "timer"])
    def test_a_missing_parameter_is_invalid(self, fabrique: Fabrique, missing: str) -> None:
        session, member, bake = oven(fabrique)
        parameters = {"session": session, "key": uuid4(), "timer": bake} | {missing: None}

        result = call(
            fabrique.admin,
            member,
            GESTURE,
            parameters["session"],
            parameters["key"],
            "out",
            parameters["timer"],
        )

        assert result == {"status": "parametre_invalide"}

    def test_a_member_out_of_the_crew_can_take_a_dish_out(self, fabrique: Fabrique) -> None:
        # Comme lire la cuisine : quiconque du foyer entend sonner peut sortir le plat.
        session, _, bake = oven(fabrique)
        neighbour = fabrique.personne(household_of(fabrique, session)).id

        assert gesture(fabrique, neighbour, session, "out", bake)["outcome"] == "applied"
        assert step_row(fabrique, session, "bake") == ("done", NOW, neighbour)

    def test_the_private_function_is_not_open_to_people(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)

        with pytest.raises(Exception, match="permission denied"):
            call(
                fabrique.admin,
                member,
                "select private.cuisiner_geste_de_minuteur(%s, 'out', %s, %s, now())",
                session,
                bake,
                member,
            )


def out_elsewhere(
    results: dict[str, Any], name: str, person: UUID, session: UUID, timer_id: UUID
) -> threading.Thread:
    """« Sorti » depuis un autre téléphone : sa propre connexion, dans un fil."""

    def run() -> None:
        with connecte(DSN_ADMIN) as connection:
            results[name] = call(connection, person, GESTURE, session, uuid4(), "out", timer_id)

    phone = threading.Thread(target=run)
    phone.start()
    return phone


class TestTwoPhones:
    def test_one_out_stops_it_everywhere(self, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (session,))
            phones = [
                out_elsewhere(results, "member", member, session, bake),
                out_elsewhere(results, "other", other, session, bake),
            ]
            wait_until_blocked(fabrique, "cuisiner_geste_de_minuteur", connections=2)
        for phone in phones:
            phone.join(10)

        assert sorted(result["outcome"] for result in results.values()) == ["already_done", "applied"]
        rests = one(
            fabrique,
            "select count(*) as n from public.cook_timer where session_id = %s and step_id = 'rest'",
            session,
        )
        assert rests["n"] == 1


class TestCustomTimer:
    def test_it_runs_from_the_server_time(self, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)
        timer_id = uuid4()

        result = custom(fabrique, member, session, timer_id=timer_id)

        ends_at = NOW + timedelta(minutes=8)
        assert result == {
            "status": "ok",
            "timer": {
                "id": str(timer_id),
                "minutes": 8,
                "label_code": "eggs",
                "started_at": NOW.isoformat(),
                "ends_at": ends_at.isoformat(),
            },
        }
        assert timer_of(fabrique, timer_id) == {
            "session_id": session,
            "step_id": None,
            "kind": "custom",
            "label_code": "eggs",
            "minutes": 8,
            "started_at": NOW,
            "ends_at": ends_at,
            "generation": 1,
            "state": "running",
            "done_at": None,
            "recipe_ids": [],
            "created_by": member,
        }
        timers = read(fabrique, session, 1)["timers"]
        assert [t["id"] for t in timers if t["step_id"] is None] == [str(timer_id)]

    def test_without_a_label(self, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)

        assert custom(fabrique, member, session, label_code=None)["timer"]["label_code"] is None

    def test_the_same_id_again_answers_the_timer_once(self, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)
        timer_id = uuid4()
        first = custom(fabrique, member, session, timer_id=timer_id)

        assert custom(fabrique, member, session, timer_id=timer_id) == first
        assert one(fabrique, "select count(*) as n from public.cook_timer where id = %s", timer_id)["n"] == 1

    @pytest.mark.parametrize("change", ["minutes", "label_code", "person", "session", "step timer"])
    def test_the_same_id_for_another_timer_is_taken(self, fabrique: Fabrique, change: str) -> None:
        session, member, bake = oven(fabrique)
        timer_id = uuid4()
        custom(fabrique, member, session, timer_id=timer_id)
        person, target = member, session
        if change == "person":
            person = fabrique.personne(household_of(fabrique, session)).id
        if change == "session":
            target, person, _ = oven(fabrique)
        if change == "step timer":
            timer_id = bake

        result = custom(
            fabrique,
            person,
            target,
            timer_id=timer_id,
            minutes=9 if change == "minutes" else 8,
            label_code="tea" if change == "label_code" else "eggs",
        )

        assert result == {"status": "identifiant_pris"}

    @pytest.mark.parametrize(
        ("minutes", "label_code"),
        [
            (0, "eggs"),
            (601, "eggs"),
            (None, "eggs"),
            (8, "Œufs"),
            (8, ""),
            (8, "a" * 41),
            (8, "_eggs"),
            (8, "egg s"),
        ],
    )
    def test_an_invalid_timer_is_refused(
        self, fabrique: Fabrique, minutes: int | None, label_code: str
    ) -> None:
        session, member, _ = oven(fabrique)

        result = call(fabrique.admin, member, CUSTOM, session, uuid4(), minutes, label_code)

        assert result == {"status": "parametre_invalide"}

    @pytest.mark.parametrize("minutes", [1, 600])
    def test_the_bounds_are_accepted(self, fabrique: Fabrique, minutes: int) -> None:
        session, member, _ = oven(fabrique)

        assert custom(fabrique, member, session, minutes=minutes, label_code="a" * 40)["status"] == "ok"

    def test_a_paused_session_gets_its_timer(self, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))

        assert custom(fabrique, member, session)["status"] == "ok"

    @pytest.mark.parametrize("state", ["to_store", "stopped"])
    def test_out_of_the_cooking_it_is_refused(self, fabrique: Fabrique, state: str) -> None:
        session, member, _ = oven(fabrique)
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (state, session))

        assert custom(fabrique, member, session) == {"status": "session_etat_incompatible", "state": state}

    def test_ten_running_custom_timers_are_the_most(self, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)
        timer(fabrique, session, None, RANG, state="done")
        for _ in range(10):
            assert custom(fabrique, member, session)["status"] == "ok"

        assert custom(fabrique, member, session) == {"status": "trop_de_minuteurs"}

    def test_another_household_does_not_find_the_session(self, fabrique: Fabrique) -> None:
        session, _, _ = oven(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        assert custom(fabrique, stranger, session) == {"status": "session_introuvable"}

    def test_an_account_without_household_is_refused(self, fabrique: Fabrique) -> None:
        session, _, _ = oven(fabrique)

        assert custom(fabrique, fabrique.compte(), session) == {"status": "aucun_foyer"}


async def post(
    application: httpx.AsyncClient, headers: dict[str, str], session: UUID, path: str, body: dict[str, Any]
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{session}/{path}",
        json=body,
        headers=headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
    )


class TestTheRoutes:
    async def test_out_answers_its_acknowledgement(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, bake = oven(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "out", "target_id": str(bake)},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body | {"done_at": None} == {
            "kind": "out",
            "timer_id": str(bake),
            "outcome": "applied",
            "step_id": "bake",
            "done_at": None,
            "finished": None,
        }
        assert datetime.fromisoformat(body["done_at"]) <= datetime.now(UTC)
        assert step_row(fabrique, session, "bake")[0] == "done"

    async def test_plus_five_answers_the_new_end(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, bake = oven(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "plus5", "target_id": str(bake)},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["kind"], body["timer_id"], body["outcome"]) == ("plus5", str(bake), "applied")
        assert datetime.fromisoformat(body["ends_at"]) == timer_of(fabrique, bake)["ends_at"]

    async def test_already_done_answers_200(self, application: httpx.AsyncClient, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)
        eaten = timer(fabrique, session, None, RANG, state="done")

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "plus5", "target_id": str(eaten)},
        )

        assert response.status_code == 200, response.text
        assert response.json() == {
            "kind": "plus5",
            "timer_id": str(eaten),
            "outcome": "already_done",
            "ends_at": None,
        }

    async def test_done_answers_its_kind(self, application: httpx.AsyncClient, fabrique: Fabrique) -> None:
        session, member, bake = oven(fabrique)
        await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "out", "target_id": str(bake)},
        )
        fabrique.admin.execute(
            "update public.cook_step_state set state = 'done', done_at = %s"
            " where session_id = %s and step_id = 'rest'",
            (NOW, session),
        )

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "done", "target_id": "plate"},
        )

        assert response.status_code == 200, response.text
        assert response.json()["kind"] == "done"

    async def test_an_unknown_timer_is_404(self, application: httpx.AsyncClient, fabrique: Fabrique) -> None:
        session, member, _ = oven(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "out", "target_id": str(uuid4())},
        )

        assert response.status_code == 404, response.text
        assert response.json()["code"] == "minuteur_introuvable"

    async def test_a_step_timer_after_the_cooking_is_409_with_the_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, bake = oven(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'stopped' where id = %s", (session,))

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "out", "target_id": str(bake)},
        )

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["state"]) == ("session_etat_incompatible", "stopped")

    async def test_the_key_of_another_gesture_is_409(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, bake = oven(fabrique)
        headers = cookie(fabrique.session(member))
        key = str(uuid4())
        await post(
            application, headers, session, "gestures", {"key": key, "kind": "out", "target_id": str(bake)}
        )

        response = await post(
            application, headers, session, "gestures", {"key": key, "kind": "plus5", "target_id": str(bake)}
        )

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "identifiant_pris"

    async def test_the_key_of_another_person_is_403(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, bake = oven(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        key = str(uuid4())
        body = {"key": key, "kind": "out", "target_id": str(bake)}
        await post(application, cookie(fabrique.session(member)), session, "gestures", body)

        response = await post(application, cookie(fabrique.session(other)), session, "gestures", body)

        assert response.status_code == 403, response.text
        assert response.json()["code"] == "geste_d_un_autre_compte"

    @pytest.mark.parametrize(
        "fields",
        [
            {"kind": "out", "target_id": "bake"},
            {"kind": "out", "cook_id": str(uuid4())},
            {"kind": "plus5", "at": "2026-11-12T18:40:00+00:00"},
            {"kind": "rinse"},
        ],
        ids=["step id", "cook id", "at", "unknown kind"],
    )
    async def test_a_malformed_timer_gesture_is_422(
        self, application: httpx.AsyncClient, fabrique: Fabrique, fields: dict[str, Any]
    ) -> None:
        session, member, bake = oven(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "target_id": str(bake)} | fields,
        )

        assert response.status_code == 422, response.text
        assert timer_row(fabrique, bake) == ("running", None)

    async def test_a_custom_timer_is_created(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = oven(fabrique)
        timer_id = uuid4()

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "timers",
            {"id": str(timer_id), "minutes": 8, "label_code": "eggs"},
        )

        assert response.status_code == 201, response.text
        body = response.json()
        assert (body["id"], body["minutes"], body["label_code"]) == (str(timer_id), 8, "eggs")
        assert datetime.fromisoformat(body["ends_at"]) - datetime.fromisoformat(
            body["started_at"]
        ) == timedelta(minutes=8)

    @pytest.mark.parametrize(
        "fields",
        [{"minutes": 0}, {"minutes": 601}, {"label_code": "Œufs"}, {"label_code": ""}, {"step_id": "bake"}],
        ids=["0 min", "601 min", "accent", "empty", "step"],
    )
    async def test_a_malformed_custom_timer_is_422(
        self, application: httpx.AsyncClient, fabrique: Fabrique, fields: dict[str, Any]
    ) -> None:
        session, member, _ = oven(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "timers",
            {"id": str(uuid4()), "minutes": 8} | fields,
        )

        assert response.status_code == 422, response.text

    @pytest.mark.parametrize(
        ("setup", "status", "code"),
        [
            ("taken", 409, "identifiant_pris"),
            ("stopped", 409, "session_etat_incompatible"),
            ("full", 409, "trop_de_minuteurs"),
        ],
    )
    async def test_a_custom_timer_refused_says_why(
        self, application: httpx.AsyncClient, fabrique: Fabrique, setup: str, status: int, code: str
    ) -> None:
        session, member, bake = oven(fabrique)
        timer_id = bake if setup == "taken" else uuid4()
        if setup == "stopped":
            fabrique.admin.execute(
                "update public.cook_session set state = 'stopped' where id = %s", (session,)
            )
        if setup == "full":
            for _ in range(10):
                timer(fabrique, session, None, NOW + timedelta(minutes=5))

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "timers",
            {"id": str(timer_id), "minutes": 8},
        )

        assert response.status_code == status, response.text
        assert response.json()["code"] == code
