"""`GET /api/v1/cooking/state` de bout en bout : l'entrée du monde Cuisiner (spec § 5, K1). Données
inventées ; un foyer neuf par cas. Le détail des cartes, de la bulle et des minuteurs est jugé contre la base
(`tests/db/etat-du-monde.test.ts`) ; ici, la route, sa forme et ses requêtes conditionnelles.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

STATE = "/api/v1/cooking/state"
# Les états permis par la garde de 0330, de la naissance au menu jusqu'à l'état voulu.
PATHS = {
    "menu": [],
    "shopping": ["shopping"],
    "ready": ["ready"],
    "cooking": ["ready", "cooking"],
    "paused": ["ready", "cooking", "paused"],
    "to_store": ["ready", "cooking", "to_store"],
}


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


def member(fabrique: Fabrique, household: UUID) -> dict[str, str]:
    return cookie(fabrique.session(fabrique.personne(household).id))


def session(fabrique: Fabrique, household: UUID, state: str) -> UUID:
    session_id = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_session (id, household_id, target_servings, created_on, created_at)"
        " values (%s, %s, 10, '2026-12-01', '2026-12-01T11:40:00+01:00')",
        (session_id, household),
    )
    for step in PATHS[state]:
        fabrique.admin.execute("update public.cook_session set state = %s where id = %s", (step, session_id))
    if state == "paused":
        fabrique.admin.execute(
            "insert into public.cook_pause (session_id, from_at) values (%s, now())", (session_id,)
        )
    return session_id


def ringing_timer(fabrique: Fabrique, session_id: UUID) -> UUID:
    row = fabrique.admin.execute(
        "insert into public.cook_timer (session_id, kind, minutes, started_at, ends_at)"
        " values (%s, 'custom', 10, now() - interval '11 minutes', now() - interval '1 minute') returning id",
        (session_id,),
    ).fetchone()
    assert row is not None
    timer: UUID = row[0]
    return timer


class TestTheState:
    async def test_a_member_reads_the_open_sessions_of_the_household(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        menu = session(fabrique, household, "menu")
        gratin = fabrique.recette(household, titre="Gratin de courgettes")
        fabrique.admin.execute(
            "insert into public.cook_session_recipe (session_id, recipe_id, servings, position)"
            " values (%s, %s, 4, 0)",
            (menu, gratin),
        )
        session(fabrique, fabrique.foyer(), "ready")

        response = await application.get(STATE, headers=member(fabrique, household))

        assert response.status_code == 200, response.text
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {
            "sessions": [
                {
                    "id": str(menu),
                    "state": "menu",
                    "recipes": [
                        {"recipe_id": str(gratin), "title": "Gratin de courgettes", "image_id": None}
                    ],
                    "target_servings": 10,
                    "retained_servings": 4,
                    "day": None,
                    "created_on": "2026-12-01",
                    "created_at": "2026-12-01T10:40:00Z",
                    "current_step": None,
                    "ask_still_current": False,
                }
            ],
            "bubble": {"situation": "menu", "session_id": str(menu), "servings": 4, "target": 10},
            "ringing": [],
        }

    @pytest.mark.parametrize("state", ["menu", "shopping", "ready", "cooking", "paused", "to_store"])
    async def test_each_situation_of_the_bubble_is_served(
        self, application: httpx.AsyncClient, fabrique: Fabrique, state: str
    ) -> None:
        household = fabrique.foyer()
        session_id = session(fabrique, household, state)

        response = await application.get(STATE, headers=member(fabrique, household))

        assert response.status_code == 200, response.text
        bubble = response.json()["bubble"]
        assert (bubble["situation"], bubble["session_id"]) == (state, str(session_id))

    async def test_a_pause_without_its_interval_still_answers(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        session_id = session(fabrique, household, "paused")
        fabrique.admin.execute("delete from public.cook_pause where session_id = %s", (session_id,))

        response = await application.get(STATE, headers=member(fabrique, household))

        assert response.status_code == 200, response.text
        assert response.json()["bubble"] == {
            "situation": "paused",
            "session_id": str(session_id),
            "since": None,
        }

    async def test_a_household_without_session_is_offered_a_new_one(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        response = await application.get(STATE, headers=member(fabrique, fabrique.foyer()))

        assert response.status_code == 200, response.text
        assert response.json() == {"sessions": [], "bubble": {"situation": "nothing"}, "ringing": []}

    async def test_a_timer_past_its_end_rings_at_the_server_time(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        session_id = session(fabrique, household, "cooking")
        timer = ringing_timer(fabrique, session_id)

        before = datetime.now(UTC)
        response = await application.get(STATE, headers=member(fabrique, household))

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["bubble"] == {"situation": "ringing", "session_id": str(session_id)}
        [ringing] = body["ringing"]
        assert (ringing["id"], ringing["session_id"], ringing["step_id"]) == (
            str(timer),
            str(session_id),
            None,
        )
        assert datetime.fromisoformat(ringing["ends_at"]) < before - timedelta(seconds=30)

    async def test_a_person_without_household_is_refused(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        response = await application.get(STATE, headers=cookie(fabrique.session(fabrique.compte())))

        assert response.status_code == 403
        assert response.json()["code"] == "aucun_foyer"


class TestConditionalRead:
    async def test_the_same_state_answers_304_with_its_strong_etag(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        session(fabrique, household, "menu")
        headers = member(fabrique, household)
        first = await application.get(STATE, headers=headers)
        etag = first.headers["ETag"]

        again = await application.get(STATE, headers=headers | {"If-None-Match": etag})

        assert not etag.startswith("W/")
        assert again.status_code == 304
        assert again.content == b""
        assert (again.headers["ETag"], again.headers["Cache-Control"]) == (etag, "no-store")

    async def test_the_etag_changes_after_a_write(
        self, application: httpx.AsyncClient, fabrique: Fabrique
    ) -> None:
        household = fabrique.foyer()
        session_id = session(fabrique, household, "menu")
        headers = member(fabrique, household)
        etag = (await application.get(STATE, headers=headers)).headers["ETag"]
        fabrique.admin.execute(
            "update public.cook_session set target_servings = 12 where id = %s", (session_id,)
        )

        response = await application.get(STATE, headers=headers | {"If-None-Match": etag})

        assert response.status_code == 200
        assert response.headers["ETag"] != etag
        assert response.json()["bubble"]["target"] == 12
