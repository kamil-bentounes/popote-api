"""Les heures de la semaine : quand un repas est passé, quand l'écran de la semaine change (D17, I8)."""

import random
from datetime import UTC, date, datetime, timedelta

import pytest

from popote_api.domain.meal_schedule import meal_end, meal_has_passed, next_change
from popote_api.formats import PARIS


def utc(*parts: int) -> datetime:
    return datetime(*parts, tzinfo=UTC)


def test_le_midi_passe_a_15h_paris() -> None:
    assert not meal_has_passed(date(2026, 11, 13), "lunch", utc(2026, 11, 13, 13, 59, 59))  # 14:59:59 (UTC+1)
    assert meal_has_passed(date(2026, 11, 13), "lunch", utc(2026, 11, 13, 14, 0, 0))  # 15:00:00


def test_le_soir_passe_a_minuit_paris() -> None:
    assert not meal_has_passed(date(2026, 11, 13), "dinner", utc(2026, 11, 13, 22, 59, 59))  # 23:59:59
    assert meal_has_passed(date(2026, 11, 13), "dinner", utc(2026, 11, 13, 23, 0, 0))  # minuit du 14
    assert meal_has_passed(date(2026, 11, 13), "dinner", utc(2026, 11, 13, 23, 5, 0))  # 00:05 le 14


def test_le_midi_en_heure_d_ete() -> None:
    assert meal_end(date(2027, 6, 1), "lunch") == utc(2027, 6, 1, 13, 0, 0)  # 15:00 à Paris, UTC+2


def test_jour_de_25_heures_25_octobre_2026() -> None:
    assert meal_end(date(2026, 10, 25), "dinner") == utc(2026, 10, 25, 23, 0, 0)  # minuit du 26, UTC+1
    assert meal_end(date(2026, 10, 25), "lunch") == utc(2026, 10, 25, 14, 0, 0)  # 15:00, déjà UTC+1


def test_jour_de_23_heures_28_mars_2027() -> None:
    assert meal_end(date(2027, 3, 28), "dinner") == utc(2027, 3, 28, 22, 0, 0)  # minuit du 29, UTC+2
    assert meal_end(date(2027, 3, 28), "lunch") == utc(2027, 3, 28, 13, 0, 0)  # 15:00, déjà UTC+2


def test_le_prochain_changement_est_strictement_apres_l_instant() -> None:
    assert next_change(utc(2026, 11, 13, 13, 59, 59)) == utc(2026, 11, 13, 14, 0, 0)  # 15:00 : le midi passe
    assert next_change(utc(2026, 11, 13, 14, 0, 0)) == utc(2026, 11, 13, 16, 0, 0)  # 17:00 : « Sors… »
    assert next_change(utc(2026, 11, 13, 15, 59, 59)) == utc(2026, 11, 13, 16, 0, 0)
    assert next_change(utc(2026, 11, 13, 16, 0, 0)) == utc(2026, 11, 13, 23, 0, 0)  # minuit : le soir passe
    assert next_change(utc(2026, 11, 13, 23, 0, 0)) == utc(2026, 11, 14, 14, 0, 0)  # de minuit à 15:00


def test_le_prochain_changement_ne_depend_pas_du_fuseau_de_l_instant() -> None:
    instant = utc(2026, 11, 13, 15, 30)
    assert next_change(instant.astimezone(PARIS)) == next_change(instant)


def test_le_prochain_changement_est_en_utc() -> None:
    assert next_change(utc(2026, 11, 13, 10, 0)).tzinfo is UTC


def test_le_prochain_changement_suit_dans_les_25_heures() -> None:
    tirage = random.Random(20261115)
    debut = utc(2026, 1, 1)
    for _ in range(2000):
        instant = debut + timedelta(seconds=tirage.randrange(2 * 365 * 24 * 3600))
        suivant = next_change(instant)
        assert instant < suivant <= instant + timedelta(hours=25)


def test_un_instant_sans_fuseau_est_refuse() -> None:
    naif = datetime(2026, 11, 13, 12, 0)
    with pytest.raises(ValueError):
        meal_has_passed(date(2026, 11, 13), "lunch", naif)
    with pytest.raises(ValueError):
        next_change(naif)
