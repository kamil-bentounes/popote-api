"""Le type de plat d'une recette (plan S6c) : des règles sur le titre, puis sur les ingrédients."""

import pytest

from popote_api.domain.dish_type import DishType, dish_type


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Velouté de potimarron", DishType.SOUP),
        ("Soupe au pistou", DishType.SOUP),
        ("Gaspacho andalou", DishType.SOUP),
        ("Salade niçoise", DishType.SALAD),
        ("Taboulé libanais", DishType.SALAD),
        ("Gratin dauphinois", DishType.GRATIN),
        ("Hachis parmentier", DishType.GRATIN),
        ("Quiche lorraine", DishType.PIE),
        ("Tartes aux poireaux", DishType.PIE),
        ("Curry de pois chiches", DishType.CURRY),
        ("Dal de lentilles corail", DishType.CURRY),
        ("Blanquette de veau", DishType.STEW),
        ("Pot-au-feu", DishType.STEW),
        ("Bœuf bourguignon", DishType.STEW),
        ("Spaghettis à la carbonara", DishType.PASTA),
        ("LASAGNES", DishType.PASTA),
        ("Pâtes au pesto", DishType.PASTA),
        ("Risotto aux champignons", DishType.RICE),
        ("Riz cantonais", DishType.RICE),
        ("Poulet rôti", DishType.OVEN_DISH),
        ("Courge rôtie", DishType.OVEN_DISH),
        ("Saumon en papillote", DishType.OVEN_DISH),
        ("Légumes au four", DishType.OVEN_DISH),
        ("Omelette aux herbes", DishType.OTHER),
        ("", DishType.OTHER),
    ],
)
def test_title_gives_the_type(title: str, expected: DishType) -> None:
    assert dish_type(title, ()) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Gratin de pâtes", DishType.GRATIN),
        ("Soupe de pâtes", DishType.SOUP),
        ("Salade de riz", DishType.SALAD),
        ("Tarte au curry", DishType.PIE),
        ("Riz au curry", DishType.CURRY),
        ("Ragoût de pâtes", DishType.STEW),
        ("Lasagnes au four", DishType.PASTA),
    ],
)
def test_the_shape_of_the_dish_comes_before_its_base(title: str, expected: DishType) -> None:
    assert dish_type(title, ()) == expected


@pytest.mark.parametrize(
    "title",
    ["Pâte à crêpes", "Tartine de chèvre", "Souper du dimanche", "Compotée d'oignons", "Chorizo grillé"],
)
def test_only_whole_words_count(title: str) -> None:
    assert dish_type(title, ()) == DishType.OTHER


@pytest.mark.parametrize(
    ("foods", "expected"),
    [
        (["Spaghetti, cuit", "Boeuf, haché"], DishType.PASTA),
        (["Pâtes alimentaires sèches, cuites"], DishType.PASTA),
        (["Riz basmati, cuit"], DishType.RICE),
        (["Pâte feuilletée pur beurre, crue"], DishType.PIE),
        (["Vinaigre de riz", "Farine de riz"], DishType.OTHER),
        (["Pâte de curry rouge"], DishType.OTHER),
    ],
)
def test_without_a_rule_on_the_title_the_first_word_of_an_ingredient_decides(
    foods: list[str], expected: DishType
) -> None:
    assert dish_type("Bolognaise maison", foods) == expected


@pytest.mark.parametrize("food", ["Riz blanc, cuit", "Spaghetti, cuit", "Pâte brisée, crue"])
def test_title_comes_before_the_ingredients(food: str) -> None:
    assert dish_type("Salade composée", [food]) == DishType.SALAD


def test_ingredient_order_does_not_matter() -> None:
    foods = ["Riz blanc, cuit", "Spaghetti, cuit"]
    assert dish_type("Assiette", foods) == dish_type("Assiette", list(reversed(foods))) == DishType.PASTA
