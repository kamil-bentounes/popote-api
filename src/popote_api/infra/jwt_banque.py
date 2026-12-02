"""Le jeton RS256 qui signe chaque appel à Enable Banking (documentation : `Authorization: Bearer <JWT>`).

Un jeton vit 300 s et se garde 240 s en mémoire ; il en part au plus un par processus et par intervalle.
La clé privée n'entre ni dans `repr`, ni dans une exception.
"""

import base64
import json
import threading
import time
from collections.abc import Callable, Mapping

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

DUREE_S = 300
GARDE_S = 240
DERIVE_S = 10
TAILLE_MINIMALE_DE_CLE = 3072
EMETTEUR = "enablebanking.com"
AUDIENCE = "api.enablebanking.com"


class CleRefusee(Exception):
    """La clé n'est pas une clé RSA lisible d'au moins 3072 bits. Le texte ne contient rien de la clé."""


def _base64url(octets: bytes) -> str:
    return base64.urlsafe_b64encode(octets).rstrip(b"=").decode("ascii")


def _json_compact(objet: Mapping[str, object]) -> bytes:
    return json.dumps(objet, separators=(",", ":")).encode("ascii")


class SignataireBanque:
    def __init__(self, cle_pem: bytes, application_id: str, horloge: Callable[[], float] = time.time) -> None:
        try:
            cle = serialization.load_pem_private_key(cle_pem, None)
        except (ValueError, TypeError, UnsupportedAlgorithm):
            raise CleRefusee("clé illisible : un PEM RSA sans mot de passe est attendu") from None
        if not isinstance(cle, rsa.RSAPrivateKey) or cle.key_size < TAILLE_MINIMALE_DE_CLE:
            raise CleRefusee(f"la clé doit être du RSA d'au moins {TAILLE_MINIMALE_DE_CLE} bits")
        self._cle = cle
        self._application_id = application_id
        self._horloge = horloge
        self._verrou = threading.Lock()
        self._jeton: str | None = None
        self._signe_a = 0.0

    def __repr__(self) -> str:
        return "SignataireBanque(...)"

    def jeton(self) -> str:
        with self._verrou:
            maintenant = self._horloge()
            if self._jeton is None or not 0 <= maintenant - self._signe_a < GARDE_S:
                self._jeton = self._signe(maintenant)
                self._signe_a = maintenant
            return self._jeton

    def _signe(self, maintenant: float) -> str:
        emis_a = int(maintenant) - DERIVE_S
        en_tete = {"typ": "JWT", "alg": "RS256", "kid": self._application_id}
        corps = {"iss": EMETTEUR, "aud": AUDIENCE, "iat": emis_a, "exp": emis_a + DUREE_S}
        signe = f"{_base64url(_json_compact(en_tete))}.{_base64url(_json_compact(corps))}"
        signature = self._cle.sign(signe.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
        return f"{signe}.{_base64url(signature)}"
