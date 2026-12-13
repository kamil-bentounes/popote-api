"""Un seul appareil à la fois écoute en mains libres par session (spec § 11.5, critère 52 ; plan A17).

L'appareil est la session de connexion qui fait la requête. Il prend l'écoute pour 60 s et la reprend tant
qu'il écoute ; un autre appareil apprend qui écoute (« … écoute déjà sur son téléphone. »). Un bail passé,
une session de connexion fermée ou un départ du foyer libèrent l'écoute. En SQL, puis de bout en bout par
`POST` et `DELETE /api/v1/cooking-sessions/{id}/hands-free` et la cuisine lue. Données inventées ; un foyer
neuf par cas.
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
from _plan import wait_until_blocked
from test_kitchen_cards import NOW
from test_kitchen_crew import started
from test_plan_current_http import household_of
from test_plan_jobs_http import WRITE
from test_step_done import call

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

TAKE = "select public.cuisiner_prend_l_ecoute(%s, %s)"
RELEASE = "select public.cuisiner_rend_l_ecoute(%s, %s)"
WHO = "select public.cuisiner_qui_ecoute(%s, %s)"
LEASE = timedelta(seconds=60)


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def take(fabrique: Fabrique, person: UUID, session: UUID, device: UUID, *, now: datetime = NOW) -> Any:
    return call(fabrique.admin, person, TAKE, session, device, now=now)


def release(fabrique: Fabrique, person: UUID, session: UUID, device: UUID, *, now: datetime = NOW) -> Any:
    return call(fabrique.admin, person, RELEASE, session, device, now=now)


def who(fabrique: Fabrique, person: UUID, session: UUID, device: UUID, *, now: datetime = NOW) -> Any:
    return call(fabrique.admin, person, WHO, session, device, now=now)


def listening(fabrique: Fabrique) -> tuple[UUID, UUID, UUID, UUID]:
    """Une session en cuisine, son membre et l'appareil qui y écoute, et un autre membre du foyer."""
    session, member, _ = started(fabrique)
    device = fabrique.session(member).id
    assert take(fabrique, member, session, device)["outcome"] == "taken"
    return session, member, device, fabrique.personne(household_of(fabrique, session)).id


def lease(fabrique: Fabrique, session: UUID) -> tuple[Any, ...]:
    row = fabrique.admin.execute(
        "select hands_free_device, hands_free_until from public.cook_session where id = %s", (session,)
    ).fetchone()
    assert row is not None
    return tuple(row)


def session_marks(fabrique: Fabrique, session: UUID) -> tuple[Any, ...]:
    row = fabrique.admin.execute(
        "select version, inputs_epoch, last_activity_at, last_gesture_at"
        " from public.cook_session where id = %s",
        (session,),
    ).fetchone()
    assert row is not None
    return tuple(row)


def set_state(fabrique: Fabrique, session: UUID, state: str) -> None:
    fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (state, session))


class TestTaking:
    def test_a_device_takes_the_listening_for_a_minute(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        device = fabrique.session(member).id

        result = take(fabrique, member, session, device)

        assert (result["status"], result["outcome"]) == ("ok", "taken")
        assert datetime.fromisoformat(result["expires_at"]) == NOW + LEASE
        assert lease(fabrique, session) == (device, NOW + LEASE)

    def test_the_listening_device_renews_it(self, fabrique: Fabrique) -> None:
        session, member, device, _ = listening(fabrique)
        later = NOW + timedelta(seconds=20)

        result = take(fabrique, member, session, device, now=later)

        assert result["outcome"] == "renewed"
        assert lease(fabrique, session) == (device, later + LEASE)

    @pytest.mark.parametrize("by", ["another_member", "the_same_member"])
    def test_another_device_learns_who_listens_and_changes_nothing(self, fabrique: Fabrique, by: str) -> None:
        session, member, device, other = listening(fabrique)
        person = other if by == "another_member" else member

        result = take(fabrique, person, session, fabrique.session(person).id, now=NOW + timedelta(seconds=59))

        taken = {"person_id": str(member), "mine": False}
        assert result == {"status": "mains_libres_prises", "listener": taken}
        assert lease(fabrique, session) == (device, NOW + LEASE)

    def test_a_lapsed_lease_is_free_for_another_device(self, fabrique: Fabrique) -> None:
        session, _, _, other = listening(fabrique)
        their_device = fabrique.session(other).id

        result = take(fabrique, other, session, their_device, now=NOW + LEASE)

        assert result["outcome"] == "taken"
        assert lease(fabrique, session)[0] == their_device

    @pytest.mark.parametrize(
        "ending",
        [
            "update public.login_session set revoked_at = now() where id = %(device)s",
            "update public.login_session set expires_at = now() - interval '1 second' where id = %(device)s",
            "delete from public.login_session where id = %(device)s",
            "update public.user_profile set household_id = %(elsewhere)s where id = %(member)s",
        ],
        ids=["signed_out", "expired", "deleted", "left_the_household"],
    )
    def test_a_listener_gone_frees_the_listening(self, fabrique: Fabrique, ending: str) -> None:
        session, member, device, other = listening(fabrique)
        fabrique.admin.execute(ending, {"device": device, "member": member, "elsewhere": fabrique.foyer()})

        assert take(fabrique, other, session, fabrique.session(other).id)["outcome"] == "taken"

    def test_the_paused_kitchen_still_listens(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        set_state(fabrique, session, "paused")

        assert take(fabrique, member, session, fabrique.session(member).id)["outcome"] == "taken"

    @pytest.mark.parametrize("state", ["to_store", "stopped"])
    def test_out_of_the_cooking_nobody_listens(self, fabrique: Fabrique, state: str) -> None:
        session, member, _ = started(fabrique)
        set_state(fabrique, session, state)

        result = take(fabrique, member, session, fabrique.session(member).id)

        assert result == {"status": "session_etat_incompatible", "state": state}
        assert lease(fabrique, session) == (None, None)

    @pytest.mark.parametrize("device", ["of_another_person", "signed_out", "unknown"])
    def test_a_device_not_a_live_one_of_mine_is_refused(self, fabrique: Fabrique, device: str) -> None:
        session, member, _ = started(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        devices = {
            "of_another_person": fabrique.session(other).id,
            "signed_out": fabrique.session(member, revoquee=True).id,
            "unknown": uuid4(),
        }

        assert take(fabrique, member, session, devices[device]) == {"status": "session_inconnue"}
        assert lease(fabrique, session) == (None, None)

    def test_another_household_finds_no_session(self, fabrique: Fabrique) -> None:
        session, _, _ = started(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        assert take(fabrique, stranger, session, fabrique.session(stranger).id) == {
            "status": "session_introuvable"
        }
        assert lease(fabrique, session) == (None, None)


class TestNotAChangeOfTheSession:
    def test_listening_moves_neither_the_version_nor_the_plan_inputs_nor_the_activity(
        self, fabrique: Fabrique
    ) -> None:
        session, member, _ = started(fabrique)
        device = fabrique.session(member).id
        before = session_marks(fabrique, session)

        take(fabrique, member, session, device)
        take(fabrique, member, session, device, now=NOW + timedelta(seconds=20))
        release(fabrique, member, session, device)

        assert session_marks(fabrique, session) == before

    def test_any_other_change_still_moves_the_version(self, fabrique: Fabrique) -> None:
        session, _, _, _ = listening(fabrique)
        version = session_marks(fabrique, session)[0]

        fabrique.admin.execute(
            "update public.cook_session set hands_free_device = null, hands_free_until = null,"
            " last_activity_at = last_activity_at + interval '1 second' where id = %s",
            (session,),
        )

        assert session_marks(fabrique, session)[0] == version + 1


class TestReleasing:
    def test_the_listening_device_releases_it_for_another(self, fabrique: Fabrique) -> None:
        session, member, device, other = listening(fabrique)

        assert release(fabrique, member, session, device) == {"status": "ok", "outcome": "released"}
        assert lease(fabrique, session) == (None, None)
        assert take(fabrique, other, session, fabrique.session(other).id)["outcome"] == "taken"

    def test_another_device_releases_nothing(self, fabrique: Fabrique) -> None:
        session, member, device, other = listening(fabrique)

        for person in (other, member):
            result = release(fabrique, person, session, fabrique.session(person).id)
            assert result == {"status": "ok", "outcome": "already_done"}
        assert lease(fabrique, session) == (device, NOW + LEASE)

    def test_the_listening_is_released_after_the_cooking(self, fabrique: Fabrique) -> None:
        session, member, device, _ = listening(fabrique)
        set_state(fabrique, session, "to_store")

        assert release(fabrique, member, session, device)["outcome"] == "released"

    def test_nobody_releases_with_the_device_of_another(self, fabrique: Fabrique) -> None:
        session, _, device, other = listening(fabrique)

        assert release(fabrique, other, session, device) == {"status": "session_inconnue"}
        assert lease(fabrique, session) == (device, NOW + LEASE)

    def test_another_household_finds_no_session(self, fabrique: Fabrique) -> None:
        session, _, device, _ = listening(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        assert release(fabrique, stranger, session, fabrique.session(stranger).id) == {
            "status": "session_introuvable"
        }
        assert lease(fabrique, session) == (device, NOW + LEASE)


class TestWhoListens:
    def test_nobody_listens_at_first(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)

        assert who(fabrique, member, session, fabrique.session(member).id) is None

    def test_the_listening_device_reads_its_own(self, fabrique: Fabrique) -> None:
        session, member, device, _ = listening(fabrique)

        assert who(fabrique, member, session, device) == {"person_id": str(member), "mine": True}

    def test_another_device_of_the_same_person_is_not_the_one_listening(self, fabrique: Fabrique) -> None:
        session, member, _, _ = listening(fabrique)

        assert who(fabrique, member, session, fabrique.session(member).id) == {
            "person_id": str(member),
            "mine": False,
        }

    def test_nobody_listens_once_the_lease_lapsed_or_the_cooking_ended(self, fabrique: Fabrique) -> None:
        session, member, device, _ = listening(fabrique)

        assert who(fabrique, member, session, device, now=NOW + LEASE) is None
        set_state(fabrique, session, "to_store")
        assert who(fabrique, member, session, device) is None

    def test_another_household_reads_nobody(self, fabrique: Fabrique) -> None:
        session, _, _, _ = listening(fabrique)
        stranger = fabrique.personne(fabrique.foyer()).id

        assert who(fabrique, stranger, session, fabrique.session(stranger).id) is None


class TestTwoDevices:
    def test_two_devices_taking_it_at_once_get_one_listening(self, fabrique: Fabrique) -> None:
        session, member, _ = started(fabrique)
        other = fabrique.personne(household_of(fabrique, session)).id
        devices = {member: fabrique.session(member).id, other: fabrique.session(other).id}
        results: dict[UUID, Any] = {}

        def run(person: UUID) -> None:
            with connecte(DSN_ADMIN) as connection:
                results[person] = call(connection, person, TAKE, session, devices[person])

        with connecte(DSN_ADMIN) as holder, holder.transaction():
            holder.execute("select 1 from public.cook_session where id = %s for update", (session,))
            phones = [threading.Thread(target=run, args=(person,)) for person in devices]
            for phone in phones:
                phone.start()
            wait_until_blocked(fabrique, "cuisiner_prend_l_ecoute", connections=2)
        for phone in phones:
            phone.join(10)

        statuses = sorted(result["status"] for result in results.values())
        assert statuses == ["mains_libres_prises", "ok"]
        winner = next(person for person, result in results.items() if result["status"] == "ok")
        assert lease(fabrique, session)[0] == devices[winner]


async def hands_free(
    application: httpx.AsyncClient, method: str, headers: dict[str, str], session: UUID
) -> httpx.Response:
    return await application.request(
        method, f"/api/v1/cooking-sessions/{session}/hands-free", headers=headers | WRITE
    )


async def read_listener(application: httpx.AsyncClient, headers: dict[str, str], session: UUID) -> Any:
    response = await application.get(f"/api/v1/cooking-sessions/{session}/kitchen", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["hands_free"]


class TestTheRoutes:
    async def test_a_device_takes_renews_and_releases_the_listening(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = started(fabrique)
        phone = cookie(fabrique.session(member))

        taken = await hands_free(application, "POST", phone, session)
        renewed = await hands_free(application, "POST", phone, session)
        listener = await read_listener(application, phone, session)
        released = await hands_free(application, "DELETE", phone, session)

        assert (taken.status_code, taken.json()["outcome"]) == (200, "taken"), taken.text
        assert (renewed.status_code, renewed.json()["outcome"]) == (200, "renewed")
        assert datetime.fromisoformat(renewed.json()["expires_at"]) > datetime.fromisoformat(
            taken.json()["expires_at"]
        ) - timedelta(seconds=1)
        assert listener == {"person_id": str(member), "mine": True}
        assert (released.status_code, released.json()) == (200, {"outcome": "released"})
        assert await read_listener(application, phone, session) is None

    async def test_another_device_is_409_with_who_listens(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = started(fabrique)
        other = cookie(fabrique.session(fabrique.personne(household_of(fabrique, session)).id))
        await hands_free(application, "POST", cookie(fabrique.session(member)), session)

        response = await hands_free(application, "POST", other, session)
        listener = await read_listener(application, other, session)
        released = await hands_free(application, "DELETE", other, session)

        assert (response.status_code, response.json()["code"]) == (409, "mains_libres_prises")
        assert response.json()["listener"] == {"person_id": str(member), "mine": False}
        assert listener == {"person_id": str(member), "mine": False}
        assert released.json() == {"outcome": "already_done"}

    async def test_out_of_the_cooking_it_is_409_with_the_state(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        session, member, _ = started(fabrique)
        set_state(fabrique, session, "to_store")

        response = await hands_free(application, "POST", cookie(fabrique.session(member)), session)

        assert (response.status_code, response.json()["code"]) == (409, "session_etat_incompatible")
        assert response.json()["state"] == "to_store"

    @pytest.mark.parametrize("method", ["POST", "DELETE"])
    async def test_another_household_is_404(
        self, application: httpx.AsyncClient, fabrique: Fabrique, method: str
    ) -> None:
        session, _, _ = started(fabrique)
        stranger = cookie(fabrique.session(fabrique.personne(fabrique.foyer()).id))

        response = await hands_free(application, method, stranger, session)

        assert (response.status_code, response.json()["code"]) == (404, "session_introuvable")
