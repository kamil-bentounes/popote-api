"""Une paire de clés VAPID jetable pour les tests : jamais une clé de production."""

from cryptography.hazmat.primitives import serialization
from py_vapid import Vapid02, b64urlencode


def paire_vapid() -> tuple[str, str]:
    """(privée, publique) en base64url sans remplissage : le scalaire de 32 octets et le point de 65."""
    cle = Vapid02()
    cle.generate_keys()
    privee = cle.private_key.private_numbers().private_value.to_bytes(32, "big")
    point = cle.public_key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return str(b64urlencode(privee)), str(b64urlencode(point))
