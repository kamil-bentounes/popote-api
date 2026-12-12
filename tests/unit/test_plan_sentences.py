"""Les phrases du plan, « au lieu de » et le goulot (spec Cuisiner § 10.2 « ce que le plan montre »)."""

from dataclasses import replace

import pytest
from _plan_recipes import ALONE, HANDS, bake, curry, gratin, lasagna, step

from popote_api.domain.plan import sentences as sentences_module
from popote_api.domain.plan.generator import generate
from popote_api.domain.plan.model import Instance, Plan
from popote_api.domain.plan.scaling import Recipe, retain
from popote_api.domain.plan.search import SearchResult, score, search
from popote_api.domain.plan.sentences import (
    Bottleneck,
    DuringCooking,
    LongestFirst,
    Merged,
    OvenChain,
    SharedWork,
    bottleneck,
    instead_of,
    sentences,
)

KITCHEN = {"four": 2, "plaques": 4}
SLICED = step(1, HANDS, 8, food="onion", gesture="slice", cut="thin")


def in_order(instance: Instance, *recipes: str) -> Plan:
    """Le plan du générateur, les recettes dans l'ordre donné, puis chacune dans l'ordre de ses étapes."""
    plan = generate(
        instance, [each.id for recipe in recipes for each in instance.steps if each.recipes == (recipe,)]
    )
    assert plan is not None
    return plan


def gesture(name: str, minutes: int) -> tuple[Recipe, int]:
    return Recipe(name, 2, (step(1, HANDS, minutes),)), 2


def kinds(found: tuple[object, ...]) -> list[type]:
    return [type(sentence) for sentence in found]


def test_a_merge_kept_by_the_plan_is_said_with_its_recipes_in_menu_order() -> None:
    menu = [(Recipe("tart", 2, (SLICED, step(2, HANDS, 4))), 2), (Recipe("soup", 2, (SLICED,)), 2)]
    instance = retain(menu, cooks=(0,), appliances=KITCHEN)
    plan = search(instance, seed=1).plan
    assert plan is not None

    assert sentences(instance, plan)[0] == Merged(recipes=("tart", "soup"), gesture="slice", food="onion")


def test_the_merge_said_is_the_one_that_serves_the_most_recipes() -> None:
    diced = step(1, HANDS, 6, food="carrot", gesture="dice", cut="small")
    sliced = replace(SLICED, rank=2)
    menu = [(Recipe(name, 2, (diced, sliced)), 2) for name in ("a", "b")] + [(Recipe("c", 2, (SLICED,)), 2)]
    instance = retain(menu, cooks=(0,), appliances=KITCHEN)
    plan = search(instance, seed=1).plan
    assert plan is not None
    assert sum(len(each.recipes) > 1 for each in plan.instance.steps) == 2

    assert sentences(instance, plan)[0] == Merged(recipes=("a", "b", "c"), gesture="slice", food="onion")


def test_a_merge_the_plan_did_not_keep_is_not_said() -> None:
    menu = [(Recipe("tart", 2, (SLICED, step(2, HANDS, 4))), 2), (Recipe("soup", 2, (SLICED,)), 2)]
    instance = retain(menu, cooks=(0,), appliances=KITCHEN)

    assert Merged not in kinds(sentences(instance, in_order(instance, "tart", "soup")))


def test_an_oven_that_cooks_one_dish_after_another_is_said() -> None:
    instance = retain([bake("pie", None), bake("bread", None)], cooks=(0,), appliances={"four": 1})

    assert sentences(instance, in_order(instance, "pie", "bread"))[0] == OvenChain(("pie", "bread"))


def test_dishes_cooked_together_are_no_chain() -> None:
    instance = retain([bake("pie", None), bake("bread", None)], cooks=(0, 1), appliances={"four": 2})

    assert OvenChain not in kinds(sentences(instance, in_order(instance, "pie", "bread")))


def test_one_recipe_baking_twice_is_no_chain() -> None:
    twice = Recipe(
        "twice",
        2,
        (step(1, HANDS, 2), step(2, ALONE, 10, appliance="four"), step(3, ALONE, 10, appliance="four")),
    )
    instance = retain([(twice, 2)], cooks=(0,), appliances={"four": 1})

    assert OvenChain not in kinds(sentences(instance, in_order(instance, "twice")))


def test_the_longest_gesture_of_another_recipe_during_a_cooking_is_said() -> None:
    stew = Recipe("stew", 2, (step(1, ALONE, 30, appliance="plaques"),))
    instance = retain([(stew, 2), gesture("dip", 4), gesture("salad", 10)], cooks=(0,), appliances=KITCHEN)

    found = sentences(instance, in_order(instance, "stew", "dip", "salad"))

    assert DuringCooking(cooking_recipe="stew", working_recipe="salad") in found


def test_a_gesture_that_outlasts_the_cooking_is_not_said_during_it() -> None:
    stew = Recipe("stew", 2, (step(1, ALONE, 30, appliance="plaques"),))
    instance = retain([(stew, 2), gesture("salad", 40)], cooks=(0, 1), appliances=KITCHEN)

    assert DuringCooking not in kinds(sentences(instance, in_order(instance, "stew", "salad")))


def test_a_gesture_during_a_cooking_of_its_own_recipe_is_not_said() -> None:
    pot = Recipe(
        "pot",
        2,
        (step(1, HANDS, 1), step(2, ALONE, 30, appliance="plaques"), step(3, HANDS, 10, depends_on=(1,))),
    )
    instance = retain([(pot, 2)], cooks=(0,), appliances=KITCHEN)
    plan = in_order(instance, "pot")
    assert {p.step: p.start for p in plan.placements}["pot:3"] < 30

    assert DuringCooking not in kinds(sentences(instance, plan))


def test_the_work_shared_between_cooks_is_said_by_rank_never_by_name() -> None:
    instance = retain([gesture("a", 10), gesture("b", 7)], cooks=(0, 2), appliances=KITCHEN)

    assert SharedWork(cooks=(0, 2), minutes=(10, 7)) in sentences(instance, in_order(instance, "a", "b"))


@pytest.mark.parametrize(("cooks", "recipes"), [((0,), ("a", "b")), ((0, 1), ("a",))])
def test_no_shared_work_without_two_cooks_who_work(cooks: tuple[int, ...], recipes: tuple[str, ...]) -> None:
    instance = retain([gesture(name, 5) for name in recipes], cooks=cooks, appliances=KITCHEN)

    assert SharedWork not in kinds(sentences(instance, in_order(instance, *recipes)))


def test_starting_with_the_longest_recipe_is_said_when_it_is_not_first_in_the_menu() -> None:
    rested = Recipe("rested", 2, (step(1, HANDS, 3), step(2, ALONE, 60)))
    instance = retain([gesture("quick", 5), (rested, 2)], cooks=(0,), appliances=KITCHEN)

    assert sentences(instance, in_order(instance, "rested", "quick")) == (LongestFirst("rested"),)
    assert sentences(instance, in_order(instance, "quick", "rested")) == ()


def test_the_longest_recipe_first_in_the_menu_is_not_said() -> None:
    rested = Recipe("rested", 2, (step(1, HANDS, 3), step(2, ALONE, 60)))
    instance = retain([(rested, 2), gesture("quick", 5)], cooks=(0,), appliances=KITCHEN)

    assert sentences(instance, in_order(instance, "rested", "quick")) == ()


def test_at_most_three_sentences_in_the_order_of_the_spec() -> None:
    """Ce menu a les cinq : fusion, four, cuisson, partage, le plus long d'abord."""
    instance = retain(
        [(gratin(), 2), (curry(), 4), (lasagna(), 4)], cooks=(0, 1), appliances={"four": 1, "plaques": 4}
    )
    plan = search(instance, seed=1).plan
    assert plan is not None

    assert kinds(sentences(instance, plan)) == [Merged, OvenChain, DuringCooking]


def gesture_plan(minutes: int) -> Plan:
    """Le plan d'un seul geste : son `leave` est sa durée."""
    return in_order(retain([gesture("g", minutes)], cooks=(0,), appliances=KITCHEN), "g")


@pytest.mark.parametrize(
    ("leave", "sequential_leave", "said"), [(50, 60, 60), (51, 60, None), (50, None, None), (60, 60, None)]
)
def test_instead_of_is_said_only_when_the_plan_saves_ten_minutes(
    leave: int, sequential_leave: int | None, said: int | None
) -> None:
    sequential = None if sequential_leave is None else gesture_plan(sequential_leave)

    assert instead_of(SearchResult(gesture_plan(leave), sequential, evaluations=2)) == said


def bakes(count: int, places: int, servings: int = 2) -> Instance:
    """Des plats de 10 minutes au four, une place pour 2 parts, trois pour 8 ; trois cuisiniers les préparent
    ensemble : seul le four les fait attendre."""
    menu = [bake(f"d{index}", 180, servings) for index in range(count)]
    return retain(menu, cooks=(0, 1, 2), appliances={"four": places})


def test_an_oven_too_small_for_three_dishes_is_the_bottleneck(monkeypatch: pytest.MonkeyPatch) -> None:
    instance = bakes(3, places=1)
    plan = search(instance, seed=1).plan
    assert plan is not None
    wider = search(replace(instance, appliances={"four": 2}), seed=1).plan
    assert wider is not None
    seeds: list[int] = []

    def replayed(replayed_instance: Instance, *, seed: int) -> SearchResult:
        seeds.append(seed)
        return search(replayed_instance, seed=seed)

    monkeypatch.setattr(sentences_module, "search", replayed)

    found = bottleneck(instance, plan, seed=1)

    assert found == Bottleneck("four", 1, 2, score(plan).leave - score(wider).leave)
    assert found.gain_minutes >= 5
    assert seeds == [1]


@pytest.mark.parametrize(("count", "places", "servings"), [(2, 2, 2), (9, 8, 2), (3, 8, 8)])
def test_no_bottleneck_when_one_more_place_gains_little_or_cannot_be_added(
    count: int, places: int, servings: int
) -> None:
    instance = bakes(count, places, servings)
    plan = search(instance, seed=1).plan
    assert plan is not None

    assert bottleneck(instance, plan, seed=1) is None


def test_an_appliance_never_full_is_no_bottleneck_and_costs_no_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    instance = bakes(2, places=3)
    plan = search(instance, seed=1).plan
    assert plan is not None

    def replayed(replayed_instance: Instance, *, seed: int) -> SearchResult:
        raise AssertionError(replayed_instance, seed)

    monkeypatch.setattr(sentences_module, "search", replayed)

    assert bottleneck(instance, plan, seed=1) is None
