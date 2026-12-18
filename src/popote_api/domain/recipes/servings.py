"""Une recette à l'échelle des parts choisies (spec Cuisiner § 4.3, § 4.4) : pur.

Le facteur, parts choisies sur parts écrites, multiplie les quantités ; les durées suivent la règle de
leur étape. Les trois temps : « pour toi », la somme des étapes « tes gestes » et « à surveiller », et des
gestes faits avant une étape « sans toi » ; « en tout », du premier geste à la fin de la dernière étape
quand une seule personne cuisine.

Sans arc écrit, une étape attend celle d'avant ; un préchauffage n'est pas « celle d'avant » : on prépare
pendant que l'appareil chauffe, et seule la première étape qui s'en sert l'attend. Une étape écrite pendant
celle d'avant (« Pendant ce temps, … ») attend ce qu'attendait celle-ci, et l'étape qui suit les attend
toutes deux, comme au plan (`domain/plan/scaling.py`). Une recette gardée écrit aussi en arc la chaîne par
défaut, vers l'étape d'avant : cet arc-là se lit comme la chaîne.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Final

from popote_api.domain.recipes.durations import (
    ScaleRule,
    StepNature,
    default_scale_rule,
    rounded_minutes,
    scaled_duration,
)

_QUANTITY_STEP: Final = Decimal("0.01")
_OCCUPYING_THE_COOK: Final = frozenset({StepNature.HANDS, StepNature.WATCH})
_PREHEATING: Final = "préchauffer"


@dataclass(frozen=True, slots=True)
class SheetStep:
    rank: int
    nature: StepNature | None
    minutes: Decimal | None  # pour les parts écrites
    scale_rule: ScaleRule | None
    depends_on: tuple[int, ...]  # rangs ; vide : l'étape d'avant dans la recette
    verb: str | None  # celui du référentiel
    appliance: str | None
    hands_minutes: Decimal | None  # les gestes d'une étape sans toi avant son attente, pour les parts écrites
    meanwhile: bool  # « Pendant ce temps, … » : l'étape se fait pendant celle d'avant


@dataclass(frozen=True, slots=True)
class Times:
    for_you: int | None
    in_all: int | None


def scale_factor(*, servings: int, recipe_servings: int) -> Fraction:
    if servings <= 0 or recipe_servings <= 0:
        raise ValueError("servings must be positive")
    return Fraction(servings, recipe_servings)


def scaled_quantity(quantity: Decimal, factor: Fraction) -> Decimal:
    scaled = quantity * factor.numerator / factor.denominator
    return scaled.quantize(_QUANTITY_STEP, ROUND_HALF_UP)


def step_minutes(step: SheetStep, factor: Fraction) -> int | None:
    if step.minutes is None:
        return None
    rule = step.scale_rule or (None if step.nature is None else default_scale_rule(step.nature))
    if rule is None:
        # Sans règle ni nature, on ne sait pas comment la durée suit la quantité : elle ne vaut qu'écrite.
        return rounded_minutes(step.minutes) if factor == 1 else None
    return scaled_duration(step.minutes, rule, Decimal(factor.numerator) / Decimal(factor.denominator))


def hands_minutes(step: SheetStep, factor: Fraction) -> int | None:
    """Les gestes d'une étape sans toi, à l'échelle comme ceux d'une étape « tes gestes »."""
    if step.hands_minutes is None:
        return None
    return scaled_duration(
        step.hands_minutes,
        default_scale_rule(StepNature.HANDS),
        Decimal(factor.numerator) / Decimal(factor.denominator),
    )


def recipe_times(steps: Sequence[SheetStep], factor: Fraction) -> Times:
    parents = _parents(steps)
    if not steps or any(step.nature is None for step in steps):
        return Times(for_you=None, in_all=None)
    known = {step.rank: scaled for step in steps if (scaled := step_minutes(step, factor)) is not None}
    hands = {step.rank: scaled for step in steps if (scaled := hands_minutes(step, factor)) is not None}
    gestures = [step.rank for step in steps if step.nature in _OCCUPYING_THE_COOK]
    # Sans rien qui prenne le cuisinier, « 0 min pour toi » ne se croit pas : la liste aussi le tait (0721).
    for_you = (
        sum(known[rank] for rank in gestures) + sum(hands.values())
        if (gestures or hands) and all(rank in known for rank in gestures)
        else None
    )
    in_all = _cooked_alone(steps, parents, known, hands) if len(known) == len(steps) else None
    return Times(for_you=for_you, in_all=in_all)


def _parents(steps: Sequence[SheetStep]) -> dict[int, tuple[int, ...]]:
    parents: dict[int, tuple[int, ...]] = {}
    together: tuple[int, ...] = ()  # l'étape d'avant, suivie de celles écrites pendant elle
    waited: tuple[int, ...] = ()  # ce qu'attendait la première d'entre elles
    heating: dict[str, int] = {}  # l'appareil qui préchauffe, et le rang de son préchauffage
    for step in steps:
        arcs = () if step.depends_on == together[-1:] else step.depends_on
        meanwhile = step.meanwhile and bool(together) and not arcs
        before = waited if meanwhile else together
        if step.verb == _PREHEATING and step.appliance is not None:
            parents[step.rank] = arcs or before
            heating[step.appliance] = step.rank
            continue
        preheat = None if step.appliance is None else heating.pop(step.appliance, None)
        parents[step.rank] = arcs or (before if preheat is None else (*before, preheat))
        if meanwhile:
            together = (*together, step.rank)
        else:
            waited, together = arcs or before, (step.rank,)
    for rank, ranks in parents.items():
        for parent in ranks:
            if parent not in parents:
                raise ValueError(f"step {rank} depends on rank {parent}, outside the recipe")
    return parents


def _cooked_alone(
    steps: Sequence[SheetStep],
    parents: dict[int, tuple[int, ...]],
    minutes: dict[int, int],
    hands: dict[int, int],
) -> int | None:
    """La fin de la dernière étape quand une seule personne cuisine : elle prend, parmi les étapes dont
    tout ce qu'elles attendent est placé, celle qui peut commencer le plus tôt, puis la première de la
    recette ; ce qui cuit sans elle ne l'occupe pas, les gestes faits avant si. `None` si les dépendances
    forment un cycle."""
    order = {step.rank: position for position, step in enumerate(steps)}
    occupying = {step.rank for step in steps if step.nature in _OCCUPYING_THE_COOK}
    ends: dict[int, int] = {}
    cook_free = 0
    while len(ends) < len(steps):
        candidates = []
        for rank, ranks in parents.items():
            if rank in ends or any(parent not in ends for parent in ranks):
                continue
            ready = max((ends[parent] for parent in ranks), default=0)
            start = max(ready, cook_free) if rank in occupying or rank in hands else ready
            candidates.append((start, order[rank], rank))
        if not candidates:
            return None
        start, _, rank = min(candidates)
        ends[rank] = start + hands.get(rank, 0) + minutes[rank]
        if rank in occupying:
            cook_free = ends[rank]
        elif rank in hands:
            cook_free = start + hands[rank]
    return max(ends.values())
