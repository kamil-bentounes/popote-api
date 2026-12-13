"""Tests de ops/lit_le_budget.py : la passe est signée sur `/internal/budget/readings` ; le bilan fixe le
code de sortie."""

import json
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import lit_le_budget as outil

from popote_api.security import signature

SECRET = "s" * 32
T0 = 1_700_000_000
ENV = {outil.VARIABLE: SECRET}
API = "https://api.exemple.invalide/"
SAIN = {
    "read": 2,
    "failed": 0,
    "rate_limited": 0,
    "lost_access": 0,
    "closed": 1,
    "closure_failed": 0,
    "remaining": 0,
    "stale": 0,
    "cron_alive": True,
}

Vue = tuple[str, Mapping[str, str], bytes]


def transmission(
    statut: int, corps: bytes, vues: list[Vue]
) -> Callable[[str, Mapping[str, str], bytes], tuple[int, bytes]]:
    def transmet(url: str, en_tetes: Mapping[str, str], envoye: bytes) -> tuple[int, bytes]:
        vues.append((url, en_tetes, envoye))
        return statut, corps

    return transmet


def bilan(**changes: Any) -> bytes:
    return json.dumps(SAIN | changes).encode()


def test_la_requete_porte_le_corps_de_pg_net_signe_pour_la_route_des_lectures() -> None:
    vues: list[Vue] = []
    assert outil.main([API], ENV, T0, transmission(200, bilan(), vues)) == 0
    ((url, en_tetes, envoye),) = vues
    assert url == "https://api.exemple.invalide/internal/budget/readings" and envoye == b"{}"
    lu = signature.lit_l_en_tete(en_tetes[signature.EN_TETE], T0)
    signature.verifie([SECRET.encode()], lu, "POST", b"/internal/budget/readings", envoye)


def test_une_passe_saine_donne_0_et_le_bilan(capsys: pytest.CaptureFixture[str]) -> None:
    assert outil.main([API], ENV, T0, transmission(200, bilan(), [])) == 0
    sortie = capsys.readouterr().out
    assert "lues : 2" in sortie and "fermées : 1" in sortie


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"cron_alive": False}, id="reveil-en-panne"),
        pytest.param({"remaining": 1}, id="restantes"),
        pytest.param({"stale": 1}, id="en-retard"),
        pytest.param({"closure_failed": 1}, id="fermeture-echouee"),
    ],
)
def test_un_retard_donne_1_et_dit_lequel(changes: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    assert outil.main([API], ENV, T0, transmission(200, bilan(**changes), [])) == 1
    assert capsys.readouterr().err != ""


@pytest.mark.parametrize("champ", ["failed", "rate_limited", "lost_access"])
def test_l_issue_d_une_lecture_ne_fait_pas_echouer_a_elle_seule(champ: str) -> None:
    """Une banque en panne un soir se relit au créneau suivant ; c'est `stale` qui dit qu'elle s'éternise."""
    assert outil.main([API], ENV, T0, transmission(200, bilan(**{champ: 1}), [])) == 0


@pytest.mark.parametrize(
    ("statut", "corps"),
    [
        pytest.param(404, b"", id="introuvable"),
        pytest.param(503, b"", id="banque-indisponible"),
        pytest.param(200, b"<html>", id="illisible"),
        pytest.param(200, json.dumps({"read": 0}).encode(), id="incomplet"),
        pytest.param(200, bilan(stale="0"), id="nombre-en-texte"),
        pytest.param(200, bilan(remaining=True), id="nombre-booleen"),
        pytest.param(200, bilan(cron_alive=1), id="drapeau-nombre"),
    ],
)
def test_une_reponse_inattendue_donne_2(statut: int, corps: bytes) -> None:
    assert outil.main([API], ENV, T0, transmission(statut, corps, [])) == 2


@pytest.mark.parametrize(
    ("argv", "environ"),
    [
        pytest.param([API], {outil.VARIABLE: "court"}, id="secret-court"),
        pytest.param(["http://api.exemple.invalide"], ENV, id="http-distant"),
        pytest.param([], ENV, id="sans-adresse"),
    ],
)
def test_un_appel_mal_forme_est_refuse_sans_rien_envoyer(argv: list[str], environ: dict[str, str]) -> None:
    vues: list[Vue] = []
    assert outil.main(argv, environ, T0, transmission(200, bilan(), vues)) == 2
    assert vues == []
