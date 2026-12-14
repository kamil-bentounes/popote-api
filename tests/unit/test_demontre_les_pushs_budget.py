"""Tests de ops/demontre_les_pushs_budget.py : la démonstration est signée ; le bilan fixe le code de sortie.

La route est éprouvée contre la base (`tests/integration/test_push_demonstration.py`) ; son absence en
production, dans `test_internes.py`.
"""

import json
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import demontre_les_pushs_budget as outil

from popote_api.security import signature

ROUTE = "/internal/push/budget-demonstration"
SECRET = "s" * 32
T0 = 1_700_000_000
ENV = {outil.VARIABLE: SECRET}
API = "https://api.essai.invalide/"
SAM = "6f1c2a8e-0b7d-4c1e-9a55-2f3b4c5d6e7f"
DEMONSTRATION = UUID("0d9e8f7a-6b5c-4d3e-8f2a-1b0c9d8e7f6a")

Vue = tuple[str, Mapping[str, str], bytes]


def transmission(
    statut: int, corps: bytes, vues: list[Vue]
) -> Callable[[str, Mapping[str, str], bytes], tuple[int, bytes]]:
    def transmet(url: str, en_tetes: Mapping[str, str], envoye: bytes) -> tuple[int, bytes]:
        vues.append((url, en_tetes, envoye))
        return statut, corps

    return transmet


def bilan(**changes: Any) -> bytes:
    return json.dumps({"taken": 9, "sent": 9, "retrying": 0, "expired": 0, "refused": 0} | changes).encode()


def lance(transmet: Callable[[str, Mapping[str, str], bytes], tuple[int, bytes]], *argv: str) -> int:
    return outil.main(list(argv or (API, SAM)), ENV, T0, transmet, lambda: DEMONSTRATION)


def test_la_requete_est_signee_pour_la_route_avec_la_personne_et_une_demonstration_neuve() -> None:
    vues: list[Vue] = []

    assert lance(transmission(200, bilan(), vues)) == 0

    ((url, en_tetes, envoye),) = vues
    assert url == f"https://api.essai.invalide{ROUTE}"
    assert json.loads(envoye) == {"person_id": SAM, "demonstration_id": str(DEMONSTRATION)}
    lu = signature.lit_l_en_tete(en_tetes[signature.EN_TETE], T0)
    signature.verifie([SECRET.encode()], lu, "POST", ROUTE.encode(), envoye)


def test_tout_est_parti_donne_0_et_le_bilan(capsys: pytest.CaptureFixture[str]) -> None:
    assert lance(transmission(200, bilan(), [])) == 0

    assert "9 notification(s) envoyée(s) sur 9" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"taken": 0, "sent": 0}, "aucun appareil"),
        ({"sent": 7, "retrying": 2}, "2 à réessayer"),
        ({"sent": 0, "expired": 1}, "1 appareil(s) expiré(s)"),
        ({"sent": 7}, "2 sans réponse à temps"),
    ],
)
def test_un_envoi_incomplet_donne_1(
    changes: dict[str, int], message: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert lance(transmission(200, bilan(**changes), [])) == 1

    assert message in capsys.readouterr().err


def test_la_route_absente_dit_production_et_donne_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert lance(transmission(404, b"", [])) == 2

    assert "production" in capsys.readouterr().err


@pytest.mark.parametrize("corps", [b"{}", b"pas du json", json.dumps({"taken": "9"}).encode()])
def test_une_reponse_d_une_autre_forme_donne_2(corps: bytes) -> None:
    assert lance(transmission(200, corps, [])) == 2


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param((API,), id="sans-personne"),
        pytest.param(("http://api.essai.invalide", SAM), id="http-hors-local"),
        pytest.param((API, "sam"), id="personne-qui-n-est-pas-un-uuid"),
    ],
)
def test_une_erreur_d_usage_donne_2_sans_rien_envoyer(argv: tuple[str, ...]) -> None:
    vues: list[Vue] = []

    assert lance(transmission(200, bilan(), vues), *argv) == 2

    assert vues == []


def test_sans_secret_2_sans_rien_envoyer() -> None:
    vues: list[Vue] = []

    assert outil.main([API, SAM], {}, T0, transmission(200, bilan(), vues), lambda: DEMONSTRATION) == 2

    assert vues == []
