"""La ligne de journal d'une alerte de l'assistant : son niveau, et rien d'autre que son type et son objet.

L'ouverture, la déduplication et la résolution sont dans `tests/integration/ia/test_ops_ia.py`.
"""

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest

from popote_api import journal
from popote_api.ia.alertes import Alert, AlertType, log_opened


@pytest.fixture
def sortie() -> Iterator[io.StringIO]:
    flux = io.StringIO()
    gestionnaire = logging.StreamHandler(flux)
    gestionnaire.setFormatter(journal.Formateur())
    gestionnaire.addFilter(journal.Reduction())
    racine = logging.getLogger()
    racine.addHandler(gestionnaire)
    yield flux
    racine.removeHandler(gestionnaire)


def ligne(sortie: io.StringIO) -> dict[str, Any]:
    (seule,) = sortie.getvalue().splitlines()
    parsed: dict[str, Any] = json.loads(seule)
    return parsed


@pytest.mark.parametrize(
    ("alerte", "niveau"),
    [
        # Le propriétaire doit agir : le payant est fermé.
        (Alert(AlertType.PAID_ACCESS_DENIED, "gemini_payant"), "CRITICAL"),
        (Alert(AlertType.BALANCE_EMPTY), "CRITICAL"),
        (Alert(AlertType.FREE_ACCESS_DENIED, "groq"), "ERROR"),
        (Alert(AlertType.LINK_RETIRED, "groq/qwen/qwen3.8-27b"), "ERROR"),
        (Alert(AlertType.MODEL_DRIFTED, "groq/qwen/qwen3.8-27b"), "ERROR"),
        (Alert(AlertType.BALANCE_LOW), "ERROR"),
        (Alert(AlertType.BALANCE_TO_PLAN), "WARNING"),
        (Alert(AlertType.COST_OFF_TARGET, task="aider"), "WARNING"),
    ],
    ids=lambda valeur: valeur.type if isinstance(valeur, Alert) else valeur,
)
def test_une_alerte_ouverte_est_journalisee_a_son_niveau(
    alerte: Alert, niveau: str, sortie: io.StringIO
) -> None:
    log_opened(alerte)

    assert ligne(sortie)["level"] == niveau


def test_la_ligne_ne_porte_que_le_type_et_l_objet_de_l_alerte(sortie: io.StringIO) -> None:
    log_opened(Alert(AlertType.COST_OFF_TARGET, task="aider"))

    portee = ligne(sortie)
    assert (portee["ia_alert"], portee["ia_task"]) == ("cout_hors_cible", "aider")
    assert "ia_link" not in portee
