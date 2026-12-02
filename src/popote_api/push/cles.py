"""Les clés d'un abonnement push, vérifiées avant d'être rangées (RFC 8291 § 3.1 et § 3.2)."""

import base64
import binascii
import re
from typing import Final

from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, EllipticCurvePublicKey

BASE64_URL: Final = re.compile(r"[A-Za-z0-9_-]+")
OCTETS_P256DH: Final = 65
OCTETS_AUTH: Final = 16


class CleInvalide(ValueError):
    """Une clé d'abonnement mal formée : le message ne contient jamais la valeur reçue."""


def _decode(texte: object, octets: int) -> bytes:
    # Base64url sans remplissage : l'alphabet standard et le `=` sont refusés, la taille se déduit du texte.
    if not isinstance(texte, str) or BASE64_URL.fullmatch(texte) is None or len(texte) % 4 == 1:
        raise CleInvalide("base64url sans remplissage attendu")
    try:
        brut = base64.urlsafe_b64decode(texte + "=" * (-len(texte) % 4))
    except (binascii.Error, ValueError) as erreur:
        raise CleInvalide("base64url sans remplissage attendu") from erreur
    if len(brut) != octets:
        raise CleInvalide(f"{octets} octets attendus")
    return brut


def decode_p256dh(texte: object) -> bytes:
    """La clé publique du navigateur : 65 octets, point non compressé, sur la courbe P-256."""
    brut = _decode(texte, OCTETS_P256DH)
    if brut[0] != 0x04:
        raise CleInvalide("point non compressé attendu")
    try:
        EllipticCurvePublicKey.from_encoded_point(SECP256R1(), brut)
    except ValueError as erreur:
        raise CleInvalide("point hors de la courbe P-256") from erreur
    return brut


def decode_auth(texte: object) -> bytes:
    """Le secret d'authentification de l'abonnement : 16 octets."""
    return _decode(texte, OCTETS_AUTH)
