"""Le curseur des parts neuves (plan « Semaine et Frigo », S1 et S2) : opaque pour le client.

La base rend l'instant de la plus récente part neuve ; le client le rend tel quel au placement, qui le relit
et le borne lui-même. Encodé, il ne se lit pas comme une date que le client pourrait fabriquer.
"""

from base64 import urlsafe_b64encode


def opaque_fresh_cursor(instant: str | None) -> str | None:
    """L'instant que la base a rendu, encodé tel quel (base64url sans remplissage) ; nul sans part neuve."""
    if instant is None:
        return None
    return urlsafe_b64encode(instant.encode()).decode().rstrip("=")
