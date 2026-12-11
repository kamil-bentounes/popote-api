"""Le moment du jour d'« Aujourd'hui » : jour, repas et salutation de Paris, et l'instant où ils changent."""

from datetime import UTC, datetime, timedelta

import pytest

from popote_api.domain.moment import moment_de


def utc(*parties: int) -> datetime:
    return datetime(*parties, tzinfo=UTC)


def test_midi_jusqu_a_15h_paris() -> None:
    assert moment_de(utc(2026, 11, 13, 13, 59, 59)).meal == "lunch"  # 14:59:59 à Paris (hiver, UTC+1)
    assert moment_de(utc(2026, 11, 13, 14, 0, 0)).meal == "dinner"  # 15:00:00


def test_salutation() -> None:
    assert moment_de(utc(2026, 11, 13, 3, 59)).greeting == "evening"  # 04:59
    assert moment_de(utc(2026, 11, 13, 4, 0)).greeting == "daytime"  # 05:00
    assert moment_de(utc(2026, 11, 13, 16, 59)).greeting == "daytime"  # 17:59
    assert moment_de(utc(2026, 11, 13, 17, 0)).greeting == "evening"  # 18:00


def test_entre_minuit_et_5h_le_repas_est_le_midi_et_la_salutation_le_soir() -> None:
    moment = moment_de(utc(2026, 11, 12, 23, 0, 5))  # 00:00:05 à Paris
    assert (moment.day.isoformat(), moment.meal, moment.greeting) == ("2026-11-13", "lunch", "evening")


def test_jour_de_paris_et_heure_d_ete() -> None:
    assert moment_de(utc(2026, 11, 12, 23, 30)).day.isoformat() == "2026-11-13"  # 00:30 à Paris
    assert moment_de(utc(2026, 7, 1, 21, 59)).day.isoformat() == "2026-07-01"  # 23:59 (UTC+2)
    assert moment_de(utc(2026, 7, 1, 22, 0)).day.isoformat() == "2026-07-02"
    assert moment_de(utc(2026, 7, 1, 12, 59)).meal == "lunch"  # 14:59 (UTC+2)
    assert moment_de(utc(2026, 7, 1, 13, 0)).meal == "dinner"


@pytest.mark.parametrize(
    ("instant", "prochain_changement"),
    [
        (utc(2026, 11, 13, 13, 59, 59), utc(2026, 11, 13, 14)),  # 14:59:59 → 15:00
        (utc(2026, 11, 13, 14), utc(2026, 11, 13, 17)),  # 15:00 pile → 18:00
        (utc(2026, 11, 13, 17), utc(2026, 11, 13, 23)),  # 18:00 pile → minuit
        (utc(2026, 11, 12, 23), utc(2026, 11, 13, 4)),  # minuit pile → 05:00
        (utc(2026, 11, 13, 4), utc(2026, 11, 13, 14)),  # 05:00 pile → 15:00
        (utc(2026, 11, 13, 22, 59, 59), utc(2026, 11, 13, 23)),  # 23:59:59 → minuit
    ],
)
def test_valid_until_est_le_prochain_changement(instant: datetime, prochain_changement: datetime) -> None:
    valid_until = moment_de(instant).valid_until
    assert valid_until == prochain_changement
    assert valid_until.utcoffset() == timedelta(0)


def test_changement_d_heure_d_hiver_jour_de_25h() -> None:
    # Le 25/10/2026, Paris passe de UTC+2 à UTC+1 à 3 h : minuit du 26 est à 23 h UTC.
    assert moment_de(utc(2026, 10, 25, 22, 59)).day.isoformat() == "2026-10-25"
    assert moment_de(utc(2026, 10, 25, 23, 0)).day.isoformat() == "2026-10-26"
    assert moment_de(utc(2026, 10, 25, 0, 30)).valid_until == utc(2026, 10, 25, 4)  # 05:00 en heure d'hiver


def test_changement_d_heure_d_ete_jour_de_23h() -> None:
    # Le 29/03/2026, Paris passe de UTC+1 à UTC+2 à 2 h : 05:00 est à 3 h UTC, 15:00 à 13 h UTC.
    assert moment_de(utc(2026, 3, 28, 23, 30)).valid_until == utc(2026, 3, 29, 3)
    assert moment_de(utc(2026, 3, 29, 3)).valid_until == utc(2026, 3, 29, 13)


def test_un_instant_d_un_autre_fuseau_donne_le_meme_moment() -> None:
    paris_ete = datetime.fromisoformat("2026-07-01T14:59:59+02:00")
    assert moment_de(paris_ete) == moment_de(utc(2026, 7, 1, 12, 59, 59))


def test_valid_until_est_toujours_apres_l_instant() -> None:
    debut = utc(2026, 3, 28)
    for quart_d_heure in range(4 * 24 * 3):
        instant = debut + timedelta(minutes=15 * quart_d_heure, seconds=7)
        assert moment_de(instant).valid_until > instant


def test_un_instant_sans_fuseau_est_refuse() -> None:
    with pytest.raises(ValueError, match="fuseau"):
        moment_de(datetime(2026, 11, 13, 12))
