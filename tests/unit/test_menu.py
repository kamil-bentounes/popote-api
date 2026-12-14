"""Le classement des menus (spec Cuisiner § 6.2, plan S6a) : pur, déterministe, borné."""

import random
import time
from dataclasses import replace
from datetime import date, timedelta
from uuid import UUID

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from popote_api.domain import menu as menu_module
from popote_api.domain.allergens import Allergen, AllergenContent, Ingredient
from popote_api.domain.dish_type import DishType
from popote_api.domain.menu import (
    SERVING_SIZES,
    Candidate,
    FreezesWell,
    Liked,
    Menu,
    MenuContext,
    MenuFilters,
    MenuLine,
    NeverTried,
    Protein,
    Quick,
    StockFood,
    WithStock,
    change_recipe,
    rank_menus,
    resize_recipe,
)
from popote_api.domain.tastes import Tastes

TODAY = date(2026, 11, 20)
CONTEXT = MenuContext(
    today=TODAY,
    cooks=2,
    daily_servings=2,
    protein_target=None,
    energy_target=None,
    allergies=None,
    appliances=None,
    filters=MenuFilters(),
    tastes=Tastes(),
)
LONG_AGO = date(2026, 1, 1)
SPINACH = UUID(int=1001)
RICE = UUID(int=1002)
CHICKPEA = UUID(int=1003)


def recipe(number: int, **changes: object) -> Candidate:
    """Une recette quelconque, déjà cuisinée il y a longtemps : seul ce que le cas change la distingue."""
    base = Candidate(
        recipe_id=UUID(int=number),
        dish_type=DishType.OTHER,
        servings=4,
        never_again=False,
        plannable=True,
        appliances=frozenset(),
        ingredients=(),
        main_food=None,
        stock=(),
        minutes=30,
        ready_minutes=30,
        protein_grams=None,
        energy_kcal=None,
        liked=False,
        last_cooked=LONG_AGO,
        freezable=None,
        flesh=False,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def first_choices(candidates: list[Candidate], context: MenuContext = CONTEXT) -> list[int]:
    """Les recettes des menus d'une seule recette (cible de 2 parts), dans l'ordre du classement."""
    return [menu.recipes[0].recipe_id.int for menu in rank_menus(candidates, context, 2)]


def recipe_numbers(menu: Menu) -> set[int]:
    return {line.recipe_id.int for line in menu.recipes}


def lines(menu: Menu) -> list[tuple[int, int]]:
    return [(line.recipe_id.int, line.servings) for line in menu.recipes]


def kept(*numbered: tuple[int, int]) -> tuple[MenuLine, ...]:
    return tuple(MenuLine(UUID(int=number), servings) for number, servings in numbered)


def filtered(**filters: object) -> MenuContext:
    return replace(CONTEXT, filters=MenuFilters(**filters))  # type: ignore[arg-type]


def allergic_to(allergen: Allergen, *, unverifiable: bool = False) -> Ingredient:
    content = frozenset({allergen})
    if unverifiable:
        return Ingredient(UUID(int=77), AllergenContent(contains=frozenset(), unverifiable=content))
    return Ingredient(UUID(int=77), AllergenContent(contains=content, unverifiable=frozenset()))


class TestExcluded:
    @pytest.mark.parametrize(
        "changes",
        [
            {"never_again": True},
            {"servings": None},
            {"plannable": False},
            {"appliances": frozenset({"oven", "wok"})},
            {"ingredients": (allergic_to(Allergen.PEANUT),)},
            {"ingredients": (allergic_to(Allergen.PEANUT, unverifiable=True),)},
            {"ingredients": (Ingredient(None, None),)},
        ],
        ids=["never again", "no servings", "not plannable", "missing appliance", "allergen", "unverifiable",
             "unknown food"],
    )  # fmt: skip
    def test_a_recipe_that_cannot_be_offered_never_is(self, changes: dict[str, object]) -> None:
        context = replace(CONTEXT, allergies=frozenset({Allergen.PEANUT}), appliances=frozenset({"oven"}))
        assert first_choices([recipe(1, **changes), recipe(2)], context) == [2]

    def test_a_recipe_of_an_excluded_dish_type_never_is_offered(self) -> None:
        context = filtered(excluded_dish_types=frozenset({DishType.SOUP, DishType.PIE}))
        candidates = [recipe(1, dish_type=DishType.SOUP), recipe(2, dish_type=DishType.SALAD), recipe(3)]
        assert first_choices(candidates, context) == [2, 3]

    def test_a_recipe_with_an_excluded_food_never_is_offered(self) -> None:
        context = filtered(excluded_foods=frozenset({SPINACH}))
        with_spinach = (Ingredient(RICE, None), Ingredient(SPINACH, None))
        candidates = [recipe(1, ingredients=with_spinach), recipe(2, ingredients=(Ingredient(RICE, None),))]
        assert first_choices(candidates, context) == [2]

    def test_a_recipe_not_ready_within_the_time_limit_never_is_offered(self) -> None:
        # Une terrine : 4 min pour toi, mais 3 h 16 en tout (bain-marie, puis au frais).
        candidates = [
            recipe(1, minutes=4, ready_minutes=196),
            recipe(2, minutes=10, ready_minutes=30),
            recipe(3, minutes=5, ready_minutes=5),
        ]
        assert first_choices(candidates, filtered(max_minutes=30)) == [3, 2]

    def test_without_known_allergies_nothing_is_filtered(self) -> None:
        unknown = recipe(1, ingredients=(Ingredient(None, None), allergic_to(Allergen.PEANUT)))
        assert first_choices([unknown], CONTEXT) == [1]

    def test_a_household_without_allergy_filters_nothing(self) -> None:
        context = replace(CONTEXT, allergies=frozenset())
        assert first_choices([recipe(1, ingredients=(Ingredient(None, None),))], context) == [1]

    def test_a_vegetarian_household_is_never_offered_meat_or_fish(self) -> None:
        context = replace(CONTEXT, tastes=Tastes(vegetarian=True))
        assert first_choices([recipe(1, flesh=True), recipe(2)], context) == [2]

    def test_meat_or_fish_is_offered_to_a_household_that_is_not_vegetarian(self) -> None:
        context = replace(CONTEXT, tastes=Tastes(more_protein=True))
        assert first_choices([recipe(1, flesh=True)], context) == [1]

    def test_without_known_appliances_nothing_is_filtered(self) -> None:
        assert first_choices([recipe(1, appliances=frozenset({"oven"}))], CONTEXT) == [1]

    def test_a_recipe_needing_only_present_appliances_stays(self) -> None:
        context = replace(CONTEXT, appliances=frozenset({"oven", "hob"}))
        assert first_choices([recipe(1, appliances=frozenset({"oven", "hob"}))], context) == [1]

    def test_recipes_without_servings_take_no_place_from_the_others(self) -> None:
        empty = [recipe(n, servings=0, liked=True) for n in range(1, 41)]
        assert first_choices([*empty, recipe(41)]) == [41]

    def test_nothing_to_offer_gives_no_menu(self) -> None:
        assert rank_menus([recipe(1, never_again=True)], CONTEXT, 10) == []
        assert rank_menus([], CONTEXT, 10) == []

    def test_one_recipe_is_not_a_menu_of_four_servings_or_more(self) -> None:
        assert rank_menus([recipe(1, servings=12)], CONTEXT, 4) == []


class TestServings:
    @pytest.mark.parametrize("target", [1, 2, 3])
    def test_under_four_servings_a_menu_is_one_recipe(self, target: int) -> None:
        menus = rank_menus([recipe(n) for n in range(1, 6)], CONTEXT, target)
        assert menus
        assert all(len(menu.recipes) == 1 and menu.servings == target for menu in menus)

    def test_two_recipes_share_the_target_as_evenly_as_the_sizes_allow(self) -> None:
        [menu] = rank_menus([recipe(1), recipe(2)], CONTEXT, 10)
        assert [(line.recipe_id.int, line.servings) for line in menu.recipes] == [(1, 6), (2, 4)]

    def test_a_recipe_is_never_made_more_than_three_times(self) -> None:
        [menu] = rank_menus([recipe(1, servings=1), recipe(2, servings=1)], CONTEXT, 6)
        assert [line.servings for line in menu.recipes] == [3, 3]

    def test_an_unreachable_target_stops_at_the_largest_reachable_total(self) -> None:
        menus = rank_menus([recipe(1, servings=1), recipe(2, servings=1)], CONTEXT, 7)
        assert [menu.servings for menu in menus] == [6]

    def test_up_to_thirty_servings_a_menu_has_at_most_five_recipes(self) -> None:
        menus = rank_menus([recipe(n, servings=1) for n in range(1, 11)], CONTEXT, 30)
        assert menus
        assert all(menu.servings == 15 and len(menu.recipes) == 5 for menu in menus)

    def test_beyond_thirty_servings_a_menu_may_have_eight_recipes(self) -> None:
        menus = rank_menus([recipe(n, servings=1) for n in range(1, 11)], CONTEXT, 31)
        assert menus
        assert all(menu.servings == 24 and len(menu.recipes) == 8 for menu in menus)

    def test_at_most_ten_menus_all_different(self) -> None:
        menus = rank_menus([recipe(n) for n in range(1, 13)], CONTEXT, 10)
        assert len(menus) == 10
        assert len({frozenset(recipe_numbers(menu)) for menu in menus}) == 10


class TestScore:
    def test_the_pantry_counts_and_what_expires_first_counts_more(self) -> None:
        soon = recipe(3, stock=(StockFood(SPINACH, TODAY + timedelta(days=1)),))
        later = recipe(2, stock=(StockFood(RICE, TODAY + timedelta(days=10)),))
        assert first_choices([recipe(1), later, soon]) == [3, 2, 1]

    def test_a_pantry_food_without_date_counts_less_than_one_that_expires(self) -> None:
        dated = recipe(2, stock=(StockFood(RICE, TODAY + timedelta(days=30)),))
        undated = recipe(1, stock=(StockFood(SPINACH, None),))
        assert first_choices([undated, dated]) == [2, 1]

    def test_a_pantry_food_counts_once_per_menu(self) -> None:
        both_spinach = [
            recipe(1, stock=(StockFood(SPINACH, None),)),
            recipe(2, stock=(StockFood(SPINACH, None),)),
        ]
        rice = recipe(3, stock=(StockFood(RICE, None),))
        assert recipe_numbers(rank_menus([*both_spinach, rice], CONTEXT, 8)[0]) == {1, 3}

    def test_the_closest_to_the_goals_comes_first(self) -> None:
        context = replace(CONTEXT, protein_target=30.0, energy_target=600.0)
        far = recipe(1, protein_grams=10.0, energy_kcal=300.0)
        close = recipe(2, protein_grams=28.0, energy_kcal=650.0)
        unknown = recipe(3)
        assert first_choices([far, close, unknown], context) == [2, 1, 3]

    def test_the_goals_are_an_average_that_more_recipes_do_not_raise(self) -> None:
        context = replace(CONTEXT, protein_target=30.0)
        on_target = [recipe(n, protein_grams=30.0) for n in range(1, 4)]
        assert len(rank_menus(on_target, context, 8)[0].recipes) == 2

    def test_more_protein_does_not_count_a_serving_above_the_goal_against_it(self) -> None:
        rich, close = recipe(1, protein_grams=45.0), recipe(2, protein_grams=25.0)
        context = replace(CONTEXT, protein_target=30.0)
        assert first_choices([rich, close], context) == [2, 1]
        assert first_choices([rich, close], replace(context, tastes=Tastes(more_protein=True))) == [1, 2]

    def test_more_protein_without_goals_aims_at_a_protein_rich_serving(self) -> None:
        candidates = [recipe(1, protein_grams=10.0), recipe(2, protein_grams=32.0), recipe(3)]
        context = replace(CONTEXT, tastes=Tastes(more_protein=True))
        assert first_choices(candidates, context) == [2, 1, 3]

    def test_without_goals_nutrition_does_not_count(self) -> None:
        assert first_choices([recipe(2, protein_grams=40.0, energy_kcal=600.0), recipe(1)]) == [1, 2]

    def test_the_quickest_comes_first(self) -> None:
        assert first_choices([recipe(1, minutes=60), recipe(2, minutes=20)]) == [2, 1]

    def test_what_the_household_liked_comes_first(self) -> None:
        assert first_choices([recipe(1), recipe(2, liked=True)]) == [2, 1]

    def test_a_recipe_cooked_in_the_last_three_weeks_comes_last(self) -> None:
        recent = recipe(1, last_cooked=TODAY - timedelta(days=20))
        older = recipe(2, last_cooked=TODAY - timedelta(days=21))
        assert first_choices([recent, older]) == [2, 1]

    def test_a_liked_recipe_cooked_recently_is_not_set_back(self) -> None:
        recent = recipe(1, liked=True, last_cooked=TODAY - timedelta(days=2))
        assert first_choices([recent, recipe(2, liked=True)]) == [1, 2]

    def test_two_recipes_on_the_same_main_food_are_set_back(self) -> None:
        both_rice = [recipe(1, main_food=RICE), recipe(2, main_food=RICE)]
        chickpea = recipe(3, main_food=CHICKPEA)
        assert recipe_numbers(rank_menus([*both_rice, chickpea], CONTEXT, 8)[0]) == {1, 3}

    def test_beyond_four_days_of_eating_recipes_that_freeze_come_first(self) -> None:
        candidates = [recipe(1), recipe(2), recipe(3, freezable=True), recipe(4, freezable=True)]
        assert recipe_numbers(rank_menus(candidates, CONTEXT, 10)[0]) == {3, 4}

    def test_within_four_days_of_eating_freezing_does_not_count(self) -> None:
        candidates = [recipe(1), recipe(2), recipe(3, freezable=True), recipe(4, freezable=True)]
        assert recipe_numbers(rank_menus(candidates, CONTEXT, 8)[0]) == {1, 2}

    def test_a_tie_goes_to_the_smallest_recipe_ids(self) -> None:
        assert first_choices([recipe(3), recipe(1), recipe(2)]) == [1, 2, 3]
        assert recipe_numbers(rank_menus([recipe(3), recipe(1), recipe(2)], CONTEXT, 8)[0]) == {1, 2}


class TestReasons:
    def reason(self, candidate: Candidate, context: MenuContext = CONTEXT) -> object:
        return rank_menus([candidate], context, 2)[0].recipes[0].reason

    def test_the_pantry_food_that_expires_first(self) -> None:
        stock = (
            StockFood(RICE, None),
            StockFood(CHICKPEA, TODAY + timedelta(days=5)),
            StockFood(SPINACH, TODAY + timedelta(days=2)),
        )
        assert self.reason(recipe(1, stock=stock, liked=True)) == WithStock(SPINACH)

    def test_between_pantry_foods_expiring_together_the_smallest_id(self) -> None:
        stock = (StockFood(RICE, TODAY), StockFood(SPINACH, TODAY))
        assert self.reason(recipe(1, stock=stock)) == WithStock(SPINACH)

    def test_liked(self) -> None:
        assert self.reason(recipe(1, liked=True, last_cooked=None)) == Liked()

    def test_never_tried_with_the_minutes_of_each_cook(self) -> None:
        assert self.reason(recipe(1, last_cooked=None, minutes=25, freezable=True)) == NeverTried(13)

    def test_protein_when_a_serving_reaches_the_goal(self) -> None:
        context = replace(CONTEXT, protein_target=30.0)
        assert self.reason(recipe(1, protein_grams=40.4, freezable=True), context) == Protein(40)
        assert self.reason(recipe(1, protein_grams=30.0), context) == Protein(30)
        assert self.reason(recipe(1, protein_grams=29.0), context) == Quick(30)

    def test_protein_for_a_household_that_wants_more_without_goals(self) -> None:
        context = replace(CONTEXT, tastes=Tastes(more_protein=True))
        assert self.reason(recipe(1, protein_grams=31.6), context) == Protein(32)
        assert self.reason(recipe(1, protein_grams=29.0), context) == Quick(30)

    def test_protein_needs_a_goal(self) -> None:
        assert self.reason(recipe(1, protein_grams=40.0)) == Quick(30)

    def test_freezes_well(self) -> None:
        assert self.reason(recipe(1, freezable=True)) == FreezesWell()

    def test_otherwise_the_time_it_is_ready_in(self) -> None:
        assert self.reason(recipe(1, minutes=4, ready_minutes=196, freezable=False)) == Quick(196)


class TestAllFreeze:
    def test_only_when_every_recipe_freezes(self) -> None:
        [frozen] = rank_menus([recipe(1, freezable=True), recipe(2, freezable=True)], CONTEXT, 8)
        assert frozen.all_freeze

    @pytest.mark.parametrize("other", [None, False])
    def test_unknown_is_never_yes(self, other: bool | None) -> None:
        [mixed] = rank_menus([recipe(1, freezable=True), recipe(2, freezable=other)], CONTEXT, 8)
        assert not mixed.all_freeze


class TestCompletion:
    """« J'en propose » (§ 6.3) : Popote complète les recettes retenues, sans y toucher."""

    def test_the_kept_recipes_stay_with_their_servings_and_the_rest_fills_the_target(self) -> None:
        menus = rank_menus([recipe(n) for n in range(1, 6)], CONTEXT, 10, kept((3, 4)))
        assert menus
        for menu in menus:
            assert (3, 4) in lines(menu)
            assert menu.servings == 10
            assert len(recipe_numbers(menu)) == len(menu.recipes)

    def test_kept_servings_outside_the_usual_sizes_are_kept_as_they_are(self) -> None:
        [first, *_] = rank_menus([recipe(1), recipe(2)], CONTEXT, 8, kept((1, 5)))
        assert lines(first) == [(1, 5), (2, 3)]

    def test_under_four_missing_servings_one_recipe_is_added(self) -> None:
        menus = rank_menus([recipe(n) for n in range(1, 6)], CONTEXT, 10, kept((1, 4), (2, 3)))
        assert menus
        assert all(len(menu.recipes) == 3 for menu in menus)

    def test_a_pantry_food_of_a_kept_recipe_does_not_count_again(self) -> None:
        candidates = [
            recipe(1, stock=(StockFood(SPINACH, None),)),
            recipe(2, stock=(StockFood(SPINACH, None),)),
            recipe(3, stock=(StockFood(RICE, None),)),
        ]
        assert lines(rank_menus(candidates, CONTEXT, 6, kept((1, 4)))[0]) == [(1, 4), (3, 2)]

    def test_the_main_food_of_a_kept_recipe_counts_for_variety(self) -> None:
        candidates = [recipe(1, main_food=RICE), recipe(2, main_food=RICE), recipe(3, main_food=CHICKPEA)]
        assert lines(rank_menus(candidates, CONTEXT, 6, kept((1, 4)))[0]) == [(1, 4), (3, 2)]

    def test_a_kept_recipe_the_filters_would_exclude_still_stays(self) -> None:
        context = replace(CONTEXT, allergies=frozenset({Allergen.PEANUT}))
        peanut = (allergic_to(Allergen.PEANUT),)
        candidates = [recipe(1, ingredients=peanut), recipe(2, ingredients=peanut), recipe(3)]
        menus = rank_menus(candidates, context, 6, kept((1, 4)))
        assert [lines(menu) for menu in menus] == [[(1, 4), (3, 2)]]

    def test_a_kept_recipe_with_meat_stays_for_a_vegetarian_household(self) -> None:
        context = replace(CONTEXT, tastes=Tastes(vegetarian=True))
        candidates = [recipe(1, flesh=True), recipe(2, flesh=True), recipe(3)]
        menus = rank_menus(candidates, context, 6, kept((1, 4)))
        assert [lines(menu) for menu in menus] == [[(1, 4), (3, 2)]]

    def test_the_menu_never_has_more_than_eight_recipes(self) -> None:
        candidates = [recipe(n, servings=1) for n in range(1, 13)]
        menus = rank_menus(candidates, CONTEXT, 40, kept(*((n, 1) for n in range(1, 8))))
        assert menus
        assert all(len(menu.recipes) == 8 and menu.servings == 10 for menu in menus)

    def test_eight_kept_recipes_leave_no_room(self) -> None:
        candidates = [recipe(n, servings=1) for n in range(1, 10)]
        assert rank_menus(candidates, CONTEXT, 40, kept(*((n, 1) for n in range(1, 9)))) == []

    def test_an_unreachable_remainder_stops_at_the_largest_reachable_total(self) -> None:
        menus = rank_menus([recipe(1), recipe(2, servings=1)], CONTEXT, 10, kept((1, 4)))
        assert [lines(menu) for menu in menus] == [[(1, 4), (2, 3)]]

    def test_nothing_missing_gives_no_menu(self) -> None:
        assert rank_menus([recipe(1), recipe(2)], CONTEXT, 6, kept((1, 6))) == []

    @pytest.mark.parametrize("changes", [{"never_again": True}, {"servings": None}])
    def test_a_kept_recipe_no_longer_allowed_in_a_menu_gives_none(self, changes: dict[str, object]) -> None:
        assert rank_menus([recipe(1, **changes), recipe(2)], CONTEXT, 8, kept((1, 4))) == []

    def test_a_kept_recipe_popote_would_not_offer_is_completed_all_the_same(self) -> None:
        candidates = [recipe(1, plannable=False, servings=8), recipe(2), recipe(3)]
        menus = rank_menus(candidates, CONTEXT, 6, kept((1, 2), (2, 2)))
        assert [lines(menu) for menu in menus] == [[(1, 2), (2, 2), (3, 2)]]

    def test_a_kept_recipe_missing_from_the_candidates_gives_no_menu(self) -> None:
        assert rank_menus([recipe(2)], CONTEXT, 8, kept((1, 4))) == []

    def test_every_recipe_must_freeze_kept_ones_included(self) -> None:
        candidates = [recipe(1), recipe(2, freezable=True)]
        [menu] = rank_menus(candidates, CONTEXT, 6, kept((1, 4)))
        assert not menu.all_freeze


class TestChange:
    """« Changer » (§ 6.2) : la carte cède sa place à la recette suivante du classement hors du menu."""

    def test_the_card_gives_way_to_the_next_recipe_with_the_same_servings(self) -> None:
        candidates = [recipe(n) for n in range(1, 6)]
        menu = change_recipe(candidates, CONTEXT, 10, kept((1, 6), (2, 4)), UUID(int=2))
        assert menu is not None
        assert lines(menu) == [(1, 6), (3, 4)]
        assert menu.servings == 10

    def test_changing_again_goes_down_the_ranking_and_stops_at_its_end(self) -> None:
        candidates = [recipe(n) for n in range(1, 5)]
        second = change_recipe(candidates, CONTEXT, 10, kept((1, 6), (2, 4)), UUID(int=2))
        third = change_recipe(candidates, CONTEXT, 10, kept((1, 6), (3, 4)), UUID(int=3))
        last = change_recipe(candidates, CONTEXT, 10, kept((1, 6), (4, 4)), UUID(int=4))
        assert second is not None
        assert third is not None
        assert (lines(second), lines(third), last) == ([(1, 6), (3, 4)], [(1, 6), (4, 4)], None)

    def test_the_next_recipe_is_ranked_with_the_rest_of_the_menu(self) -> None:
        candidates = [
            recipe(1, stock=(StockFood(SPINACH, None),)),
            recipe(2, liked=True),
            recipe(3, stock=(StockFood(SPINACH, None),)),
            recipe(4, stock=(StockFood(CHICKPEA, None),)),
        ]
        menu = change_recipe(candidates, CONTEXT, 8, kept((1, 4), (2, 4)), UUID(int=2))
        assert menu is not None
        assert lines(menu) == [(1, 4), (4, 4)]

    def test_a_recipe_that_cannot_make_the_servings_is_skipped(self) -> None:
        candidates = [recipe(1), recipe(2), recipe(3, servings=1), recipe(4)]
        menu = change_recipe(candidates, CONTEXT, 10, kept((1, 4), (2, 6)), UUID(int=2))
        assert menu is not None
        assert lines(menu) == [(1, 4), (4, 6)]

    def test_servings_outside_the_usual_sizes_are_kept(self) -> None:
        menu = change_recipe([recipe(n) for n in range(1, 4)], CONTEXT, 10, kept((1, 5), (2, 5)), UUID(int=1))
        assert menu is not None
        assert lines(menu) == [(2, 5), (3, 5)]

    def test_a_recipe_that_cannot_be_offered_never_comes_in(self) -> None:
        context = filtered(excluded_dish_types=frozenset({DishType.SOUP}))
        soup, never = recipe(3, dish_type=DishType.SOUP), recipe(4, never_again=True)
        candidates = [recipe(1), recipe(2), soup, never, recipe(5)]
        menu = change_recipe(candidates, context, 8, kept((1, 4), (2, 4)), UUID(int=2))
        assert menu is not None
        assert lines(menu) == [(1, 4), (5, 4)]

    def test_a_card_that_can_no_longer_be_offered_gives_way_to_the_best(self) -> None:
        context = replace(CONTEXT, allergies=frozenset({Allergen.PEANUT}))
        candidates = [recipe(1), recipe(2), recipe(3, ingredients=(allergic_to(Allergen.PEANUT),)), recipe(4)]
        menu = change_recipe(candidates, context, 8, kept((1, 4), (3, 4)), UUID(int=3))
        assert menu is not None
        assert lines(menu) == [(1, 4), (2, 4)]

    def test_a_rest_of_the_menu_popote_would_not_offer_stays(self) -> None:
        candidates = [recipe(1, plannable=False), recipe(2), recipe(3)]
        menu = change_recipe(candidates, CONTEXT, 8, kept((1, 4), (2, 4)), UUID(int=2))
        assert menu is not None
        assert lines(menu) == [(1, 4), (3, 4)]

    def test_a_rest_of_the_menu_that_cannot_be_proposed_gives_nothing(self) -> None:
        candidates = [recipe(1, never_again=True), recipe(2), recipe(3)]
        assert change_recipe(candidates, CONTEXT, 8, kept((1, 4), (2, 4)), UUID(int=2)) is None

    def test_the_reasons_and_freezing_follow_the_new_menu(self) -> None:
        candidates = [recipe(1, freezable=True), recipe(2, liked=True), recipe(3, freezable=True, liked=True)]
        menu = change_recipe(candidates, CONTEXT, 8, kept((1, 4), (2, 4)), UUID(int=2))
        assert menu is not None
        assert menu.all_freeze
        assert menu.recipes[1].reason == Liked()

    def test_a_card_outside_the_menu_is_refused(self) -> None:
        with pytest.raises(ValueError, match="card"):
            change_recipe([recipe(1), recipe(2)], CONTEXT, 8, kept((1, 4)), UUID(int=2))


class TestResize:
    """« Moins » et « plus » sur une carte (§ 6.2) : ses parts changent, le reste du menu ne bouge pas ; à 0
    elle s'en va."""

    def test_the_card_takes_the_new_servings_and_the_total_follows(self) -> None:
        menu = resize_recipe([recipe(1), recipe(2)], CONTEXT, kept((1, 6), (2, 4)), UUID(int=2), 5)
        assert menu is not None
        assert (lines(menu), menu.servings) == ([(1, 6), (2, 5)], 11)

    def test_at_zero_the_card_leaves_the_menu(self) -> None:
        menu = resize_recipe([recipe(1), recipe(2)], CONTEXT, kept((1, 6), (2, 4)), UUID(int=1), 0)
        assert menu is not None
        assert (lines(menu), menu.servings) == ([(2, 4)], 4)

    def test_servings_beyond_what_the_ranking_would_offer_are_kept(self) -> None:
        menu = resize_recipe(
            [recipe(1, servings=2)],
            CONTEXT,
            kept(
                (1, 2),
            ),
            UUID(int=1),
            20,
        )
        assert menu is not None
        assert lines(menu) == [(1, 20)]

    def test_the_filters_do_not_touch_the_menu_shown(self) -> None:
        context = filtered(excluded_dish_types=frozenset({DishType.SOUP}), max_minutes=10)
        soup = recipe(2, dish_type=DishType.SOUP, minutes=90)
        menu = resize_recipe([recipe(1), soup], context, kept((1, 4), (2, 4)), UUID(int=1), 2)
        assert menu is not None
        assert lines(menu) == [(1, 2), (2, 4)]

    def test_the_reasons_and_freezing_follow_the_menu_left(self) -> None:
        candidates = [recipe(1, freezable=True, liked=True), recipe(2)]
        menu = resize_recipe(candidates, CONTEXT, kept((1, 4), (2, 4)), UUID(int=2), 0)
        assert menu is not None
        assert menu.all_freeze
        assert menu.recipes[0].reason == Liked()

    def test_a_recipe_popote_would_not_offer_is_resized_all_the_same(self) -> None:
        candidates = [recipe(1, plannable=False), recipe(2)]
        menu = resize_recipe(candidates, CONTEXT, kept((1, 4), (2, 4)), UUID(int=1), 6)
        assert menu is not None
        assert lines(menu) == [(1, 6), (2, 4)]

    def test_a_menu_with_a_recipe_that_can_no_longer_be_proposed_gives_nothing(self) -> None:
        candidates = [recipe(1, never_again=True), recipe(2)]
        assert resize_recipe(candidates, CONTEXT, kept((1, 4), (2, 4)), UUID(int=2), 6) is None

    def test_a_card_outside_the_menu_is_refused(self) -> None:
        with pytest.raises(ValueError, match="card"):
            resize_recipe(
                [recipe(1), recipe(2)],
                CONTEXT,
                kept(
                    (1, 4),
                ),
                UUID(int=2),
                2,
            )

    @pytest.mark.parametrize("servings", [-1, 21])
    def test_servings_outside_zero_to_twenty_are_refused(self, servings: int) -> None:
        with pytest.raises(ValueError, match="servings"):
            resize_recipe(
                [recipe(1)],
                CONTEXT,
                kept(
                    (1, 4),
                ),
                UUID(int=1),
                servings,
            )

    def test_the_last_card_cannot_leave(self) -> None:
        with pytest.raises(ValueError, match="dernière"):
            resize_recipe(
                [recipe(1)],
                CONTEXT,
                kept(
                    (1, 4),
                ),
                UUID(int=1),
                0,
            )


OVEN = frozenset({"four"})
WANTS_OVEN = filtered(wanted_appliance="four")


class TestWantedAppliance:
    """« Plutôt un plat au four » : au moins un plat du menu se sert de l'appareil voulu."""

    def test_every_menu_has_a_dish_using_it(self) -> None:
        candidates = [*(recipe(n, liked=True) for n in range(1, 7)), recipe(7, appliances=OVEN)]
        assert 7 not in recipe_numbers(rank_menus(candidates, CONTEXT, 8)[0])
        menus = rank_menus(candidates, WANTS_OVEN, 8)
        assert menus
        assert all(7 in recipe_numbers(menu) for menu in menus)

    def test_a_dish_ranked_beyond_the_shortlist_still_comes_in(self) -> None:
        liked = [recipe(n, liked=True) for n in range(1, menu_module.SHORTLIST + 6)]
        slow = recipe(99, appliances=OVEN, minutes=240)
        menus = rank_menus([*liked, slow], WANTS_OVEN, 8)
        assert menus
        assert all(99 in recipe_numbers(menu) for menu in menus)

    def test_the_beam_keeps_menus_that_can_still_take_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(menu_module, "BEAM_WIDTH", 1)
        candidates = [*(recipe(n, liked=True) for n in range(1, 6)), recipe(6, appliances=OVEN)]
        menus = rank_menus(candidates, WANTS_OVEN, 12)
        assert menus
        assert all(6 in recipe_numbers(menu) for menu in menus)

    def test_a_menu_of_one_recipe_is_a_dish_using_it(self) -> None:
        assert first_choices([recipe(1, liked=True), recipe(2, appliances=OVEN)], WANTS_OVEN) == [2]

    def test_without_any_dish_using_it_there_is_no_menu(self) -> None:
        assert rank_menus([recipe(1), recipe(2, appliances=frozenset({"plaques"}))], WANTS_OVEN, 8) == []

    def test_a_kept_dish_using_it_is_enough(self) -> None:
        candidates = [recipe(1, appliances=OVEN), recipe(2, liked=True), recipe(3, appliances=OVEN)]
        assert lines(rank_menus(candidates, WANTS_OVEN, 8, kept((1, 4)))[0]) == [(1, 4), (2, 4)]

    def test_without_a_kept_dish_using_it_one_is_added(self) -> None:
        candidates = [recipe(1), recipe(2, liked=True), recipe(3, appliances=OVEN)]
        menus = rank_menus(candidates, WANTS_OVEN, 8, kept((1, 4)))
        assert menus
        assert all(3 in recipe_numbers(menu) for menu in menus)

    def test_a_change_keeps_a_dish_using_it(self) -> None:
        candidates = [
            recipe(1, appliances=OVEN),
            recipe(2, liked=True),
            recipe(3),
            recipe(4, appliances=OVEN, minutes=60),
        ]
        menu = kept((1, 4), (2, 4))
        changed = change_recipe(candidates, WANTS_OVEN, 8, menu, UUID(int=1))
        assert changed is not None
        assert lines(changed) == [(2, 4), (4, 4)]
        changed = change_recipe(candidates, WANTS_OVEN, 8, menu, UUID(int=2))
        assert changed is not None
        assert lines(changed) == [(1, 4), (3, 4)]

    @settings(max_examples=60, derandomize=True, deadline=None)
    @given(seed=st.integers(0, 10_000), target=st.integers(1, 40))
    def test_every_menu_keeps_the_wish(self, seed: int, target: int) -> None:
        draw = random.Random(seed)
        candidates = [
            replace(candidate, appliances=OVEN if draw.random() < 0.2 else frozenset())
            for candidate in random_candidates(seed, 30)
        ]
        wished = {candidate.recipe_id for candidate in candidates if candidate.appliances}
        for menu in rank_menus(candidates, replace(GOALS, filters=WANTS_OVEN.filters), target):
            assert {line.recipe_id for line in menu.recipes} & wished


def random_candidates(seed: int, count: int) -> list[Candidate]:
    draw = random.Random(seed)
    foods = [UUID(int=2000 + n) for n in range(15)]
    return [
        recipe(
            n,
            servings=draw.choice([1, 2, 4, 6]),
            main_food=draw.choice([None, *foods]),
            stock=tuple(
                StockFood(food, TODAY + timedelta(days=draw.randint(0, 9))) for food in draw.sample(foods, 2)
            ),
            minutes=draw.randint(5, 120),
            protein_grams=draw.uniform(5, 50),
            energy_kcal=draw.uniform(200, 900),
            liked=draw.random() < 0.2,
            last_cooked=draw.choice([None, TODAY - timedelta(days=draw.randint(1, 90))]),
            freezable=draw.choice([None, True, False]),
        )
        for n in range(1, count + 1)
    ]


GOALS = replace(CONTEXT, protein_target=30.0, energy_target=650.0)


class TestRanking:
    @settings(max_examples=80, derandomize=True, deadline=None)
    @given(seed=st.integers(0, 10_000), count=st.integers(1, 14), target=st.integers(1, 40))
    def test_every_menu_keeps_the_rules(self, seed: int, count: int, target: int) -> None:
        candidates = random_candidates(seed, count)
        bases = {candidate.recipe_id: candidate.servings for candidate in candidates}
        menus = rank_menus(candidates, GOALS, target)
        fewest, most = (1, 1) if target < 4 else (2, 8 if target > 30 else 5)
        assert len(menus) <= 10
        assert len({frozenset(recipe_numbers(menu)) for menu in menus}) == len(menus)
        assert len({menu.servings for menu in menus}) <= 1
        for menu in menus:
            assert fewest <= len(menu.recipes) <= most
            assert len(recipe_numbers(menu)) == len(menu.recipes)
            assert menu.servings == sum(line.servings for line in menu.recipes) <= target
            for line in menu.recipes:
                base = bases[line.recipe_id]
                assert base is not None
                assert line.servings in SERVING_SIZES
                assert line.servings <= 3 * base

    @settings(max_examples=30, derandomize=True, deadline=None)
    @given(seed=st.integers(0, 10_000), target=st.integers(1, 40), order=st.randoms(use_true_random=False))
    def test_the_same_inputs_give_the_same_menus_in_any_order(
        self, seed: int, target: int, order: random.Random
    ) -> None:
        candidates = random_candidates(seed, 12)
        shuffled = list(candidates)
        order.shuffle(shuffled)
        assert rank_menus(shuffled, GOALS, target) == rank_menus(candidates, GOALS, target)

    @settings(max_examples=30, derandomize=True, deadline=None)
    @given(seed=st.integers(0, 10_000), target=st.integers(4, 40))
    def test_with_nine_recipes_the_beam_misses_no_menu(self, seed: int, target: int) -> None:
        """Neuf recettes font au plus 126 menus d'une même taille : le faisceau les garde tous."""
        candidates = random_candidates(seed, 9)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(menu_module, "BEAM_WIDTH", 10**6)
            everything = rank_menus(candidates, GOALS, target)
        assert rank_menus(candidates, GOALS, target) == everything

    @settings(max_examples=60, derandomize=True, deadline=None)
    @given(seed=st.integers(0, 10_000), target=st.integers(1, 40), chosen=st.integers(0, 2**12 - 1))
    def test_a_completed_menu_keeps_what_is_kept_and_the_rules(
        self, seed: int, target: int, chosen: int
    ) -> None:
        candidates = random_candidates(seed, 12)
        held = kept(*((n, 2) for n in range(1, 13) if chosen >> (n - 1) & 1))
        menus = rank_menus(candidates, GOALS, target, held)
        bases = {candidate.recipe_id: candidate.servings for candidate in candidates}
        held_servings = sum(line.servings for line in held)
        if held_servings >= target or len(held) >= 8:
            assert menus == []
        assert len({menu.servings for menu in menus}) <= 1
        for menu in menus:
            added = [line for line in menu.recipes if MenuLine(line.recipe_id, line.servings) not in held]
            assert {MenuLine(line.recipe_id, line.servings) for line in menu.recipes} >= set(held)
            assert len(menu.recipes) <= 8
            assert len(added) == len(menu.recipes) - len(held) >= 1
            assert menu.servings == sum(line.servings for line in menu.recipes) <= target
            for line in added:
                base = bases[line.recipe_id]
                assert base is not None
                assert line.servings in SERVING_SIZES
                assert line.servings <= 3 * base

    @pytest.mark.serie("mesure une durée : les autres processus de la phase parallèle la gonflent")
    @pytest.mark.parametrize("target", [10, 40])
    def test_ranking_takes_at_most_fifty_milliseconds(self, target: int) -> None:
        candidates = random_candidates(3, 120)
        durations = []
        for _ in range(3):
            # Le temps de calcul du processus : l'attente du processeur ne compte pas.
            start = time.process_time()
            assert rank_menus(candidates, GOALS, target)
            durations.append(time.process_time() - start)
        assert min(durations) < 0.050

    @pytest.mark.parametrize(
        "field, value", [("target", 0), ("cooks", 0), ("daily_servings", 0)], ids=["target", "cooks", "daily"]
    )
    def test_a_count_below_one_is_refused(self, field: str, value: int) -> None:
        target = value if field == "target" else 10
        context = CONTEXT if field == "target" else replace(CONTEXT, **{field: value})  # type: ignore[arg-type]
        with pytest.raises(ValueError, match=field):
            rank_menus([recipe(1), recipe(2)], context, target)
