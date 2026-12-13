"""Les quotas du mois de Cuisiner vus de `quota_cuisiner.py` (migration 0267) : prendre, garder, rendre.

Les droits et les lectures simultanées sont dans `tests/db/quota-cuisiner.test.ts`.
"""

import asyncio
from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from _fabrique import Fabrique

from popote_api.errors import Probleme
from popote_api.ia.quota_cuisiner import CookKind, spend
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 15, 12, tzinfo=UTC)
DECEMBER = date(2026, 12, 1)


class ModelFailed(Exception):
    pass


def used(fabrique: Fabrique, household_id: UUID, kind: CookKind, month: date = DECEMBER) -> int | None:
    row = fabrique.admin.execute(
        "select used from public.cook_quota where household_id = %s and kind = %s and month = %s",
        (household_id, kind, month),
    ).fetchone()
    return None if row is None else int(row[0])  # type: ignore[call-overload]


async def succeeds() -> str:
    return "lue"


async def fails() -> str:
    raise ModelFailed


async def test_un_resultat_valide_garde_l_usage(base: Base, fabrique: Fabrique) -> None:
    household = fabrique.foyer()

    assert await spend(base, household, CookKind.READ, 40, NOW, succeeds) == "lue"

    assert used(fabrique, household, CookKind.READ) == 1


async def test_un_echec_du_modele_rend_l_usage(base: Base, fabrique: Fabrique) -> None:
    household = fabrique.foyer()
    await spend(base, household, CookKind.READ, 40, NOW, succeeds)

    with pytest.raises(ModelFailed):
        await spend(base, household, CookKind.READ, 40, NOW, fails)

    assert used(fabrique, household, CookKind.READ) == 1


async def test_un_appel_annule_rend_l_usage(base: Base, fabrique: Fabrique) -> None:
    household = fabrique.foyer()
    started = asyncio.Event()

    async def hangs() -> str:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("jamais atteint")

    call = asyncio.create_task(spend(base, household, CookKind.INVENT, 20, NOW, hangs))
    await started.wait()
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert used(fabrique, household, CookKind.INVENT) == 0


async def test_le_quota_epuise_refuse_sans_appeler_le_modele(base: Base, fabrique: Fabrique) -> None:
    household = fabrique.foyer()
    await spend(base, household, CookKind.TICKET, 1, NOW, succeeds)
    called = False

    async def counts() -> str:
        nonlocal called
        called = True
        return "lu"

    with pytest.raises(Probleme) as refusal:
        await spend(base, household, CookKind.TICKET, 1, NOW, counts)

    assert (refusal.value.status, refusal.value.code) == (429, "quota_cuisiner_epuise")
    assert refusal.value.extensions == {"kind": "ticket", "resets_on": "2027-01-01"}
    assert not called
    assert used(fabrique, household, CookKind.TICKET) == 1


async def test_un_autre_foyer_a_son_propre_compte(base: Base, fabrique: Fabrique) -> None:
    household, other = fabrique.foyer(), fabrique.foyer()
    await spend(base, household, CookKind.READ, 1, NOW, succeeds)

    assert await spend(base, other, CookKind.READ, 1, NOW, succeeds) == "lue"


async def test_le_1er_a_00_h_05_a_paris_compte_dans_le_nouveau_mois(base: Base, fabrique: Fabrique) -> None:
    household = fabrique.foyer()
    await spend(base, household, CookKind.READ, 1, datetime(2026, 12, 31, 22, 55, tzinfo=UTC), succeeds)

    await spend(base, household, CookKind.READ, 1, datetime(2026, 12, 31, 23, 5, tzinfo=UTC), succeeds)

    assert used(fabrique, household, CookKind.READ, DECEMBER) == 1
    assert used(fabrique, household, CookKind.READ, date(2027, 1, 1)) == 1
