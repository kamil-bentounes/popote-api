"""Tests de ops/finit_les_suppressions.py : la requête est signée, le bilan fixe le code de sortie."""

import sys
from collections.abc import Callable
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import finit_les_suppressions as outil

from popote_api.security import signature

SECRET = "s" * 32
T0 = 1_700_000_000
ENV = {outil.VARIABLE: SECRET}
API = "https://api.exemple.invalide/"


def transmission(
    statut: int, corps: bytes, vues: list[tuple[str, str]]
) -> Callable[[str, str], tuple[int, bytes]]:
    def transmet(url: str, en_tete: str) -> tuple[int, bytes]:
        vues.append((url, en_tete))
        return statut, corps

    return transmet


def test_la_requete_est_signee_pour_la_route_interne_avec_un_corps_vide() -> None:
    vues: list[tuple[str, str]] = []
    code = outil.main([API], ENV, T0, transmission(200, b'{"deleted": 2, "failed": 0}', vues))
    assert code == 0
    ((url, valeur),) = vues
    assert url == "https://api.exemple.invalide/internal/accounts/deletions"
    en_tete = signature.lit_l_en_tete(valeur, T0)
    signature.verifie([SECRET.encode()], en_tete, "POST", b"/internal/accounts/deletions", b"")


def test_un_echec_donne_le_code_1_et_le_bilan(capsys: pytest.CaptureFixture[str]) -> None:
    code = outil.main([API], ENV, T0, transmission(200, b'{"deleted": 1, "failed": 2}', []))
    assert code == 1
    assert "supprimés : 1" in capsys.readouterr().out


@pytest.mark.parametrize("corps", [b"", b"<html>", b'{"deleted": 1}'])
def test_une_reponse_inattendue_donne_le_code_2(corps: bytes) -> None:
    assert outil.main([API], ENV, T0, transmission(404, corps, [])) == 2


@pytest.mark.parametrize("environ", [{}, {outil.VARIABLE: "court"}, {outil.VARIABLE: "é" * 32}])
def test_un_secret_absent_ou_invalide_est_refuse_sans_rien_envoyer(environ: dict[str, str]) -> None:
    vues: list[tuple[str, str]] = []
    assert outil.main([API], environ, T0, transmission(200, b"{}", vues)) == 2
    assert vues == []


@pytest.mark.parametrize("argv", [[], ["ftp://x"], ["http://api.exemple.invalide"], [API, "autre"]])
def test_une_adresse_absente_ou_etrangere_est_refusee(argv: list[str]) -> None:
    assert outil.main(argv, ENV, T0, transmission(200, b"{}", [])) == 2
