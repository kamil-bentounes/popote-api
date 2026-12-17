"""Le nom du foyer (spec Foyer et réglages § 8) : celui qu'un membre choisit, que l'autre lit.

La forme est celle du domaine `public.nom_de_foyer` (migrations 0303 et 0936), vérifiée ici avant la base
pour un `422` qui désigne le champ ; la base garde la même règle en filet, et un test d'intégration aligne
les deux sur chaque caractère. Pas de lien : le nom s'affiche chez l'autre, comme s'il venait de Popote.
"""

import re
import unicodedata
from typing import Final

from popote_api.domain.shown_text import EMOJI_JOINER, HIDDEN_CHARACTER

MAX_LENGTH: Final = 40

_LINK: Final = re.compile(r"https?:|www\.|://", re.IGNORECASE)


def household_name(written: str) -> str | None:
    """Le nom tel qu'il sera gardé (NFC, sans blancs autour), ou `None` s'il est refusé."""
    name = unicodedata.normalize("NFC", written).strip()
    if not 1 <= len(name) <= MAX_LENGTH or _LINK.search(name):
        return None
    if HIDDEN_CHARACTER.search(EMOJI_JOINER.sub("", name)):
        return None
    return name
