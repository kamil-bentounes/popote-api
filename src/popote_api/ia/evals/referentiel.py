"""Le référentiel d'une base neuve, lu de `seed/` comme `scripts/seed.mjs` l'y pose : les aliments CIQUAL,
leurs densités, poids unitaires et allergènes, les mesures et les durées par défaut. Une évaluation juge
ainsi une recette comme la route, sans base. Le foyer est neuf : il n'a appris ni nom, ni pesée, ni
contenant.

Les allergènes se déduisent des noms par les règles de `scripts/allergens.mjs`, que le seed applique : elles
sont lues là, par Node, pour n'avoir qu'une source."""

import json
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Final
from uuid import NAMESPACE_URL, UUID, uuid5

from popote_api.api.recipe_drafts import References
from popote_api.domain.allergens import Allergen, AllergenContent
from popote_api.domain.recipes.durations import nature_from_load_type
from popote_api.domain.recipes.food_recognition import FoodIndex, IndexedFood
from popote_api.domain.recipes.step_reading import DurationRow, StepReader
from popote_api.schemas.recipe_drafts import DraftContent

REPOSITORY: Final = Path(__file__).parents[4]
SEED: Final = REPOSITORY / "seed"
_ALLERGENS: Final = """
import { allergensOf, readCiqualFoods, readRules } from './scripts/allergens.mjs'
const rules = readRules()
const table = readCiqualFoods().map(food => [food.code, allergensOf(food, rules)])
process.stdout.write(JSON.stringify(Object.fromEntries(table)))
"""
_NODE_SECONDS: Final = 60


def food_id(code: str) -> UUID:
    """L'identifiant d'un aliment CIQUAL ; la base en tire un autre, mais rien ici ne sort du référentiel."""
    return uuid5(NAMESPACE_URL, f"ciqual:{code}")


@dataclass(frozen=True, slots=True)
class Referential:
    foods: FoodIndex
    steps: StepReader
    ids: Mapping[str, UUID]  # par nom
    allergens: Mapping[UUID, AllergenContent]
    _rows: Mapping[UUID, Mapping[str, Any]]
    _measures: Sequence[Mapping[str, Any]]

    def name(self, food: UUID) -> str:
        return str(self._rows[food]["name"])

    def references(self, content: DraftContent) -> References:
        """Ce que `load_references` lit en base pour ce contenu."""
        foods = {line.food_id for line in content.ingredients if line.food_id is not None} | {
            candidate for line in content.ingredients for candidate in line.candidates
        }
        units = {line.unit for line in content.ingredients if line.unit is not None}
        return References(
            {food: self._rows[food] for food in foods},
            [],
            [measure for measure in self._measures if measure["unit_label"] in units],
        )


def load_referential() -> Referential:
    foods = json.loads((SEED / "ciqual.json").read_text(encoding="utf-8"))
    conversions = json.loads((SEED / "conversions.json").read_text(encoding="utf-8"))
    densities = {row["ciqual_code"]: _decimal(row["grams_per_ml"]) for row in conversions["density"]}
    # Le poids de référence le plus sûr, le premier posé à égalité, comme `order by confidence desc, id`.
    pieces: dict[str, Decimal] = {}
    for row in sorted(conversions["unit_weight"], key=lambda row: -row["confidence"]):
        pieces.setdefault(row["ciqual_code"], _decimal(row["grams"]))
    rows = {
        food_id(food["code"]): {
            "id": food_id(food["code"]),
            "name": food["nom"],
            "ciqual_subgroup": food["sous_groupe"],
            "nutrients": food["nutriments"],
            "grams_per_ml": densities.get(food["code"]),
            "reference_piece_grams": pieces.get(food["code"]),
            "household_piece_grams": None,
        }
        for food in foods
    }
    return Referential(
        foods=FoodIndex(IndexedFood(food_id(food["code"]), food["nom"], food["etat"]) for food in foods),
        steps=StepReader(
            durations=[
                DurationRow(
                    verb=row["verb"],
                    appliance_type=row["appliance_type"],
                    base_minutes=_decimal(row["base_minutes"]),
                    nature=nature_from_load_type(row["load_type"]),
                    scales_with_weight=row["scaling"] == "lineaire_plafonne",
                )
                for row in conversions["default_duration"]
            ],
            aliases=conversions["verbe_alias"]["alias"],
            non_actions=conversions["non_action"]["motifs"],
        ),
        ids={food["nom"]: food_id(food["code"]) for food in foods},
        allergens=_allergens(),
        _rows=rows,
        _measures=[{**row, "grams": _decimal(row["grams"])} for row in conversions["unit_conversion"]],
    )


def _allergens() -> dict[UUID, AllergenContent]:
    table = json.loads(
        subprocess.run(  # noqa: S603
            ["node", "--input-type=module", "--eval", _ALLERGENS],  # noqa: S607
            cwd=REPOSITORY,
            capture_output=True,
            check=True,
            timeout=_NODE_SECONDS,
        ).stdout
    )
    return {
        food_id(code): AllergenContent(
            frozenset(map(Allergen, content["contains"])), frozenset(map(Allergen, content["unverifiable"]))
        )
        for code, content in table.items()
    }


def _decimal(value: float) -> Decimal:
    # La base rend un `numeric` ; `str` garde le nombre tel que le seed l'écrit.
    return Decimal(str(value))
