"""Les bornes basses : le plan rendu ne passe jamais dessous (spec Cuisiner § 10.3 « près du meilleur »)."""

from _plan_recipes import ALONE, HANDS, WATCH, bake, menus, step
from hypothesis import given, settings
from hypothesis import strategies as st

from popote_api.domain.plan.bounds import Bounds, bounds
from popote_api.domain.plan.scaling import PlanRefusal, Recipe, check_size, retain
from popote_api.domain.plan.search import score, search

KITCHEN = {"four": 2, "plaques": 4}


def test_the_critical_path_follows_links_dependencies_and_exits() -> None:
    simmered = Recipe(
        "simmered",
        2,
        (
            step(1, HANDS, 5),
            step(2, ALONE, 20, appliance="plaques"),
            step(3, HANDS, 3, depends_on=(2,)),
        ),
    )
    instance = retain([(simmered, 2)], cooks=(0,), appliances=KITCHEN)

    assert bounds(instance).critical_path == 5 + 20 + 1 + 3


def test_the_held_path_ends_on_the_last_step_that_needs_a_cook() -> None:
    rested = Recipe("rested", 2, (step(1, HANDS, 4), step(2, WATCH, 6), step(3, ALONE, 30)))
    instance = retain([(rested, 2)], cooks=(0,), appliances=KITCHEN)

    computed = bounds(instance)

    assert computed.critical_path == 40
    assert computed.held_path == 10
    assert computed.leave == 10
    assert computed.finish == 40


def test_gestures_and_watching_are_shared_between_the_cooks_rounded_up() -> None:
    menu = [
        (Recipe("a", 2, (step(1, HANDS, 10),)), 2),
        (Recipe("b", 2, (step(1, WATCH, 7),)), 2),
        (Recipe("c", 2, (step(1, HANDS, 6), step(2, ALONE, 50))), 2),
    ]

    assert bounds(retain(menu, cooks=(0, 1), appliances=KITCHEN)).hands_per_cook == 12
    assert bounds(retain(menu, cooks=(0,), appliances=KITCHEN)).hands_per_cook == 23
    assert bounds(retain(menu, cooks=(), appliances=KITCHEN)).hands_per_cook == 23


def test_an_appliance_load_counts_each_dish_by_its_places_rounded_up() -> None:
    menu = [bake("a", None, servings=4), bake("b", None), bake("c", None)]
    instance = retain(menu, cooks=(0,), appliances={"four": 3, "plaques": 4})

    assert bounds(instance).appliance_load == {"four": 14, "plaques": 0}


def test_the_finish_bound_is_the_largest_of_the_paths_loads_and_leave() -> None:
    assert Bounds(critical_path=3, held_path=2, hands_per_cook=1, appliance_load={"four": 9}).finish == 9
    assert Bounds(critical_path=3, held_path=2, hands_per_cook=7, appliance_load={"four": 5}).finish == 7
    assert Bounds(critical_path=8, held_path=2, hands_per_cook=7, appliance_load={}).finish == 8
    assert Bounds(critical_path=8, held_path=9, hands_per_cook=7, appliance_load={}).leave == 9


def test_bounds_are_those_of_the_merged_instance_the_plan_comes_from() -> None:
    sliced = (step(1, HANDS, 8, food="onion", gesture="slice", cut="thin"),)
    menu = [(Recipe("soup", 2, sliced), 2), (Recipe("tart", 2, (*sliced, step(2, HANDS, 4))), 2)]
    instance = retain(menu, cooks=(0,), appliances=KITCHEN)

    plan = search(instance, seed=1).plan

    assert plan is not None and plan.instance != instance
    assert score(plan).leave < bounds(instance).leave
    assert score(plan).leave >= bounds(plan.instance).leave


@settings(max_examples=60, deadline=None)
@given(menu=menus(), cooks=st.integers(1, 3), seed=st.integers(0, 2**32))
def test_no_plan_ever_beats_its_bounds(menu: list[tuple[Recipe, int]], cooks: int, seed: int) -> None:
    instance = retain(menu, cooks=tuple(range(cooks)), appliances={"four": 2, "plaques": 3})
    try:
        check_size(instance)
    except PlanRefusal:
        return
    result = search(instance, seed=seed, units=50)
    for plan in (result.plan, result.sequential):
        if plan is not None:
            reached, floor = score(plan), bounds(plan.instance)
            assert reached.leave >= floor.leave
            assert reached.finish >= floor.finish
