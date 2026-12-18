"""« Passer », « Pause » et « Reprendre » (spec § 11.2, § 11.6 ; S10b).

« Passer » remet à plus tard une étape du cuisinier que rien n'attend : elle revient comme carte quand il
n'a plus rien d'autre à faire, et « Terminer quand même » la nomme. « Pause » suspend la session pour tout
le monde, les minuteurs continuent ; « Reprendre » la remet en cuisine et la finit si sa dernière étape
s'est finie pendant la pause. En SQL, puis de bout en bout par `POST /api/v1/cooking-sessions/{id}/gestures`
et `…/resumptions`. Données inventées ; un foyer neuf par cas.
"""

import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_ADMIN, connecte
from _fabrique import Fabrique
from _plan import one, wait_until_blocked
from test_cooking_end import session_row
from test_kitchen_cards import NOW, RECIPE, STARTED_AT, read, step, timer
from test_plan_current_http import household_of
from test_plan_jobs_http import WRITE
from test_step_done import call, crew, done, steps

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

SKIP = "select public.cuisiner_passe(%s, %s, %s, %s)"
PAUSE = "select public.cuisiner_met_en_pause(%s, %s)"
RESUME = "select public.cuisiner_reprend(%s)"
LATER = NOW + timedelta(minutes=20)


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def skip(
    fabrique: Fabrique,
    person: UUID,
    session: UUID,
    step_id: str,
    *,
    key: UUID | None = None,
    cook: UUID | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = call(fabrique.admin, person, SKIP, session, key or uuid4(), cook, step_id)
    return result


def pause(
    fabrique: Fabrique, person: UUID, session: UUID, *, key: UUID | None = None, now: datetime = NOW
) -> dict[str, Any]:
    result: dict[str, Any] = call(fabrique.admin, person, PAUSE, session, key or uuid4(), now=now)
    return result


def resume(fabrique: Fabrique, person: UUID, session: UUID, *, now: datetime = LATER) -> dict[str, Any]:
    result: dict[str, Any] = call(fabrique.admin, person, RESUME, session, now=now)
    return result


def epoch(fabrique: Fabrique, session: UUID) -> tuple[int, datetime | None]:
    row = one(
        fabrique, "select inputs_epoch, last_gesture_at from public.cook_session where id = %s", session
    )
    return row["inputs_epoch"], row["last_gesture_at"]


def pauses(fabrique: Fabrique, session: UUID) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select from_at, to_at from public.cook_pause where session_id = %s order by from_at", (session,)
    ).fetchall()


def gestures(fabrique: Fabrique, session: UUID) -> list[tuple[Any, ...]]:
    return fabrique.admin.execute(
        "select key, person_id, kind, target_id, at, offline, result from public.cook_gesture"
        " where session_id = %s order by created_at, key",
        (session,),
    ).fetchall()


def written(fabrique: Fabrique, session: UUID) -> list[Any]:
    """Tout ce que ces gestes écrivent : étapes, minuteurs, pauses, gestes et session."""
    return [
        steps(fabrique, session),
        fabrique.admin.execute(
            "select id, ends_at, state, done_at from public.cook_timer where session_id = %s order by id",
            (session,),
        ).fetchall(),
        pauses(fabrique, session),
        gestures(fabrique, session),
        session_row(fabrique, session),
        epoch(fabrique, session),
    ]


def set_state(fabrique: Fabrique, session: UUID, state: str) -> None:
    fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (state, session))


def paused(fabrique: Fabrique, session: UUID, since: datetime = NOW) -> None:
    set_state(fabrique, session, "paused")
    fabrique.admin.execute(
        "insert into public.cook_pause (session_id, from_at) values (%s, %s)", (session, since)
    )


def all_done_but(fabrique: Fabrique, session: UUID, *left: str) -> None:
    fabrique.admin.execute(
        "update public.cook_step_state set state = 'done', done_at = %s"
        " where session_id = %s and state = 'todo' and step_id <> all (%s)",
        (STARTED_AT, session, list(left)),
    )


class TestSkip:
    def test_the_current_card_is_put_aside_and_the_next_one_comes(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        step(fabrique, session, "wash", 0, 1)
        key = uuid4()
        before = epoch(fabrique, session)[0]

        result = skip(fabrique, member, session, "wash", key=key)

        assert result == {"status": "ok", "step_id": "wash"}
        assert steps(fabrique, session)["wash"] == ("skipped", None, None)
        assert read(fabrique, session, 1)["current"]["step_id"] == "chop"
        assert epoch(fabrique, session) == (before + 1, NOW)
        assert gestures(fabrique, session) == [(key, member, "skip", "wash", NOW, False, result)]

    def test_a_card_ahead_can_be_put_aside(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)

        assert skip(fabrique, member, session, "sauce") == {"status": "ok", "step_id": "sauce"}
        assert read(fabrique, session, 1)["current"]["step_id"] == "chop"

    def test_a_step_another_step_waits_for_is_not_passable(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        step(fabrique, session, "wash", 0, 1)
        step(fabrique, session, "toss", 9, 1, depends_on=("wash",), label_code="exit_take_out")
        before = written(fabrique, session)

        result = skip(fabrique, member, session, "wash")

        assert result == {
            "status": "etape_non_passable",
            "needed_by": [
                {"step_id": "toss", "label_code": "exit_take_out", "text": None, "recipe_ids": [str(RECIPE)]}
            ],
        }
        assert written(fabrique, session) == before

    def test_what_the_kitchen_says_passable_is_what_it_accepts(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        step(fabrique, session, "wash", 0, 1)
        step(fabrique, session, "toss", 9, 1, depends_on=("wash",))
        kitchen = read(fabrique, session, 1)
        offered = {card["step_id"]: card["passable"] for card in [kitchen["current"], *kitchen["ahead"]]}

        # Dans l'ordre du plan, passer une étape n'en rend aucune autre de la liste passable.
        accepted = {
            step_id: skip(fabrique, member, session, step_id)["status"] == "ok" for step_id in offered
        }

        assert offered == {"wash": False, "chop": False, "sauce": True, "plate": True, "toss": True}
        assert accepted == offered

    def test_a_step_waited_for_only_by_a_step_put_aside_is_passable(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        step(fabrique, session, "wash", 0, 1)
        step(fabrique, session, "toss", 9, 1, depends_on=("wash",), state="skipped")

        assert skip(fabrique, member, session, "wash")["status"] == "ok"

    def test_a_guest_cook_of_the_person_puts_his_step_aside(self, fabrique: Fabrique) -> None:
        session, member, guest = crew(fabrique)

        assert skip(fabrique, member, session, "mix", cook=guest) == {"status": "ok", "step_id": "mix"}
        assert steps(fabrique, session)["mix"][0] == "skipped"

    @pytest.mark.parametrize(
        ("step_id", "status"),
        [
            ("mix", "etape_deja_prise"),
            ("bake", "plan_perime"),
            ("nope", "plan_perime"),
            ("done_before", "plan_perime"),
            ("aside", "plan_perime"),
        ],
        ids=["another cook", "alone", "unknown", "done", "already aside"],
    )
    def test_a_step_that_is_not_his_to_do_is_refused(
        self, fabrique: Fabrique, step_id: str, status: str
    ) -> None:
        session, member, _ = crew(fabrique)
        step(fabrique, session, "done_before", 0, 1, state="done")
        step(fabrique, session, "aside", 10, 1, state="skipped")
        before = written(fabrique, session)

        assert skip(fabrique, member, session, step_id) == {"status": status}
        assert written(fabrique, session) == before

    def test_the_last_step_put_aside_comes_back_and_the_cooking_can_still_end_without_it(
        self, fabrique: Fabrique
    ) -> None:
        session, member, guest = crew(fabrique)
        all_done_but(fabrique, session, "garnish")

        skip(fabrique, member, session, "garnish", cook=guest)

        left = one(fabrique, "select private.cuisiner_reste_a_finir(%s, %s) as left", session, NOW)["left"]
        assert session_row(fabrique, session) == ("cooking", None)
        assert read(fabrique, session, 2)["current"]["step_id"] == "garnish"
        assert [unfinished["step_id"] for unfinished in left["steps"]] == ["garnish"]

    def test_a_step_put_aside_comes_back_when_the_cook_has_nothing_left(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        all_done_but(fabrique, session, "sauce", "plate", "bake")
        skip(fabrique, member, session, "sauce")

        # « plate » attend la cuisson : la carte passée ne revient pas avant ce qui reste du plan.
        assert read(fabrique, session, 1)["current"] is None
        all_done_but(fabrique, session, "sauce", "plate")
        assert read(fabrique, session, 1)["current"]["step_id"] == "plate"
        assert done(fabrique, member, session, "plate")["status"] == "ok"
        assert read(fabrique, session, 1)["current"]["step_id"] == "sauce"

    def test_done_on_the_step_back_finishes_the_cooking(self, fabrique: Fabrique) -> None:
        session, member, guest = crew(fabrique)
        all_done_but(fabrique, session, "garnish")
        skip(fabrique, member, session, "garnish", cook=guest)

        result = done(fabrique, member, session, "garnish", cook=guest)

        assert result["status"] == "ok" and result["finished"] is not None
        assert steps(fabrique, session)["garnish"] == ("done", NOW, member)
        assert session_row(fabrique, session)[0] == "to_store"

    def test_putting_aside_the_step_back_again_leaves_it_as_the_card(self, fabrique: Fabrique) -> None:
        session, member, guest = crew(fabrique)
        all_done_but(fabrique, session, "garnish")
        skip(fabrique, member, session, "garnish", cook=guest)
        before = epoch(fabrique, session)

        again = skip(fabrique, member, session, "garnish", cook=guest)

        assert again == {"status": "ok", "step_id": "garnish"}
        assert steps(fabrique, session)["garnish"][0] == "skipped"
        assert epoch(fabrique, session) == before
        assert read(fabrique, session, 2)["current"]["step_id"] == "garnish"

    @pytest.mark.parametrize("state", ["paused", "to_store"])
    def test_out_of_the_cooking_it_is_refused(self, fabrique: Fabrique, state: str) -> None:
        session, member, _ = crew(fabrique)
        set_state(fabrique, session, state)

        assert skip(fabrique, member, session, "sauce") == {
            "status": "session_etat_incompatible",
            "state": state,
        }
        assert steps(fabrique, session)["sauce"][0] == "todo"

    def test_a_cook_who_is_not_his_is_refused(self, fabrique: Fabrique) -> None:
        session, _, guest = crew(fabrique)
        stranger = fabrique.personne(household_of(fabrique, session)).id

        assert skip(fabrique, stranger, session, "mix", cook=guest) == {"status": "geste_d_un_autre_compte"}
        assert skip(fabrique, stranger, session, "sauce") == {"status": "geste_d_un_autre_compte"}


class TestTheKey:
    def test_the_same_key_gives_the_kept_result_without_doing_it_again(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        key = uuid4()
        first = skip(fabrique, member, session, "sauce", key=key)
        before = written(fabrique, session)

        assert skip(fabrique, member, session, "sauce", key=key) == first
        assert written(fabrique, session) == before

    def test_the_key_of_another_person_is_refused(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        key = uuid4()
        skip(fabrique, member, session, "sauce", key=key)

        assert skip(fabrique, other, session, "sauce", key=key) == {"status": "geste_d_un_autre_compte"}
        assert pause(fabrique, other, session, key=key) == {"status": "geste_d_un_autre_compte"}

    def test_the_key_of_another_gesture_is_taken(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        skipped, paused_key = uuid4(), uuid4()
        skip(fabrique, member, session, "sauce", key=skipped)
        pause(fabrique, member, session, key=paused_key)

        assert skip(fabrique, member, session, "plate", key=skipped) == {"status": "identifiant_pris"}
        assert pause(fabrique, member, session, key=skipped) == {"status": "identifiant_pris"}
        assert skip(fabrique, member, session, "plate", key=paused_key) == {"status": "identifiant_pris"}
        assert done(fabrique, member, session, "chop", key=skipped) == {"status": "identifiant_pris"}

    def test_a_refusal_keeps_nothing(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        key = uuid4()
        skip(fabrique, member, session, "mix", key=key)

        assert skip(fabrique, member, session, "sauce", key=key) == {"status": "ok", "step_id": "sauce"}


class TestPause:
    def test_the_session_is_paused_for_everyone_from_the_gesture(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        key = uuid4()
        before = epoch(fabrique, session)[0]

        result = pause(fabrique, member, session, key=key)

        assert result == {"status": "ok", "outcome": "applied", "paused_at": NOW.isoformat()}
        assert session_row(fabrique, session)[0] == "paused"
        assert pauses(fabrique, session) == [(NOW, None)]
        assert epoch(fabrique, session) == (before, NOW)
        assert gestures(fabrique, session) == [(key, member, "pause", None, NOW, False, result)]
        assert read(fabrique, session, 1)["session_state"] == "paused"

    def test_a_member_out_of_the_crew_can_pause(self, fabrique: Fabrique) -> None:
        session, _, _ = crew(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id

        assert pause(fabrique, other, session)["outcome"] == "applied"

    def test_the_timers_keep_running(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        bake = timer(fabrique, session, "bake", NOW + timedelta(minutes=5))

        pause(fabrique, member, session)

        timers = read(fabrique, session, 1, now=LATER)["timers"]
        assert [(running["id"], running["state"]) for running in timers] == [(str(bake), "ringing")]

    def test_a_second_pause_is_already_done_since_the_first(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        pause(fabrique, member, session)
        before = written(fabrique, session)

        result = pause(fabrique, member, session, now=LATER)

        assert result == {"status": "ok", "outcome": "already_done", "paused_at": NOW.isoformat()}
        assert written(fabrique, session)[:3] == before[:3]

    @pytest.mark.parametrize("state", ["to_store", "stopped"])
    def test_out_of_the_cooking_it_is_refused(self, fabrique: Fabrique, state: str) -> None:
        session, member, _ = crew(fabrique)
        set_state(fabrique, session, state)
        before = written(fabrique, session)

        assert pause(fabrique, member, session) == {"status": "session_etat_incompatible", "state": state}
        assert written(fabrique, session) == before

    def test_a_pause_again_at_the_instant_of_the_resumption_reopens_it(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        pause(fabrique, member, session)
        resume(fabrique, member, session, now=NOW)

        assert pause(fabrique, member, session)["outcome"] == "applied"
        assert pauses(fabrique, session) == [(NOW, None)]


class TestResume:
    def test_the_session_cooks_again_and_the_pause_is_closed(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        pause(fabrique, member, session)
        before = epoch(fabrique, session)[0]

        result = resume(fabrique, member, session)

        assert result == {"status": "ok", "state": "cooking", "finished": None}
        assert session_row(fabrique, session)[0] == "cooking"
        assert pauses(fabrique, session) == [(NOW, LATER)]
        assert epoch(fabrique, session) == (before + 1, LATER)
        assert read(fabrique, session, 1, now=LATER)["current"]["step_id"] == "chop"

    def test_the_end_is_pushed_back_by_the_pause(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        planned = read(fabrique, session, 1)["finish_at"]
        pause(fabrique, member, session)
        resume(fabrique, member, session)

        assert read(fabrique, session, 1, now=LATER)["finish_at"] > planned

    def test_a_rest_that_ended_during_the_pause_finishes_the_cooking(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        fabrique.admin.execute(
            "update public.cook_step_state set state = 'done', done_at = %s"
            " where session_id = %s and step_id <> 'rest'",
            (STARTED_AT + timedelta(minutes=10), session),
        )
        timer(fabrique, session, "rest", NOW + timedelta(minutes=5))
        pause(fabrique, member, session)

        result = resume(fabrique, member, session)

        # Elle a fini à 5 min dans la pause : la durée réelle ne compte que la cuisine.
        assert result["state"] == "to_store"
        assert result["finished"]["real_min"] == 40
        assert session_row(fabrique, session) == ("to_store", NOW + timedelta(minutes=5))

    def test_a_session_already_cooking_is_left_as_it_is(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        before = written(fabrique, session)

        assert resume(fabrique, member, session) == {"status": "ok", "state": "cooking", "finished": None}
        assert written(fabrique, session) == before

    @pytest.mark.parametrize("state", ["to_store", "stopped"])
    def test_an_ended_session_is_refused(self, fabrique: Fabrique, state: str) -> None:
        session, member, _ = crew(fabrique)
        set_state(fabrique, session, state)

        assert resume(fabrique, member, session) == {"status": "session_etat_incompatible", "state": state}

    def test_a_member_out_of_the_crew_can_resume(self, fabrique: Fabrique) -> None:
        session, _, _ = crew(fabrique)
        paused(fabrique, session)
        other = fabrique.personne(household_of(fabrique, session)).id

        assert resume(fabrique, other, session)["state"] == "cooking"


class TestRefusals:
    def test_another_household_does_not_see_the_session(self, fabrique: Fabrique) -> None:
        session, _, _ = crew(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id
        before = written(fabrique, session)

        assert skip(fabrique, stranger, session, "sauce") == {"status": "session_introuvable"}
        assert pause(fabrique, stranger, session) == {"status": "session_introuvable"}
        assert resume(fabrique, stranger, session) == {"status": "session_introuvable"}
        assert written(fabrique, session) == before

    def test_a_person_without_household_is_refused(self, fabrique: Fabrique) -> None:
        session, _, _ = crew(fabrique)
        nobody = fabrique.compte()

        assert skip(fabrique, nobody, session, "sauce") == {"status": "aucun_foyer"}
        assert pause(fabrique, nobody, session) == {"status": "aucun_foyer"}
        assert resume(fabrique, nobody, session) == {"status": "aucun_foyer"}

    def test_a_missing_parameter_is_refused(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)

        assert call(fabrique.admin, member, SKIP, session, uuid4(), None, None) == {
            "status": "parametre_invalide"
        }
        assert call(fabrique.admin, member, PAUSE, session, None) == {"status": "parametre_invalide"}
        assert call(fabrique.admin, member, RESUME, None) == {"status": "parametre_invalide"}

    @pytest.mark.parametrize(
        "sql",
        [
            "select private.cuisiner_passe(%s, 1, 'chop', now())",
            "select private.cuisiner_met_en_pause(%s, now())",
            "select private.cuisiner_geste_rejoue(%s, gen_random_uuid(), null, 'pause', null)",
        ],
    )
    def test_the_private_functions_are_out_of_reach(self, fabrique: Fabrique, sql: str) -> None:
        session, member, _ = crew(fabrique)

        with pytest.raises(Exception, match="permission denied"):
            call(fabrique.admin, member, sql, session)


def pause_elsewhere(results: dict[str, Any], name: str, person: UUID, session: UUID) -> threading.Thread:
    """« Pause » depuis un autre téléphone : sa propre connexion, dans un fil."""

    def run() -> None:
        with connecte(DSN_ADMIN) as connection:
            results[name] = call(connection, person, PAUSE, session, uuid4())

    phone = threading.Thread(target=run)
    phone.start()
    return phone


class TestTwoPhones:
    def test_two_pauses_at_once_open_one_pause(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        results: dict[str, Any] = {}

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (session,))
            phones = [
                pause_elsewhere(results, "member", member, session),
                pause_elsewhere(results, "other", other, session),
            ]
            wait_until_blocked(fabrique, "cuisiner_met_en_pause", connections=2)
        for phone in phones:
            phone.join(10)

        assert sorted(result["outcome"] for result in results.values()) == ["already_done", "applied"]
        assert pauses(fabrique, session) == [(NOW, None)]


async def post(
    application: httpx.AsyncClient,
    headers: dict[str, str],
    session: UUID,
    path: str,
    body: dict[str, Any] | None = None,
) -> httpx.Response:
    return await application.post(
        f"/api/v1/cooking-sessions/{session}/{path}",
        json=body,
        headers=headers | WRITE | {"Idempotency-Key": f'"{uuid4()}"'},
    )


class TestTheRoutes:
    async def test_skip_answers_its_acknowledgement(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "skip", "target_id": "sauce"},
        )

        assert (response.status_code, response.json()) == (200, {"kind": "skip", "step_id": "sauce"})

    async def test_a_step_waited_for_is_409_with_what_needs_it(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "skip", "target_id": "chop"},
        )

        assert response.status_code == 409, response.text
        body = response.json()
        assert body["code"] == "etape_non_passable"
        assert body["needed_by"] == [
            {"step_id": waiting, "label_code": None, "text": f"Étape {waiting}", "recipe_ids": [str(RECIPE)]}
            for waiting in ("bake", "rest")
        ]
        assert body["kitchen"]["current"]["step_id"] == "chop"

    async def test_another_cook_step_is_409_with_the_kitchen(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "skip", "target_id": "mix"},
        )

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "etape_deja_prise"
        assert response.json()["kitchen"]["current"]["step_id"] == "chop"

    async def test_pause_answers_its_acknowledgement(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "pause"},
        )

        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["kind"], body["outcome"]) == ("pause", "applied")
        assert body["paused_at"] is not None
        assert session_row(fabrique, session)[0] == "paused"

    async def test_a_pause_after_the_cooking_is_409_with_the_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)
        set_state(fabrique, session, "to_store")

        response = await post(
            application,
            cookie(fabrique.session(member)),
            session,
            "gestures",
            {"key": str(uuid4()), "kind": "pause"},
        )

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["state"]) == (
            "session_etat_incompatible",
            "to_store",
        )

    @pytest.mark.parametrize(
        "fields",
        [
            {"kind": "pause", "target_id": "chop"},
            {"kind": "pause", "cook_id": str(uuid4())},
            {"kind": "skip"},
            {"kind": "skip", "target_id": "chop", "at": "2026-11-12T18:40:00+00:00"},
        ],
        ids=["pause target", "pause cook", "skip without step", "at"],
    )
    async def test_a_malformed_gesture_is_422(
        self, application: httpx.AsyncClient, fabrique: Fabrique, fields: dict[str, Any]
    ) -> None:
        session, member, _ = crew(fabrique)

        response = await post(
            application, cookie(fabrique.session(member)), session, "gestures", {"key": str(uuid4())} | fields
        )

        assert response.status_code == 422, response.text
        assert session_row(fabrique, session)[0] == "cooking"

    async def test_resumption_answers_the_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)
        paused(fabrique, session)

        response = await post(application, cookie(fabrique.session(member)), session, "resumptions")

        assert (response.status_code, response.json()) == (200, {"state": "cooking", "finished": None})
        assert session_row(fabrique, session)[0] == "cooking"

    async def test_a_resumption_after_the_cooking_is_409_with_the_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)
        set_state(fabrique, session, "stopped")

        response = await post(application, cookie(fabrique.session(member)), session, "resumptions")

        assert response.status_code == 409, response.text
        assert (response.json()["code"], response.json()["state"]) == ("session_etat_incompatible", "stopped")
