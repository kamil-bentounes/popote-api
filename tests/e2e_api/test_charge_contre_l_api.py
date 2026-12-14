"""Ce que les preuves de charge posent se lit par l'API réelle, puis s'efface sans reste (`ops/_charge.py`).

Les appuis de `ops/preuve_aujourdhui.py` partent ici ensemble par l'application en mémoire, comme k6 les
enverrait à l'essai : seules les parts manquent, jamais un repas libre. Chaque test a sa propre marque : le
balayage d'un test ne touche pas les foyers d'un autre qui tourne en même temps.
"""

import asyncio
import sys
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from _client import application_de_test, client_de
from _fabrique import Fabrique

from popote_api.infra.db import Base

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import _charge
import preuve_aujourdhui
import preuve_budget

pytestmark = pytest.mark.integration


@pytest.fixture
def banc(fabrique: Fabrique) -> Iterator[_charge.Bench]:
    banc = _charge.Bench(fabrique.admin, mark=f"{_charge.MARK}-test-{uuid4().hex[:8]}")
    yield banc
    banc.sweep()


@pytest.fixture
async def client(base: Base, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    async with client_de(application_de_test(base, monkeypatch)) as client:
        yield client


def cookie(personne: _charge.Person) -> dict[str, str]:
    return {"Cookie": f"__Host-popote_session={personne.token}"}


def assert_rien_ne_reste(banc: _charge.Bench) -> None:
    banc.sweep()
    assert banc.leftovers() == {"foyers": 0, "comptes": 0, "sessions": 0}


async def test_vingt_cinq_mange_ensemble_ne_prennent_que_les_dix_parts(
    banc: _charge.Bench, client: httpx.AsyncClient
) -> None:
    foyer, membres = preuve_aujourdhui.seed_portions_household(banc)
    personnes = [banc.open_session(membre) for membre in membres]
    appuis = preuve_aujourdhui.taps(personnes, preuve_aujourdhui.today(datetime.now(UTC)))
    en_tetes = {"Origin": _charge.LOCAL.origin, "X-Popote-Client": "web"}

    reponses = await asyncio.gather(
        *(
            client.post(
                "/api/v1/me/meal-entries",
                json=appui["body"],
                headers=en_tetes
                | {
                    "Cookie": f"__Host-popote_session={appui['token']}",
                    "Idempotency-Key": f'"{appui["key"]}"',
                },
            )
            for appui in appuis
        )
    )

    statuts = sorted(reponse.status_code for reponse in reponses)
    assert statuts == [201] * preuve_aujourdhui.PORTIONS + [409] * (25 - preuve_aujourdhui.PORTIONS)
    refus = {reponse.json()["code"] for reponse in reponses if reponse.status_code == 409}
    assert refus == {"part_plus_disponible"}
    assert preuve_aujourdhui.portions_left(banc, foyer) == (preuve_aujourdhui.PORTIONS, 0)
    assert_rien_ne_reste(banc)


async def test_les_foyers_d_un_an_se_lisent_puis_s_effacent(
    banc: _charge.Bench, client: httpx.AsyncClient
) -> None:
    creation = banc.household_creation()
    membres = preuve_aujourdhui.seed_today_households(banc, 2, datetime.now(UTC))
    personnes = [banc.open_session(membre) for membre in membres]

    for personne in personnes:
        reponse = await client.get("/api/v1/me/today", headers=cookie(personne))
        assert reponse.status_code == 200, reponse.text

    assert len(personnes) == 4
    assert_rien_ne_reste(banc)
    banc.restore_household_creation(creation)
    assert banc.household_creation() == creation


async def test_un_an_de_budget_se_lit_par_les_deux_puis_s_efface(
    banc: _charge.Bench, client: httpx.AsyncClient
) -> None:
    membres = preuve_budget.seed_budget_households(banc, 1)
    personnes = [banc.open_session(membre) for membre in membres]

    for personne in personnes:
        reponse = await client.get("/api/v1/me/budget", headers=cookie(personne))
        assert reponse.status_code == 200, reponse.text
        assert reponse.json()["my_share"] is not None, "le budget n'est pas posé : la charge ne lirait rien"

    assert_rien_ne_reste(banc)
