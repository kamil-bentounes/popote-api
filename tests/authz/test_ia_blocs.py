"""Les blocs de l'assistant, de bout en bout (plan socle 0.5 IA, I13b2) : le bloc de Sam n'est qu'à Sam. Léa,
de son foyer, ne le valide, ne l'abandonne ni ne le corrige, et ne sait pas qu'il existe (`404`, jamais
`403`). Un autre foyer et l'appel sans session sont dans la matrice (`test_matrice.py`).

Données inventées.
"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import pytest
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _ia import Settings

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

THREADS = "/api/v1/threads"


@dataclass
class Households:
    sam: Acteur
    lea: Acteur
    thread: UUID  # le fil de Sam
    block: UUID  # son récapitulatif en attente
    fabrique: Fabrique

    def block_state(self) -> tuple[Any, ...] | None:
        return self.fabrique.admin.execute(
            "select etat, version from public.ia_bloc where id = %s", (self.block,)
        ).fetchone()


@pytest.fixture
def households(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, settings: Settings
) -> Households:
    del settings  # l'assistant est allumé
    client = client_de(application_de_test(base, monkeypatch))
    household = fabrique.foyer()
    sam, lea = fabrique.personne(household), fabrique.personne(household)
    thread, block = fabrique.fil_et_son_bloc(sam)

    def actor(person: UUID) -> Acteur:
        return Acteur(person, client, cookie(fabrique.session(person)))

    return Households(actor(sam.id), actor(lea.id), thread, block, fabrique)


def calls(households: Households) -> dict[str, tuple[str, dict[str, Any]]]:
    path = f"{THREADS}/{households.thread}/blocks/{households.block}"
    return {
        "valider": (f"{path}/validations", {"version": 1, "action": "valider"}),
        "abandonner": (f"{path}/validations", {"version": 1, "action": "abandonner"}),
        "corriger": (f"{path}/modifications", {"version": 1, "meal": "dinner", "lines": []}),
    }


@pytest.mark.parametrize("call", ["valider", "abandonner", "corriger"])
async def test_le_bloc_de_sam_est_introuvable_pour_lea(households: Households, call: str) -> None:
    lea = households.lea
    path, payload = calls(households)[call]

    response = await lea.client.post(path, json=payload, headers=lea.entetes())

    assert (response.status_code, response.json()["code"]) == (404, "bloc_introuvable")
    assert str(households.block) not in response.text
    assert households.block_state() == ("attente", 1)


async def test_sam_valide_son_bloc(households: Households) -> None:
    sam = households.sam
    path, payload = calls(households)["valider"]

    response = await sam.client.post(path, json=payload, headers=sam.entetes())

    assert response.status_code == 200, response.text
    assert households.block_state() == ("valide", 1)
