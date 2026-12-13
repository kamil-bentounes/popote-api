"""W17, A-4 à A-6 : P1, P2 et leurs morceaux ont les formes de MS11 (0459), et elles seules.

0459 part avant ce code : la base rend déjà ces formes. Les anciennes (`discard_thawed`, la sortie sans
plat, le prochain repas sans genre, la ligne sans libellé) sont refusées : un monde qui les rendrait encore
serait un défaut.
"""

from typing import Any
from uuid import uuid4

import pytest
from pydantic import TypeAdapter, ValidationError

from popote_api.schemas.aujourdhui import Chore, MealRow, NextMeal
from popote_api.schemas.choses import ChoreResolution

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
    ("modele", "ancienne"),
    [
        (
            CHORE,
            {"kind": "discard_thawed", "dish_short_name": "Gratin", "portion_ids": [str(uuid4())]}
            | {"thawed_on": "2026-11-12"},
        ),
        (
            CHORE,
            {"kind": "take_out", "dish_short_name": "Gratin", "portion_ids": [str(uuid4())], "for": MOMENT},
        ),
        (TypeAdapter(NextMeal), MOMENT | {"short_name": "Gratin"}),
        (TypeAdapter(MealRow), _ligne(state="nothing_planned")),
    ],
)
def test_les_formes_d_avant_ms11_sont_refusees(modele: TypeAdapter[Any], ancienne: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        modele.validate_python(ancienne)


@pytest.mark.parametrize(("kind", "short_name"), [("other", "Resto"), ("away", None)])
def test_le_prochain_repas_peut_etre_autre_chose_ou_pas_la(kind: str, short_name: str | None) -> None:
    prochain = NextMeal.model_validate(MOMENT | {"kind": kind, "short_name": short_name})

    assert (prochain.kind, prochain.short_name) == (kind, short_name)


def test_regler_jette_sans_confirmer_par_defaut_et_refuse_l_ancien_genre() -> None:
    parts = [str(uuid4())]

    assert (
        ChoreResolution.model_validate({"kind": "discard", "portion_ids": parts}).confirmed_not_eaten is False
    )
    with pytest.raises(ValidationError):
        ChoreResolution.model_validate({"kind": "discard_thawed", "portion_ids": parts})
