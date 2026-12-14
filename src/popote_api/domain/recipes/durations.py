"""Les durées d'une étape (spec Cuisiner § 4.5) : comment elles suivent la quantité, ce que les
sessions apprennent.

Pour le facteur f d'une recette (parts retenues sur parts écrites), « tes gestes » suivent la quantité
(f, entre la moitié et le triple), « à surveiller » suit un peu (racine de f, entre les trois quarts et
le double), « sans toi » ne bouge pas. Une durée s'arrondit à la minute la plus proche, jamais sous une
minute.
"""

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Final, overload


class ScaleRule(StrEnum):
    LINEAR = "linear"
    SQRT = "sqrt"
    FIXED = "fixed"


class StepNature(StrEnum):
    HANDS = "hands"
    WATCH = "watch"
    ALONE = "alone"


class TimeOrigin(StrEnum):
    WRITTEN = "written"
    ESTIMATED = "estimated"
    SAID = "said"
    LEARNED = "learned"


@dataclass(frozen=True)
class Sample:
    minutes: Decimal
    factor: Decimal  # le facteur de la session mesurée


_MULTIPLIER_BOUNDS: Final = {
    ScaleRule.LINEAR: (Decimal("0.5"), Decimal(3)),
    ScaleRule.SQRT: (Decimal("0.75"), Decimal(2)),
}
_DEFAULT_RULES: Final = {
    StepNature.HANDS: ScaleRule.LINEAR,
    StepNature.WATCH: ScaleRule.SQRT,
    StepNature.ALONE: ScaleRule.FIXED,
}
_NATURES_BY_LOAD_TYPE: Final = {
    "actif": StepNature.HANDS,
    "bloquant": StepNature.WATCH,
    "passif": StepNature.ALONE,
}
_LOAD_TYPES_BY_NATURE: Final = {nature: load_type for load_type, nature in _NATURES_BY_LOAD_TYPE.items()}
_ORIGINS_BY_DURATION_SOURCE: Final = {
    "declaree": TimeOrigin.WRITTEN,
    "defaut": TimeOrigin.ESTIMATED,
    "llm": TimeOrigin.ESTIMATED,
    "confirmee": TimeOrigin.SAID,
}
_MINIMUM_SAMPLES: Final = 3
# Un « Fait » oublié ou donné trop tôt : la mesure s'écarte au-delà du quart ou du quadruple du prévu.
_OUTLIER_RATIO: Final = Decimal(4)


def scaled_duration(base: Decimal, rule: ScaleRule, factor: Decimal) -> int:
    return rounded_minutes(base * _multiplier(rule, factor))


def rounded_minutes(minutes: Decimal) -> int:
    return max(1, int(minutes.quantize(Decimal(1), ROUND_HALF_UP)))


def learned_duration(samples: Sequence[Sample], rule: ScaleRule, base: Decimal) -> int | None:
    """La médiane des mesures ramenées à la recette écrite, chacune par son propre facteur ; `None` sous trois
    mesures retenues. Une étape « sans toi » ne s'apprend jamais."""
    if rule is ScaleRule.FIXED:
        return None
    brought_back = [sample.minutes / _multiplier(rule, sample.factor) for sample in samples]
    kept = [minutes for minutes in brought_back if base / _OUTLIER_RATIO <= minutes <= base * _OUTLIER_RATIO]
    if len(kept) < _MINIMUM_SAMPLES:
        return None
    return rounded_minutes(statistics.median(kept))


def default_scale_rule(nature: StepNature) -> ScaleRule:
    return _DEFAULT_RULES[nature]


@overload
def nature_from_load_type(load_type: str) -> StepNature: ...
@overload
def nature_from_load_type(load_type: None) -> None: ...
@overload
def nature_from_load_type(load_type: str | None) -> StepNature | None: ...
def nature_from_load_type(load_type: str | None) -> StepNature | None:
    """La nature d'une étape du catalogue, où elle reste nulle : dérivée de `load_type` à la lecture."""
    return None if load_type is None else _NATURES_BY_LOAD_TYPE[load_type]


def load_type_of(nature: StepNature | None) -> str | None:
    """Le `load_type` du catalogue qu'écrit une étape gardée : l'inverse de `nature_from_load_type`."""
    return None if nature is None else _LOAD_TYPES_BY_NATURE[nature]


def time_origin_from_duration_source(duration_source: str | None) -> TimeOrigin | None:
    """L'origine d'une durée du catalogue, où elle reste nulle : dérivée de `duration_source` à la lecture."""
    return None if duration_source is None else _ORIGINS_BY_DURATION_SOURCE[duration_source]


def _multiplier(rule: ScaleRule, factor: Decimal) -> Decimal:
    if factor <= 0:
        raise ValueError("factor must be positive")
    if rule is ScaleRule.FIXED:
        return Decimal(1)
    low, high = _MULTIPLIER_BOUNDS[rule]
    raw = factor if rule is ScaleRule.LINEAR else factor.sqrt()
    return min(max(raw, low), high)
