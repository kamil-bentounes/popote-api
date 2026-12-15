"""Le coût d'une session par la banque, de bout en bout : les opérations proposées
(`GET /api/v1/cooking-sessions/{id}/cost-candidates`), « Oui » (`POST …/cost-links`), « Non »
(`POST …/cost-links/refusals`) et les courses par part (`GET …/cost`).

Le Budget ne livre pas encore ses opérations « Courses » : sur la pile, il n'en propose aucune. Le choix des
opérations, des sessions et d'« environ » a son banc en base, contre un faux Budget
(`tests/db/cout.test.ts`) ; ici, ce que les routes en rendent, à qui, et leurs conditions. Données inventées.
"""

from dataclasses import dataclass
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie, corps_sans_instance
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

WRITE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}


def _once() -> dict[str, str]:
    return WRITE | {"Idempotency-Key": f'"{uuid4()}"'}


def _url(session: UUID, path: str) -> str:
    return f"/api/v1/cooking-sessions/{session}/{path}"


@pytest.fixture
def application(base: Base, monkeypatch: pytest.MonkeyPatch) -> httpx.AsyncClient:
    return client_de(application_de_test(base, monkeypatch))


@dataclass(frozen=True)
class Member:
    household: UUID
    headers: dict[str, str]


def _member(fabrique: Fabrique) -> Member:
    household = fabrique.foyer()
    person = fabrique.personne(household).id
    return Member(household, cookie(fabrique.session(person)))


def _session(fabrique: Fabrique, household: UUID, *servings: int) -> UUID:
    """Une session au menu, d'une recette par nombre de parts retenues."""
    session = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_session (id, household_id, target_servings, created_on)"
        " values (%s, %s, 4, current_date)",
        (session, household),
    )
    for position, parts in enumerate(servings, start=1):
        fabrique.admin.execute(
            "insert into public.cook_session_recipe (session_id, recipe_id, servings, position)"
            " values (%s, %s, %s, %s)",
            (session, fabrique.recette(household), parts, position),
        )
    return session


def _linked(fabrique: Fabrique, session: UUID, cents: int, *, approximate: bool = False) -> UUID:
    """Une opération déjà rattachée à la session, comme « Oui » l'écrit."""
    operation = uuid4()
    fabrique.admin.execute(
        "insert into public.cook_cost_link (operation_id, session_id, amount_cents, approximate)"
        " values (%s, %s, %s, %s)",
        (operation, session, cents, approximate),
    )
    return operation


async def test_without_the_budget_no_operation_is_asked_about(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    sam = _member(fabrique)
    tonight = _session(fabrique, sam.household, 4)

    async with application as client:
        asked = await client.get(_url(tonight, "cost-candidates"), headers=sam.headers)
        unknown = {"operation_id": str(uuid4())}
        linked = await client.post(_url(tonight, "cost-links"), json=unknown, headers=sam.headers | _once())
        refused = await client.post(
            _url(tonight, "cost-links/refusals"), json=unknown, headers=sam.headers | _once()
        )

    assert asked.status_code == 200
    assert asked.json() == {"items": [], "speakable": False}
    assert (linked.status_code, linked.json()["code"]) == (404, "operation_introuvable")
    assert (refused.status_code, refused.json()["code"]) == (404, "operation_introuvable")


async def test_the_cost_per_part_is_paid_over_kept_parts(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    sam = _member(fabrique)
    tonight = _session(fabrique, sam.household, 4, 2)
    sunday = _session(fabrique, sam.household, 4)

    async with application as client:
        before = await client.get(_url(tonight, "cost"), headers=sam.headers)
        _linked(fabrique, tonight, 6180)
        _linked(fabrique, tonight, 1000, approximate=True)
        after = await client.get(_url(tonight, "cost"), headers=sam.headers)
        other = await client.get(_url(sunday, "cost"), headers=sam.headers)

    assert before.status_code == 200
    assert before.json() == {"cents_per_part": None, "approximate": False, "speakable": False}
    assert after.json() == {"cents_per_part": 1197, "approximate": True, "speakable": False}
    assert other.json()["cents_per_part"] is None


async def test_an_operation_linked_to_a_session_is_not_linked_to_another(
    application: httpx.AsyncClient, fabrique: Fabrique
) -> None:
    sam = _member(fabrique)
    tonight = _session(fabrique, sam.household, 4)
    sunday = _session(fabrique, sam.household, 2)
    paid = _linked(fabrique, tonight, 6180)

    async with application as client:
        again = await client.post(
            _url(tonight, "cost-links"), json={"operation_id": str(paid)}, headers=sam.headers | _once()
        )
        elsewhere = await client.post(
            _url(sunday, "cost-links"), json={"operation_id": str(paid)}, headers=sam.headers | _once()
        )
        chosen_elsewhere = await client.post(
            _url(tonight, "cost-links"),
            json={"operation_id": str(paid), "session_id": str(sunday)},
            headers=sam.headers | _once(),
        )

    assert again.status_code == 200
    assert again.json() == {
        "session_id": str(tonight),
        "cost": {"cents_per_part": 1545, "approximate": False, "speakable": False},
    }
    for refused in (elsewhere, chosen_elsewhere):
        assert refused.status_code == 409
        assert refused.json()["code"] == "operation_deja_rattachee"


async def test_another_household_sees_no_session(application: httpx.AsyncClient, fabrique: Fabrique) -> None:
    sam = _member(fabrique)
    neighbour = _member(fabrique)
    tonight = _session(fabrique, sam.household, 4)
    paid = _linked(fabrique, tonight, 6180)
    theirs = _session(fabrique, neighbour.household, 4)

    async with application as client:
        responses = [
            await client.get(_url(tonight, "cost-candidates"), headers=neighbour.headers),
            await client.get(_url(tonight, "cost"), headers=neighbour.headers),
            await client.post(
                _url(tonight, "cost-links"),
                json={"operation_id": str(paid)},
                headers=neighbour.headers | _once(),
            ),
            await client.post(
                _url(tonight, "cost-links/refusals"),
                json={"operation_id": str(paid)},
                headers=neighbour.headers | _once(),
            ),
            await client.post(
                _url(tonight, "cost-links"),
                json={"operation_id": str(paid), "session_id": str(theirs)},
                headers=sam.headers | _once(),
            ),
        ]

    for response in responses:
        assert response.status_code == 404
        assert response.json()["code"] == "session_introuvable"
        assert "6180" not in corps_sans_instance(response)


async def test_a_link_names_its_operation(application: httpx.AsyncClient, fabrique: Fabrique) -> None:
    sam = _member(fabrique)
    tonight = _session(fabrique, sam.household, 4)

    async with application as client:
        responses = [
            await client.post(_url(tonight, path), json=body, headers=sam.headers | _once())
            for path in ("cost-links", "cost-links/refusals")
            for body in ({}, {"operation_id": "pas-un-identifiant"})
        ]

    assert [response.status_code for response in responses] == [422] * 4
