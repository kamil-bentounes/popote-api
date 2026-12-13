"""Les heures calmes (22 h à 8 h, heure de Paris) : instants UTC injectés, jamais l'horloge."""

import json
import re
from datetime import UTC, datetime
from typing import Any

import pytest
from _commun import reglages

from popote_api.main import create_app
from popote_api.push.calme import reprise_apres_les_heures_calmes


def utc(texte: str) -> datetime:
    return datetime.fromisoformat(texte).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("maintenant", "reprise"),
    [
        ("2026-12-14 06:59:00", "2026-12-14 07:00:00"),  # 07 h 59 à Paris (hiver) : 8 h le même jour
        ("2026-12-14 07:00:00", None),  # 08 h 00
        ("2026-12-14 20:59:00", None),  # 21 h 59
        ("2026-12-14 21:00:00", "2026-12-15 07:00:00"),  # 22 h 00 : 8 h le lendemain
        ("2026-12-14 23:00:00", "2026-12-15 07:00:00"),  # minuit à Paris
        ("2026-12-15 00:30:00", "2026-12-15 07:00:00"),
        ("2026-07-14 05:59:00", "2026-07-14 06:00:00"),  # été : 07 h 59 à Paris
        ("2026-07-14 06:00:00", None),  # 08 h 00 à Paris l'été
        ("2026-07-14 19:59:00", None),  # 21 h 59 à Paris l'été
        ("2026-07-14 20:00:00", "2026-07-15 06:00:00"),  # 22 h 00 à Paris l'été
        ("2026-07-14 21:30:00", "2026-07-15 06:00:00"),  # 23 h 30 à Paris l'été
        ("2026-07-14 22:30:00", "2026-07-15 06:00:00"),  # 00 h 30 à Paris l'été (déjà le 15)
    ],
)
def test_une_notification_de_nuit_part_a_8_h_de_paris(maintenant: str, reprise: str | None) -> None:
    attendu = None if reprise is None else utc(reprise)
    assert reprise_apres_les_heures_calmes(utc(maintenant)) == attendu


@pytest.mark.parametrize(
    ("maintenant", "reprise"),
    [
        # 25/10/2026 : journée de 25 h, retour à l'heure d'hiver à 3 h.
        ("2026-10-24 20:30:00", "2026-10-25 07:00:00"),  # 22 h 30 CEST la veille : 8 h CET (après le recul)
        ("2026-10-25 05:59:00", "2026-10-25 07:00:00"),  # 06 h 59 CET : 8 h CET (07 h UTC)
        ("2026-10-25 07:00:00", None),
        ("2026-10-25 21:00:00", "2026-10-26 07:00:00"),
        # 28/03/2027 : journée de 23 h, passage à l'heure d'été à 2 h.
        ("2027-03-27 21:30:00", "2027-03-28 06:00:00"),  # 22 h 30 CET la veille : 8 h CEST (06 h UTC)
        ("2027-03-28 05:59:00", "2027-03-28 06:00:00"),
        ("2027-03-28 06:00:00", None),
        ("2027-03-28 20:00:00", "2027-03-29 06:00:00"),
    ],
)
def test_le_jour_d_un_changement_d_heure_la_reprise_est_toujours_8_h_de_paris(
    maintenant: str, reprise: str | None
) -> None:
    attendu = None if reprise is None else utc(reprise)
    assert reprise_apres_les_heures_calmes(utc(maintenant)) == attendu


def test_un_instant_sans_fuseau_est_refuse() -> None:
    with pytest.raises(ValueError, match="fuseau"):
        reprise_apres_les_heures_calmes(datetime(2026, 12, 14, 23, 0))


def test_la_reprise_est_en_utc() -> None:
    reprise = reprise_apres_les_heures_calmes(utc("2026-12-14 23:00:00"))
    assert (
        reprise is not None and reprise.utcoffset() is not None and reprise.utcoffset().total_seconds() == 0
    )


def _schemas_lus(contrat: dict[str, Any], racine: object) -> list[object]:
    """`racine` et tous les schémas qu'elle référence, de proche en proche."""
    composants, vus, a_lire, lus = contrat["components"]["schemas"], set(), [racine], []
    while a_lire:
        schema = a_lire.pop()
        lus.append(schema)
        for nom in re.findall(r'"#/components/schemas/([^"]+)"', json.dumps(schema)):
            if nom not in vus:
                vus.add(nom)
                a_lire.append(composants[nom])
    return lus


def test_aucune_route_n_ecrit_les_heures_calmes() -> None:
    # Elles sont fixes (spec Foyer et réglages § 6) : l'écran les montre, personne ne les règle.
    contrat = create_app(reglages("local")).openapi()
    lecture = contrat["paths"]["/api/v1/me/notification-settings"]["get"]["responses"]
    assert any("quiet_hours" in json.dumps(schema) for schema in _schemas_lus(contrat, lecture))
    for chemin, operations in contrat["paths"].items():
        for methode, operation in operations.items():
            if methode in {"get", "head"}:
                continue
            assert "quiet" not in chemin
            entrees = [operation.get("requestBody", {}), operation.get("parameters", [])]
            for entree in entrees:
                assert all("quiet" not in json.dumps(schema) for schema in _schemas_lus(contrat, entree))
