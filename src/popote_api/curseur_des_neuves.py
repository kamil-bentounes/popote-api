"""Le curseur des parts neuves (plan « Semaine et Frigo », S1 et S2) : opaque pour le client.

La base rend l'instant de la plus récente part neuve ; le client le rend tel quel au placement, qui le relit
et le borne lui-même. Encodé, il ne se lit pas comme une date que le client pourrait fabriquer.
"""

import re
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import datetime
from typing import Final

# Un instant ISO 8601 avec son décalage tient en moins de 48 caractères encodés.
OPAQUE_CURSOR: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
NOT_A_CURSOR: Final = "Ce curseur n'a pas été rendu par une lecture."


def opaque_fresh_cursor(instant: str | None) -> str | None:
    """L'instant que la base a rendu, encodé tel quel (base64url sans remplissage) ; nul sans part neuve."""
    if instant is None:
        return None
    return urlsafe_b64encode(instant.encode()).decode().rstrip("=")


def read_fresh_cursor(opaque: object) -> datetime:
    """L'instant d'un curseur rendu par une lecture ; `ValueError` (un `422`) pour tout autre texte."""
    if isinstance(opaque, str) and OPAQUE_CURSOR.fullmatch(opaque):
        try:
            instant = datetime.fromisoformat(urlsafe_b64decode(opaque + "=" * (-len(opaque) % 4)).decode())
        except ValueError:  # du base64 illisible, de l'UTF-8 invalide ou autre chose qu'un instant
            pass
        else:
            if instant.tzinfo is not None:
                return instant
    raise ValueError(NOT_A_CURSOR)
