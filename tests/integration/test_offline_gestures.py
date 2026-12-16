"""Les gestes faits hors ligne et leur heure bornée (spec § 19, D2 ; critères 18, 43, 45 ; S10b).

L'écran garde le jeton de synchro de sa dernière lecture et renvoie, avec chaque geste de sa file, le temps
écoulé depuis. L'API vérifie le jeton, recalcule l'heure, puis `public.cuisiner_geste_hors_ligne`, que
`popote_api` est seul à pouvoir exécuter, revérifie les bornes et applique le geste à cette heure. En SQL,
puis de bout en bout par `POST /api/v1/cooking-sessions/{id}/gestures`. Données inventées ; un foyer neuf par
cas.
"""

import base64
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _connexions import DSN_API, connecte
from _fabrique import Fabrique
from _plan import one
from test_cooking_end import session_row
from test_kitchen_cards import NOW, STARTED_AT, cook_ids
from test_plan_current_http import household_of
from test_skip_and_pause import gestures, paused, pauses, post
from test_step_done import call, crew, done, steps
from test_timer_gestures import gesture, oven, timer_of

from popote_api.domain.gestures import read_sync_token, sign_sync_token
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

OFFLINE = "select public.cuisiner_geste_hors_ligne(%s, %s, %s, %s, %s, %s, %s)"
KEY = bytes(range(32))
TWELVE_HOURS = timedelta(hours=12)


def offline(
    fabrique: Fabrique,
    person: UUID,
    session: UUID,
    kind: str,
    target: str | UUID | None,
    *,
    at: datetime,
    key: UUID | None = None,
    cook: UUID | None = None,
    now: datetime = NOW,
) -> dict[str, Any]:
    """Un geste hors ligne comme l'API l'envoie : sous `popote_api`, sans aucune revendication."""
    target_id = None if target is None else str(target)
    with connecte(DSN_API) as connection:
        connection.execute("select set_config('popote.maintenant', %s, true)", (now.isoformat(),))
        row = connection.execute(
            OFFLINE, (person, session, key or uuid4(), kind, target_id, cook, at)
        ).fetchone()
        connection.commit()
    assert row is not None
    result: dict[str, Any] = row[0]
    return result


def last_gesture_at(fabrique: Fabrique, session: UUID) -> datetime | None:
    moment: datetime | None = one(
        fabrique, "select last_gesture_at from public.cook_session where id = %s", session
    )["last_gesture_at"]
    return moment


class TestTheOfflineFunction:
    def test_a_done_takes_the_time_of_the_tap_and_starts_its_timers_then(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        tapped = NOW - timedelta(minutes=7)
        key = uuid4()

        result = offline(fabrique, member, session, "done", "chop", at=tapped, key=key)

        assert result == {"status": "ok", "step_id": "chop", "done_at": tapped.isoformat()}
        assert steps(fabrique, session)["chop"] == ("done", tapped, member)
        bake = one(
            fabrique,
            "select started_at, ends_at from public.cook_timer where session_id = %s and step_id = 'bake'",
            session,
        )
        assert (bake["started_at"], bake["ends_at"]) == (tapped, tapped + timedelta(minutes=10))
        assert gestures(fabrique, session) == [(key, member, "done", "chop", tapped, True, result)]

    def test_the_same_key_twice_has_one_effect(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        key = uuid4()
        first = offline(fabrique, member, session, "done", "chop", at=NOW - timedelta(minutes=7), key=key)

        again = offline(fabrique, member, session, "done", "chop", at=NOW - timedelta(minutes=3), key=key)

        assert again == first
        assert len(gestures(fabrique, session)) == 1
        assert steps(fabrique, session)["chop"][1] == NOW - timedelta(minutes=7)

    def test_an_online_gesture_replayed_offline_answers_its_kept_result(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        key = uuid4()
        first = done(fabrique, member, session, "chop", key=key)

        assert (
            offline(fabrique, member, session, "done", "chop", at=NOW - timedelta(minutes=1), key=key)
            == first
        )
        assert len(gestures(fabrique, session)) == 1

    def test_three_queued_dones_apply_in_order_at_their_own_times(self, fabrique: Fabrique) -> None:
        session, member, guest = crew(fabrique)
        times = [NOW - timedelta(minutes=minutes) for minutes in (30, 20, 10)]

        results = [
            offline(fabrique, member, session, "done", "chop", at=times[0]),
            offline(fabrique, member, session, "done", "sauce", at=times[1]),
            offline(fabrique, member, session, "done", "mix", at=times[2], cook=guest),
        ]

        assert [result["status"] for result in results] == ["ok", "ok", "ok"]
        written = steps(fabrique, session)
        assert [written[name][1] for name in ("chop", "sauce", "mix")] == times

    def test_a_gesture_by_another_person_under_the_same_key_is_refused(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        key = uuid4()
        offline(fabrique, member, session, "pause", None, at=NOW - timedelta(minutes=2), key=key)

        result = offline(fabrique, other, session, "pause", None, at=NOW - timedelta(minutes=1), key=key)

        assert result == {"status": "geste_d_un_autre_compte"}

    def test_a_timer_out_after_the_other_phone_s_is_already_done(self, fabrique: Fabrique) -> None:
        session, member, timer_id = oven(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        gesture(fabrique, other, session, "out", timer_id)

        result = offline(fabrique, member, session, "out", timer_id, at=NOW - timedelta(seconds=30))

        assert (result["status"], result["outcome"]) == ("ok", "already_done")
        assert timer_of(fabrique, timer_id)["done_at"] == NOW

    def test_a_timer_out_and_plus5_take_the_time_of_the_tap(self, fabrique: Fabrique) -> None:
        session, member, timer_id = oven(fabrique)
        tapped = NOW - timedelta(minutes=1)

        extended = offline(fabrique, member, session, "plus5", timer_id, at=tapped)
        out = offline(fabrique, member, session, "out", timer_id, at=NOW - timedelta(seconds=10))

        assert extended["ends_at"] == (tapped + timedelta(minutes=5)).isoformat()
        assert (out["outcome"], out["done_at"]) == ("applied", (NOW - timedelta(seconds=10)).isoformat())

    def test_skip_and_pause_take_the_time_of_the_tap(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        tapped = NOW - timedelta(minutes=4)

        assert offline(fabrique, member, session, "skip", "sauce", at=tapped - timedelta(minutes=1)) == {
            "status": "ok",
            "step_id": "sauce",
        }
        paused_now = offline(fabrique, member, session, "pause", None, at=tapped)

        assert paused_now == {"status": "ok", "outcome": "applied", "paused_at": tapped.isoformat()}
        assert steps(fabrique, session)["sauce"][0] == "skipped"
        assert pauses(fabrique, session) == [(tapped, None)]
        assert session_row(fabrique, session)[0] == "paused"

    def test_the_last_gesture_time_never_moves_back(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        done(fabrique, member, session, "chop")

        offline(fabrique, member, session, "skip", "sauce", at=NOW - timedelta(seconds=1), now=NOW)

        assert last_gesture_at(fabrique, session) == NOW


class TestTheBounds:
    @pytest.mark.parametrize(
        ("at", "now"),
        [
            (NOW + timedelta(seconds=2, milliseconds=1), NOW),
            (
                STARTED_AT + timedelta(hours=1) - TWELVE_HOURS - timedelta(milliseconds=1),
                STARTED_AT + timedelta(hours=1),
            ),
            (STARTED_AT - timedelta(milliseconds=1), NOW),
        ],
        ids=["future", "older than 12 h", "before the start"],
    )
    def test_a_time_out_of_bounds_is_refused_by_the_function_itself(
        self, fabrique: Fabrique, at: datetime, now: datetime
    ) -> None:
        session, member, _ = crew(fabrique)
        before = steps(fabrique, session)

        result = offline(fabrique, member, session, "done", "chop", at=at, now=now)

        assert result == {"status": "geste_hors_bornes"}
        assert steps(fabrique, session) == before
        assert gestures(fabrique, session) == []

    def test_the_bounds_are_inclusive(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        late = STARTED_AT + TWELVE_HOURS + timedelta(hours=1)

        assert offline(fabrique, member, session, "done", "chop", at=STARTED_AT)["status"] == "ok"
        assert (
            offline(fabrique, member, session, "done", "sauce", at=late - TWELVE_HOURS, now=late)["status"]
            == "ok"
        )
        assert (
            offline(fabrique, member, session, "pause", None, at=late + timedelta(seconds=2), now=late)[
                "status"
            ]
            == "ok"
        )

    def test_a_gesture_before_the_end_of_the_cook_s_previous_step_is_refused(
        self, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)
        offline(fabrique, member, session, "done", "chop", at=NOW - timedelta(minutes=10))

        refused = offline(fabrique, member, session, "skip", "sauce", at=NOW - timedelta(minutes=11))
        accepted = offline(fabrique, member, session, "skip", "sauce", at=NOW - timedelta(minutes=10))

        assert (refused, accepted["status"]) == ({"status": "geste_hors_bornes"}, "ok")

    def test_a_done_before_what_its_card_waits_for_ended_is_refused(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        fabrique.admin.execute(
            "update public.cook_step_state set state = 'done', done_at = %s"
            " where session_id = %s and step_id in ('chop', 'sauce')",
            (NOW - timedelta(minutes=30), session),
        )
        fabrique.admin.execute(
            "update public.cook_step_state set state = 'done', done_at = %s"
            " where session_id = %s and step_id = 'bake'",
            (NOW - timedelta(minutes=5), session),
        )

        refused = offline(fabrique, member, session, "done", "plate", at=NOW - timedelta(minutes=6))
        accepted = offline(fabrique, member, session, "done", "plate", at=NOW - timedelta(minutes=5))

        assert (refused, accepted["status"]) == ({"status": "geste_hors_bornes"}, "ok")

    @pytest.mark.parametrize("kind", ["out", "plus5"])
    def test_a_timer_gesture_before_its_timer_started_is_refused(self, fabrique: Fabrique, kind: str) -> None:
        session, member, timer_id = oven(fabrique)
        started_at = timer_of(fabrique, timer_id)["started_at"]
        before = timer_of(fabrique, timer_id)

        refused = offline(
            fabrique, member, session, kind, timer_id, at=started_at - timedelta(milliseconds=1)
        )

        assert refused == {"status": "geste_hors_bornes"}
        assert timer_of(fabrique, timer_id) == before
        assert offline(fabrique, member, session, kind, timer_id, at=started_at)["status"] == "ok"

    def test_a_pause_inside_a_pause_already_closed_is_refused(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        fabrique.admin.execute(
            "insert into public.cook_pause (session_id, from_at, to_at) values (%s, %s, %s)",
            (session, NOW - timedelta(minutes=20), NOW - timedelta(minutes=10)),
        )

        refused = offline(fabrique, member, session, "pause", None, at=NOW - timedelta(minutes=15))
        accepted = offline(fabrique, member, session, "pause", None, at=NOW - timedelta(minutes=10))

        assert (refused, accepted["status"]) == ({"status": "geste_hors_bornes"}, "ok")
        assert pauses(fabrique, session) == [
            (NOW - timedelta(minutes=20), NOW - timedelta(minutes=10)),
            (NOW - timedelta(minutes=10), None),
        ]


class TestTheRefusals:
    def test_a_person_of_another_household_does_not_find_the_session(self, fabrique: Fabrique) -> None:
        session, _, _ = crew(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        result = offline(fabrique, stranger, session, "pause", None, at=NOW)

        assert result == {"status": "session_introuvable"}
        assert pauses(fabrique, session) == []

    def test_a_person_without_a_household_is_refused(self, fabrique: Fabrique) -> None:
        session, _, _ = crew(fabrique)

        assert offline(fabrique, uuid4(), session, "pause", None, at=NOW) == {"status": "aucun_foyer"}

    def test_a_member_s_cook_is_done_offline_from_the_screen_of_another(self, fabrique: Fabrique) -> None:
        session, _, _ = crew(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        member_cook = UUID(cook_ids(fabrique, session)[1])
        at = NOW - timedelta(minutes=1)

        result = offline(fabrique, other, session, "done", "chop", at=at, cook=member_cook)

        assert result["status"] == "ok", result
        assert steps(fabrique, session)["chop"] == ("done", at, other)

    def test_a_cook_that_is_not_his_is_refused(self, fabrique: Fabrique) -> None:
        session, member, guest = crew(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id

        assert offline(fabrique, other, session, "done", "mix", at=NOW, cook=guest) == {
            "status": "geste_d_un_autre_compte"
        }
        assert offline(fabrique, other, session, "done", "chop", at=NOW) == {
            "status": "geste_d_un_autre_compte"
        }
        assert steps(fabrique, session)["mix"][0] == "todo"
        assert member != other

    def test_a_done_out_of_the_cooking_is_refused_with_the_state(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)
        paused(fabrique, session)

        assert offline(fabrique, member, session, "done", "chop", at=NOW) == {
            "status": "session_etat_incompatible",
            "state": "paused",
        }

    @pytest.mark.parametrize(
        ("kind", "target"),
        [("rinse", "chop"), ("done", None), ("pause", "chop"), ("out", "bake"), (None, None)],
    )
    def test_a_malformed_gesture_is_refused(
        self, fabrique: Fabrique, kind: str | None, target: str | None
    ) -> None:
        session, member, _ = crew(fabrique)

        result = offline(fabrique, member, session, kind, target, at=NOW)  # type: ignore[arg-type]

        assert result == {"status": "parametre_invalide"}

    @pytest.mark.parametrize("kind", ["out", "pause"])
    def test_a_helped_cook_only_goes_with_a_step_gesture(self, fabrique: Fabrique, kind: str) -> None:
        session, member, timer_id = oven(fabrique)
        target = timer_id if kind == "out" else None

        result = offline(fabrique, member, session, kind, target, at=NOW, cook=uuid4())

        assert result == {"status": "parametre_invalide"}
        assert gestures(fabrique, session) == []

    @pytest.mark.parametrize("role", ["anon", "authenticated", "service_role", "popote_internal"])
    def test_no_role_of_a_person_or_of_the_service_can_run_it(self, fabrique: Fabrique, role: str) -> None:
        signature = "public.cuisiner_geste_hors_ligne(uuid, uuid, uuid, text, text, uuid, timestamptz)"
        allowed = fabrique.admin.execute(
            "select has_function_privilege(%s, %s, 'execute'),"
            " has_function_privilege('popote_api', %s, 'execute')",
            (role, signature, signature),
        ).fetchone()

        assert allowed == (False, True)

    def test_an_open_supabase_client_cannot_forge_a_time(self, fabrique: Fabrique) -> None:
        session, member, _ = crew(fabrique)

        with pytest.raises(Exception, match="permission denied"):
            call(fabrique.admin, member, OFFLINE, member, session, uuid4(), "done", "chop", None, NOW)


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch, sync_token_key=base64.b64encode(KEY).decode()))


async def sync_token(application: httpx.AsyncClient, headers: dict[str, str], session: UUID) -> str:
    response = await application.get(f"/api/v1/cooking-sessions/{session}/kitchen", headers=headers)
    assert response.status_code == 200, response.text
    token: str = response.json()["sync_token"]
    return token


def issued_at(token: str, session: UUID, person: UUID) -> datetime:
    return read_sync_token(token, (KEY,), session_id=session, person_id=person)


class TestTheRoute:
    async def test_the_kitchen_signs_a_token_for_the_person_and_the_session(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)
        headers = cookie(fabrique.session(member))

        first = await application.get(f"/api/v1/cooking-sessions/{session}/kitchen", headers=headers)
        second = await application.get(f"/api/v1/cooking-sessions/{session}/kitchen", headers=headers)

        assert first.status_code == 200, first.text
        token = first.json()["sync_token"]
        server_now = datetime.fromisoformat(first.json()["server_now"])
        assert issued_at(token, session, member) == server_now.replace(
            microsecond=server_now.microsecond // 1000 * 1000
        )
        assert second.json()["sync_token"] != token
        assert second.headers["ETag"] == first.headers["ETag"]

    async def test_an_offline_done_is_applied_at_the_time_of_the_tap(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)
        headers = cookie(fabrique.session(member))
        token = await sync_token(application, headers, session)
        key = uuid4()
        body = {"key": str(key), "kind": "done", "target_id": "chop", "sync_token": token, "elapsed_ms": 250}

        first = await post(application, headers, session, "gestures", body)
        again = await post(application, headers, session, "gestures", body)

        tapped = issued_at(token, session, member) + timedelta(milliseconds=250)
        assert first.status_code == 200, first.text
        assert first.json() == {
            "kind": "done",
            "step_id": "chop",
            "done_at": tapped.isoformat().replace("+00:00", "Z"),
            "finished": None,
        }
        assert again.json() == first.json()
        assert [(row[0], row[4], row[5]) for row in gestures(fabrique, session)] == [(key, tapped, True)]

    async def test_every_gesture_kind_goes_offline(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, timer_id = oven(fabrique)
        headers = cookie(fabrique.session(member))
        token = await sync_token(application, headers, session)
        queue = [
            {"kind": "plus5", "target_id": str(timer_id)},
            {"kind": "out", "target_id": str(timer_id)},
            {"kind": "skip", "target_id": "plate"},
            {"kind": "pause"},
        ]

        kinds = []
        for elapsed, queued in enumerate(queue):
            body = queued | {"key": str(uuid4()), "sync_token": token, "elapsed_ms": elapsed}
            response = await post(application, headers, session, "gestures", body)
            assert response.status_code == 200, response.text
            kinds.append(response.json()["kind"])

        assert kinds == ["plus5", "out", "skip", "pause"]
        assert all(row[5] for row in gestures(fabrique, session))
        assert session_row(fabrique, session)[0] == "paused"

    async def test_a_token_that_is_not_ours_for_them_is_422(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)
        headers = cookie(fabrique.session(member))
        now = datetime.now(UTC)
        forged = [
            sign_sync_token(bytes(32), session_id=session, person_id=member, issued_at=now),
            sign_sync_token(KEY, session_id=uuid4(), person_id=member, issued_at=now),
            sign_sync_token(KEY, session_id=session, person_id=uuid4(), issued_at=now),
            "pas-un-jeton",
        ]

        for token in forged:
            body = {"key": str(uuid4()), "kind": "pause", "sync_token": token, "elapsed_ms": 0}
            response = await post(application, headers, session, "gestures", body)
            assert response.status_code == 422, response.text
            assert response.json()["code"] == "jeton_de_synchro_invalide"
        assert session_row(fabrique, session)[0] == "cooking"

    async def test_a_time_in_the_future_or_too_old_is_422(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)
        headers = cookie(fabrique.session(member))
        now = datetime.now(UTC)
        cases = [
            (sign_sync_token(KEY, session_id=session, person_id=member, issued_at=now), 60_000),
            (
                sign_sync_token(
                    KEY, session_id=session, person_id=member, issued_at=now - timedelta(hours=13)
                ),
                0,
            ),
        ]

        for token, elapsed in cases:
            body = {"key": str(uuid4()), "kind": "pause", "sync_token": token, "elapsed_ms": elapsed}
            response = await post(application, headers, session, "gestures", body)
            assert response.status_code == 422, response.text
            assert response.json()["code"] == "geste_hors_bornes"
        assert session_row(fabrique, session)[0] == "cooking"

    async def test_a_time_before_the_previous_step_is_422_from_the_database(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)
        headers = cookie(fabrique.session(member))
        token = await sync_token(application, headers, session)
        fabrique.admin.execute(
            "update public.cook_step_state set state = 'done', done_at = %s"
            " where session_id = %s and step_id = 'chop'",
            (issued_at(token, session, member) + timedelta(milliseconds=1), session),
        )
        body = {
            "key": str(uuid4()),
            "kind": "skip",
            "target_id": "sauce",
            "sync_token": token,
            "elapsed_ms": 0,
        }

        response = await post(application, headers, session, "gestures", body)

        assert response.status_code == 422, response.text
        assert response.json()["code"] == "geste_hors_bornes"
        assert steps(fabrique, session)["sauce"][0] == "todo"

    async def test_a_gesture_replayed_by_another_person_is_403(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        key = str(uuid4())
        for person in (member, other):
            headers = cookie(fabrique.session(person))
            token = await sync_token(application, headers, session)
            response = await post(
                application,
                headers,
                session,
                "gestures",
                {"key": key, "kind": "pause", "sync_token": token, "elapsed_ms": 0},
            )

        assert response.status_code == 403, response.text
        assert response.json()["code"] == "geste_d_un_autre_compte"

    async def test_a_refused_done_answers_the_kitchen_with_a_fresh_token(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)
        headers = cookie(fabrique.session(member))
        token = await sync_token(application, headers, session)
        body = {
            "key": str(uuid4()),
            "kind": "done",
            "target_id": "sauce",
            "sync_token": token,
            "elapsed_ms": 0,
        }

        response = await post(application, headers, session, "gestures", body)

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "plan_perime"
        assert response.json()["kitchen"]["current"]["step_id"] == "chop"
        assert issued_at(response.json()["kitchen"]["sync_token"], session, member) >= issued_at(
            token, session, member
        )

    @pytest.mark.parametrize(
        "extra",
        [
            {"at": "2026-11-12T18:30:00Z"},
            {"sync_token": "x.y"},
            {"elapsed_ms": 0},
            {"sync_token": "x.y", "elapsed_ms": -1},
            {"sync_token": "x.y", "elapsed_ms": 12 * 3_600_000 + 1},
        ],
        ids=["an instant", "a token alone", "an elapsed time alone", "a negative time", "more than 12 h"],
    )
    async def test_a_body_with_a_client_instant_or_half_a_sync_is_422(
        self, application: httpx.AsyncClient, fabrique: Fabrique, extra: dict[str, Any]
    ) -> None:
        session, member, _ = crew(fabrique)
        body = {"key": str(uuid4()), "kind": "pause"} | extra

        response = await post(application, cookie(fabrique.session(member)), session, "gestures", body)

        assert response.status_code == 422, response.text
        assert session_row(fabrique, session)[0] == "cooking"

    async def test_without_a_key_the_kitchen_signs_nothing_and_no_token_is_read(
        self, base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique
    ) -> None:
        session, member, _ = crew(fabrique)
        headers = cookie(fabrique.session(member))
        token = sign_sync_token(KEY, session_id=session, person_id=member, issued_at=datetime.now(UTC))
        async with client_de(application_de_test(base, monkeypatch)) as keyless:
            kitchen = await keyless.get(f"/api/v1/cooking-sessions/{session}/kitchen", headers=headers)
            body = {"key": str(uuid4()), "kind": "pause", "sync_token": token, "elapsed_ms": 0}
            response = await post(keyless, headers, session, "gestures", body)

        assert kitchen.json()["sync_token"] is None
        assert (response.status_code, response.json()["code"]) == (422, "jeton_de_synchro_invalide")
