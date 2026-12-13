"""Durées d'une étape : mise à l'échelle, arrondi, durées apprises (spec Cuisiner § 4.5)."""

from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from popote_api.domain.recipes.durations import (
    Sample,
    ScaleRule,
    StepNature,
    TimeOrigin,
    default_scale_rule,
    learned_duration,
    nature_from_load_type,
    rounded_minutes,
    scaled_duration,
    time_origin_from_duration_source,
)


@pytest.mark.parametrize(
    ("rule", "factor", "base", "expected"),
    [
        (ScaleRule.LINEAR, 2, 8, 16),  # critère 29 : « tes gestes » x 2
        (ScaleRule.LINEAR, 10, 8, 24),  # plafonné au triple
        (ScaleRule.LINEAR, 0.1, 8, 4),  # plancher à la moitié
        (ScaleRule.SQRT, 2, 10, 14),  # √2 ≈ 1,414
        (ScaleRule.SQRT, 9, 10, 20),  # plafonné au double
        (ScaleRule.SQRT, 0.25, 10, 8),  # √0,25 = 0,5, plancher aux trois quarts : 7,5 arrondi à 8
        (ScaleRule.FIXED, 3, 40, 40),  # « sans toi » ne bouge pas
        (ScaleRule.LINEAR, 1.5, 5, 8),  # 7,5 arrondi au-dessus, jamais au pair
    ],
)
def test_scaled_duration(rule: ScaleRule, factor: float, base: int, expected: int) -> None:
    assert scaled_duration(Decimal(base), rule, Decimal(str(factor))) == expected


def test_rounded_minutes_goes_to_the_nearest_minute_never_below_one() -> None:
    assert rounded_minutes(Decimal("6.5")) == 7
    assert rounded_minutes(Decimal("0.2")) == 1
    assert rounded_minutes(Decimal("6.49")) == 6
    assert rounded_minutes(Decimal("2.5")) == 3


def test_learned_duration_is_the_median_brought_back_by_each_sample_factor() -> None:
    samples = [
        Sample(Decimal(20), Decimal(2)),
        Sample(Decimal(24), Decimal(2)),
        Sample(Decimal(22), Decimal(2)),
    ]
    assert learned_duration(samples, ScaleRule.LINEAR, base=Decimal(10)) == 11


def test_learned_duration_normalizes_each_sample_by_its_own_factor() -> None:
    samples = [
        Sample(Decimal(10), Decimal(1)),
        Sample(Decimal(24), Decimal(2)),
        Sample(Decimal(33), Decimal(3)),
    ]
    assert learned_duration(samples, ScaleRule.LINEAR, base=Decimal(10)) == 11


def test_learned_duration_brings_back_by_the_clamped_multiplier() -> None:
    samples = [
        Sample(Decimal(30), Decimal(10)),
        Sample(Decimal(33), Decimal(10)),
        Sample(Decimal(27), Decimal(10)),
    ]
    assert learned_duration(samples, ScaleRule.LINEAR, base=Decimal(10)) == 10  # prévu : 10 x 3, pas 10 x 10


def test_learned_duration_uses_the_square_root_for_the_sqrt_rule() -> None:
    samples = [
        Sample(Decimal(14), Decimal(4)),
        Sample(Decimal(16), Decimal(4)),
        Sample(Decimal(18), Decimal(4)),
    ]
    assert learned_duration(samples, ScaleRule.SQRT, base=Decimal(8)) == 8


def test_learned_duration_drops_outliers_and_needs_three_samples() -> None:
    kept_two = [
        Sample(Decimal(20), Decimal(2)),
        Sample(Decimal(24), Decimal(2)),
        Sample(Decimal(200), Decimal(2)),
    ]
    assert learned_duration(kept_two, ScaleRule.LINEAR, base=Decimal(10)) is None
    too_short = [
        Sample(Decimal(4), Decimal(2)),
        Sample(Decimal(20), Decimal(2)),
        Sample(Decimal(22), Decimal(2)),
    ]
    assert learned_duration(too_short, ScaleRule.LINEAR, base=Decimal(10)) is None


def test_learned_duration_keeps_samples_on_the_quarter_and_quadruple_bounds() -> None:
    samples = [
        Sample(Decimal(5), Decimal(1)),
        Sample(Decimal(20), Decimal(1)),
        Sample(Decimal(80), Decimal(1)),
    ]
    assert learned_duration(samples, ScaleRule.LINEAR, base=Decimal(20)) == 20


def test_a_fixed_step_never_learns() -> None:
    samples = [
        Sample(Decimal(50), Decimal(1)),
        Sample(Decimal(50), Decimal(1)),
        Sample(Decimal(50), Decimal(1)),
    ]
    assert learned_duration(samples, ScaleRule.FIXED, base=Decimal(40)) is None


@pytest.mark.parametrize(
    ("nature", "rule"),
    [
        (StepNature.HANDS, ScaleRule.LINEAR),
        (StepNature.WATCH, ScaleRule.SQRT),
        (StepNature.ALONE, ScaleRule.FIXED),
    ],
)
def test_default_scale_rule_follows_the_nature(nature: StepNature, rule: ScaleRule) -> None:
    assert default_scale_rule(nature) is rule


@pytest.mark.parametrize(
    ("load_type", "nature"),
    [("actif", StepNature.HANDS), ("bloquant", StepNature.WATCH), ("passif", StepNature.ALONE), (None, None)],
)
def test_nature_is_derived_from_the_catalogue_load_type(
    load_type: str | None, nature: StepNature | None
) -> None:
    assert nature_from_load_type(load_type) is nature


@pytest.mark.parametrize(
    ("source", "origin"),
    [
        ("declaree", TimeOrigin.WRITTEN),
        ("defaut", TimeOrigin.ESTIMATED),
        ("llm", TimeOrigin.ESTIMATED),
        ("confirmee", TimeOrigin.SAID),
        (None, None),
    ],
)
def test_time_origin_is_derived_from_the_catalogue_duration_source(
    source: str | None, origin: TimeOrigin | None
) -> None:
    assert time_origin_from_duration_source(source) is origin


@settings(max_examples=500, derandomize=True)
@given(
    base=st.integers(min_value=1, max_value=720),
    rule=st.sampled_from(ScaleRule),
    factor=st.decimals(min_value=Decimal("0.05"), max_value=Decimal(20), places=2),
)
def test_scaled_duration_stays_within_the_rule_bounds(base: int, rule: ScaleRule, factor: Decimal) -> None:
    low, high = {ScaleRule.LINEAR: (0.5, 3), ScaleRule.SQRT: (0.75, 2), ScaleRule.FIXED: (1, 1)}[rule]
    duration = scaled_duration(Decimal(base), rule, factor)
    assert duration >= 1
    assert rounded_minutes(Decimal(base) * Decimal(str(low))) <= duration
    assert duration <= rounded_minutes(Decimal(base) * Decimal(str(high)))


def test_a_factor_must_be_positive() -> None:
    with pytest.raises(ValueError, match="factor"):
        scaled_duration(Decimal(10), ScaleRule.FIXED, Decimal(0))
