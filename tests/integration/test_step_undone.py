"""Annuler un « Fait » (spec § 11.2, K11 ; critères 14, 31), par `public.cuisiner_annule_un_fait`, et les
« Fait » qu'« Annuler » peut encore défaire, par `public.cuisiner_faits_annulables`.

L'étape redevient à faire tant qu'aucune étape qui en dépend n'a été donnée à un cuisinier ; les minuteurs
qu'elle avait libérés s'arrêtent. Chaque cas appelle la fonction comme la personne, à l'heure qu'il règle.
Données inventées ; un foyer neuf par cas.
"""

import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import ready_session, wait_until_blocked
from test_kitchen_cards import NOW, STARTED_AT, cook_ids, launched, read, step, timer
from test_plan_current_http import household_of
from test_step_done import call, crew, done, steps, written

pytestmark = pytest.mark.integration

UNDO = "select public.cuisiner_annule_un_fait(%s, %s)"
UNDOABLE = "select public.cuisiner_faits_annulables(%s)"
LATER = NOW + timedelta(minutes=1)


def undo(
    fabrique: Fabrique, person: UUID, session: UUID, key: UUID, *, now: datetime = LATER
) -> dict[str, Any]:
    result: dict[str, Any] = call(fabrique.admin, person, UNDO, session, key, now=now)
    return result


def undoable(fabrique: Fabrique, person: UUID, session: UUID, *, now: datetime = LATER) -> set[UUID]:
    keys: list[UUID] = call(fabrique.admin, person, UNDOABLE, session, now=now)
    return set(keys)


def chopped(fabrique: Fabrique) -> tuple[UUID, UUID, UUID, UUID]:
    """L'équipage de `crew`, plus « servir » au cuisinier 2 après hacher ; hacher est fait à `NOW`."""
    session, member, guest = crew(fabrique)
    step(fabrique, session, "serve", 8, 2, depends_on=("chop",))
    key = uuid4()
    assert done(fabrique, member, session, "chop", key=key)["status"] == "ok"
    return session, member, guest, key


def finish(fabrique: Fabrique, session: UUID, *step_ids: str, state: str = "done") -> None:
    fabrique.admin.execute(
        "update public.cook_step_state set state = %s, done_at = case when %s = 'done' then %s end"
        " where session_id = %s and step_id = any(%s)",
        (state, state, NOW, session, list(step_ids)),
    )


def timers(fabrique: Fabrique, session: UUID) -> dict[str | None, str]:
    rows = fabrique.admin.execute(
        "select coalesce(step_id, 'custom'), state from public.cook_timer where session_id = %s", (session,)
    ).fetchall()
    return {step_id: state for step_id, state in rows}


class TestUndo:
    def test_the_step_is_to_do_again_and_the_timers_it_freed_stop(self, fabrique: Fabrique) -> None:
        session, member, _, key = chopped(fabrique)
        timer(fabrique, session, None, NOW + timedelta(minutes=30))

        result = undo(fabrique, member, session, key)

        assert result == {"status": "ok", "step_id": "chop", "cancelled_at": LATER.isoformat()}
        assert steps(fabrique, session)["chop"] == ("todo", None, None)
        assert timers(fabrique, session) == {"bake": "cancelled", "rest": "cancelled", "custom": "running"}
        assert read(fabrique, session, 1, now=LATER)["current"]["step_id"] == "chop"

    def test_it_marks_the_gesture_and_moves_the_inputs_of_the_plan(self, fabrique: Fabrique) -> None:
        session, member, _, key = chopped(fabrique)
        sauce = uuid4()
        done(fabrique, member, session, "sauce", key=sauce)
        fabrique.admin.execute(
            "update public.cook_session set last_activity_at = %s where id = %s", (STARTED_AT, session)
        )
        before = written(fabrique, session)["session"]

        undo(fabrique, member, session, key)

        after = written(fabrique, session)["session"]
        assert after["inputs_epoch"] == before["inputs_epoch"] + 1
        assert after["last_activity_at"] == LATER
        cancelled_at = fabrique.admin.execute(
            "select key, cancelled_at from public.cook_gesture where session_id = %s", (session,)
        ).fetchall()
        assert dict(cancelled_at) == {key: LATER, sauce: None}

    def test_a_rest_already_over_is_undone_with_it(self, fabrique: Fabrique) -> None:
        # Le repos fini à son minuteur n'a été donné à personne : rien n'empêche d'annuler.
        session, member, _, key = chopped(fabrique)
        over = NOW + timedelta(minutes=11)

        assert undo(fabrique, member, session, key, now=over)["status"] == "ok"
        assert timers(fabrique, session)["rest"] == "cancelled"

    def test_the_step_is_done_again_with_a_new_key(self, fabrique: Fabrique) -> None:
        session, member, _, key = chopped(fabrique)
        undo(fabrique, member, session, key)

        assert done(fabrique, member, session, "chop", now=LATER)["status"] == "ok"
        running = fabrique.admin.execute(
            "select step_id, started_at from public.cook_timer where session_id = %s and state = 'running'"
            " order by step_id",
            (session,),
        ).fetchall()
        assert running == [("bake", LATER), ("rest", LATER)]

    def test_the_guest_s_gesture_is_undone_by_who_did_it(self, fabrique: Fabrique) -> None:
        session, member, guest = crew(fabrique)
        key = uuid4()
        done(fabrique, member, session, "mix", key=key, cook=guest)

        assert undo(fabrique, member, session, key)["status"] == "ok"
        assert steps(fabrique, session)["mix"] == ("todo", None, None)

    def test_undoing_twice_answers_the_same_and_writes_nothing_more(self, fabrique: Fabrique) -> None:
        session, member, _, key = chopped(fabrique)
        first = undo(fabrique, member, session, key)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))
        before = written(fabrique, session)

        assert undo(fabrique, member, session, key, now=LATER + timedelta(minutes=5)) == first
        assert written(fabrique, session) == before


class TestTooLate:
    def test_a_step_given_to_a_cook_since_is_refused(self, fabrique: Fabrique) -> None:
        # Critère 31 : « servir » vient d'être donné au cuisinier 2, même pas commencé.
        session, member, _, key = chopped(fabrique)
        finish(fabrique, session, "mix", "garnish")
        assert read(fabrique, session, 2, now=LATER)["current"]["step_id"] == "serve"
        before = written(fabrique, session)

        assert undo(fabrique, member, session, key) == {
            "status": "annulation_impossible",
            "cook_id": cook_ids(fabrique, session)[1],
        }
        assert written(fabrique, session) == before

    def test_in_time_the_step_waiting_behind_another_card_does_not_stop_it(self, fabrique: Fabrique) -> None:
        session, member, _, key = chopped(fabrique)
        finish(fabrique, session, "mix")

        assert undo(fabrique, member, session, key)["status"] == "ok"

    @pytest.mark.parametrize("state", ["done", "skipped"])
    def test_a_step_finished_since_is_refused(self, fabrique: Fabrique, state: str) -> None:
        session, member, _, key = chopped(fabrique)
        finish(fabrique, session, "bake", state=state)
        before = written(fabrique, session)

        assert undo(fabrique, member, session, key)["status"] == "annulation_impossible"
        assert written(fabrique, session) == before

    def test_a_step_given_behind_a_rest_already_over_is_refused(self, fabrique: Fabrique) -> None:
        # « goûter » attend le repos, qui attend hacher : le repos fini, « goûter » est donné.
        session, member, _, key = chopped(fabrique)
        step(fabrique, session, "taste", 3, 2, depends_on=("rest",))
        finish(fabrique, session, "mix")
        over = NOW + timedelta(minutes=11)
        assert read(fabrique, session, 2, now=over)["current"]["step_id"] == "taste"

        assert undo(fabrique, member, session, key, now=over)["status"] == "annulation_impossible"

    def test_the_refusal_names_the_guest_whose_step_it_is(self, fabrique: Fabrique) -> None:
        session, member, guest = crew(fabrique)
        key = uuid4()
        done(fabrique, member, session, "mix", key=key, cook=guest)
        step(fabrique, session, "whisk", 8, 1, depends_on=("mix",), state="done", done_at=NOW)

        assert undo(fabrique, member, session, key) == {
            "status": "annulation_impossible",
            "cook_id": str(guest),
        }

    def test_the_refusal_names_no_cook_the_person_cannot_act_for(self, fabrique: Fabrique) -> None:
        # Un nouveau plan a pu donner l'étape au cuisinier sans compte d'une autre personne.
        session, member, _, key = chopped(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        fabrique.admin.execute(
            "update public.cook_session_cook set added_by = %s where session_id = %s and rank = 2",
            (other, session),
        )
        fabrique.admin.execute(
            "update public.cook_step_state set cook_index = 2 where session_id = %s and step_id = 'chop'",
            (session,),
        )
        finish(fabrique, session, "bake")

        assert undo(fabrique, member, session, key) == {"status": "annulation_impossible", "cook_id": None}

    def test_a_step_no_longer_done_is_refused(self, fabrique: Fabrique) -> None:
        session, member, _, key = chopped(fabrique)
        finish(fabrique, session, "chop", state="todo")

        assert undo(fabrique, member, session, key)["status"] == "annulation_impossible"

    def test_a_step_of_another_session_does_not_stop_it(self, fabrique: Fabrique) -> None:
        # Dans l'autre session, « griller » attend hacher et « tartiner » le repos ; ici, ni l'un ni l'autre.
        session, member, _, key = chopped(fabrique)
        step(fabrique, session, "toast", 9, 1, state="done", done_at=NOW)
        step(fabrique, session, "spread", 10, 1, state="done", done_at=NOW)
        other = launched(fabrique)
        step(fabrique, other, "chop", 1, 1)
        step(fabrique, other, "rest", 2, None, nature="alone", depends_on=("chop",))
        step(fabrique, other, "toast", 3, 1, depends_on=("chop",))
        step(fabrique, other, "spread", 4, 1, depends_on=("rest",))

        assert undo(fabrique, member, session, key)["status"] == "ok"

    def test_a_dropped_step_does_not_stop_it(self, fabrique: Fabrique) -> None:
        session, member, _, key = chopped(fabrique)
        finish(fabrique, session, "serve", state="dropped")

        assert undo(fabrique, member, session, key)["status"] == "ok"


class TestUndoable:
    """« Annuler » n'est offert que s'il réussirait (§ 11.2) : la même règle que l'annulation."""

    def test_my_done_is_offered_while_what_follows_waits_another_card(self, fabrique: Fabrique) -> None:
        session, member, _, key = chopped(fabrique)
        finish(fabrique, session, "mix")

        assert undoable(fabrique, member, session) == {key}

    def test_a_step_given_behind_it_since_takes_it_back(self, fabrique: Fabrique) -> None:
        # Critère 31 : « servir » vient d'être donné au cuisinier 2, même pas commencé.
        session, member, _, key = chopped(fabrique)
        finish(fabrique, session, "mix", "garnish")

        assert undoable(fabrique, member, session) == set()
        assert undo(fabrique, member, session, key)["status"] == "annulation_impossible"

    @pytest.mark.parametrize("state", ["done", "skipped"])
    def test_a_step_finished_behind_it_since_takes_it_back(self, fabrique: Fabrique, state: str) -> None:
        session, member, _, _ = chopped(fabrique)
        finish(fabrique, session, "bake", state=state)

        assert undoable(fabrique, member, session) == set()

    def test_only_my_dones_still_standing_are_offered_guest_s_included(self, fabrique: Fabrique) -> None:
        session, member, guest, key = chopped(fabrique)
        sauce, mix = uuid4(), uuid4()
        done(fabrique, member, session, "sauce", key=sauce)
        done(fabrique, member, session, "mix", key=mix, cook=guest)
        undo(fabrique, member, session, key)
        other = fabrique.personne(household_of(fabrique, session)).id

        assert undoable(fabrique, member, session) == {sauce, mix}
        assert undoable(fabrique, other, session) == set()

    def test_outside_the_cooking_nothing_is_offered(self, fabrique: Fabrique) -> None:
        session, member, _, _ = chopped(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))

        assert undoable(fabrique, member, session) == set()

    def test_another_household_reads_nothing(self, fabrique: Fabrique) -> None:
        session, _, _, _ = chopped(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        assert undoable(fabrique, stranger, session) == set()
        assert undoable(fabrique, fabrique.compte(), session) == set()


class TestRefusals:
    def test_the_gesture_of_another_person_is_not_his_to_undo(self, fabrique: Fabrique) -> None:
        session, _, _, key = chopped(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        before = written(fabrique, session)

        assert undo(fabrique, other, session, key) == {"status": "geste_d_un_autre_compte"}
        assert written(fabrique, session) == before

    def test_an_unknown_key_is_not_found(self, fabrique: Fabrique) -> None:
        session, member, _, _ = chopped(fabrique)

        assert undo(fabrique, member, session, uuid4()) == {"status": "geste_introuvable"}

    def test_a_key_of_another_kind_of_gesture_is_not_found(self, fabrique: Fabrique) -> None:
        session, member, _, _ = chopped(fabrique)
        key = uuid4()
        fabrique.admin.execute(
            "insert into public.cook_gesture (session_id, key, person_id, kind, target_id, at, result)"
            " values (%s, %s, %s, 'out', 'bake', %s, '{}')",
            (session, key, member, NOW),
        )

        assert undo(fabrique, member, session, key) == {"status": "geste_introuvable"}

    def test_the_key_of_another_session_of_the_household_is_not_found(self, fabrique: Fabrique) -> None:
        session, member, _, key = chopped(fabrique)
        other = ready_session(fabrique, household_of(fabrique, session))

        assert undo(fabrique, member, other, key) == {"status": "geste_introuvable"}

    def test_a_paused_session_is_refused_with_its_state(self, fabrique: Fabrique) -> None:
        session, member, _, key = chopped(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))

        assert undo(fabrique, member, session, key) == {
            "status": "session_etat_incompatible",
            "state": "paused",
        }

    def test_another_household_does_not_find_the_session(self, fabrique: Fabrique) -> None:
        session, _, _, key = chopped(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        assert undo(fabrique, stranger, session, key) == {"status": "session_introuvable"}

    def test_an_account_without_household_is_refused(self, fabrique: Fabrique) -> None:
        session, _, _, key = chopped(fabrique)

        assert undo(fabrique, fabrique.compte(), session, key) == {"status": "aucun_foyer"}

    @pytest.mark.parametrize("missing", ["session", "key"])
    def test_a_missing_parameter_is_refused(self, fabrique: Fabrique, missing: str) -> None:
        session, member, _, key = chopped(fabrique)
        parameters = {"session": session, "key": key} | {missing: None}

        assert call(fabrique.admin, member, UNDO, parameters["session"], parameters["key"], now=LATER) == {
            "status": "parametre_invalide"
        }


class TestLocks:
    def _undo_elsewhere(
        self, results: dict[str, Any], person: UUID, session: UUID, key: UUID
    ) -> threading.Thread:
        def run() -> None:
            with connecte(DSN_ADMIN) as connection:
                results["undo"] = call(connection, person, UNDO, session, key, now=LATER)

        phone = threading.Thread(target=run)
        phone.start()
        return phone

    def test_a_gesture_that_gives_the_step_behind_waits_for_the_session(self, fabrique: Fabrique) -> None:
        # « Fait » sur la garniture donnerait « servir » : l'annulation qui attend la session le voit.
        session, member, _, key = chopped(fabrique)
        finish(fabrique, session, "mix")
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (session,))
            phone = self._undo_elsewhere(results, member, session, key)
            wait_until_blocked(fabrique, "cuisiner_annule_un_fait")
            holder.execute(
                "update public.cook_step_state set state = 'done', done_at = %s"
                " where session_id = %s and step_id = 'garnish'",
                (NOW, session),
            )
        phone.join(10)

        assert results["undo"]["status"] == "annulation_impossible"

    def test_every_step_is_locked_before_the_cards_are_read(self, fabrique: Fabrique) -> None:
        session, member, _, key = chopped(fabrique)
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute(
                "select 1 from public.cook_step_state where session_id = %s and step_id = 'garnish'"
                " for update",
                (session,),
            )
            phone = self._undo_elsewhere(results, member, session, key)
            wait_until_blocked(fabrique, "cuisiner_annule_un_fait")
        phone.join(10)

        assert results["undo"]["status"] == "ok"
