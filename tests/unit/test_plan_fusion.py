"""La fusion de gestes identiques de recettes différentes (spec Cuisiner § 10.3 « la fusion », critère 28)."""

from dataclasses import replace

import pytest
from _plan_recipes import ALONE, HANDS, WATCH, curry, lasagna, step

from popote_api.domain.plan.fusion import (
    merge,
    merge_candidates,
    merged_duration,
    merged_from,
    merged_id,
    named_food,
    written_cut,
)
from popote_api.domain.plan.model import Dependency, Link, LinkKind, Pin
from popote_api.domain.plan.scaling import Recipe, RecipeStep, retain

KITCHEN = {"four": 2, "plaques": 4}


def onion(rank: int, minutes: int, *, chained: bool = False) -> RecipeStep:
    return step(rank, HANDS, minutes, food="onion", gesture="slice", cut="thin", chained=chained)


def carrot(rank: int, minutes: int) -> RecipeStep:
    return step(rank, HANDS, minutes, food="carrot", gesture="slice", cut="thin")


@pytest.mark.parametrize(
    ("durations", "expected"),
    [((8, 4), 10), ((4, 8), 10), ((8, 4, 4), 12), ((8, 3), 10), ((10, 10), 18), ((2, 1), 3)],
)
def test_setup_is_paid_once_up_to_two_and_a_half_minutes(durations: tuple[int, ...], expected: int) -> None:
    assert merged_duration(durations) == expected


def test_criterion_28_two_onion_slicings_of_8_and_4_minutes_last_10() -> None:
    instance = retain([(lasagna(), 4), (curry(), 2)], cooks=(0,), appliances=KITCHEN)
    assert merge_candidates(instance) == [("curry:1", "lasagna:1")]
    merged = merge(instance, ("curry:1", "lasagna:1"))
    assert merged is not None
    steps = {s.id: s for s in merged.steps}
    fused = steps["fusion:curry:1+lasagna:1"]
    assert (fused.duration, fused.recipes, fused.nature) == (10, ("curry", "lasagna"), HANDS)
    assert (fused.food, fused.gesture, fused.cut, fused.appliance) == ("onion", "slice", "thin", None)
    assert "lasagna:1" not in steps and "curry:1" not in steps
    assert Dependency("fusion:curry:1+lasagna:1", "lasagna:2") in merged.dependencies
    assert Dependency("fusion:curry:1+lasagna:1", "curry:2") in merged.dependencies
    assert len(merged.steps) == len(instance.steps) - 1


def test_a_merge_is_a_choice_and_leaves_the_instance_intact() -> None:
    instance = retain([(lasagna(), 4), (curry(), 2)], cooks=(0,), appliances=KITCHEN)
    merge(instance, ("curry:1", "lasagna:1"))
    assert {"curry:1", "lasagna:1"} <= {s.id for s in instance.steps}


def test_two_cookings_never_merge() -> None:
    boil = step(1, ALONE, 10, appliance="plaques", food="pasta", gesture="boil")
    first, second = Recipe("first", 2, (boil,)), Recipe("second", 2, (boil,))
    assert merge_candidates(retain([(first, 2), (second, 2)], cooks=(0,), appliances=KITCHEN)) == []


@pytest.mark.parametrize(
    "other",
    [
        step(1, WATCH, 4, food="onion", gesture="slice", cut="thin"),
        step(1, HANDS, 4, appliance="plaques", food="onion", gesture="slice", cut="thin"),
        step(1, HANDS, 4, food="onion", gesture="slice", cut="dice"),
        step(1, HANDS, 4, food="carrot", gesture="slice", cut="thin"),
        step(1, HANDS, 4, food="onion", gesture="peel", cut="thin"),
        step(1, HANDS, 4, food=None, gesture="slice", cut="thin"),
    ],
)
def test_only_the_same_gesture_on_the_same_food_cut_the_same_way_by_hand_merges(other: RecipeStep) -> None:
    first, second = Recipe("first", 2, (onion(1, 8),)), Recipe("second", 2, (other,))
    assert merge_candidates(retain([(first, 2), (second, 2)], cooks=(0,), appliances=KITCHEN)) == []


def test_steps_of_one_recipe_never_merge_together() -> None:
    twice = Recipe("twice", 2, (onion(1, 8), onion(2, 4)))
    once = Recipe("once", 2, (onion(1, 6),))
    instance = retain([(twice, 2), (once, 2)], cooks=(0,), appliances=KITCHEN)
    assert merge_candidates(instance) == [("once:1", "twice:1")]
    assert merge_candidates(retain([(twice, 2)], cooks=(0,), appliances=KITCHEN)) == []


def test_three_recipes_merge_in_one_group() -> None:
    recipes = [(Recipe(name, 2, (onion(1, minutes),)), 2) for name, minutes in (("a", 8), ("b", 4), ("c", 4))]
    instance = retain(recipes, cooks=(0,), appliances=KITCHEN)
    assert merge_candidates(instance) == [("a:1", "b:1", "c:1")]
    merged = merge(instance, ("a:1", "b:1", "c:1"))
    assert merged is not None
    assert [(s.id, s.duration) for s in merged.steps] == [("fusion:a:1+b:1+c:1", 12)]


def test_a_step_under_way_never_merges() -> None:
    recipes = [(Recipe(name, 2, (onion(1, minutes),)), 2) for name, minutes in (("a", 8), ("b", 4), ("c", 4))]
    instance = replace(retain(recipes, cooks=(0,), appliances=KITCHEN), pins=(Pin("a:1", 0),))
    assert merge_candidates(instance) == [("b:1", "c:1")]


def test_a_merge_that_creates_a_loop_is_refused() -> None:
    first = Recipe("first", 2, (onion(1, 4), carrot(2, 4)))
    second = Recipe("second", 2, (carrot(1, 4), onion(2, 4)))
    instance = retain([(first, 2), (second, 2)], cooks=(0,), appliances=KITCHEN)
    assert merge_candidates(instance) == [("first:1", "second:2"), ("first:2", "second:1")]
    onions = merge(instance, ("first:1", "second:2"))
    assert onions is not None
    assert merge(onions, ("first:2", "second:1")) is None


def test_a_merge_that_would_be_chained_to_two_steps_is_refused() -> None:
    first = Recipe("first", 2, (step(1, HANDS, 3), onion(2, 4, chained=True)))
    second = Recipe("second", 2, (step(1, HANDS, 5), onion(2, 6, chained=True)))
    instance = retain([(first, 2), (second, 2)], cooks=(0,), appliances=KITCHEN)
    assert merge(instance, ("first:2", "second:2")) is None


def test_the_links_of_a_merged_step_follow_it() -> None:
    first = Recipe("first", 2, (step(1, HANDS, 3), onion(2, 4, chained=True), step(3, HANDS, 2)))
    second = Recipe("second", 2, (onion(1, 6), step(2, ALONE, 20, appliance="plaques")))
    instance = retain([(first, 2), (second, 2)], cooks=(0,), appliances=KITCHEN, chain_gap=2)
    merged = merge(instance, ("first:2", "second:1"))
    assert merged is not None
    fused = "fusion:first:2+second:1"
    assert Link("first:1", fused, LinkKind.CHAINED, 2) in merged.links
    assert Link(fused, "second:2", LinkKind.LAUNCH, 0) in merged.links
    assert Dependency(fused, "first:3") in merged.dependencies


@pytest.mark.parametrize(
    ("step_id", "origins"),
    [
        pytest.param(merged_id(("lasagna:1", "curry:1")), ("curry:1", "lasagna:1"), id="fusion de deux"),
        pytest.param(merged_id(("c:1", "a:1", "b:1")), ("a:1", "b:1", "c:1"), id="fusion de trois"),
        pytest.param("curry:1", ("curry:1",), id="étape de recette"),
        pytest.param("curry:4:exit", ("curry:4:exit",), id="sortie"),
        pytest.param("oven:180:heat", ("oven:180:heat",), id="préchauffage"),
    ],
)
def test_a_step_names_the_steps_it_was_made_of(step_id: str, origins: tuple[str, ...]) -> None:
    assert merged_from(step_id) == origins


BURGER_FOODS = {
    "onion": "Oignon rouge, cru",
    "chicken": "Poulet, filet, sans peau, cru",
    "bun": "Pain pour hamburger",
}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Épluchez puis émincez finement les oignons rouges.", "onion"),
        ("Émincez l'oignon.", "onion"),
        ("Coupez le poulet en lanières.", "chicken"),
        ("Faites revenir les oignons avec le poulet.", None),  # deux aliments : aucun en propre
        ("Toastez les pains.", "bun"),
        ("Préchauffez le four.", None),
        ("Huilez la poêle.", None),
    ],
)
def test_a_step_cuts_the_one_food_of_its_lines_that_it_names(text: str, expected: str | None) -> None:
    assert named_food(text, BURGER_FOODS) == expected


def test_two_foods_with_the_same_head_word_leave_the_step_without_food() -> None:
    foods = {"red": "Oignon rouge, cru", "yellow": "Oignon jaune, cru", "garlic": "Ail, cru"}
    assert named_food("Émincez les oignons.", foods) is None
    assert named_food("Hachez l'ail.", foods) == "garlic"


def test_a_longer_head_names_its_food_alone() -> None:
    foods = {"apple": "Pomme, pulpe, crue", "potato": "Pomme de terre, chair, crue"}
    assert named_food("Épluchez les pommes de terre.", foods) == "potato"
    assert named_food("Épluchez les pommes.", foods) == "apple"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Coupez les carottes en rondelles.", "rondelle"),
        ("Coupez les carottes en fines rondelles.", "rondelle"),
        ("Taillez les carottes en dés.", "des"),
        ("Coupez le poulet en LANIÈRES.", "laniere"),
        ("Coupez les tomates en quatre.", "quatre"),
        ("Émincez finement les oignons.", None),
    ],
)
def test_a_step_says_its_cut_after_en(text: str, expected: str | None) -> None:
    assert written_cut(text) == expected
