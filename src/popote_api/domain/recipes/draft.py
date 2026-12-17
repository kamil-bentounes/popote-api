"""Un brouillon de recette tel qu'il se montre (spec Cuisiner § 8.2, § 8.3) : pur.

Le brouillon ne garde que ce que la source ou la personne a dit, et le poids que la recette corrigée donnait
à chaque ligne. L'état de chaque ligne, son poids, les contrôles des étapes, les valeurs et les questions se
recalculent ici à chaque lecture, avec ce que le foyer a appris depuis : la réponse donnée sur un autre
brouillon (« un pot de crème, c'est 125 g ») retire aussi la question de celui-ci. Les valeurs sont celles que
dira la fiche de la recette gardée.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal
from uuid import UUID

from popote_api.domain.recipes import nutrition
from popote_api.domain.recipes.nutrition import NothingToWeigh, Per100g, ServingValues, UnknownValues
from popote_api.domain.recipes.plausibility import CheckCode, CookedFood, check_step
from popote_api.domain.recipes.quantity import (
    Food,
    HouseholdWeights,
    IngredientLine,
    LineState,
    Weight,
    catalogue_weight,
    weigh,
    written_weight,
)
from popote_api.domain.recipes.questions import (
    Draft,
    DraftLine,
    DraftStep,
    Question,
    ServingsOrigin,
    questions,
)


@dataclass(frozen=True)
class Line:
    id: UUID
    quantity: Decimal | None
    unit: str | None
    food: Food | None  # `None` : pas reconnu, ou un aliment que le référentiel n'a plus
    confidence: Decimal
    counted: bool
    grams_reference: Decimal | None  # de la recette corrigée ou dits par le foyer, tant qu'elle pèse pareil


@dataclass(frozen=True)
class Step:
    id: UUID
    minutes: int | None
    appliance: str | None
    temperature_c: int | None
    cooks: CookedFood | None
    verified: bool


@dataclass(frozen=True)
class Assessment:
    weights: tuple[Weight, ...]  # une par ligne, dans l'ordre
    checks: tuple[tuple[CheckCode, ...], ...]  # une par étape, dans l'ordre
    values: ServingValues | UnknownValues | NothingToWeigh | None  # `None` : les parts ne sont pas sûres
    questions: tuple[Question, ...]


def assess(
    *,
    servings: int | None,
    servings_origin: ServingsOrigin,
    lines: Sequence[Line],
    steps: Sequence[Step],
    nutrients: Mapping[UUID, Per100g],
    measures: Mapping[tuple[str, str | None], Decimal],
    household: HouseholdWeights,
) -> Assessment:
    """`nutrients` : par aliment ; un aliment sans nutriments compte comme non reconnu dans les valeurs."""
    weights = tuple(_weight(line, measures, household) for line in lines)
    checks = tuple(_checks(step) for step in steps)
    sure = servings is not None and servings_origin is not ServingsOrigin.ASSUMED
    values = (
        nutrition.values_per_serving(
            [
                (weight, None if line.food is None else nutrients.get(line.food.id))
                for line, weight in zip(lines, weights, strict=True)
            ],
            servings,
        )
        if sure and servings is not None
        else None
    )
    draft = Draft(
        servings=servings,
        servings_origin=servings_origin,
        lines=tuple(
            DraftLine(line.id, weight.state, line.unit) for line, weight in zip(lines, weights, strict=True)
        ),
        steps=tuple(
            DraftStep(step.id, step.minutes, codes) for step, codes in zip(steps, checks, strict=True)
        ),
    )
    return Assessment(weights, checks, values, tuple(questions(draft)))


def _weight(
    line: Line, measures: Mapping[tuple[str, str | None], Decimal], household: HouseholdWeights
) -> Weight:
    if not line.counted:
        return Weight(LineState.SEASONING)
    if line.food is not None and line.grams_reference is not None:
        return catalogue_weight(
            food_id=line.food.id,
            subgroup=line.food.subgroup,
            quantity=line.quantity,
            unit=line.unit,
            grams_reference=line.grams_reference,
            confidence=line.confidence,
        )
    weight = weigh(IngredientLine(line.quantity, line.unit, line.food, line.confidence), measures, household)
    # La recette gardée n'écrit que les grammes : le brouillon montre déjà les valeurs que dira sa fiche.
    if weight.grams is None:
        return weight
    return replace(written_weight(weight.grams, line.unit), state=weight.state)


def _checks(step: Step) -> tuple[CheckCode, ...]:
    if step.verified:
        return ()
    minutes = None if step.minutes is None else Decimal(step.minutes)
    return tuple(
        check_step(
            minutes=minutes, appliance=step.appliance, temperature_c=step.temperature_c, cooks=step.cooks
        )
    )
