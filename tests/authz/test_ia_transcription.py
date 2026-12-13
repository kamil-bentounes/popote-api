"""La dictée de bout en bout (plan socle 0.6, J1) : chacun dicte pour soi. Sam et Léa sont entendus avec les
aliments de leur foyer ; Eve, d'un autre, ne reçoit jamais un mot de celui de Sam ; une personne sans foyer
ne dicte pas.

Données inventées.
"""

from dataclasses import dataclass
from uuid import UUID

import pytest
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _dictee import dictate, dictation_assistant, transcriptions
from _fabrique import Fabrique
from _wav import wav
from fastapi import FastAPI

from popote_api.ia.adaptateurs.base import SimulatedModel, reply
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration


@dataclass
class Households:
    app: FastAPI
    sam: Acteur
    lea: Acteur
    eve: Acteur
    orpheline: Acteur
    link: str

    def serve(self, calls: int) -> SimulatedModel:
        self.app.state.assistant, model = dictation_assistant(
            self.link, *(reply("du skyr") for _ in range(calls))
        )
        return model


@pytest.fixture
def households(
    base: Base,
    monkeypatch: pytest.MonkeyPatch,
    fabrique: Fabrique,
    dictation_link: str,
    popote_available: str,
) -> Households:
    del popote_available  # Popote écoute
    app = application_de_test(base, monkeypatch)
    client = client_de(app)
    household, elsewhere = fabrique.foyer(), fabrique.foyer()
    sam, lea = fabrique.personne(household), fabrique.personne(household)
    eve = fabrique.personne(elsewhere)
    for foyer, label in ((household, "Skyr"), (elsewhere, "Tempeh")):
        fabrique.admin.execute(
            "insert into public.aliment (household_id, label, kcal_100g, protein_100g, unite, unite_g)"
            " values (%s, %s, 95, 12, 'pot', 125)",
            (foyer, label),
        )

    def actor(person: UUID) -> Acteur:
        return Acteur(person, client, cookie(fabrique.session(person)))

    return Households(
        app, actor(sam.id), actor(lea.id), actor(eve.id), actor(fabrique.compte()), dictation_link
    )


async def test_sam_et_lea_dictent_avec_les_mots_de_leur_foyer(households: Households) -> None:
    model = households.serve(2)

    for actor in (households.sam, households.lea):
        assert (await dictate(actor, wav(1))).status_code == 200

    assert [call.vocabulary for call in transcriptions(model)] == [("Skyr",), ("Skyr",)]


async def test_eve_n_entend_jamais_les_mots_d_un_autre_foyer(households: Households) -> None:
    model = households.serve(1)

    assert (await dictate(households.eve, wav(1))).status_code == 200

    [call] = transcriptions(model)
    assert call.vocabulary == ("Tempeh",)


async def test_une_personne_sans_foyer_ne_dicte_pas(households: Households) -> None:
    model = households.serve(0)

    response = await dictate(households.orpheline, wav(1))

    assert (response.status_code, response.json()["code"]) == (403, "aucun_foyer")
    assert model.sent == []
