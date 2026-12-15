"""Les valeurs par part d'une recette (spec Cuisiner § 4.4) : des aliments et de leurs poids, jamais
d'un modèle.

Une seule règle : elles existent quand chaque ligne est reconnue avec un poids, ou un assaisonnement, et
qu'une au moins a un poids. Sinon la recette dit pourquoi, par la raison la plus fréquente ; sans rien à
peser, elles restent à calculer (zéro serait faux). Les sommes sont exactes, arrondies une fois par part.
"""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Final

from popote_api.domain.recipes.quantity import LineState, Weight

_REASONS_IN_ORDER: Final = (
    LineState.NO_QUANTITY,
    LineState.TO_CONFIRM,
    LineState.HOW_MUCH,
    LineState.NOT_RECOGNIZED,
)
_WHOLE: Final = Decimal(1)
_TENTH: Final = Decimal("0.1")


@dataclass(frozen=True)
class Per100g:
    kcal: Decimal
    protein_g: Decimal
    fiber_g: Decimal
    carb_g: Decimal
    fat_g: Decimal
    salt_g: Decimal


@dataclass(frozen=True)
class Amount:
    value: Decimal
    low: Decimal
    high: Decimal


@dataclass(frozen=True)
class ServingValues:
    kcal: Amount
    protein_g: Amount
    fiber_g: Amount
    carb_g: Amount
    fat_g: Amount
    salt_g: Amount
    grams: Amount


@dataclass(frozen=True)
class UnknownValues:
    reason: LineState
    count: int


@dataclass(frozen=True)
class NothingToWeigh:
    """Aucune ligne, ou des assaisonnements seuls."""


@dataclass(frozen=True)
class StoredValues:
    """Une ligne de `recipe_nutrition`, que lisent la liste et « Propose-moi » : les valeurs par part, et
    l'écart à la fourchette du côté qui compte pour chacune (« Protéiné » lit la borne basse)."""

    grams: Decimal
    kcal: Decimal
    protein_g: Decimal
    fiber_g: Decimal
    carb_g: Decimal
    fat_g: Decimal
    kcal_margin: Decimal
    protein_g_margin: Decimal
    # Des valeurs connues pèsent chaque ligne comptée : elles couvrent toute la recette.
    coverage: int = 1


@dataclass(frozen=True)
class _Weighed:
    grams: Decimal
    low: Decimal
    high: Decimal
    food: Per100g


def per_100g(nutrients: Mapping[str, object]) -> Per100g:
    """Lit les nutriments CIQUAL de `food.nutrients` ; une valeur absente compte pour zéro.

    L'énergie manque sur un quart des aliments : elle se reconstitue par Atwater (4, 4, 9, et 2 pour les
    fibres), l'approximation réglementaire.
    """
    protein, carb, fat, fiber = (
        _read(nutrients, key) or Decimal(0) for key in ("proteines_g", "glucides_g", "lipides_g", "fibres_g")
    )
    kcal = _read(nutrients, "energie_kcal")
    if kcal is None:
        kcal = 4 * protein + 4 * carb + 9 * fat + 2 * fiber
    return Per100g(
        kcal=kcal,
        protein_g=protein,
        fiber_g=fiber,
        carb_g=carb,
        fat_g=fat,
        salt_g=_read(nutrients, "sel_g") or Decimal(0),
    )


def values_per_serving(
    lines: Sequence[tuple[Weight, Per100g | None]], servings: int
) -> ServingValues | UnknownValues | NothingToWeigh:
    if servings < 1:
        raise ValueError("servings must be positive")
    weighed: list[_Weighed] = []
    missing: Counter[LineState] = Counter()
    for weight, food in lines:
        if weight.state is LineState.SEASONING:
            continue
        if weight.state is not LineState.RECOGNIZED:
            missing[weight.state] += 1
        elif food is None:
            missing[LineState.NOT_RECOGNIZED] += 1
        elif weight.grams is None:
            missing[LineState.HOW_MUCH] += 1
        else:
            low = weight.grams if weight.low is None else weight.low
            high = weight.grams if weight.high is None else weight.high
            weighed.append(_Weighed(weight.grams, low, high, food))
    if missing:
        reason = min(missing, key=lambda state: (-missing[state], _REASONS_IN_ORDER.index(state)))
        return UnknownValues(reason, missing[reason])
    if not weighed:
        return NothingToWeigh()

    def per_serving(nutrient: Callable[[Per100g], Decimal], quantum: Decimal) -> Amount:
        def total(grams: Callable[[_Weighed], Decimal]) -> Decimal:
            summed = sum((grams(line) * nutrient(line.food) for line in weighed), Decimal(0))
            return (summed / 100 / servings).quantize(quantum, ROUND_HALF_UP)

        return Amount(
            total(lambda line: line.grams), total(lambda line: line.low), total(lambda line: line.high)
        )

    return ServingValues(
        kcal=per_serving(lambda food: food.kcal, _WHOLE),
        protein_g=per_serving(lambda food: food.protein_g, _TENTH),
        fiber_g=per_serving(lambda food: food.fiber_g, _TENTH),
        carb_g=per_serving(lambda food: food.carb_g, _TENTH),
        fat_g=per_serving(lambda food: food.fat_g, _TENTH),
        salt_g=per_serving(lambda food: food.salt_g, _TENTH),
        grams=per_serving(lambda _food: Decimal(100), _WHOLE),  # cent grammes pour cent grammes : la masse
    )


def stored(values: ServingValues | UnknownValues | NothingToWeigh | None) -> StoredValues | None:
    """Ce que `recipe_nutrition` garde des valeurs : rien si elles sont inconnues ou ne pèsent rien."""
    if not isinstance(values, ServingValues) or values.grams.value <= 0:
        return None
    return StoredValues(
        grams=values.grams.value,
        kcal=values.kcal.value,
        protein_g=values.protein_g.value,
        fiber_g=values.fiber_g.value,
        carb_g=values.carb_g.value,
        fat_g=values.fat_g.value,
        kcal_margin=values.kcal.high - values.kcal.value,
        protein_g_margin=values.protein_g.value - values.protein_g.low,
    )


def _read(nutrients: Mapping[str, object], key: str) -> Decimal | None:
    value = nutrients.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = Decimal(str(value))
    return number if number.is_finite() else None
