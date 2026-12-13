"""W17, A-4 à A-6 : P1 et ses morceaux lisent la base d'avant MS11 comme celle d'après.

L'API se déploie avant la migration qui change les valeurs (expand, puis contract) : pendant l'entre-deux,
chaque modèle doit accepter l'ancienne forme et la nouvelle, sinon la base fraîchement migrée fait tomber
l'appli en 500.
"""

from typing import Any
from uuid import uuid4

import pytest
from pydantic import TypeAdapter

from popote_api.schemas.aujourdhui import Chore, MealRow, NextMeal

CHORE: TypeAdapter[Any] = TypeAdapter(Chore)
MOMENT = {"day": "2026-11-18", "meal": "dinner"}


def _parts() -> dict[str, Any]:
    return {"dish_id": str(uuid4()), "dish_short_name": "Gratin", "portion_ids": [str(uuid4())]}


def _ligne(**champs: Any) -> dict[str, Any]:
    return {"dish": None, "last_entry": None, "other_ate_planned": None} | champs


@pytest.mark.parametrize("state", ["away", "other_planned"])
def test_la_ligne_du_repas_dit_pas_la_ou_autre_chose_de_prevu(state: str) -> None:
    label = "Resto" if state == "other_planned" else None

    ligne = MealRow.model_validate(_ligne(state=state, label=label))

    assert (ligne.state, ligne.dish, ligne.label) == (state, None, label)


def test_la_ligne_du_repas_d_avant_sans_libelle_se_lit() -> None:
    assert MealRow.model_validate(_ligne(state="nothing_planned")).label is None


@pytest.mark.parametrize(
    ("kind", "champs"),
    [
        ("ask_eaten", {"meal": MOMENT, "person_id": str(uuid4()), "slot_version": 3}),
        ("discard", {"origin": "taken_out", "due_on": "2026-11-15", "taken_out_on": "2026-11-13"}),
        ("take_out", {"for": MOMENT}),
        (
            "ask_fate",
            {
                "portion_version": 2,
                "meal": MOMENT,
                "person_id": str(uuid4()),
                "noted": None,
                "freeze": "check",
                "freeze_refusal": None,
            },
        ),
    ],
)
def test_les_choses_a_faire_de_ms11_se_lisent(kind: str, champs: dict[str, Any]) -> None:
    assert CHORE.validate_python({"kind": kind} | _parts() | champs).kind == kind


@pytest.mark.parametrize(
    "ancienne",
    [
        {"kind": "discard_thawed", "dish_short_name": "Gratin", "portion_ids": [str(uuid4())]}
        | {"thawed_on": "2026-11-12"},
        {"kind": "take_out", "dish_short_name": "Gratin", "portion_ids": [str(uuid4())], "for": MOMENT},
    ],
)
def test_les_choses_a_faire_d_avant_ms11_se_lisent_encore(ancienne: dict[str, Any]) -> None:
    assert CHORE.validate_python(ancienne).kind == ancienne["kind"]


def test_le_prochain_repas_d_avant_ms11_est_une_part() -> None:
    assert NextMeal.model_validate(MOMENT | {"short_name": "Gratin"}).kind == "portion"


@pytest.mark.parametrize(("kind", "short_name"), [("other", "Resto"), ("away", None)])
def test_le_prochain_repas_peut_etre_autre_chose_ou_pas_la(kind: str, short_name: str | None) -> None:
    prochain = NextMeal.model_validate(MOMENT | {"kind": kind, "short_name": short_name})

    assert (prochain.kind, prochain.short_name) == (kind, short_name)
