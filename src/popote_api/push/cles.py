"""Les clés d'un abonnement push, vérifiées avant d'être rangées (RFC 8291 § 3.1 et § 3.2)."""

import base64
import math
import re
from typing import Final

from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, EllipticCurvePublicKey

BASE64_URL: Final = re.compile(r"[A-Za-z0-9_-]+")
OCTETS_P256DH: Final = 65
OCTETS_AUTH: Final = 16


class CleInvalide(ValueError):
    """Une clé d'abonnement mal formée : le message ne contient jamais la valeur reçue."""


def _decode(texte: object, octets: int) -> bytes:
    # Base64url sans remplissage, sous sa seule écriture canonique : un même secret ne s'écrit pas de
    # plusieurs façons (les bits de fin sont nuls), sinon l'unicité des abonnements se contournerait.
    longueur = math.ceil(octets * 4 / 3)
    if not isinstance(texte, str) or len(texte) != longueur or BASE64_URL.fullmatch(texte) is None:
        raise CleInvalide("base64url sans remplissage attendu")
    brut = base64.urlsafe_b64decode(texte + "=" * (-len(texte) % 4))
    if len(brut) != octets or base64.urlsafe_b64encode(brut).decode("ascii").rstrip("=") != texte:
        raise CleInvalide(f"{octets} octets attendus, écrits sous leur forme canonique")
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
