"""Créer, lire, régler et annuler une session de cuisine de bout en bout (spec Cuisiner § 4.2, K2).

Données inventées ; chaque cas a son foyer neuf, effacé à la fin avec ses sessions.
"""

from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

SESSIONS = "/api/v1/cooking-sessions"
WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
MERGE_PATCH = {"Content-Type": "application/merge-patch+json"}


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def _row(fabrique: Fabrique, sql: str, *parameters: Any) -> tuple[Any, ...]:
    row = fabrique.admin.execute(sql, parameters).fetchone()
    assert row is not None
    return row


def _today(fabrique: Fabrique) -> date:
    today: date = _row(fabrique, "select public.aujourdhui()")[0]
    return today


def _session(fabrique: Fabrique, household: UUID, *, state: str = "menu", day: date | None = None) -> UUID:
    session = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_session (id, household_id, target_servings, day, created_on)"
        " values (%s, %s, 4, %s, public.aujourdhui())",
        (session, household, day),
    )
    path = {"menu": [], "shopping": ["shopping"], "ready": ["ready"], "cooking": ["ready", "cooking"]}[state]
    for step in path:
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (step, session))
    return session


def _retain(
    fabrique: Fabrique, session: UUID, recipe: UUID, *, servings: int, position: int, dropped: bool = False
) -> None:
    fabrique.admin.execute(
        "insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position,"
        " dropped_at) values (%s, %s, %s, %s, %s, case when %s then now() end)",
        (session, recipe, f"copie-{recipe.hex[:8]}", servings, position, dropped),
    )


def _version(fabrique: Fabrique, session: UUID) -> int:
    return int(_row(fabrique, "select version from public.cook_session where id = %s", session)[0])


def _epoch(fabrique: Fabrique, session: UUID) -> int:
    """Avance à chaque changement d'une entrée du plan : le plan d'avant est oublié."""
    return int(_row(fabrique, "select inputs_epoch from public.cook_session where id = %s", session)[0])


def _key() -> dict[str, str]:
    return {"Idempotency-Key": f'"{uuid4()}"'}


class TestCreate:
    async def test_creates_a_session_at_the_menu(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        me = fabrique.personne(fabrique.foyer()).id
        session = uuid4()
        response = await application.post(
            SESSIONS,
            json={"id": str(session), "target_servings": 6},
            headers=cookie(fabrique.session(me)) | WRITE | _key(),
        )
        assert response.status_code == 201
        assert response.headers["Location"] == f"{SESSIONS}/{session}"
        assert response.headers["ETag"] == '"v1"'
        assert response.json() == {
            "id": str(session),
            "version": 1,
            "state": "menu",
            "target_servings": 6,
            "retained_servings": 0,
            "day": None,
            "created_on": _today(fabrique).isoformat(),
            "recipes": [],
        }
        created_by = _row(fabrique, "select created_by from public.cook_session where id = %s", session)[0]
        assert created_by == me

    async def test_keeps_the_day_it_is_for(self, application: httpx.AsyncClient, fabrique: Fabrique) -> None:
        me = fabrique.personne(fabrique.foyer()).id
        sunday = _today(fabrique) + timedelta(days=3)
        response = await application.post(
            SESSIONS,
            json={"id": str(uuid4()), "target_servings": 4, "day": sunday.isoformat()},
            headers=cookie(fabrique.session(me)) | WRITE | _key(),
        )
        assert response.status_code == 201
        assert response.json()["day"] == sunday.isoformat()

    async def test_the_same_id_again_reads_the_session(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        me = fabrique.personne(fabrique.foyer()).id
        session, headers = uuid4(), cookie(fabrique.session(me)) | WRITE
        first = await application.post(
            SESSIONS, json={"id": str(session), "target_servings": 6}, headers=headers | _key()
        )
        again = await application.post(
            SESSIONS, json={"id": str(session), "target_servings": 2}, headers=headers | _key()
        )
        assert (first.status_code, again.status_code) == (201, 200)
        assert again.json() == first.json()
        assert again.headers["ETag"] == '"v1"'
        assert "Location" not in again.headers

    async def test_the_same_key_replays_the_first_response(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        me = fabrique.personne(fabrique.foyer()).id
        request = {
            "json": {"id": str(uuid4()), "target_servings": 3},
            "headers": cookie(fabrique.session(me)) | WRITE | _key(),
        }
        first = await application.post(SESSIONS, **request)  # type: ignore[arg-type]
        again = await application.post(SESSIONS, **request)  # type: ignore[arg-type]
        assert (first.status_code, again.status_code) == (201, 201)
        assert again.headers["Location"] == first.headers["Location"]
        assert again.json() == first.json()

    async def test_offers_the_menu_already_open(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        open_menu = _session(fabrique, household)
        session = uuid4()
        response = await application.post(
            SESSIONS,
            json={"id": str(session), "target_servings": 4},
            headers=cookie(fabrique.session(me)) | WRITE | _key(),
        )
        assert response.status_code == 409
        assert response.json()["code"] == "session_au_menu_existe"
        assert response.json()["id"] == str(open_menu)
        assert _row(fabrique, "select count(*) from public.cook_session where id = %s", session)[0] == 0

    async def test_opens_another_menu_when_told_not_to_reuse(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        _session(fabrique, household)
        response = await application.post(
            SESSIONS,
            json={"id": str(uuid4()), "target_servings": 4, "reuse": False},
            headers=cookie(fabrique.session(me)) | WRITE | _key(),
        )
        assert response.status_code == 201
        assert response.json()["state"] == "menu"

    async def test_an_id_taken_by_another_household_reveals_nothing(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        theirs = _session(fabrique, fabrique.foyer())
        me = fabrique.personne(fabrique.foyer()).id
        response = await application.post(
            SESSIONS,
            json={"id": str(theirs), "target_servings": 4},
            headers=cookie(fabrique.session(me)) | WRITE | _key(),
        )
        assert response.status_code == 409
        assert response.json()["code"] == "identifiant_pris"
        assert set(response.json()) == {"type", "title", "status", "detail", "instance", "code"}

    async def test_refuses_a_day_already_gone(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        me = fabrique.personne(fabrique.foyer()).id
        response = await application.post(
            SESSIONS,
            json={
                "id": str(uuid4()),
                "target_servings": 4,
                "day": (_today(fabrique) - timedelta(days=1)).isoformat(),
            },
            headers=cookie(fabrique.session(me)) | WRITE | _key(),
        )
        assert response.status_code == 422
        assert response.json()["code"] == "jour_passe"

    @pytest.mark.parametrize("body", [{"target_servings": 0}, {"target_servings": 41}, {"reuse": None}])
    async def test_refuses_a_body_out_of_bounds(
        self, application: httpx.AsyncClient, fabrique: Fabrique, body: dict[str, Any]
    ) -> None:
        me = fabrique.personne(fabrique.foyer()).id
        response = await application.post(
            SESSIONS,
            json={"id": str(uuid4()), "target_servings": 4} | body,
            headers=cookie(fabrique.session(me)) | WRITE | _key(),
        )
        assert response.status_code == 422
        assert response.json()["code"] == "donnees_invalides"

    async def test_requires_an_idempotency_key(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        me = fabrique.personne(fabrique.foyer()).id
        response = await application.post(
            SESSIONS,
            json={"id": str(uuid4()), "target_servings": 4},
            headers=cookie(fabrique.session(me)) | WRITE,
        )
        assert response.status_code == 400
        assert response.json()["code"] == "cle_idempotence_manquante"


class TestRead:
    async def test_reads_the_retained_recipes_in_order(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        sunday = _today(fabrique) + timedelta(days=2)
        session = _session(fabrique, household, day=sunday)
        pictured, plain, dropped = (fabrique.recette(household) for _ in range(3))
        deleted = uuid4()
        fabrique.admin.execute("update public.recipe set yield_servings = 6 where id = %s", (pictured,))
        # `tg_recipe_photo` réserve la photo à la connexion du service : la fixture contourne le déclencheur.
        with fabrique.admin.transaction():
            fabrique.admin.execute("set local session_replication_role = replica")
            fabrique.admin.execute(
                "update public.recipe set image_url = 'https://exemple.test/plat.jpg' where id = %s",
                (pictured,),
            )
        _retain(fabrique, session, plain, servings=2, position=2)
        _retain(fabrique, session, dropped, servings=8, position=1, dropped=True)
        _retain(fabrique, session, pictured, servings=4, position=3)
        _retain(fabrique, session, deleted, servings=3, position=0)
        response = await application.get(f"{SESSIONS}/{session}", headers=cookie(fabrique.session(me)))
        assert response.status_code == 200
        version = _version(fabrique, session)
        assert response.headers["ETag"] == f'"v{version}"'
        assert response.json() == {
            "id": str(session),
            "version": version,
            "state": "menu",
            "target_servings": 4,
            "retained_servings": 9,
            "day": sunday.isoformat(),
            "created_on": _today(fabrique).isoformat(),
            "recipes": [
                {
                    "recipe_id": str(deleted),
                    "title": f"copie-{deleted.hex[:8]}",
                    "image_id": None,
                    "servings": 3,
                    "recipe_servings": None,
                },
                {
                    "recipe_id": str(plain),
                    "title": f"copie-{plain.hex[:8]}",
                    "image_id": None,
                    "servings": 2,
                    "recipe_servings": None,
                },
                {
                    "recipe_id": str(pictured),
                    "title": f"copie-{pictured.hex[:8]}",
                    "image_id": str(pictured),
                    "servings": 4,
                    "recipe_servings": 6,
                },
            ],
        }

    async def test_a_session_of_another_household_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        theirs = _session(fabrique, fabrique.foyer())
        me = fabrique.personne(fabrique.foyer()).id
        for session in (theirs, uuid4()):
            response = await application.get(f"{SESSIONS}/{session}", headers=cookie(fabrique.session(me)))
            assert response.status_code == 404
            assert response.json()["code"] == "session_introuvable"


class TestChange:
    async def _patch(
        self,
        application: httpx.AsyncClient,
        fabrique: Fabrique,
        me: UUID,
        session: UUID,
        body: dict[str, Any],
        *,
        version: int | None = 1,
    ) -> httpx.Response:
        condition = {} if version is None else {"If-Match": f'"v{version}"'}
        return await application.patch(
            f"{SESSIONS}/{session}",
            json=body,
            headers=cookie(fabrique.session(me)) | WRITE | MERGE_PATCH | condition | _key(),
        )

    async def test_changes_the_target_and_forgets_the_plan(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        sunday = _today(fabrique) + timedelta(days=4)
        session = _session(fabrique, household, day=sunday)
        version, epoch = _version(fabrique, session), _epoch(fabrique, session)
        response = await self._patch(
            application, fabrique, me, session, {"target_servings": 8}, version=version
        )
        assert response.status_code == 200
        assert response.headers["ETag"] == f'"v{version + 1}"'
        assert response.json()["version"] == version + 1
        assert (response.json()["target_servings"], response.json()["day"]) == (8, sunday.isoformat())
        assert _epoch(fabrique, session) == epoch + 1

    async def test_changes_the_day_and_keeps_the_target(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household, state="shopping")
        friday = _today(fabrique) + timedelta(days=1)
        version = _version(fabrique, session)
        response = await self._patch(
            application, fabrique, me, session, {"day": friday.isoformat()}, version=version
        )
        assert response.status_code == 200
        assert (response.json()["target_servings"], response.json()["day"]) == (4, friday.isoformat())
        cleared = await self._patch(application, fabrique, me, session, {"day": None}, version=version + 1)
        assert cleared.status_code == 200
        assert cleared.json()["day"] is None

    @pytest.mark.parametrize("body", [{}, {"target_servings": 4}, {"day": None}])
    async def test_a_change_that_changes_nothing_writes_nothing(
        self, application: httpx.AsyncClient, fabrique: Fabrique, body: dict[str, Any]
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household)
        version, epoch = _version(fabrique, session), _epoch(fabrique, session)
        response = await self._patch(application, fabrique, me, session, body, version=version)
        assert response.status_code == 200
        assert response.headers["ETag"] == f'"v{version}"'
        assert response.json()["version"] == version
        assert (_version(fabrique, session), _epoch(fabrique, session)) == (version, epoch)

    async def test_a_past_day_already_held_stays_when_the_target_changes(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        yesterday = _today(fabrique) - timedelta(days=1)
        session = _session(fabrique, household, day=yesterday)
        version = _version(fabrique, session)
        response = await self._patch(
            application, fabrique, me, session, {"target_servings": 2}, version=version
        )
        assert response.status_code == 200
        assert (response.json()["target_servings"], response.json()["day"]) == (2, yesterday.isoformat())

    async def test_requires_the_version_read(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household)
        response = await self._patch(application, fabrique, me, session, {"target_servings": 2}, version=None)
        assert response.status_code == 428

    @pytest.mark.parametrize("body", [{"target_servings": 2}, {}])
    async def test_a_stale_version_is_refused_with_the_current_one(
        self, application: httpx.AsyncClient, fabrique: Fabrique, body: dict[str, Any]
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household)
        version = _version(fabrique, session)
        response = await self._patch(application, fabrique, me, session, body, version=version + 7)
        assert response.status_code == 412
        assert response.headers["ETag"] == f'"v{version}"'
        assert _version(fabrique, session) == version

    async def test_refuses_a_day_already_gone(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household)
        yesterday = _today(fabrique) - timedelta(days=1)
        response = await self._patch(
            application,
            fabrique,
            me,
            session,
            {"day": yesterday.isoformat()},
            version=_version(fabrique, session),
        )
        assert response.status_code == 422
        assert response.json()["code"] == "jour_passe"

    @pytest.mark.parametrize("body", [{"target_servings": None}, {"target_servings": 41}])
    async def test_the_target_cannot_be_removed_or_overflow(
        self, application: httpx.AsyncClient, fabrique: Fabrique, body: dict[str, Any]
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household)
        response = await self._patch(
            application, fabrique, me, session, body, version=_version(fabrique, session)
        )
        assert response.status_code == 422
        assert response.json()["code"] == "donnees_invalides"

    async def test_refuses_once_cooking_has_started(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household, state="cooking")
        response = await self._patch(
            application, fabrique, me, session, {"target_servings": 2}, version=_version(fabrique, session)
        )
        assert response.status_code == 409
        assert response.json()["code"] == "session_etat_incompatible"
        assert response.json()["state"] == "cooking"

    async def test_a_session_of_another_household_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        theirs = _session(fabrique, fabrique.foyer())
        me = fabrique.personne(fabrique.foyer()).id
        response = await self._patch(application, fabrique, me, theirs, {"target_servings": 2})
        assert response.status_code == 404
        assert response.json()["code"] == "session_introuvable"
        assert _row(fabrique, "select target_servings from public.cook_session where id = %s", theirs)[0] == 4


class TestCancel:
    async def _cancel(
        self, application: httpx.AsyncClient, fabrique: Fabrique, me: UUID, session: UUID
    ) -> httpx.Response:
        return await application.post(
            f"{SESSIONS}/{session}/cancellations", headers=cookie(fabrique.session(me)) | WRITE | _key()
        )

    async def test_cancels_before_cooking_and_again_changes_nothing(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household, state="ready")
        version = _version(fabrique, session)
        first = await self._cancel(application, fabrique, me, session)
        again = await self._cancel(application, fabrique, me, session)
        assert (first.status_code, again.status_code) == (200, 200)
        assert (first.json()["state"], first.json()["version"]) == ("cancelled", version + 1)
        assert first.headers["ETag"] == f'"v{version + 1}"'
        assert again.json() == first.json()

    async def test_refuses_once_cooking_has_started(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        me = fabrique.personne(household).id
        session = _session(fabrique, household, state="cooking")
        response = await self._cancel(application, fabrique, me, session)
        assert response.status_code == 409
        assert response.json()["code"] == "session_etat_incompatible"
        assert response.json()["state"] == "cooking"

    async def test_a_session_of_another_household_is_not_found(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        theirs = _session(fabrique, fabrique.foyer())
        me = fabrique.personne(fabrique.foyer()).id
        response = await self._cancel(application, fabrique, me, theirs)
        assert response.status_code == 404
        assert response.json()["code"] == "session_introuvable"
        assert _row(fabrique, "select state from public.cook_session where id = %s", theirs)[0] == "menu"
