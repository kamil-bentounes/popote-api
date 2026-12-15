"""Tests de ops/preuve_push_minuteurs.py : déchiffrer un push reçu, l'apparier à son minuteur, résumer."""

import base64
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import http_ece
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import _charge
import preuve_push_minuteurs as proof

START = datetime(2026, 12, 15, 2, 0, tzinfo=UTC)


def _sent_by_the_api(device: proof.TestDevice, text: str) -> dict[str, object]:
    """Un message d'autopush tel que le service le remet : le corps chiffré en `aes128gcm` pour l'appareil."""
    body = json.dumps({"web_push": 8030, "notification": {"title": "Popote", "body": text}}).encode()
    encrypted = http_ece.encrypt(
        body,
        private_key=ec.generate_private_key(ec.SECP256R1()),
        dh=base64.urlsafe_b64decode(device.p256dh + "=="),
        auth_secret=base64.urlsafe_b64decode(device.auth + "=="),
        version="aes128gcm",
    )
    return {
        "messageType": "notification",
        "channelID": str(device.channel),
        "version": "v1",
        "data": base64.urlsafe_b64encode(encrypted).decode().rstrip("="),
        "headers": {"encoding": "aes128gcm"},
    }


def test_un_push_du_minuteur_se_dechiffre_avec_les_cles_de_l_appareil() -> None:
    device = proof.TestDevice.create()

    assert device.read(_sent_by_the_api(device, proof.TIMER_TEXT)) == proof.TIMER_TEXT


def test_un_push_chiffre_pour_un_autre_appareil_est_un_ecart() -> None:
    message = _sent_by_the_api(proof.TestDevice.create(), proof.TIMER_TEXT)

    with pytest.raises(_charge.Discrepancy, match="déchiffr"):
        proof.TestDevice.create().read(message)


def test_un_push_sans_corps_est_un_ecart() -> None:
    device = proof.TestDevice.create()

    with pytest.raises(_charge.Discrepancy, match="sans corps"):
        device.read({"messageType": "notification", "channelID": str(device.channel)})


def test_chaque_reception_s_apparie_au_minuteur_de_meme_rang_de_la_personne() -> None:
    sam, lea = uuid4(), uuid4()
    ends = {sam: [START + timedelta(minutes=2), START + timedelta(minutes=1)], lea: [START]}
    received = {
        sam: [START + timedelta(minutes=2, seconds=40), START + timedelta(minutes=1, seconds=30)],
        lea: [START + timedelta(seconds=55)],
    }

    assert sorted(proof.latencies(received, ends)) == [30.0, 40.0, 55.0]


def test_un_push_manquant_ou_de_trop_est_un_ecart() -> None:
    sam = uuid4()
    ends = {sam: [START, START + timedelta(minutes=1)]}

    with pytest.raises(_charge.Discrepancy, match="1 push reçu pour 2 minuteurs"):
        proof.latencies({sam: [START + timedelta(seconds=20)]}, ends)
    with pytest.raises(_charge.Discrepancy, match="3 push reçus pour 2 minuteurs"):
        proof.latencies({sam: [START, START, START]}, ends)


def test_un_push_recu_avant_la_fin_de_son_minuteur_est_un_ecart() -> None:
    sam = uuid4()

    with pytest.raises(_charge.Discrepancy, match="avant la fin"):
        proof.latencies({sam: [START - timedelta(seconds=5)]}, {sam: [START]})


def test_le_resume_donne_la_mediane_le_p95_et_le_pire() -> None:
    assert proof.summary([float(second) for second in range(1, 21)]) == "p50 10,0 s, p95 19,0 s, pire 20,0 s"


def test_l_horloge_de_la_base_se_corrige_par_l_echange_le_plus_court() -> None:
    samples = [(100.0, 100.4, 102.0), (200.0, 200.1, 201.05)]  # (envoi, réponse, heure de la base)

    assert proof.clock_offset(samples) == pytest.approx(1.0)
