"""Recettes inventées pour les tests du plan : lasagnes (4 parts), curry (4), gratin (2)."""

from dataclasses import replace
from decimal import Decimal

from hypothesis import strategies as st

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
    hands: int | None = None,
    meanwhile: bool = False,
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
        hands=None if hands is None else Decimal(hands),
        meanwhile=meanwhile,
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


def two_pots() -> Recipe:
    """Un geste met deux casseroles en route ensemble ; chacune s'égoutte dès qu'elle est cuite."""
    return Recipe(
        "pasta",
        2,
        (
            step(1, HANDS, 2),
            step(2, ALONE, 10, appliance="plaques"),
            step(3, ALONE, 10, appliance="plaques", depends_on=(1,)),
            step(4, HANDS, 3, chained=True, depends_on=(2,)),
            step(5, HANDS, 3, chained=True, depends_on=(3,)),
        ),
    )


def slaw() -> Recipe:
    return Recipe("slaw", 2, (step(1, HANDS, 3), step(2, HANDS, 3, chained=True)))


def rice() -> Recipe:
    return Recipe(
        "rice",
        2,
        (step(1, HANDS, 4), step(2, HANDS, 2, chained=True), step(3, ALONE, 2, appliance="plaques")),
    )


def bake(name: str, temperature: int | None, servings: int = 2) -> tuple[Recipe, int]:
    """Une préparation de 2 minutes, puis 10 minutes au four ; pour 2, une place."""
    recipe = Recipe(
        name, 2, (step(1, HANDS, 2), step(2, ALONE, 10, appliance="four", temperature=temperature))
    )
    return recipe, servings


@st.composite
def menus(draw: st.DrawFn) -> list[tuple[Recipe, int]]:
    """De 1 à 4 recettes de 1 à 8 étapes ; une étape attend la précédente, ou des étapes plus tôt."""
    recipes = []
    for index in range(draw(st.integers(1, 4))):
        steps = []
        for rank in range(1, draw(st.integers(1, 8)) + 1):
            nature = draw(st.sampled_from([HANDS, WATCH, ALONE]))
            appliance = draw(st.sampled_from([None, "four", "plaques"]))
            earlier = st.sets(st.integers(1, rank - 1), max_size=2) if rank > 1 else st.just(set[int]())
            steps.append(
                step(
                    rank,
                    nature,
                    draw(st.integers(1, 90)),
                    appliance=appliance,
                    temperature=draw(st.sampled_from([150, 180, 220])) if appliance == "four" else None,
                    chained=rank > 1 and draw(st.booleans()),
                    depends_on=tuple(sorted(draw(earlier))),
                )
            )
        recipes.append((Recipe(f"r{index}", draw(st.integers(1, 8)), tuple(steps)), draw(st.integers(1, 20))))
    return recipes


@st.composite
def menus_with_gestures_before_waits(draw: st.DrawFn) -> list[tuple[Recipe, int]]:
    """Les menus de `menus`, où une étape sans toi peut commencer par des gestes."""
    return [
        (
            replace(
                recipe,
                steps=tuple(
                    replace(written, hands=Decimal(draw(st.integers(1, 12))))
                    if written.nature is ALONE and draw(st.booleans())
                    else written
                    for written in recipe.steps
                ),
            ),
            servings,
        )
        for recipe, servings in draw(menus())
    ]
