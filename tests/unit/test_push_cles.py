"""Les clés d'un abonnement : base64url sans remplissage, bonnes tailles, point sur la courbe."""

import base64

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from popote_api.push.cles import CleInvalide, decode_auth, decode_p256dh


def b64(octets: bytes) -> str:
    return base64.urlsafe_b64encode(octets).decode().rstrip("=")


def point_valide() -> bytes:
    cle = ec.generate_private_key(ec.SECP256R1()).public_key()
    return cle.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def test_une_cle_publique_valide_est_decodee() -> None:
    brut = point_valide()
    assert decode_p256dh(b64(brut)) == brut


def test_un_secret_d_authentification_valide_est_decode() -> None:
    assert decode_auth(b64(bytes(range(16)))) == bytes(range(16))


@pytest.mark.parametrize(
    "fabrique",
    [
        lambda b: b64(b) + "=",
        lambda b: base64.b64encode(b).decode(),
        lambda b: b64(b[:-1]),
        lambda b: b64(b + b"\x00"),
        lambda b: b64(b"\x02" + b[1:]),
        lambda b: b64(b"\x04" + b"\x01" * 64),
        lambda b: "",
        lambda b: "A" * 87 + "!",
        lambda b: " " + b64(b),
    ],
)
def test_une_cle_publique_mal_formee_est_refusee(fabrique: object) -> None:
    texte = fabrique(point_valide())  # type: ignore[operator]
    with pytest.raises(CleInvalide):
        decode_p256dh(texte)


@pytest.mark.parametrize(
    "texte",
    [b64(bytes(15)), b64(bytes(17)), b64(bytes(16)) + "=", base64.b64encode(b"\xfb" * 16).decode(), "", None],
)
def test_un_secret_d_authentification_mal_forme_est_refuse(texte: object) -> None:
    with pytest.raises(CleInvalide):
        decode_auth(texte)


def test_le_message_d_erreur_ne_contient_pas_la_valeur() -> None:
    secret = b64(bytes(15))
    with pytest.raises(CleInvalide) as erreur:
        decode_auth(secret)
    assert secret not in str(erreur.value)
