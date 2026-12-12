from uuid import uuid4

from popote_api.domain.allergens import (
    Allergen,
    AllergenContent,
    Blocked,
    Ingredient,
    Safe,
    Unverifiable,
    verify,
)

PEANUT, MILK, GLUTEN = Allergen.PEANUT, Allergen.MILK, Allergen.GLUTEN
UNRECOGNIZED = Ingredient(None, None)


def food(
    contains: frozenset[Allergen] = frozenset(), unverifiable: frozenset[Allergen] = frozenset()
) -> Ingredient:
    return Ingredient(uuid4(), AllergenContent(contains, unverifiable))


def test_nothing_is_refused_without_a_recorded_allergy() -> None:
    ingredients = [food(contains=frozenset({PEANUT})), food(unverifiable=frozenset({MILK})), UNRECOGNIZED]
    assert verify(ingredients, frozenset()) == Safe()


def test_a_recipe_without_ingredients_is_safe() -> None:
    assert verify([], frozenset({PEANUT})) == Safe()


def test_a_food_that_contains_a_recorded_allergen_is_blocked() -> None:
    peanut_butter = food(contains=frozenset({PEANUT}))
    assert verify([food(), peanut_butter], frozenset({PEANUT})) == Blocked(PEANUT, peanut_butter)


def test_an_allergen_the_household_did_not_record_does_not_count() -> None:
    milk_bread = food(contains=frozenset({MILK}), unverifiable=frozenset({GLUTEN}))
    assert verify([milk_bread], frozenset({PEANUT})) == Safe()


def test_a_food_that_may_contain_the_allergen_cannot_be_verified() -> None:
    dish = food(unverifiable=frozenset({PEANUT}))
    assert verify([dish], frozenset({PEANUT})) == Unverifiable(dish)


def test_a_line_without_a_recognized_food_cannot_be_verified() -> None:
    assert verify([food(), UNRECOGNIZED], frozenset({MILK})) == Unverifiable(UNRECOGNIZED)


def test_a_food_no_rule_has_read_cannot_be_verified() -> None:
    unread = Ingredient(uuid4(), None)
    assert verify([food(), unread], frozenset({MILK})) == Unverifiable(unread)


def test_a_blocked_food_wins_over_an_unverifiable_one_read_before_it() -> None:
    milk = food(contains=frozenset({MILK}))
    assert verify([UNRECOGNIZED, milk], frozenset({MILK})) == Blocked(MILK, milk)


def test_the_first_blocked_food_in_recipe_order_then_its_first_allergen() -> None:
    milk_bread = food(contains=frozenset({MILK, GLUTEN}))
    milk = food(contains=frozenset({MILK}))
    assert verify([milk_bread, milk], frozenset({GLUTEN, MILK})) == Blocked(MILK, milk_bread)


def test_the_first_unverifiable_food_in_recipe_order() -> None:
    first, second = food(unverifiable=frozenset({GLUTEN})), food(unverifiable=frozenset({GLUTEN}))
    assert verify([first, second], frozenset({GLUTEN})) == Unverifiable(first)


def test_a_food_blocked_for_one_allergen_is_blocked_even_if_unverifiable_for_another() -> None:
    milk_bread = food(contains=frozenset({MILK}), unverifiable=frozenset({GLUTEN}))
    assert verify([milk_bread], frozenset({MILK, GLUTEN})) == Blocked(MILK, milk_bread)
