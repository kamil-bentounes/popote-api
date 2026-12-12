"""Objectifs : bornes et pas, la part d'un repas, le jour d'effet d'un changement (jours de Paris)."""

from datetime import UTC, date, datetime, timedelta

import pytest

from popote_api.domain.goals import BOUNDS, effective_day, per_meal, start_of_paris_day
from popote_api.formats import PARIS, jour_a_paris


def utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)


@pytest.mark.parametrize(
    ("energy_kcal", "protein_g", "expected"),
    [
        (2200, 160, (770, 56)),
        (2400, 160, (840, 56)),
        # 525 kcal et 24,5 g : la moitié monte (un arrondi bancaire rendrait 520 et 24).
        (1500, 70, (530, 25)),
    ],
)
def test_a_meal_is_35_percent_of_the_day_energy_rounded_to_ten(
    energy_kcal: int, protein_g: int, expected: tuple[int, int]
) -> None:
    assert per_meal(energy_kcal, protein_g) == expected


@pytest.mark.parametrize("value", [1200, 2200, 4000])
def test_energy_inside_bounds_on_a_step(value: int) -> None:
    assert BOUNDS["energy_kcal"].contains(value)


@pytest.mark.parametrize("value", [0, 1150, 1225, 4050])
def test_energy_outside_bounds_or_off_step(value: int) -> None:
    assert not BOUNDS["energy_kcal"].contains(value)


@pytest.mark.parametrize("value", [40, 160, 250])
def test_protein_inside_bounds_on_a_step(value: int) -> None:
    assert BOUNDS["protein_g"].contains(value)


@pytest.mark.parametrize("value", [37, 163, 255])
def test_protein_outside_bounds_or_off_step(value: int) -> None:
    assert not BOUNDS["protein_g"].contains(value)


@pytest.mark.parametrize(
    ("instant", "expected"),
    [
        (utc(2026, 11, 14, 22, 58), date(2026, 11, 15)),  # 23 h 58 le 14 à Paris
        (utc(2026, 11, 14, 23, 2), date(2026, 11, 16)),  # 0 h 02 le 15
        (utc(2026, 7, 1, 22, 30), date(2026, 7, 3)),  # 0 h 30 le 2, heure d'été
        (utc(2026, 11, 30, 12), date(2026, 12, 1)),  # fin de mois
        (utc(2026, 12, 31, 12), date(2027, 1, 1)),  # fin d'année
        (utc(2028, 2, 28, 12), date(2028, 2, 29)),  # année bissextile
    ],
)
def test_a_change_takes_effect_the_next_paris_day(instant: datetime, expected: date) -> None:
    assert effective_day(instant, first_time=False) == expected


def test_the_first_goal_takes_effect_on_the_paris_day_itself() -> None:
    assert effective_day(utc(2026, 11, 14, 23, 2), first_time=True) == date(2026, 11, 15)


def test_an_instant_without_offset_is_refused() -> None:
    with pytest.raises(ValueError, match="décalage"):
        effective_day(datetime(2026, 11, 14, 12), first_time=False)


def test_sweep_every_quarter_hour_over_three_years() -> None:
    """Changements d'heure (25/10/2026, 28/03/2027, 31/10/2027, 26/03/2028) et 29/02/2028 compris."""
    instant = utc(2026, 1, 1)
    end = utc(2029, 1, 1)
    previous = effective_day(instant, first_time=False)
    while instant < end:
        day = jour_a_paris(instant)
        effective = effective_day(instant, first_time=False)
        assert effective == day + timedelta(days=1)
        assert effective >= previous
        assert start_of_paris_day(day) <= instant < start_of_paris_day(effective)
        previous = effective
        instant += timedelta(minutes=15)


def test_start_of_paris_day_is_local_midnight_and_days_last_23_24_or_25_hours() -> None:
    day = date(2026, 1, 1)
    lengths: set[timedelta] = set()
    while day < date(2029, 1, 1):
        start = start_of_paris_day(day)
        assert start.utcoffset() == timedelta(0)
        local = start.astimezone(PARIS)
        assert (local.date(), local.hour, local.minute) == (day, 0, 0)
        lengths.add(start_of_paris_day(day + timedelta(days=1)) - start)
        day += timedelta(days=1)
    assert lengths == {timedelta(hours=23), timedelta(hours=24), timedelta(hours=25)}
