"""Valeurs par part (spec Cuisiner § 4.4) : une seule règle, une fourchette, ou la raison de l'absence."""

from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from popote_api.domain.recipes.nutrition import (
    Amount,
    NothingToWeigh,
    Per100g,
    ServingValues,
    UnknownValues,
    per_100g,
    values_per_serving,
)
from popote_api.domain.recipes.quantity import LineState, Weight

ONION = Per100g(
    kcal=Decimal(40), protein_g=Decimal("1.2"), fiber_g=Decimal("1.7"), carb_g=Decimal("7.5"),
    fat_g=Decimal("0.2"), salt_g=Decimal("0.01"),
)  # fmt: skip
CREAM = Per100g(
    kcal=Decimal(292), protein_g=Decimal("2.2"), fiber_g=Decimal(0), carb_g=Decimal("3.1"),
    fat_g=Decimal(30), salt_g=Decimal("0.08"),
)  # fmt: skip
SALT = Per100g(
    kcal=Decimal(0), protein_g=Decimal(0), fiber_g=Decimal(0), carb_g=Decimal(0), fat_g=Decimal(0),
    salt_g=Decimal(99),
)  # fmt: skip


def exact(grams: int) -> Weight:
    return Weight(LineState.RECOGNIZED, Decimal(grams), Decimal(grams), Decimal(grams))


def fixed(value: str) -> Amount:
    return Amount(Decimal(value), Decimal(value), Decimal(value))


def test_values_are_summed_divided_by_servings_and_rounded_once() -> None:
    lines = [(exact(200), CREAM), (exact(100), ONION), (Weight(LineState.SEASONING), SALT)]
    assert values_per_serving(lines, servings=3) == ServingValues(
        kcal=fixed("208"),  # (584 + 40) / 3
        protein_g=fixed("1.9"),  # (4.4 + 1.2) / 3 = 1.8666…
        fiber_g=fixed("0.6"),
        carb_g=fixed("4.6"),  # (6.2 + 7.5) / 3 = 4.5666…
        fat_g=fixed("20.1"),  # (60 + 0.2) / 3 = 20.0666…
        salt_g=fixed("0.1"),
        grams=fixed("100"),
    )


def test_rounding_is_half_up_on_the_total_not_on_each_line() -> None:
    half = Per100g(
        kcal=Decimal("0.5"), protein_g=Decimal("0.05"), fiber_g=Decimal(0), carb_g=Decimal(0),
        fat_g=Decimal(0), salt_g=Decimal(0),
    )  # fmt: skip
    values = values_per_serving([(exact(100), half)] * 5, servings=1)
    assert isinstance(values, ServingValues)
    assert values.kcal == fixed(
        "3"
    )  # 2,5 arrondi une fois, au-dessus ; cinq arrondis par ligne donneraient 5
    assert values.protein_g == fixed("0.3")


def test_a_piece_gives_a_range_and_a_measured_line_does_not_widen_it() -> None:
    onions = Weight(LineState.RECOGNIZED, Decimal(330), Decimal(297), Decimal(363))
    values = values_per_serving([(onions, ONION), (exact(200), CREAM)], servings=1)
    assert isinstance(values, ServingValues)
    assert values.kcal == Amount(Decimal(716), Decimal(703), Decimal(729))  # 132 ± 13,2, plus 584
    assert values.grams == Amount(Decimal(530), Decimal(497), Decimal(563))


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        (
            [LineState.NO_QUANTITY, LineState.NO_QUANTITY, LineState.HOW_MUCH],
            UnknownValues(LineState.NO_QUANTITY, 2),
        ),
        ([LineState.TO_CONFIRM], UnknownValues(LineState.TO_CONFIRM, 1)),
        ([LineState.NOT_RECOGNIZED, LineState.HOW_MUCH], UnknownValues(LineState.HOW_MUCH, 1)),
        ([LineState.NOT_RECOGNIZED, LineState.TO_CONFIRM], UnknownValues(LineState.TO_CONFIRM, 1)),
        (
            [LineState.NOT_RECOGNIZED] * 2 + [LineState.NO_QUANTITY],
            UnknownValues(LineState.NOT_RECOGNIZED, 2),
        ),
    ],
)
def test_one_missing_line_makes_the_values_unknown_with_the_most_frequent_reason(
    states: list[LineState], expected: UnknownValues
) -> None:
    lines = [(exact(100), ONION), *((Weight(state), None) for state in states)]
    assert values_per_serving(lines, servings=2) == expected


def test_a_line_to_confirm_never_counts_even_with_a_weight() -> None:
    doubtful = Weight(LineState.TO_CONFIRM, Decimal(200), Decimal(200), Decimal(200))
    assert values_per_serving([(doubtful, CREAM)], servings=1) == UnknownValues(LineState.TO_CONFIRM, 1)


def test_a_recognized_line_without_nutrients_cannot_be_valued() -> None:
    assert values_per_serving([(exact(100), None)], servings=1) == UnknownValues(LineState.NOT_RECOGNIZED, 1)


@pytest.mark.parametrize(
    "lines", [[], [(Weight(LineState.SEASONING), SALT)]], ids=["no line", "seasoning alone"]
)
def test_nothing_to_weigh_leaves_the_values_to_compute_not_zero(
    lines: list[tuple[Weight, Per100g | None]],
) -> None:
    assert values_per_serving(lines, servings=4) == NothingToWeigh()


def test_servings_must_be_positive() -> None:
    with pytest.raises(ValueError, match="servings"):
        values_per_serving([(exact(100), ONION)], servings=0)


def test_per_100g_reads_the_ciqual_keys_and_rebuilds_missing_energy_with_atwater() -> None:
    assert per_100g({"energie_kcal": 40, "proteines_g": 1.2, "glucides_g": 7.5}) == Per100g(
        kcal=Decimal(40), protein_g=Decimal("1.2"), fiber_g=Decimal(0), carb_g=Decimal("7.5"),
        fat_g=Decimal(0), salt_g=Decimal(0),
    )  # fmt: skip
    rebuilt = per_100g({"proteines_g": 10, "glucides_g": 20, "lipides_g": 5, "fibres_g": 3, "sel_g": "x"})
    assert rebuilt.kcal == Decimal(171)  # 4 * 10 + 4 * 20 + 9 * 5 + 2 * 3
    assert rebuilt.salt_g == Decimal(0)


@st.composite
def recipe_lines(draw: st.DrawFn) -> list[tuple[Weight, Per100g | None]]:
    grams = st.decimals(min_value=Decimal("0.1"), max_value=Decimal(5000), places=1)
    nutrient = st.decimals(min_value=Decimal(0), max_value=Decimal(900), places=2)
    lines: list[tuple[Weight, Per100g | None]] = []
    for state in draw(st.lists(st.sampled_from(LineState), min_size=1, max_size=12)):
        food = Per100g(*(draw(nutrient) for _ in range(6)))
        if state in (LineState.RECOGNIZED, LineState.TO_CONFIRM):
            weight = draw(grams)
            margin = draw(st.sampled_from([Decimal(0), Decimal("0.1")]))
            lines.append((Weight(state, weight, weight * (1 - margin), weight * (1 + margin)), food))
        else:
            lines.append((Weight(state), food if state is LineState.SEASONING else None))
    return lines


@settings(max_examples=500, derandomize=True)
@given(lines=recipe_lines(), servings=st.integers(min_value=1, max_value=20))
def test_values_are_deterministic_bounded_and_never_shown_without_every_line(
    lines: list[tuple[Weight, Per100g | None]], servings: int
) -> None:
    values = values_per_serving(lines, servings)
    assert values == values_per_serving(list(lines), servings)
    every_line_counts = all(
        weight.state in (LineState.RECOGNIZED, LineState.SEASONING) for weight, _ in lines
    )
    one_line_weighed = any(weight.state is LineState.RECOGNIZED for weight, _ in lines)
    assert isinstance(values, ServingValues) is (every_line_counts and one_line_weighed)
    if isinstance(values, ServingValues):
        for amount in (
            values.kcal,
            values.protein_g,
            values.fiber_g,
            values.carb_g,
            values.fat_g,
            values.grams,
        ):
            assert not amount.value.is_nan()
            assert 0 <= amount.low <= amount.value <= amount.high
    elif isinstance(values, UnknownValues):
        assert not every_line_counts
        assert values.count >= 1
    else:
        assert every_line_counts
        assert values == NothingToWeigh()
