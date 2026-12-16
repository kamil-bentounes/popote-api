"""« Fait » sur la carte en cours (spec § 11.2, K11 ; critères 14, 32, 45), par `public.cuisiner_fait`.

Le geste vise une étape, pas une version du plan : il est accepté tant que l'étape est la carte en cours de ce
cuisinier, et rejouable par sa clé. Chaque cas appelle la fonction comme la personne, à l'heure qu'il règle.
Données inventées ; un foyer neuf par cas.
"""

import json
import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import one, wait_until_blocked
from test_kitchen_cards import NOW, STARTED_AT, cook_ids, launched, read, step
from test_plan_current_http import household_of

pytestmark = pytest.mark.integration

DONE = "select public.cuisiner_fait(%s, %s, %s, %s)"


def call(
    connection: psycopg.Connection[Any], person: UUID, sql: str, *parameters: object, now: datetime = NOW
) -> Any:
    """Un appel comme la personne, dans sa transaction, sous `authenticated`, à l'heure `now`."""
    with connection.transaction(), connection.cursor() as cursor:
        cursor.execute(
            "select set_config('request.jwt.claims', %s, true), set_config('popote.maintenant', %s, true)",
            (json.dumps({"sub": str(person), "role": "authenticated"}), now.isoformat()),
        )
        cursor.execute("set local role authenticated")
        row = cursor.execute(sql, parameters).fetchone()
    assert row is not None
    return row[0]


def done(
    fabrique: Fabrique,
    person: UUID,
    session: UUID,
    step_id: str,
    *,
    key: UUID | None = None,
    cook: UUID | None = None,
    now: datetime = NOW,
) -> dict[str, Any]:
    result: dict[str, Any] = call(
        fabrique.admin, person, DONE, session, key or uuid4(), cook, step_id, now=now
    )
    return result


def crew(fabrique: Fabrique) -> tuple[UUID, UUID, UUID]:
    """Le cuisinier 1 est un membre ; le 2, un cuisinier sans compte qu'il a ajouté. Hacher libère la cuisson
    et le repos ; la cuisson libère le dressage."""
    session = launched(fabrique)
    member = fabrique.personne(household_of(fabrique, session)).id
    fabrique.admin.execute(
        "update public.cook_session_cook set person_id = %s, display_name = null"
        " where session_id = %s and rank = 1",
        (member, session),
    )
    fabrique.admin.execute(
        "update public.cook_session_cook set added_by = %s where session_id = %s and rank = 2",
        (member, session),
    )
    step(fabrique, session, "chop", 1, 1)
    step(fabrique, session, "mix", 2, 2)
    step(fabrique, session, "bake", 3, None, nature="alone", appliance="four", depends_on=("chop",))
    step(fabrique, session, "rest", 4, None, nature="alone", depends_on=("chop",))
    step(fabrique, session, "sauce", 5, 1)
    step(fabrique, session, "plate", 6, 1, depends_on=("bake",))
    step(fabrique, session, "garnish", 7, 2)
    return session, member, UUID(cook_ids(fabrique, session)[2])


def steps(fabrique: Fabrique, session: UUID) -> dict[str, tuple[str, datetime | None, UUID | None]]:
    rows = fabrique.admin.execute(
        "select step_id, state, done_at, done_by from public.cook_step_state where session_id = %s",
        (session,),
    ).fetchall()
    return {str(step_id): (state, done_at, done_by) for step_id, state, done_at, done_by in rows}


def written(fabrique: Fabrique, session: UUID) -> dict[str, Any]:
    """Tout ce qu'un « Fait » écrit : les étapes, les minuteurs, les gestes, la session."""
    return {
        "steps": steps(fabrique, session),
        "timers": fabrique.admin.execute(
            "select step_id, started_at, ends_at, state, created_by from public.cook_timer"
            " where session_id = %s order by step_id",
            (session,),
        ).fetchall(),
        "gestures": fabrique.admin.execute(
            "select key, person_id, kind, target_id, at, offline, result from public.cook_gesture"
            " where session_id = %s",
            (session,),
        ).fetchall(),
        "session": one(
            fabrique,
            "select state, version, inputs_epoch, last_activity_at, last_gesture_at"
            " from public.cook_session where id = %s",
            session,
        ),
    }


class TestDone:
    def test_the_current_card_is_done_and_the_next_one_is_given(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)

        result = done(fabrique, member, session, "chop")

        assert result == {"status": "ok", "step_id": "chop", "done_at": NOW.isoformat()}
        assert steps(fabrique, session)["chop"] == ("done", NOW, member)
        current = read(fabrique, session, 1)["current"]
        assert (current["step_id"], current["given_at"]) == ("sauce", NOW.isoformat())

    def test_it_starts_the_timers_it_frees_and_keeps_the_gesture(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        key = uuid4()

        done(fabrique, member, session, "chop", key=key)

        after = written(fabrique, session)
        ends_at = NOW + timedelta(minutes=10)
        assert after["timers"] == [
            ("bake", NOW, ends_at, "running", member),
            ("rest", NOW, ends_at, "running", member),
        ]
        kept = {"status": "ok", "step_id": "chop", "done_at": NOW.isoformat()}
        assert after["gestures"] == [(key, member, "done", "chop", NOW, False, kept)]

    def test_it_moves_the_inputs_of_the_plan_and_the_last_gesture(self, fabrique: Fabrique) -> None:
        # Un recalcul lu avant ce « Fait » ne se pose plus (T3).
        session, member, _ = crew(fabrique)
        fabrique.admin.execute(
            "update public.cook_session set last_activity_at = %s where id = %s", (STARTED_AT, session)
        )
        before = written(fabrique, session)["session"]

        done(fabrique, member, session, "chop")

        after = written(fabrique, session)["session"]
        assert after["inputs_epoch"] == before["inputs_epoch"] + 1
        assert (after["last_gesture_at"], after["last_activity_at"]) == (NOW, NOW)

    def test_the_screen_shared_with_a_guest_does_the_guest_s_card(self, fabrique: Fabrique) -> None:
        session, member, guest = crew(fabrique)

        assert done(fabrique, member, session, "mix", cook=guest)["status"] == "ok"
        assert steps(fabrique, session)["mix"] == ("done", NOW, member)


class TestReplay:
    def test_the_same_key_answers_the_kept_result_and_writes_nothing_more(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        key = uuid4()
        first = done(fabrique, member, session, "chop", key=key)
        before = written(fabrique, session)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))
        before["session"] |= {"state": "paused", "version": before["session"]["version"] + 1}

        again = done(fabrique, member, session, "chop", key=key, now=NOW + timedelta(minutes=5))

        assert again == first
        assert written(fabrique, session) == before

    def test_the_same_key_from_another_person_is_refused(self, fabrique: Fabrique) -> None:
        session, member, guest = crew(fabrique)
        key = uuid4()
        done(fabrique, member, session, "mix", key=key, cook=guest)
        other = fabrique.personne(household_of(fabrique, session)).id
        fabrique.admin.execute(
            "update public.cook_session_cook set added_by = %s where session_id = %s and rank = 2",
            (other, session),
        )

        assert done(fabrique, other, session, "mix", key=key, cook=guest) == {
            "status": "geste_d_un_autre_compte"
        }

    def test_the_same_key_for_another_step_is_refused(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        key = uuid4()
        done(fabrique, member, session, "chop", key=key)
        before = written(fabrique, session)

        assert done(fabrique, member, session, "sauce", key=key) == {"status": "identifiant_pris"}
        assert written(fabrique, session) == before


class TestNotTheCurrentCard:
    @pytest.mark.parametrize(
        ("step_id", "status"),
        [
            ("mix", "etape_deja_prise"),
            ("garnish", "etape_deja_prise"),
            ("sauce", "plan_perime"),
            ("bake", "plan_perime"),
            ("gone", "plan_perime"),
        ],
        ids=["other_s_current", "other_s_ahead", "own_ahead", "nobody_s", "unknown"],
    )
    def test_it_writes_nothing(self, fabrique: Fabrique, step_id: str, status: str) -> None:
        session, member, _ = crew(fabrique)
        before = written(fabrique, session)

        assert done(fabrique, member, session, step_id) == {"status": status}
        assert written(fabrique, session) == before

    def test_a_step_done_under_another_key_is_no_longer_the_card(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        done(fabrique, member, session, "chop")
        before = written(fabrique, session)

        assert done(fabrique, member, session, "chop", now=NOW + timedelta(minutes=1)) == {
            "status": "plan_perime"
        }
        assert written(fabrique, session) == before


class TestSharedScreen:
    def test_the_cook_of_a_member_is_done_from_the_screen_of_another(self, fabrique: Fabrique) -> None:
        """« On partage cet écran » (§ 11.1) : une carte par cuisinier, « chacune avec son Fait »."""
        session, _, _ = crew(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id

        result = done(fabrique, other, session, "chop", cook=UUID(cook_ids(fabrique, session)[1]))

        assert result["status"] == "ok", result
        assert steps(fabrique, session)["chop"] == ("done", NOW, other)


class TestRefusals:
    @pytest.mark.parametrize(
        ("cook", "step_id"), [("unknown", "chop"), ("guest_of_another", "mix"), ("none_of_his", "chop")]
    )
    def test_a_cook_that_is_not_his_is_refused(self, fabrique: Fabrique, cook: str, step_id: str) -> None:
        session, _, guest = crew(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        cook_id = {
            "unknown": uuid4(),
            "guest_of_another": guest,
            "none_of_his": None,
        }

        assert done(fabrique, other, session, step_id, cook=cook_id[cook]) == {
            "status": "geste_d_un_autre_compte"
        }

    def test_a_paused_session_is_refused_with_its_state(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        fabrique.admin.execute("update public.cook_session set state = 'paused' where id = %s", (session,))

        assert done(fabrique, member, session, "chop") == {
            "status": "session_etat_incompatible",
            "state": "paused",
        }

    def test_another_household_does_not_find_the_session(self, fabrique: Fabrique) -> None:
        session, _, _ = crew(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        assert done(fabrique, stranger, session, "chop") == {"status": "session_introuvable"}

    @pytest.mark.parametrize("missing", ["session", "key", "step"])
    def test_a_missing_parameter_is_refused(self, fabrique: Fabrique, missing: str) -> None:
        session, member, _ = crew(fabrique)
        parameters = {"session": session, "key": uuid4(), "step": "chop"} | {missing: None}
        before = written(fabrique, session)

        result = call(
            fabrique.admin, member, DONE, parameters["session"], parameters["key"], None, parameters["step"]
        )

        assert result == {"status": "parametre_invalide"}
        assert written(fabrique, session) == before

    def test_an_account_without_household_is_refused(self, fabrique: Fabrique) -> None:
        session, _, _ = crew(fabrique)

        assert done(fabrique, fabrique.compte(), session, "chop") == {"status": "aucun_foyer"}


def press_elsewhere(
    results: dict[str, Any], name: str, person: UUID, session: UUID, step_id: str, cook: UUID | None = None
) -> threading.Thread:
    """« Fait » depuis un autre téléphone : sa propre connexion, dans un fil."""

    def run() -> None:
        with connecte(DSN_ADMIN) as connection:
            results[name] = call(connection, person, DONE, session, uuid4(), cook, step_id)

    phone = threading.Thread(target=run)
    phone.start()
    return phone


class TestTwoPhones:
    def test_two_gestures_at_once_are_written_one_after_the_other(self, fabrique: Fabrique) -> None:
        # Le second attend le verrou de la session ; la suite de chacun vient de l'état écrit avant lui.
        session, member, guest = crew(fabrique)
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (session,))
            phones = [
                press_elsewhere(results, "chop", member, session, "chop"),
                press_elsewhere(results, "chop_again", member, session, "chop"),
                press_elsewhere(results, "mix", member, session, "mix", guest),
            ]
            wait_until_blocked(fabrique, "cuisiner_fait", connections=3)
        for phone in phones:
            phone.join(10)

        assert sorted((results["chop"]["status"], results["chop_again"]["status"])) == ["ok", "plan_perime"]
        assert results["mix"]["status"] == "ok"
        assert {step_id: state for step_id, (state, _, _) in steps(fabrique, session).items()} == {
            "chop": "done", "mix": "done", "bake": "todo", "rest": "todo", "sauce": "todo", "plate": "todo",
            "garnish": "todo",
        }  # fmt: skip

    def test_the_session_is_locked_before_the_steps(self, fabrique: Fabrique) -> None:
        # Qui tient la session peut toucher les étapes sans attendre le « Fait » qui attend la session.
        session, member, _ = crew(fabrique)
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("set local lock_timeout = '2s'")
            holder.execute("select 1 from public.cook_session where id = %s for update", (session,))
            phone = press_elsewhere(results, "chop", member, session, "chop")
            wait_until_blocked(fabrique, "cuisiner_fait")
            holder.execute(
                "update public.cook_step_state set text = 'Hache' where session_id = %s and step_id = 'chop'",
                (session,),
            )
        phone.join(10)

        assert results["chop"]["status"] == "ok"

    def test_every_step_is_locked_before_the_card_is_read(self, fabrique: Fabrique) -> None:
        # Ordre A4 : la session, puis toutes ses étapes ; une étape tenue ailleurs, même sans rapport, attend.
        session, member, _ = crew(fabrique)
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute(
                "select 1 from public.cook_step_state where session_id = %s and step_id = 'garnish'"
                " for update",
                (session,),
            )
            phone = press_elsewhere(results, "chop", member, session, "chop")
            wait_until_blocked(fabrique, "cuisiner_fait")
        phone.join(10)

        assert results["chop"]["status"] == "ok"
