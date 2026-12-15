#!/usr/bin/env python3
"""Mesure le calcul d'un plan dans le pire cas : la recherche, les bornes, les phrases et le goulot, qui
rejoue la recherche.

Usage :
    uv run python ops/measure_plan.py [--limit SECONDES] [ÉTAPES_DE_RECETTE ...]

Les menus sont fabriqués à graine fixe, avec 4 cuisiniers et 3 appareils : le menu maximal de la spec
(8 recettes de 40 étapes) coupé à chaque taille demandée (par défaut 50, 100, 150, 200 et 320 étapes de
recette), le plus long de ses débuts que `check_size` accepte, puis le menu le plus coûteux trouvé pour la
recherche exacte. Une ligne par menu : les étapes du plan (gestes ajoutés compris), les blocs, la durée et les
essais. Les tailles que `check_size` refuse sont mesurées aussi, pour le tableau. Codes de sortie : 0 tout
menu accepté tient sous la limite (30 s par défaut), 1 sinon, 2 erreur d'utilisation.
"""

import argparse
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from random import Random

from popote_api.domain.plan.bounds import bounds
from popote_api.domain.plan.exact import MAX_BLOCKS, MAX_EXACT_STEPS
from popote_api.domain.plan.model import Instance
from popote_api.domain.plan.scaling import PlanRefusal, Recipe, RecipeStep, check_size, retain
from popote_api.domain.plan.search import search
from popote_api.domain.plan.sentences import bottleneck, sentences
from popote_api.domain.recipes.durations import ScaleRule, StepNature

SIZES = (50, 100, 150, 200, 320)
LIMIT_SECONDS = 30.0
RECIPES = 8
STEPS_PER_RECIPE = 40
SERVINGS = 4
COOKS = (0, 1, 2, 3)
APPLIANCES = {"four": 2, "plaques": 4, "air_fryer": 2}
SEED = 1
_RULES = {
    StepNature.HANDS: ScaleRule.LINEAR,
    StepNature.WATCH: ScaleRule.SQRT,
    StepNature.ALONE: ScaleRule.FIXED,
}


@dataclass(frozen=True, slots=True)
class Measure:
    name: str
    steps: int
    blocks: int
    accepted: bool
    seconds: float
    evaluations: int


def largest_menu() -> list[Recipe]:
    rng = Random(SEED)  # noqa: S311 : des menus fabriqués à graine fixe, pour une mesure rejouable
    return [_recipe(rng, f"recette-{index}", STEPS_PER_RECIPE) for index in range(RECIPES)]


def sized_recipes(recipe_steps: int) -> list[Recipe]:
    """Le menu maximal réduit à ses `recipe_steps` premières étapes de recette, recette après recette."""
    recipes: list[Recipe] = []
    left = recipe_steps
    for recipe in largest_menu():
        if left <= 0:
            break
        recipes.append(Recipe(recipe.id, recipe.servings, recipe.steps[:left]))
        left -= len(recipe.steps)
    return recipes


def sized_menu(recipe_steps: int) -> Instance:
    menu = [(recipe, SERVINGS) for recipe in sized_recipes(recipe_steps)]
    return retain(menu, cooks=COOKS, appliances=APPLIANCES)


def largest_accepted_recipe_steps() -> int:
    """Les étapes de recette du plus long début du menu maximal que `check_size` accepte."""
    for recipe_steps in range(RECIPES * STEPS_PER_RECIPE, 0, -1):
        try:
            check_size(sized_menu(recipe_steps))
        except PlanRefusal:
            continue
        return recipe_steps
    raise AssertionError("aucun début du menu maximal n'est accepté")


def largest_accepted_menu() -> Instance:
    """Le pire cas d'un grand menu."""
    return sized_menu(largest_accepted_recipe_steps())


def exact_menu() -> Instance:
    """Six recettes de gestes enchaînés : un bloc chacune, la recherche exacte va au bout de son budget."""
    rng = Random(SEED)  # noqa: S311 : des menus fabriqués à graine fixe, pour une mesure rejouable
    per_recipe = MAX_EXACT_STEPS // MAX_BLOCKS
    recipes = []
    for index in range(MAX_BLOCKS):
        steps = []
        for rank in range(1, per_recipe + 1):
            nature = rng.choice([StepNature.HANDS, StepNature.WATCH])
            appliance = "plaques" if nature is StepNature.WATCH else None
            steps.append(_step(rank, nature, rng.randint(1, 12), appliance=appliance, chained=rank > 1))
        recipes.append((Recipe(f"recette-{index}", 2, tuple(steps)), 2))
    return retain(recipes, cooks=COOKS, appliances={"plaques": 2})


def measure(name: str, instance: Instance) -> Measure:
    try:
        check_size(instance)
    except PlanRefusal:
        accepted = False
    else:
        accepted = True
    start = time.perf_counter()
    result = search(instance, seed=SEED)
    if result.plan is not None:
        bounds(result.plan.instance)
        sentences(instance, result.plan)
        bottleneck(instance, result.plan, seed=SEED)
    return Measure(
        name,
        len(instance.steps),
        len(instance.steps) - len(instance.links),
        accepted,
        time.perf_counter() - start,
        result.evaluations,
    )


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description="Mesure le calcul d'un plan dans le pire cas.")
    parser.add_argument("sizes", nargs="*", type=int, default=SIZES, metavar="ÉTAPES_DE_RECETTE")
    parser.add_argument("--limit", type=float, default=LIMIT_SECONDS, metavar="SECONDES")
    arguments = parser.parse_args(argv)
    menus = [(f"{size} étapes de recette", sized_menu(size)) for size in arguments.sizes]
    menus.append(("le plus grand accepté", largest_accepted_menu()))
    menus.append(("recherche exacte", exact_menu()))
    print("| Menu | Étapes du plan | Blocs | Accepté | Durée | Essais |")
    print("|---|---|---|---|---|---|")
    too_long = False
    for name, instance in menus:
        result = measure(name, instance)
        accepted = "oui" if result.accepted else "non"
        print(
            f"| {result.name} | {result.steps} | {result.blocks} | {accepted} | {result.seconds:.1f} s"
            f" | {result.evaluations} |",
            flush=True,
        )
        too_long = too_long or (result.accepted and result.seconds > arguments.limit)
    return 1 if too_long else 0


def _recipe(rng: Random, name: str, count: int) -> Recipe:
    """Un four à une seule température ; chaque étape attend la précédente : des branches parallèles
    rendraient chaque essai moins coûteux."""
    temperature = rng.choice([180, 200, 220])
    steps = []
    for rank in range(1, count + 1):
        nature = rng.choice([StepNature.HANDS, StepNature.HANDS, StepNature.WATCH, StepNature.ALONE])
        appliance = None if nature is StepNature.HANDS else rng.choice([None, "four", "plaques", "air_fryer"])
        steps.append(
            _step(
                rank,
                nature,
                rng.randint(1, 15),
                appliance=appliance,
                temperature=temperature if appliance == "four" else None,
                chained=rank > 1 and rng.random() < 0.3,
            )
        )
    return Recipe(name, 2, tuple(steps))


def _step(
    rank: int,
    nature: StepNature,
    minutes: int,
    *,
    appliance: str | None = None,
    temperature: int | None = None,
    chained: bool = False,
) -> RecipeStep:
    return RecipeStep(
        rank=rank,
        nature=nature,
        minutes=Decimal(minutes),
        scale_rule=_RULES[nature],
        appliance=appliance,
        temperature=temperature,
        chained=chained,
        depends_on=(),
        food=None,
        gesture=None,
        cut=None,
    )


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
