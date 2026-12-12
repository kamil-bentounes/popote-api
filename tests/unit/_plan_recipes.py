"""Recettes inventées pour les tests du plan : lasagnes (4 parts), curry (4), gratin (2)."""

from decimal import Decimal

from popote_api.domain.plan.scaling import Recipe, RecipeStep
from popote_api.domain.recipes.durations import ScaleRule, StepNature

HANDS, WATCH, ALONE = StepNature.HANDS, StepNature.WATCH, StepNature.ALONE
_RULES = {HANDS: ScaleRule.LINEAR, WATCH: ScaleRule.SQRT, ALONE: ScaleRule.FIXED}


def step(
    rank: int,
    nature: StepNature,
    minutes: int,
    *,
    appliance: str | None = None,
    temperature: int | None = None,
    chained: bool = False,
    depends_on: tuple[int, ...] = (),
    food: str | None = None,
    gesture: str | None = None,
    cut: str | None = None,
) -> RecipeStep:
    return RecipeStep(
        rank=rank,
        nature=nature,
        minutes=Decimal(minutes),
        scale_rule=_RULES[nature],
        appliance=appliance,
        temperature=temperature,
        chained=chained,
        depends_on=depends_on,
        food=food,
        gesture=gesture,
        cut=cut,
    )


def lasagna() -> Recipe:
    return Recipe(
        "lasagna",
        4,
        (
            step(1, HANDS, 8, food="onion", gesture="slice", cut="thin"),
            step(2, HANDS, 6),
            step(3, WATCH, 10, appliance="plaques"),
            step(4, HANDS, 5),
            step(5, ALONE, 40, appliance="four", temperature=180),
            step(6, ALONE, 10),
        ),
    )


def curry() -> Recipe:
    return Recipe(
        "curry",
        4,
        (
            step(1, HANDS, 8, food="onion", gesture="slice", cut="thin"),
            step(2, HANDS, 10),
            step(3, WATCH, 8, appliance="plaques"),
            step(4, ALONE, 25, appliance="plaques"),
        ),
    )


def gratin(temperature: int = 185) -> Recipe:
    return Recipe(
        "gratin",
        2,
        (
            step(1, ALONE, 12, appliance="plaques"),
            step(2, HANDS, 3, chained=True),
            step(3, HANDS, 5),
            step(4, ALONE, 25, appliance="four", temperature=temperature),
        ),
    )
