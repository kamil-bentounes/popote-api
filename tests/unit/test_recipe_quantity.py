"""Poids d'une ligne d'ingrédient et son état (spec Cuisiner § 4.4, § 8.6)."""

from dataclasses import replace
from decimal import Decimal
from uuid import UUID

import pytest

from popote_api.domain.recipes.quantity import (
    Container,
    Food,
    HouseholdWeights,
    IngredientLine,
    LineState,
    Weight,
    catalogue_weight,
    stored_or_derived,
    weigh,
)

CREAM = Food(UUID(int=1), subgroup="crèmes et spécialités à base de crème")
YOGURT = Food(UUID(int=2), subgroup="produits laitiers frais et assimilés")
OIL = Food(UUID(int=3), subgroup="huiles et graisses végétales", grams_per_ml=Decimal("0.92"))
MILK = Food(UUID(int=4), subgroup="laits", grams_per_ml=Decimal("1.03"))
ONION = Food(UUID(int=5), subgroup="légumes", reference_piece_grams=Decimal(110))
SALT = Food(UUID(int=6), subgroup="sels")
PEPPER = Food(UUID(int=7), subgroup="épices")
WINE = Food(UUID(int=8), subgroup="boisson alcoolisées")
BASIL = Food(UUID(int=9), subgroup="herbes")
CARROT = Food(UUID(int=10), subgroup="légumes")
HAM = Food(UUID(int=11), subgroup="charcuteries et assimilés")
CHICKEN = Food(UUID(int=12), subgroup="viandes crues", reference_piece_grams=Decimal(150))
COD = Food(UUID(int=13), subgroup="poissons crus")

MEASURES = {
    ("c. à soupe", None): Decimal(15),
    ("c. à soupe", "huiles et graisses végétales"): Decimal("13.5"),
    ("verre", None): Decimal(200),
    ("tranche", None): Decimal(30),
    ("filet", None): Decimal(5),
    ("sachet", None): Decimal(11),
    ("pincée", None): Decimal("0.4"),
}
NOTHING_LEARNED = HouseholdWeights()


def line(
    quantity: str | None, unit: str | None, food: Food | None, confidence: str = "0.95"
) -> IngredientLine:
    return IngredientLine(
        quantity=None if quantity is None else Decimal(quantity),
        unit=unit,
        food=food,
        confidence=Decimal(confidence),
    )


def exact(grams: str) -> Weight:
    return Weight(LineState.RECOGNIZED, Decimal(grams), Decimal(grams), Decimal(grams))


@pytest.mark.parametrize(
    ("ingredient", "expected"),
    [
        (line("250", "g", CARROT), exact("250")),
        (line("1.2", "kg", CARROT), exact("1200")),
        (line("20", "cl", MILK), exact("206.00")),
        (line("2", "c. à soupe", OIL), exact("27.0")),  # la ligne du sous-groupe l'emporte
        (line("1", "verre", MILK), exact("206.00")),  # un verre se convertit par la densité
    ],
)
def test_weigh_converts_mass_and_volumes_with_the_server_tables(
    ingredient: IngredientLine, expected: Weight
) -> None:
    assert weigh(ingredient, MEASURES, NOTHING_LEARNED) == expected


@pytest.mark.parametrize(
    "ingredient",
    [
        line("20", "cl", WINE),
        line("1", "verre", WINE),
        line("2", "zorglub", CARROT),
    ],
)
def test_without_a_known_density_the_line_asks_how_much(ingredient: IngredientLine) -> None:
    assert weigh(ingredient, MEASURES, NOTHING_LEARNED) == Weight(LineState.HOW_MUCH)


def test_a_spoon_without_a_known_density_weighs_its_general_line_within_a_range() -> None:
    weight = weigh(line("2", "c. à soupe", CREAM), MEASURES, NOTHING_LEARNED)

    assert weight == Weight(LineState.RECOGNIZED, Decimal(30), Decimal(27), Decimal(33))


def test_a_container_weighs_what_the_household_said_for_this_food_only() -> None:
    learned = HouseholdWeights(container_grams={(CREAM.id, Container.POT): Decimal(125)})
    assert weigh(line("2", "pot", CREAM), MEASURES, learned) == exact("250")
    assert weigh(line("1", "pot", YOGURT), MEASURES, learned) == Weight(LineState.HOW_MUCH)
    assert weigh(line("1", "bocal", CREAM), MEASURES, learned) == Weight(LineState.HOW_MUCH)


def test_a_bag_never_takes_the_generic_table_weight() -> None:
    assert weigh(line("1", "sachet", CARROT), MEASURES, NOTHING_LEARNED) == Weight(LineState.HOW_MUCH)


def test_a_piece_gives_a_range_until_the_household_says_its_weight() -> None:
    reference = weigh(line("3", None, ONION), MEASURES, NOTHING_LEARNED)
    assert reference == Weight(LineState.RECOGNIZED, Decimal(330), Decimal("297.0"), Decimal("363.0"))
    said = HouseholdWeights(piece_grams={ONION.id: Decimal(100)})
    assert weigh(line("3", None, ONION), MEASURES, said) == exact("300")
    assert (
        weigh(line("3", None, ONION), MEASURES, HouseholdWeights(piece_grams={CARROT.id: Decimal(60)}))
        == reference
    )


def test_a_piece_without_any_known_weight_asks_how_much() -> None:
    assert weigh(line("2", None, CARROT), MEASURES, NOTHING_LEARNED) == Weight(LineState.HOW_MUCH)


def test_a_reference_measure_is_a_range() -> None:
    assert weigh(line("2", "tranche", HAM), MEASURES, NOTHING_LEARNED) == Weight(
        LineState.RECOGNIZED, Decimal(60), Decimal("54.0"), Decimal("66.0")
    )


def test_a_fillet_of_meat_or_fish_is_a_piece_and_of_anything_else_a_drizzle() -> None:
    """« 2 filets de poulet » ne pèsent pas deux filets d'huile (5 g) : 2 blancs."""
    assert weigh(line("2", "filet", CHICKEN), MEASURES, NOTHING_LEARNED) == Weight(
        LineState.RECOGNIZED, Decimal(300), Decimal("270.0"), Decimal("330.0")
    )
    assert weigh(line("4", "filet", COD), MEASURES, NOTHING_LEARNED) == Weight(LineState.HOW_MUCH)
    assert weigh(line("1", "filet", OIL), MEASURES, NOTHING_LEARNED) == Weight(
        LineState.RECOGNIZED, Decimal(5), Decimal("4.5"), Decimal("5.5")
    )


@pytest.mark.parametrize(
    "ingredient",
    [
        line(None, None, SALT),
        line(None, None, PEPPER),
        line("1", "pincée", CARROT),
        line("1", "pincée", SALT),
    ],
)
def test_seasoning_weighs_nothing(ingredient: IngredientLine) -> None:
    assert weigh(ingredient, MEASURES, NOTHING_LEARNED) == Weight(LineState.SEASONING)


def test_seasoning_with_a_weight_keeps_it() -> None:
    assert weigh(line("5", "g", SALT), MEASURES, NOTHING_LEARNED) == exact("5")
    assert weigh(line("3", None, BASIL), MEASURES, NOTHING_LEARNED) == Weight(LineState.SEASONING)


def test_a_real_ingredient_without_quantity_is_reported() -> None:
    assert weigh(line(None, None, CREAM), MEASURES, NOTHING_LEARNED) == Weight(LineState.NO_QUANTITY)


def test_an_unknown_food_is_not_recognized() -> None:
    assert weigh(line("200", "g", None), MEASURES, NOTHING_LEARNED) == Weight(LineState.NOT_RECOGNIZED)


def test_a_food_recognized_without_enough_confidence_is_to_confirm_even_with_its_weight() -> None:
    weight = weigh(line("200", "g", YOGURT, confidence="0.79"), MEASURES, NOTHING_LEARNED)
    assert weight == Weight(LineState.TO_CONFIRM, Decimal(200), Decimal(200), Decimal(200))
    assert (
        weigh(line(None, None, SALT, confidence="0.5"), MEASURES, NOTHING_LEARNED).state
        is LineState.TO_CONFIRM
    )
    assert weigh(line("200", "g", YOGURT, confidence="0.80"), MEASURES, NOTHING_LEARNED) == exact("200")


def test_a_quantity_must_be_positive() -> None:
    with pytest.raises(ValueError, match="quantity"):
        weigh(line("0", "g", CARROT), MEASURES, NOTHING_LEARNED)


@pytest.mark.parametrize(
    ("food_id", "subgroup", "quantity", "unit", "grams", "confidence", "expected"),
    [
        (UUID(int=1), "légumes", "250", "g", "250", "0.9", exact("250")),
        (UUID(int=1), "légumes", "3", None, "330", "0.9", Weight(
            LineState.RECOGNIZED, Decimal(330), Decimal("297.0"), Decimal("363.0"))),
        (UUID(int=1), "légumes", "250", "g", "250", "0.6", Weight(
            LineState.TO_CONFIRM, Decimal(250), Decimal(250), Decimal(250))),
        (UUID(int=1), "sels", None, None, None, "0.9", Weight(LineState.SEASONING)),
        (UUID(int=1), "légumes", None, None, None, "0.9", Weight(LineState.NO_QUANTITY)),
        (UUID(int=1), "légumes", "2", "zorglub", None, "0.9", Weight(LineState.HOW_MUCH)),
        (None, None, "2", "g", None, "0", Weight(LineState.NOT_RECOGNIZED)),
    ],
)  # fmt: skip
def test_catalogue_weight_is_derived_from_the_stored_columns(
    food_id: UUID | None,
    subgroup: str | None,
    quantity: str | None,
    unit: str | None,
    grams: str | None,
    confidence: str,
    expected: Weight,
) -> None:
    weight = catalogue_weight(
        food_id=food_id,
        subgroup=subgroup,
        quantity=None if quantity is None else Decimal(quantity),
        unit=unit,
        grams_reference=None if grams is None else Decimal(grams),
        confidence=Decimal(confidence),
    )
    assert weight == expected


RANGED = Weight(LineState.RECOGNIZED, Decimal(330), Decimal(297), Decimal(363))


@pytest.mark.parametrize(
    ("stored", "derived", "expected"),
    [
        (None, RANGED, RANGED),
        (None, Weight(LineState.HOW_MUCH), Weight(LineState.HOW_MUCH)),
        (LineState.RECOGNIZED, RANGED, RANGED),
        (LineState.RECOGNIZED, replace(RANGED, state=LineState.TO_CONFIRM), RANGED),
        (LineState.RECOGNIZED, Weight(LineState.HOW_MUCH), Weight(LineState.RECOGNIZED)),
        (LineState.TO_CONFIRM, RANGED, Weight(LineState.TO_CONFIRM)),
        (LineState.SEASONING, RANGED, Weight(LineState.SEASONING)),
        (LineState.HOW_MUCH, Weight(LineState.SEASONING), Weight(LineState.HOW_MUCH)),
    ],
)  # fmt: skip
def test_a_written_state_wins_and_keeps_the_derived_grams_only_when_recognized(
    stored: LineState | None, derived: Weight, expected: Weight
) -> None:
    assert stored_or_derived(stored, derived) == expected
