"""Le bloc tel que le front le lit : une charge typée par son genre, des réponses qui portent leur valeur."""

import json
from datetime import date, datetime
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from popote_api.contrat import contrat_publie
from popote_api.schemas.assistant import FactBlock, RecapBlock, block_from_row

SCHEMAS = "#/components/schemas/"


@pytest.fixture(scope="module")
def schemas() -> dict[str, Any]:
    components: dict[str, Any] = json.loads(contrat_publie())["components"]["schemas"]
    return components


def row(kind: str, content: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": uuid4(),
        "version": 1,
        "genre": kind,
        "jour_bloc": date(2026, 12, 13),
        "expire_a": datetime(2026, 12, 13, 23),
        "etat": "attente",
        "valide_possible": True,
        "a_recomposer": None,
        "charge": content,
    }


FACT = {"categorie": "materiel", "portee": "foyer", "objet": {"valeur": "four"}}
RECAP = {
    "target": None,
    "lines": [
        {
            "id": str(uuid4()),
            "mark": "a_preciser",
            "label": "chips",
            "quantity": None,
            "kcal": None,
            "protein_g": None,
            "source": None,
            "food_id": None,
            "question": {
                "text": "Quelle quantité, à peu près ?",
                "answers": [{"label": "Une poignée", "quantity": {"value": 30, "unit": "g"}, "meal": None}],
            },
            "already_noted": False,
        }
    ],
    "total": {"kcal": 0, "protein_g": 0, "estimated": False},
    "missing": 2,
    "can_validate": False,
    "question": {
        "text": "C'était à quel repas ?",
        "answers": [{"label": "Déjeuner", "quantity": None, "meal": "lunch"}],
    },
}


def test_le_bloc_publie_est_une_union_fermee_par_son_genre(schemas: dict[str, Any]) -> None:
    pending = json.dumps(schemas["Thread"]["properties"]["pending_block"])

    assert '"propertyName": "kind"' in pending
    assert f'"recapitulatif": "{SCHEMAS}RecapBlock"' in pending
    assert f'"fait": "{SCHEMAS}FactBlock"' in pending
    assert schemas["RecapBlock"]["properties"]["content"] == {"$ref": f"{SCHEMAS}MealRecap"}
    assert schemas["FactBlock"]["properties"]["content"] == {"$ref": f"{SCHEMAS}FactContent"}


def test_une_reponse_a_une_question_porte_sa_quantite_et_son_repas(schemas: dict[str, Any]) -> None:
    assert schemas["Question"]["properties"]["answers"]["items"] == {"$ref": f"{SCHEMAS}Choice"}
    choice = schemas["Choice"]["properties"]
    assert set(choice) == {"label", "quantity", "meal"}
    assert {"$ref": f"{SCHEMAS}RecapQuantity"} in choice["quantity"]["anyOf"]


def test_une_ligne_de_la_base_rend_le_bloc_de_son_genre() -> None:
    recap = block_from_row(row("recapitulatif", RECAP))
    fact = block_from_row(row("fait", FACT))

    assert isinstance(recap, RecapBlock)
    assert recap.content.question is not None
    assert recap.content.question.answers[0].meal == "lunch"
    assert isinstance(fact, FactBlock)
    assert fact.content.objet.valeur == "four"


def test_une_charge_qui_ne_suit_pas_son_genre_ne_sort_pas() -> None:
    with pytest.raises(ValidationError):
        block_from_row(row("recapitulatif", FACT))
