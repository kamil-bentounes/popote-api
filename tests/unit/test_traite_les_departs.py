"""Tests de ops/traite_les_departs.py : la requête est signée sur le corps envoyé ; le bilan fixe le code
de sortie."""

import http.server
import json
import sys
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import traite_les_departs as outil

from popote_api.security import signature

SECRET = "s" * 32
T0 = 1_700_000_000
ENV = {outil.VARIABLE: SECRET}
API = "https://api.exemple.invalide/"
RIEN_EN_RETARD = {
    "reminders_sent": 2,
    "accounts_erased": 1,
    "remaining": 0,
    "abandoned": 0,
    "dropped": 0,
    "armed": True,
    "due": 0,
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
    return json.dumps(RIEN_EN_RETARD | changes).encode()


def test_la_requete_porte_le_corps_de_pg_net_signe_pour_la_route_des_departs() -> None:
    vues: list[Vue] = []
    assert outil.main([API], ENV, T0, transmission(200, bilan(), vues)) == 0
    ((url, en_tetes, envoye),) = vues
    assert url == "https://api.exemple.invalide/internal/departures/processing"
    assert envoye == b"{}"
    assert en_tetes["Content-Type"] == "application/json"
    lu = signature.lit_l_en_tete(en_tetes[signature.EN_TETE], T0)
    signature.verifie([SECRET.encode()], lu, "POST", b"/internal/departures/processing", envoye)


def test_rien_en_retard_donne_0_et_le_bilan(capsys: pytest.CaptureFixture[str]) -> None:
    assert outil.main([API], ENV, T0, transmission(200, bilan(), [])) == 0
    sortie = capsys.readouterr().out
    assert "Rappels mis en file : 2" in sortie and "comptes effacés : 1" in sortie


@pytest.mark.parametrize(
    "changes",
    [
        pytest.param({"due": 1}, id="echus-drapeau-arme"),
        pytest.param({"due": 1, "armed": False}, id="echus-drapeau-desarme"),
        pytest.param({"remaining": 3}, id="restants"),
        pytest.param({"abandoned": 1}, id="mails-abandonnes"),
    ],
)
def test_un_retard_donne_1_et_dit_lequel(changes: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    assert outil.main([API], ENV, T0, transmission(200, bilan(**changes), [])) == 1
    assert capsys.readouterr().err != ""


def test_des_mails_ecartes_ne_font_pas_echouer(capsys: pytest.CaptureFixture[str]) -> None:
    assert outil.main([API], ENV, T0, transmission(200, bilan(dropped=4), [])) == 0
    assert "écartés : 4" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("statut", "corps"),
    [
        pytest.param(404, b"", id="introuvable"),
        pytest.param(503, bilan(), id="statut-autre-que-200"),
        pytest.param(0, b"", id="injoignable"),
        pytest.param(200, b"<html>", id="illisible"),
        pytest.param(200, json.dumps({"due": 0}).encode(), id="incomplet"),
        pytest.param(200, bilan(due="0"), id="nombre-en-texte"),
        pytest.param(200, bilan(remaining=True), id="nombre-booleen"),
        pytest.param(200, bilan(armed=1), id="drapeau-nombre"),
    ],
)
def test_une_reponse_inattendue_donne_2(statut: int, corps: bytes) -> None:
    assert outil.main([API], ENV, T0, transmission(statut, corps, [])) == 2


@pytest.mark.parametrize("environ", [{}, {outil.VARIABLE: "court"}, {outil.VARIABLE: "é" * 32}])
def test_un_secret_absent_ou_invalide_est_refuse_sans_rien_envoyer(environ: dict[str, str]) -> None:
    vues: list[Vue] = []
    assert outil.main([API], environ, T0, transmission(200, bilan(), vues)) == 2
    assert vues == []


@pytest.mark.parametrize(
    "argv",
    [
        [],
        [""],
        ["ftp://x"],
        ["https://"],
        ["https://api.exemple.invalide:99999"],
        ["http://api.exemple.invalide"],
        ["http://localhost.exemple.invalide"],
        ["http://127.0.0.1.exemple.invalide"],
        [API + "?cle=1"],
        [API + "#ancre"],
        [API, "autre"],
    ],
)
def test_une_adresse_absente_ou_etrangere_est_refusee(argv: list[str]) -> None:
    vues: list[Vue] = []
    assert outil.main(argv, ENV, T0, transmission(200, bilan(), vues)) == 2
    assert vues == []


@pytest.mark.parametrize(
    "adresse", ["http://localhost:8000", "http://127.0.0.1:8000/", "https://api.exemple.invalide/api"]
)
def test_une_adresse_locale_ou_https_est_acceptee(adresse: str) -> None:
    vues: list[Vue] = []
    assert outil.main([adresse], ENV, T0, transmission(200, bilan(), vues)) == 0
    assert vues[0][0] == adresse.rstrip("/") + outil.CHEMIN


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_une_redirection_n_est_pas_suivie(code: int) -> None:
    """La suivre donnerait l'en-tête signé à une autre adresse : le script s'arrête sur le `3xx`."""
    vues: list[str] = []

    class Redirige(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            vues.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self) -> None:
            vues.append(self.path)
            self.send_response(code)
            self.send_header("Location", "/ailleurs")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_: object) -> None:
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirige) as serveur:
        fil = threading.Thread(target=serveur.serve_forever, daemon=True)
        fil.start()
        try:
            adresse = f"http://127.0.0.1:{serveur.server_address[1]}{outil.CHEMIN}"
            statut, _ = outil.envoie(adresse, {signature.EN_TETE: "t=1,v1=00"}, outil.CORPS)
        finally:
            serveur.shutdown()
    assert statut == code
    assert vues == [outil.CHEMIN]
