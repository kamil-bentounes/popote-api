"""Les propriétés du plan sur 500 menus tirés à graine fixe : de 1 à 6 recettes, de 1 à 4 cuisiniers, un
four et de 0 à 3 autres appareils (spec Cuisiner § 10.3)."""

import functools
from collections.abc import Iterator
from dataclasses import replace
from random import Random

import pytest
from _plan_recipes import ALONE, HANDS, WATCH, step

from popote_api.domain.plan import exact
from popote_api.domain.plan.bounds import bounds
from popote_api.domain.plan.model import Dependency, Instance, Step
from popote_api.domain.plan.scaling import PlanRefusal, Recipe, RecipeStep, check_size, retain
from popote_api.domain.plan.search import score, search
from popote_api.domain.plan.validation import validate

MENUS = 500
OTHER_APPLIANCES = ("plaques", "air_fryer", "micro_ondes")
# Les propriétés valent pour tout budget : de petits budgets gardent les 500 menus sous la minute.
UNITS = 400
EXACT_UNITS = 2000


@pytest.fixture(autouse=True)
def small_exact_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(exact, "UNITS", EXACT_UNITS)


def menu(seed: int) -> Instance:
    rng = Random(seed)
    others = rng.sample(OTHER_APPLIANCES, rng.randint(0, 3))
    appliances = {"four": rng.randint(1, 3)} | {name: rng.randint(1, 4) for name in others}
    recipes = [
        (_recipe(rng, f"r{index}", ["four", *others]), rng.choice([2, 4, 6]))
        for index in range(rng.randint(1, 6))
    ]
    return retain(recipes, cooks=tuple(range(rng.randint(1, 4))), appliances=appliances)


def _recipe(rng: Random, name: str, appliances: list[str]) -> Recipe:
    """Un four à une seule température par recette ; une étape attend la précédente ou une plus ancienne."""
    temperature = rng.choice([160, 180, 200, 220, 240])
    steps: list[RecipeStep] = []
    for rank in range(1, rng.randint(1, 6) + 1):
        nature = rng.choice([HANDS, HANDS, WATCH, ALONE])
        appliance = None if nature is HANDS else rng.choice([None, *appliances])
        steps.append(
            step(
                rank,
                nature,
                rng.randint(1, 20),
                appliance=appliance,
                temperature=temperature if appliance == "four" else None,
                chained=rank > 1 and rng.random() < 0.3,
                depends_on=(rng.randint(1, rank - 1),) if rank > 2 and rng.random() < 0.3 else (),
            )
        )
    return Recipe(name, 2, tuple(steps))


@functools.cache
def plannable_seeds() -> list[int]:
    """Les graines des `MENUS` premiers menus que `check_size` accepte et qui ont un lien."""
    return [seed for seed, _ in zip(_plannable(), range(MENUS), strict=False)]


def _plannable() -> Iterator[int]:
    seed = 0
    while True:
        instance = menu(seed)
        try:
            check_size(instance)
        except PlanRefusal:
            pass
        else:
            if instance.links:
                yield seed
        seed += 1


def contradicted(instance: Instance) -> Instance:
    """Le menu où une étape s'intercale entre les deux bouts d'un lien et dure plus que son écart permis :
    aucun plan ne le tient."""
    link = instance.links[0]
    wedge = Step("wedge", ("wedge",), None, HANDS, link.max_gap + 1, None, None, 0)
    return replace(
        instance,
        steps=(*instance.steps, wedge),
        dependencies=(
            *instance.dependencies,
            Dependency(link.before, "wedge"),
            Dependency("wedge", link.after),
        ),
    )


@pytest.mark.parametrize("seed", plannable_seeds())
def test_a_plan_is_valid_replayable_above_its_bounds_and_never_longer_than_one_cook(seed: int) -> None:
    instance = menu(seed)
    result = search(instance, seed=seed, units=UNITS, check_every_plan=True)
    assert search(instance, seed=seed, units=UNITS) == result
    for plan in (result.plan, result.sequential):
        if plan is not None:
            assert validate(plan) == []
            reached, floor = score(plan), bounds(plan.instance)
            assert reached.leave >= floor.leave and reached.finish >= floor.finish
    if result.sequential is not None:
        assert result.plan is not None
        assert score(result.plan).leave <= score(result.sequential).leave


@pytest.mark.parametrize("seed", plannable_seeds())
def test_no_plan_is_given_for_contradicted_links(seed: int) -> None:
    impossible = contradicted(menu(seed))
    result = search(impossible, seed=seed, units=UNITS, check_every_plan=True)
    assert result.plan is None and result.sequential is None


def test_one_more_cook_seldom_makes_the_plan_longer() -> None:
    """La recherche n'est pas exacte : un cuisinier de plus peut allonger un plan, c'est une tendance."""
    compared = longer = 0
    for seed in plannable_seeds()[:100]:
        instance = menu(seed)
        more = replace(instance, cooks=(*instance.cooks, len(instance.cooks)))
        plan, plan_with_more = (search(case, seed=seed, units=UNITS).plan for case in (instance, more))
        if plan is not None and plan_with_more is not None:
            compared += 1
            longer += score(plan_with_more).leave > score(plan).leave
    assert compared >= 80
    assert longer <= compared // 10
