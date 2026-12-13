"""Le nom du foyer (spec Foyer et réglages § 8) : celui qu'un membre choisit, que l'autre lit.

La forme est celle du domaine `public.nom_de_foyer` (migration 0303), vérifiée ici avant la base pour un
`422` qui désigne le champ ; la base garde la même règle en filet, et un test d'intégration aligne les deux
sur chaque caractère. Pas de lien : le nom s'affiche chez l'autre, comme s'il venait de Popote.
"""

import re
import unicodedata
from typing import Final

MAX_LENGTH: Final = 40

# Les contrôles C0 et C1, le trait d'union conditionnel, les marques bidi et les invisibles : ceux du domaine.
# Plus le NUL et les substituts isolés, qu'un `text` ne peut pas porter : sans eux, la base lèverait (500).
_FORBIDDEN: Final = re.compile(
    "[\u0000-\u001f\u007f-\u009f\u00ad\u061c\u2060\u200b-\u200f\u2028-\u202e\u2066-\u2069\ud800-\udfff\ufeff]"
)
_LINK: Final = re.compile(r"https?:|www\.|://", re.IGNORECASE)


def household_name(written: str) -> str | None:
    """Le nom tel qu'il sera gardé (NFC, sans blancs autour), ou `None` s'il est refusé."""
    name = unicodedata.normalize("NFC", written).strip()
    if not 1 <= len(name) <= MAX_LENGTH or _FORBIDDEN.search(name) or _LINK.search(name):
        return None
    return name
