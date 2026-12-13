"""Les bornes « à vérifier » d'une recette (spec Cuisiner § 8.6, critère 35)."""

from decimal import Decimal

import pytest

from popote_api.domain.recipes.plausibility import CheckCode, CookedFood, check_serving, check_step


def test_a_chicken_cooked_two_minutes_needs_a_check() -> None:
    assert check_step(
        minutes=Decimal(2), appliance="plaques", temperature_c=None, cooks=CookedFood.POULTRY
    ) == [CheckCode.UNDERCOOKED]


def test_an_oven_at_400_degrees_needs_a_check() -> None:
    assert check_step(minutes=Decimal(30), appliance="four", temperature_c=400, cooks=None) == [
        CheckCode.OVEN_TEMPERATURE
    ]


@pytest.mark.parametrize(
    ("cooks", "minutes", "expected"),
    [
        (CookedFood.POULTRY, "10", []),
        (CookedFood.PORK, "9", [CheckCode.UNDERCOOKED]),
        (CookedFood.GROUND_MEAT, "5", []),
        (CookedFood.GROUND_MEAT, "4.5", [CheckCode.UNDERCOOKED]),
        (CookedFood.FISH, "3", []),
        (CookedFood.EGG, "1", [CheckCode.UNDERCOOKED]),
        (None, "1", []),
    ],
)
def test_minimum_cooking_time_by_food(
    cooks: CookedFood | None, minutes: str, expected: list[CheckCode]
) -> None:
    assert (
        check_step(minutes=Decimal(minutes), appliance="plaques", temperature_c=None, cooks=cooks) == expected
    )


@pytest.mark.parametrize(
    ("appliance", "temperature_c", "expected"),
    [
        ("four", 50, []),
        ("four", 300, []),
        ("four", 49, [CheckCode.OVEN_TEMPERATURE]),
        ("four", 301, [CheckCode.OVEN_TEMPERATURE]),
        ("four", None, []),
        ("plaques", 400, []),  # seule la température d'un four est bornée
    ],
)
def test_oven_temperature_bounds(
    appliance: str, temperature_c: int | None, expected: list[CheckCode]
) -> None:
    assert (
        check_step(minutes=Decimal(20), appliance=appliance, temperature_c=temperature_c, cooks=None)
        == expected
    )


def test_a_step_longer_than_twelve_hours_needs_a_check() -> None:
    assert check_step(minutes=Decimal(720), appliance=None, temperature_c=None, cooks=None) == []
    assert check_step(minutes=Decimal(721), appliance=None, temperature_c=None, cooks=None) == [
        CheckCode.STEP_TOO_LONG
    ]


def test_a_step_without_duration_is_not_judged_on_time() -> None:
    assert check_step(minutes=None, appliance="four", temperature_c=180, cooks=CookedFood.POULTRY) == []


def test_every_code_of_a_step_is_reported_in_a_stable_order() -> None:
    assert check_step(minutes=Decimal(800), appliance="four", temperature_c=20, cooks=CookedFood.FISH) == [
        CheckCode.OVEN_TEMPERATURE,
        CheckCode.STEP_TOO_LONG,
    ]


@pytest.mark.parametrize(
    ("kcal", "grams", "salt_g", "expected"),
    [
        ("100", "80", "5", []),
        ("1800", "1200", "0", []),
        ("99", "300", "1", [CheckCode.ENERGY_PER_SERVING]),
        ("1801", "300", "1", [CheckCode.ENERGY_PER_SERVING]),
        ("500", "79", "1", [CheckCode.MASS_PER_SERVING]),
        ("500", "1201", "1", [CheckCode.MASS_PER_SERVING]),
        ("500", "300", "5.1", [CheckCode.SALT_PER_SERVING]),
        (
            "2000",
            "50",
            "9",
            [CheckCode.ENERGY_PER_SERVING, CheckCode.MASS_PER_SERVING, CheckCode.SALT_PER_SERVING],
        ),
    ],
)
def test_serving_bounds(kcal: str, grams: str, salt_g: str, expected: list[CheckCode]) -> None:
    assert check_serving(kcal=Decimal(kcal), grams=Decimal(grams), salt_g=Decimal(salt_g)) == expected
