"""Un navigateur de test abonné au push : ses clés, et ce qu'il lit d'un message chiffré pour lui."""

import base64
import os

import http_ece
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def b64(octets: bytes) -> str:
    return base64.urlsafe_b64encode(octets).decode().rstrip("=")


class Abonne:
    """Un navigateur de test : sa clé, son secret d'authentification, ce qu'il remet au serveur."""

    def __init__(self) -> None:
        self.cle = ec.generate_private_key(ec.SECP256R1())
        point = self.cle.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
        self.p256dh = b64(point)
        self.secret = os.urandom(16)
        self.auth = b64(self.secret)

    def dechiffre(self, corps: bytes) -> bytes:
        clair: bytes = http_ece.decrypt(
            corps, private_key=self.cle, auth_secret=self.secret, version="aes128gcm"
        )
        return clair
