"""Le texte d'une notification : un gabarit du registre, formé en mémoire à l'envoi, jamais un montant.

Les paramètres viennent de `public.push_parametres` (déjà bornés par la base) ; ils ne sont ni stockés ni
journalisés. Le texte formé est revérifié ici : un montant, même apporté par un nom de plat, n'est pas envoyé.
"""

import re
from collections.abc import Mapping
from string import Formatter
from typing import Final

# Les clés que `private.borne_les_parametres_push` (0297) laisse passer : rien d'autre n'entre dans un texte.
PARAMETRES_AUTORISES: Final = frozenset({"prenom", "plat", "jours"})
# Gabarit, prénom (40) et plat (80) compris ; au-delà, la charge utile pourrait déborder (`TAILLE_MAX`).
TEXTE_MAX: Final = 200
# Un chiffre puis une monnaie, ou une monnaie puis un chiffre : « 1 250 € », « 12,50 EUR », « €12 ».
_MONTANT: Final = re.compile(r"\d[\d\s.,]*\s?(€|eur\b|euros?\b)|(€|\beuros?\b|\beur\b)\s?\d", re.IGNORECASE)


class TexteRefuseError(Exception):
    """Le message est un code de raison, jamais le texte : il finit dans les journaux."""


def parametres_du_gabarit(gabarit: str) -> frozenset[str]:
    return frozenset(nom for _, nom, _, _ in Formatter().parse(gabarit) if nom is not None)


def verifie_le_texte(texte: str) -> None:
    if _MONTANT.search(texte):
        raise TexteRefuseError("montant")


def forme_le_texte(gabarit: str, parametres: Mapping[str, object]) -> str:
    retenus = {cle: valeur for cle, valeur in parametres.items() if cle in PARAMETRES_AUTORISES}
    try:
        texte = gabarit.format_map(retenus)
    except KeyError:
        raise TexteRefuseError("parametre_manquant") from None
    if len(texte) > TEXTE_MAX:
        raise TexteRefuseError("texte_trop_long")
    verifie_le_texte(texte)
    return texte
