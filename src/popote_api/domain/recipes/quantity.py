"""Le poids d'une ligne d'ingrédient et son état (spec Cuisiner § 4.4) : pur, jamais un nombre inventé.

Une masse se convertit telle quelle ; un volume, une cuillère, un verre ou une tasse par la densité
de l'aliment prise dans les tables du serveur (une cuillère sans densité, par son poids d'eau, à peu près) ;
une pièce par le poids que le foyer a dit, sinon par le poids de référence avec une fourchette ; un contenant
par le poids que le foyer a dit pour cet aliment, jamais pour un autre.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum
from typing import Final
from uuid import UUID

SURE_CONFIDENCE: Final = Decimal("0.80")
# Un poids de référence est un ordre de grandeur : la fourchette dure tant que le foyer n'a pas pesé.
PIECE_MARGIN: Final = Decimal("0.10")
SEASONING_SUBGROUPS: Final = frozenset({"sels", "épices", "herbes"})
PINCH: Final = "pincée"

_GRAMS_PER_MASS_UNIT: Final = {"mg": Decimal("0.001"), "g": Decimal(1), "kg": Decimal(1000)}
_MILLILITRES_PER_VOLUME_UNIT: Final = {
    "ml": Decimal(1),
    "cl": Decimal(10),
    "dl": Decimal(100),
    "l": Decimal(1000),
}
# Un filet de viande ou de poisson est une pièce ; d'autre chose, un trait (la ligne « filet » de
# `unit_conversion`).
_FILLET: Final = "filet"
_FILLET_SUBGROUPS: Final = frozenset({"viandes crues", "viandes cuites", "poissons crus", "poissons cuits"})
# Leur ligne générale de `unit_conversion` pèse un volume d'eau : des millilitres, à passer par la densité.
_KITCHEN_MEASURES: Final = frozenset({"c. à soupe", "c. à café", "verre", "tasse", "bol", "louche"})
# Une cuillère pèse peu : sans densité, son poids d'eau est une estimation, pas une question (le catalogue la
# pèse déjà ainsi). Un verre ou un bol d'un aliment inconnu peut peser du simple au double : il se demande.
_SPOONS: Final = frozenset({"c. à soupe", "c. à café"})


class LineState(StrEnum):
    RECOGNIZED = "recognized"
    TO_CONFIRM = "to_confirm"
    HOW_MUCH = "how_much"
    SEASONING = "seasoning"
    NO_QUANTITY = "no_quantity"
    NOT_RECOGNIZED = "not_recognized"


# Un aliment pas sûr ne vaut pas l'aliment deviné : `private.aliment_sur` en base.
UNSURE_FOOD: Final = frozenset({LineState.TO_CONFIRM, LineState.NOT_RECOGNIZED})


class Container(StrEnum):
    POT = "pot"
    BOX = "box"
    CAN = "can"
    BAG = "bag"
    PACK = "pack"
    BOTTLE = "bottle"
    JAR = "jar"


# Un sachet est un contenant : la ligne « sachet » de `unit_conversion` (11 g) ne vaut que pour la levure.
_CONTAINER_WORDS: Final = {
    "pot": Container.POT,
    "boîte": Container.BOX,
    "conserve": Container.CAN,
    "sachet": Container.BAG,
    "paquet": Container.PACK,
    "bouteille": Container.BOTTLE,
    "bocal": Container.JAR,
}


@dataclass(frozen=True)
class Food:
    id: UUID
    subgroup: str | None
    grams_per_ml: Decimal | None = None
    reference_piece_grams: Decimal | None = None


@dataclass(frozen=True)
class IngredientLine:
    quantity: Decimal | None
    unit: str | None  # libellé normalisé ; `None` pour une pièce
    food: Food | None
    confidence: Decimal


@dataclass(frozen=True)
class HouseholdWeights:
    piece_grams: Mapping[UUID, Decimal] = field(default_factory=dict)
    container_grams: Mapping[tuple[UUID, Container], Decimal] = field(default_factory=dict)


@dataclass(frozen=True)
class Weight:
    state: LineState
    grams: Decimal | None = None
    low: Decimal | None = None
    high: Decimal | None = None


def container_of(unit: str | None) -> Container | None:
    return None if unit is None else _CONTAINER_WORDS.get(unit)


def weigh(
    line: IngredientLine,
    measures: Mapping[tuple[str, str | None], Decimal],
    household: HouseholdWeights,
) -> Weight:
    """`measures` : `unit_conversion` par (libellé, sous-groupe) ; sous-groupe `None` : la ligne générale."""
    if line.quantity is not None and line.quantity <= 0:
        raise ValueError("quantity must be positive")
    if line.food is None:
        return Weight(LineState.NOT_RECOGNIZED)
    return _unless_sure(_weight(line.quantity, line.unit, line.food, measures, household), line.confidence)


def catalogue_weight(
    *,
    food_id: UUID | None,
    subgroup: str | None,
    quantity: Decimal | None,
    unit: str | None,
    grams_reference: Decimal | None,
    confidence: Decimal,
) -> Weight:
    """L'état d'une ligne du catalogue, où `state` reste nul : dérivé de ce que l'ingestion a écrit."""
    if food_id is None:
        return Weight(LineState.NOT_RECOGNIZED)
    if unit == PINCH:
        weight = Weight(LineState.SEASONING)
    elif grams_reference is not None:
        weight = written_weight(grams_reference, unit)
    elif subgroup in SEASONING_SUBGROUPS:
        weight = Weight(LineState.SEASONING)
    else:
        weight = Weight(LineState.NO_QUANTITY if quantity is None else LineState.HOW_MUCH)
    return _unless_sure(weight, confidence)


def written_weight(grams: Decimal, unit: str | None) -> Weight:
    """Les grammes écrits sur une ligne de recette, tels que la fiche les relit. Elle ne sait plus comment ils
    ont été pesés : hors d'une masse ou d'un volume, c'est une estimation."""
    measured = unit in _GRAMS_PER_MASS_UNIT or unit in _MILLILITRES_PER_VOLUME_UNIT
    return _exact(grams) if measured else _ranged(grams)


def stored_or_derived(state: LineState | None, derived: Weight) -> Weight:
    """L'état écrit sur la ligne prime sur `derived` ; ses grammes ne valent que pour une ligne reconnue."""
    if state is None:
        return derived
    if state is LineState.RECOGNIZED and derived.grams is not None:
        return replace(derived, state=state)
    return Weight(state)


def _weight(
    quantity: Decimal | None,
    unit: str | None,
    food: Food,
    measures: Mapping[tuple[str, str | None], Decimal],
    household: HouseholdWeights,
) -> Weight:
    seasoning = food.subgroup in SEASONING_SUBGROUPS
    if unit == PINCH:
        return Weight(LineState.SEASONING)
    if quantity is None:
        return Weight(LineState.SEASONING if seasoning else LineState.NO_QUANTITY)
    weight = _converted(quantity, unit, food, measures, household)
    if weight.state is LineState.HOW_MUCH and seasoning:
        return Weight(LineState.SEASONING)
    return weight


def _converted(
    quantity: Decimal,
    unit: str | None,
    food: Food,
    measures: Mapping[tuple[str, str | None], Decimal],
    household: HouseholdWeights,
) -> Weight:
    if unit is None or (unit == _FILLET and food.subgroup in _FILLET_SUBGROUPS):
        said = household.piece_grams.get(food.id)
        if said is not None:
            return _exact(quantity * said)
        if food.reference_piece_grams is not None:
            return _ranged(quantity * food.reference_piece_grams)
        return Weight(LineState.HOW_MUCH)
    if unit in _GRAMS_PER_MASS_UNIT:
        return _exact(quantity * _GRAMS_PER_MASS_UNIT[unit])
    if unit in _MILLILITRES_PER_VOLUME_UNIT:
        return _by_density(quantity * _MILLILITRES_PER_VOLUME_UNIT[unit], food)
    container = container_of(unit)
    if container is not None:
        said = household.container_grams.get((food.id, container))
        return Weight(LineState.HOW_MUCH) if said is None else _exact(quantity * said)
    if unit in _KITCHEN_MEASURES:
        for_subgroup = None if food.subgroup is None else measures.get((unit, food.subgroup))
        if for_subgroup is not None:
            return _exact(quantity * for_subgroup)
        millilitres = measures.get((unit, None))
        if millilitres is None:
            return Weight(LineState.HOW_MUCH)
        if food.grams_per_ml is None and unit in _SPOONS:
            return _ranged(quantity * millilitres)
        return _by_density(quantity * millilitres, food)
    reference = measures.get((unit, None))
    return Weight(LineState.HOW_MUCH) if reference is None else _ranged(quantity * reference)


def _by_density(millilitres: Decimal, food: Food) -> Weight:
    if food.grams_per_ml is None:
        return Weight(LineState.HOW_MUCH)
    return _exact(millilitres * food.grams_per_ml)


def _exact(grams: Decimal) -> Weight:
    return Weight(LineState.RECOGNIZED, grams, grams, grams)


def _ranged(grams: Decimal) -> Weight:
    return Weight(LineState.RECOGNIZED, grams, grams * (1 - PIECE_MARGIN), grams * (1 + PIECE_MARGIN))


def _unless_sure(weight: Weight, confidence: Decimal) -> Weight:
    return replace(weight, state=LineState.TO_CONFIRM) if confidence < SURE_CONFIDENCE else weight
