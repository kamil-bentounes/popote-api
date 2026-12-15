"""Ce que le serveur vérifie d'une recette inventée avant de la montrer (spec Cuisiner § 8.5, § 8.6) : pur.

Le modèle n'écrit que des mots ; le serveur les a déjà lus par ses propres règles (aliments, grammes,
durées, valeurs). Ici, il juge ce qu'il a lu, dans cet ordre : une recette qu'il ne peut pas vérifier
entière est incomplète ; puis aucun aliment ne contient une allergie du foyer, ni un allergène qu'on ne
peut pas exclure (§ 4.7), qu'une ligne le porte ou que le titre ou une étape le nomme ; puis, pour un
foyer végétarien, aucun aliment n'est de la viande ou du poisson, de la même façon ; puis le périmètre
choisi (le frigo seul, ou trois courses au plus), où un aliment que le stock n'a pas en quantité compte
comme une course, et où l'aliment que l'envie nomme ne se remplace pas par un autre plat : sans lui, le refus
le dit, sans reprise ; enfin une part reste dans les bornes de masse et d'énergie. Une étape « à vérifier »
(une cuisson trop courte, un four trop chaud) ne refuse pas l'invention : elle se montre, et empêche de la
garder tant qu'elle n'est pas relue.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from itertools import chain
from typing import Final
from uuid import UUID

from popote_api.domain.allergens import (
    Allergen,
    AllergenContent,
    Blocked,
    Ingredient,
    Unverifiable,
    as_named,
    verify,
)
from popote_api.domain.rangement import PIECE_UNITS
from popote_api.domain.recipes.durations import StepNature
from popote_api.domain.recipes.nutrition import NothingToWeigh, ServingValues, UnknownValues
from popote_api.domain.recipes.plausibility import GRAMS_PER_SERVING, KCAL_PER_SERVING
from popote_api.domain.recipes.quantity import (
    SEASONING_SUBGROUPS,
    Food,
    HouseholdWeights,
    IngredientLine,
    LineState,
    weigh,
)

# Ce qu'une cuisine a toujours : ni le frigo ni les courses n'en parlent. Par sous-groupe, pas par l'état
# de la ligne : « une pincée de gruyère » est un assaisonnement, pas un ingrédient qui échappe au frigo.
AT_HAND_SUBGROUPS: Final = SEASONING_SUBGROUPS | {"eaux"}
_READ_STATES: Final = frozenset({LineState.RECOGNIZED, LineState.SEASONING})
_SURE: Final = Decimal(1)  # le stock dit son aliment : rien n'est à confirmer


WISH_MAX: Final = 300  # caractères d'une envie, ou d'un ajustement
EXCLUDED_TITLES_MAX: Final = 10  # « Autre idée » : les titres déjà proposés pour la même envie


class Scope(StrEnum):
    FRIDGE = "fridge"
    PLUS3 = "plus3"
    FREE = "free"


# Combien d'aliments peuvent manquer au placard ; `FREE` n'a pas de limite.
MISSING_AT_MOST: Final[Mapping[Scope, int]] = {Scope.FRIDGE: 0, Scope.PLUS3: 3}


class Why(StrEnum):
    INCOMPLETE = "incomplete"
    ALLERGEN = "allergen"
    DIET = "diet"
    NEEDS_INGREDIENT = "needs_ingredient"
    IMPLAUSIBLE = "implausible"


@dataclass(frozen=True, slots=True)
class InventedLine:
    """`grams` : le moins que la ligne pèse ; rien pour un assaisonnement."""

    food: Food | None
    state: LineState
    text: str
    grams: Decimal | None = None


@dataclass(frozen=True, slots=True)
class InventedStep:
    nature: StepNature | None
    minutes: int | None
    text: str


@dataclass(frozen=True, slots=True)
class Invention:
    """Ce que le serveur a lu de la recette inventée : ses lignes, ses étapes, ses valeurs par part, les
    aliments que son titre ou ses étapes nomment (`named`), qu'une ligne les porte ou non, et ceux de ses
    lignes que l'envie nomme (`wished`)."""

    lines: tuple[InventedLine, ...]
    steps: tuple[InventedStep, ...]
    values: ServingValues | UnknownValues | NothingToWeigh | None
    named: tuple[UUID, ...] = ()
    wished: tuple[UUID, ...] = ()


@dataclass(frozen=True, slots=True)
class HouseholdLimits:
    """`pantry` : les aliments du stock du foyer, et le plus qu'il en tient en grammes (`stocked_grams`),
    ou rien s'il ne le dit pas ; `allergens` : ce que contient chaque aliment connu ; `flesh` : ceux de la
    recette qui sont de la viande ou du poisson, qu'un foyer `vegetarian` refuse."""

    pantry: Mapping[UUID, Decimal | None]
    allergies: frozenset[Allergen]
    allergens: Mapping[UUID, AllergenContent]
    vegetarian: bool = False
    flesh: frozenset[UUID] = frozenset()


@dataclass(frozen=True, slots=True)
class Stocked:
    """Une ligne du stock ; `unit` : celle du rangement (`PIECE_UNITS` pour une pièce) ou d'une recette."""

    quantity: Decimal | None
    unit: str | None


@dataclass(frozen=True, slots=True)
class Held:
    to_buy: tuple[UUID, ...]  # les aliments absents du placard, dans l'ordre de la recette


@dataclass(frozen=True, slots=True)
class NotHeld:
    why: Why
    food: UUID | None = None  # l'aliment en cause, pour un allergène, le régime ou un ingrédient manquant
    unread: str | None = None  # la ligne ou l'étape que le serveur n'a pas pu lire, pour la reprise
    wished: bool = False  # l'envie nomme l'aliment qui manque : une reprise ne la tiendrait pas


def judge(invention: Invention, scope: Scope, household: HouseholdLimits) -> Held | NotHeld:
    unread = _unread(invention)
    if unread is not None:
        return NotHeld(Why.INCOMPLETE, unread=unread)
    values = invention.values
    foods = _foods(invention)
    if foods is None or not invention.steps or not isinstance(values, ServingValues):
        return NotHeld(Why.INCOMPLETE)
    lines = (Ingredient(food.id, household.allergens.get(food.id)) for food in foods)
    named = (Ingredient(food, as_named(household.allergens.get(food))) for food in invention.named)
    verdict = verify(chain(lines, named), household.allergies)
    if isinstance(verdict, Blocked | Unverifiable):
        return NotHeld(Why.ALLERGEN, verdict.ingredient.food_id)
    if household.vegetarian:
        mentioned = chain((food.id for food in foods), invention.named)
        flesh = next((food for food in mentioned if food in household.flesh), None)
        if flesh is not None:
            return NotHeld(Why.DIET, flesh)
    to_buy = missing_from_pantry(invention.lines, household.pantry)
    allowed = MISSING_AT_MOST.get(scope)
    if allowed is not None and len(to_buy) > allowed:
        wished = [food for food in to_buy if food in invention.wished]
        if len(wished) > allowed:
            return NotHeld(Why.NEEDS_INGREDIENT, wished[0], wished=True)
        # La reprise écarte l'aliment nommé : jamais celui de l'envie, quand le périmètre le permet.
        return NotHeld(Why.NEEDS_INGREDIENT, next(food for food in to_buy if food not in wished))
    if KCAL_PER_SERVING.excludes(values.kcal.value) or GRAMS_PER_SERVING.excludes(values.grams.value):
        return NotHeld(Why.IMPLAUSIBLE)
    return Held(to_buy)


def missing_from_pantry(
    lines: Iterable[InventedLine], pantry: Mapping[UUID, Decimal | None]
) -> tuple[UUID, ...]:
    """Les aliments à acheter, dans l'ordre de la recette : ceux que le stock n'a pas, ou pas autant que
    toutes leurs lignes en demandent ; jamais ceux toujours à portée. Une quantité que le stock ne dit pas
    suffit : le serveur ne dit pas qu'il en manque sans le savoir."""
    needed: dict[UUID, Decimal] = {}
    for line in lines:
        food = line.food
        if food is not None and food.subgroup not in AT_HAND_SUBGROUPS:
            needed[food.id] = needed.get(food.id, Decimal(0)) + (line.grams or Decimal(0))
    return tuple(food for food, grams in needed.items() if not _enough(pantry, food, grams))


def stocked_grams(stock: Iterable[Stocked], food: Food, household: HouseholdWeights) -> Decimal | None:
    """Le plus que ces lignes du stock tiennent de `food`, en grammes (une pièce de référence au haut de sa
    fourchette) ; rien dès qu'une ligne ne se pèse pas."""
    total = Decimal(0)
    for line in stock:
        if line.quantity is None:
            return None
        unit = None if line.unit in PIECE_UNITS else line.unit
        weight = weigh(IngredientLine(line.quantity, unit, food, _SURE), {}, household)
        if weight.high is None:
            return None
        total += weight.high
    return total


def _enough(pantry: Mapping[UUID, Decimal | None], food: UUID, grams: Decimal) -> bool:
    if food not in pantry:
        return False
    held = pantry[food]
    return held is None or grams <= held


def _unread(invention: Invention) -> str | None:
    """La première ligne qui n'est ni pesée ni un assaisonnement, sinon la première étape sans nature ou
    sans durée : la reprise la cite pour que le modèle la récrive."""
    lines = (line.text for line in invention.lines if line.state not in _READ_STATES or line.food is None)
    steps = (step.text for step in invention.steps if step.nature is None or step.minutes is None)
    return next(chain(lines, steps), None)


def _foods(invention: Invention) -> list[Food] | None:
    """L'aliment de chaque ligne, si le serveur les a toutes lues (pesées, ou assaisonnements)."""
    foods = [line.food for line in invention.lines if line.state in _READ_STATES and line.food is not None]
    return foods if foods and len(foods) == len(invention.lines) else None
