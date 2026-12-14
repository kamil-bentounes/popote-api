"""Valider un bloc `charges` (plan socle 0.5 IA, I20) : `POST /api/v1/threads/{id}/blocks/{block_id}/
validations` pose les charges dites dans le Budget du foyer, toutes ou aucune ; le graphe les relit.

Contre la base réelle et l'application complète ; le bloc est celui qu'un tour `declarer_charges` aurait
laissé. Données inventées.
"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

import httpx
import pytest
from _budget_foyers import appelle
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique, Personne
from _ia import Settings

from popote_api.ia.graphes.declarer_charges import DatabaseDrafts
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

THREADS = "/api/v1/threads"
ELECTRICITY = {
    "label": "Électricité",
    "code": "electricity",
    "theme": 1,
    "amount_cents": 6500,
    "period": "month",
    "due_month": None,
    "nature": "fixed",
    "scope": "shared",
}
WATER = {
    **ELECTRICITY,
    "label": "Eau",
    "code": "water",
    "amount_cents": 9000,
    "period": "quarter",
    "due_month": 2,
}


@dataclass
class Household:
    sam: Acteur
    person: Personne
    fabrique: Fabrique

    def block(self, *lines: dict[str, Any]) -> tuple[UUID, UUID]:
        return self.fabrique.fil_et_son_bloc(self.person, "charges", {"lines": list(lines)})

    def charges(self) -> list[tuple[str, int]]:
        rows = self.fabrique.admin.execute(
            "select label, amount_cents from public.budget_charge where household_id = %s order by label",
            (self.person.foyer_id,),
        ).fetchall()
        return [(row[0], row[1]) for row in rows]


@pytest.fixture
def household(
    base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique, settings: Settings
) -> Household:
    del settings  # l'assistant est allumé
    client = client_de(application_de_test(base, monkeypatch))
    household = fabrique.foyer()
    sam = fabrique.personne(household)
    fabrique.personne(household)
    appelle(sam.id, "select public.budget_demarre()")
    return Household(Acteur(sam.id, client, cookie(fabrique.session(sam.id))), sam, fabrique)


async def validate(actor: Acteur, thread: UUID, block: UUID) -> httpx.Response:
    return await actor.client.post(
        f"{THREADS}/{thread}/blocks/{block}/validations",
        json={"version": 1, "action": "valider"},
        headers=actor.entetes(),
    )


async def test_valider_pose_les_charges_dites_dans_le_budget(household: Household) -> None:
    thread, block = household.block(ELECTRICITY, WATER)

    response = await validate(household.sam, thread, block)

    assert response.status_code == 200, response.text
    validated = response.json()
    assert (validated["block"]["kind"], validated["block"]["state"]) == ("charges", "validated")
    assert validated["meal_entry"] is None
    assert household.charges() == [("Eau", 9000), ("Électricité", 6500)]


async def test_une_charge_existante_a_un_autre_montant_refuse_tout_le_bloc(household: Household) -> None:
    appelle(
        household.sam.id,
        "select public.budget_pose_une_charge(gen_random_uuid(), 'shared', null, 'Eau', 'water', 1::smallint,"
        " 8000::bigint, 'quarter', 2::smallint, 'fixed')",
    )
    thread, block = household.block(ELECTRICITY, WATER)

    response = await validate(household.sam, thread, block)

    assert response.status_code == 409, response.text
    problem = response.json()
    assert (problem["code"], problem["reason"], problem["line"]) == ("charges_refusees", "charge_existe", 2)
    assert (
        problem["detail"]
        == "Ligne 2 : une charge de ce nom existe déjà, à un autre montant. Rien n'est posé."
    )
    assert (problem["block"]["id"], problem["block"]["state"]) == (str(block), "pending")
    assert household.charges() == [("Eau", 8000)]


async def test_le_graphe_lit_le_brouillon_que_la_personne_voit(base: Base, household: Household) -> None:
    thread, block = household.block(ELECTRICITY, WATER)
    assert (await validate(household.sam, thread, block)).status_code == 200

    draft = await DatabaseDrafts(base).read(household.person.id)

    assert draft.state == "drafting"
    assert sorted((charge.label, charge.code, charge.theme) for charge in draft.charges) == [
        ("Eau", "water", 1),
        ("Électricité", "electricity", 1),
    ]
