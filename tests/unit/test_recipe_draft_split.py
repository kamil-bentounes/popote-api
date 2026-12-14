"""Plusieurs recettes dans un brouillon (spec Cuisiner § 8.2, « J'en vois deux ») : chacune nomme ses lignes
et ses étapes, qui sont toutes à une recette et une seule ; « Séparées » en fait un brouillon chacune.

Recettes inventées.
"""

from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from popote_api.api.recipe_drafts import separate
from popote_api.domain.recipes.plausibility import CookedFood
from popote_api.domain.recipes.questions import ServingsOrigin
from popote_api.schemas.recipe_drafts import DraftContent, StoredIngredient, StoredPart, StoredStep

FLOUR = StoredIngredient(id=uuid4(), text="250 g de farine", quantity=250, unit="g", confidence=0.7)
BUTTER = StoredIngredient(id=uuid4(), text="125 g de beurre", quantity=125, unit="g")
APPLES = StoredIngredient(id=uuid4(), text="4 pommes", quantity=4)
MIX = StoredStep(id=uuid4(), text="Mélanger la farine et le beurre.")
BAKE = StoredStep(id=uuid4(), text="Enfourner 35 minutes à 180 °C.", cooks=CookedFood.EGG)


def _content(*parts: tuple[str, list[UUID], list[UUID]]) -> DraftContent:
    return DraftContent(
        title="Tarte aux pommes",
        servings=6,
        servings_origin=ServingsOrigin.ASSUMED,
        ingredients=[FLOUR, BUTTER, APPLES],
        steps=[MIX, BAKE],
        parts=[
            StoredPart(title=title, ingredient_ids=lines, step_ids=steps) for title, lines, steps in parts
        ],
    )


PASTRY = ("La pâte", [FLOUR.id, BUTTER.id], [MIX.id])
FILLING = ("La garniture", [APPLES.id], [BAKE.id])


def test_chaque_ligne_et_chaque_etape_est_a_une_recette() -> None:
    assert [part.title for part in _content(PASTRY, FILLING).parts] == ["La pâte", "La garniture"]


@pytest.mark.parametrize(
    "parts",
    [
        [PASTRY, ("La garniture", [APPLES.id, FLOUR.id], [BAKE.id])],
        [PASTRY, ("La garniture", [], [BAKE.id])],
        [PASTRY, ("La garniture", [APPLES.id, uuid4()], [BAKE.id])],
        [PASTRY, ("La garniture", [BAKE.id], [APPLES.id])],
        [("La tarte", [FLOUR.id, BUTTER.id, APPLES.id], [MIX.id, BAKE.id])],
        [PASTRY, FILLING, ("Le caramel", [], [])],
        [PASTRY, ("La garniture", [APPLES.id, APPLES.id], [BAKE.id])],
    ],
    ids=["deux-fois", "nulle-part", "inconnue", "etape-pour-ligne", "une-seule", "vide", "repetee"],
)
def test_des_recettes_qui_ne_partagent_pas_le_brouillon_sont_refusees(parts: Any) -> None:
    with pytest.raises(ValidationError):
        _content(*parts)


def test_plus_de_trois_recettes_sont_refusees() -> None:
    lines = [StoredIngredient(id=uuid4(), text=f"{rank} oeufs") for rank in range(1, 5)]

    with pytest.raises(ValidationError):
        DraftContent(
            ingredients=lines,
            parts=[StoredPart(title=line.text, ingredient_ids=[line.id]) for line in lines],
        )


def test_separees_chaque_recette_garde_ses_lignes_ses_etapes_et_les_parts() -> None:
    pastry, filling = separate(_content(PASTRY, FILLING))

    assert pastry == DraftContent(
        title="La pâte",
        servings=6,
        servings_origin=ServingsOrigin.ASSUMED,
        ingredients=[FLOUR, BUTTER],
        steps=[MIX],
    )
    assert filling == DraftContent(
        title="La garniture",
        servings=6,
        servings_origin=ServingsOrigin.ASSUMED,
        ingredients=[APPLES],
        steps=[BAKE],
    )


def test_separees_les_lignes_restent_dans_l_ordre_de_la_recette() -> None:
    pastry, _ = separate(_content(("La pâte", [BUTTER.id, FLOUR.id], [MIX.id]), FILLING))

    assert pastry.ingredients == [FLOUR, BUTTER]
