"""Les entrées d'un menu, telles que `cuisiner_entrees_du_menu` les rend, lues pour le classement."""

from datetime import date
from typing import Any
from uuid import UUID

from popote_api.domain.allergens import Allergen
from popote_api.domain.dish_type import DishType
from popote_api.domain.menu import rank_menus
from popote_api.domain.menu_proposal import read_inputs
from popote_api.domain.tastes import Tastes

MILK = "00000000-0000-4000-8000-0000000000a1"
SAUCE = "00000000-0000-4000-8000-0000000000a2"
LENTILS = "00000000-0000-4000-8000-0000000000a3"
GRATIN = "00000000-0000-4000-8000-000000000001"
CURRY = "00000000-0000-4000-8000-000000000002"
SOUP = "00000000-0000-4000-8000-000000000003"


def _recipe(recipe_id: str, title: str, foods: list[str | None], **overrides: Any) -> dict[str, Any]:
    return {
        "id": recipe_id,
        "title": title,
        "pictured": False,
        "servings": 4,
        "plannable": True,
        "appliances": [],
        "freezable": None,
        "minutes": 20,
        "ready": 45,
        "protein_g": None,
        "kcal": None,
        "liked": False,
        "last_cooked": None,
        "foods": foods,
        "doubtful": [False] * len(foods),
        "main_food": None,
        "stock": [],
        "flesh": False,
    } | overrides


def _inputs(**overrides: Any) -> dict[str, Any]:
    return {
        "epoch": 3,
        "today": "2026-12-12",
        "target_servings": 3,
        "members": 2,
        "cooks": 1,
        "appliances": None,
        "targets": None,
        "allergies": None,
        "tastes": {"vegetarian": False, "more_protein": False},
        "recipes": [
            _recipe(GRATIN, "Gratin de chou-fleur", [MILK]),
            _recipe(CURRY, "Curry de légumes", [SAUCE]),
            _recipe(SOUP, "Velouté de lentilles", [LENTILS, None]),
        ],
        "foods": {
            MILK: {
                "name": "Lait entier, UHT",
                "everyday_name": "Lait entier",
                "contains": ["milk"],
                "unverifiable": [],
            },
            SAUCE: {
                "name": "Sauce curry",
                "everyday_name": "Sauce curry",
                "contains": [],
                "unverifiable": ["milk"],
            },
            LENTILS: {
                "name": "Lentille corail, crue",
                "everyday_name": "Lentille corail",
                "contains": [],
                "unverifiable": [],
            },
        },
    } | overrides


def _offered(inputs: dict[str, Any]) -> set[str]:
    menu_inputs = read_inputs(inputs)
    menus = rank_menus(menu_inputs.candidates, menu_inputs.context, menu_inputs.target)
    return {str(item.recipe_id) for menu in menus for item in menu.recipes}


def test_unknown_allergies_filter_nothing() -> None:
    assert read_inputs(_inputs()).context.allergies is None
    assert _offered(_inputs()) == {GRATIN, CURRY, SOUP}


def test_a_recipe_the_session_retained_without_being_plannable_is_not_offered() -> None:
    inputs = _inputs(
        recipes=[*_inputs()["recipes"][:2], _recipe(SOUP, "Velouté de lentilles", [LENTILS], plannable=False)]
    )
    assert _offered(inputs) == {GRATIN, CURRY}


def test_a_known_allergy_leaves_out_what_contains_it_and_what_cannot_be_checked() -> None:
    inputs = _inputs(
        allergies=["milk"],
        recipes=[*_inputs()["recipes"][:2], _recipe(SOUP, "Velouté de lentilles", [LENTILS])],
    )

    assert read_inputs(inputs).context.allergies == frozenset({Allergen.MILK})
    assert _offered(inputs) == {SOUP}


def test_an_ingredient_without_food_or_whose_food_was_never_read_cannot_be_checked() -> None:
    foods = _inputs()["foods"] | {
        SAUCE: {"name": "Sauce curry", "everyday_name": "Sauce curry", "contains": None, "unverifiable": None}
    }

    assert _offered(_inputs(allergies=["gluten"], foods=foods)) == {GRATIN}


def test_a_food_popote_is_unsure_it_recognized_cannot_be_checked() -> None:
    unsure = _recipe(SOUP, "Velouté de lentilles", [LENTILS], doubtful=[True])
    inputs = _inputs(recipes=[*_inputs()["recipes"][:2], unsure])

    assert _offered(inputs) == {GRATIN, CURRY, SOUP}
    assert _offered(inputs | {"allergies": ["gluten"]}) == {GRATIN, CURRY}


def test_a_vegetarian_household_is_not_offered_a_recipe_the_base_found_meat_or_fish_in() -> None:
    chicken = _recipe(CURRY, "Curry de poulet", [SAUCE], flesh=True)
    inputs = _inputs(
        tastes={"vegetarian": True, "more_protein": True}, recipes=[*_inputs()["recipes"][::2], chicken]
    )

    assert read_inputs(inputs).context.tastes == Tastes(vegetarian=True, more_protein=True)
    assert _offered(inputs) == {GRATIN, SOUP}
    omnivore = inputs | {"tastes": {"vegetarian": False, "more_protein": False}}
    assert _offered(omnivore) == {GRATIN, CURRY, SOUP}


def test_the_daily_targets_of_the_household_become_those_of_a_meal() -> None:
    context = read_inputs(_inputs(targets={"kcal": 2000, "protein_g": 100})).context

    assert (context.energy_target, context.protein_target) == (700, 35)


def test_a_candidate_carries_its_time_for_you_and_its_time_in_all() -> None:
    (candidate,) = read_inputs(
        _inputs(recipes=[_recipe(SOUP, "Terrine", [], minutes=4, ready=196)])
    ).candidates

    assert (candidate.minutes, candidate.ready_minutes) == (4, 196)


def test_a_candidate_carries_its_dish_type_its_stock_and_its_freshness() -> None:
    inputs = _inputs(
        recipes=[
            _recipe(
                SOUP,
                "Velouté de lentilles",
                [LENTILS],
                main_food=LENTILS,
                last_cooked="2026-12-01",
                stock=[
                    {"food_id": LENTILS, "expires_on": "2026-12-14"},
                    {"food_id": MILK, "expires_on": None},
                ],
            )
        ]
    )

    menu_inputs = read_inputs(inputs)
    (candidate,) = menu_inputs.candidates

    assert candidate.dish_type is DishType.SOUP
    assert candidate.main_food == UUID(LENTILS)
    assert candidate.last_cooked == date(2026, 12, 1)
    assert [(food.food_id, food.expires_on) for food in candidate.stock] == [
        (UUID(LENTILS), date(2026, 12, 14)),
        (UUID(MILK), None),
    ]
    assert menu_inputs.context.today == date(2026, 12, 12)
    assert menu_inputs.food_names[UUID(LENTILS)] == "Lentille corail, crue"
    assert menu_inputs.everyday_names[UUID(LENTILS)] == "Lentille corail"
