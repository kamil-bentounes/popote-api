"""Les statuts de `public.popote_disponible_pour_moi` (0464) qu'aucun banc d'intégration ne provoque.

`popote_au_repos` : remplacer la disponibilité de Popote dérangerait les autres bancs. La route le
traduit avant de lire la phrase, et un statut qu'elle ne connaît pas est une faute de programmation,
jamais une réponse.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request

from popote_api.api.recapitulatif import create_stock_recap
from popote_api.errors import Probleme
from popote_api.schemas.recapitulatif import RecapDraft, StockRecapRequest


class CurseurFaux:
    def __init__(self, resultat: dict[str, Any]) -> None:
        self.resultat = resultat

    async def execute(self, requete: object, parametres: object = None) -> None:
        pass

    async def fetchone(self) -> dict[str, Any]:
        return {"result": self.resultat}


class BaseFausse:
    def __init__(self, resultat: dict[str, Any]) -> None:
        self.resultat = resultat

    @asynccontextmanager
    async def personne(self, personne_id: UUID) -> AsyncIterator[CurseurFaux]:
        yield CurseurFaux(self.resultat)


class LecteurQuiNeDoitPasLire:
    async def read(self, text: str, *, household_id: UUID, person_id: UUID, recap_id: UUID) -> RecapDraft:
        pytest.fail("La phrase ne se lit pas quand Popote ne le peut pas.")


async def range_avec(disponibilite: dict[str, Any]) -> None:
    app = FastAPI()
    app.state.base = BaseFausse(disponibilite)
    app.state.stock_recap_reader = LecteurQuiNeDoitPasLire()
    corps = StockRecapRequest.model_validate({"id": str(uuid4()), "text": "deux yaourts"})
    await create_stock_recap(corps, Request({"type": "http", "app": app}), SimpleNamespace(id=uuid4()))  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("back_at", "attendu"), [("2026-11-14T18:30:00+00:00", "2026-11-14T18:30:00Z"), (None, None)]
)
async def test_popote_au_repos_dit_quand_elle_revient_sans_lire_la_phrase(
    back_at: str | None, attendu: str | None
) -> None:
    with pytest.raises(Probleme) as refus:
        await range_avec({"status": "popote_au_repos", "back_at": back_at})

    assert (refus.value.status, refus.value.code) == (409, "popote_au_repos")
    assert refus.value.extensions == {"back_at": attendu}


async def test_un_statut_inconnu_est_une_faute_de_programmation() -> None:
    with pytest.raises(RuntimeError, match="statut_venu_d_ailleurs"):
        await range_avec({"status": "statut_venu_d_ailleurs"})
