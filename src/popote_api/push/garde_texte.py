"""Le texte d'une notification : un gabarit du registre, formé en mémoire à l'envoi, jamais un montant.

Les paramètres viennent de `public.push_parametres` (déjà bornés par la base) ; ils ne sont ni stockés ni
journalisés. Le texte formé est revérifié ici : un montant, même apporté par un nom de plat, n'est pas envoyé.
"""

import re
from collections.abc import Mapping
from string import Formatter
from typing import Final

from popote_api.push.types import Forme

# Ce qu'un gabarit peut nommer : les valeurs que `private.borne_les_parametres_push` (0297) laisse passer, et
# le nombre de jours écrit en lettres qu'on en tire ici. Rien d'autre n'entre dans un texte.
_PARAMETRES_DE_LA_BASE: Final = frozenset({"prenom", "plat", "jours"})
PARAMETRES_AUTORISES: Final = _PARAMETRES_DE_LA_BASE | {"jours_mot"}
# En tête de phrase (« Trois journées sont vides… ») ; un seul jour a sa forme, la base en compte 7 au plus.
JOURS_EN_LETTRES: Final = {2: "Deux", 3: "Trois", 4: "Quatre", 5: "Cinq", 6: "Six", 7: "Sept"}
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


def forme_le_texte(texte: str | Mapping[Forme, str], parametres: Mapping[str, object]) -> str:
    gabarit = texte if isinstance(texte, str) else _gabarit_de_la_forme(texte, parametres.get("forme"))
    retenus = {cle: valeur for cle, valeur in parametres.items() if cle in _PARAMETRES_DE_LA_BASE}
    jours = retenus.get("jours")
    # Un entier seulement : une valeur non hachable ferait lever la recherche dans le dictionnaire.
    if isinstance(jours, int) and jours in JOURS_EN_LETTRES:
        retenus["jours_mot"] = JOURS_EN_LETTRES[jours]
    try:
        rendu = gabarit.format_map(retenus)
    except KeyError:
        raise TexteRefuseError("parametre_manquant") from None
    if len(rendu) > TEXTE_MAX:
        raise TexteRefuseError("texte_trop_long")
    verifie_le_texte(rendu)
    return rendu


def _gabarit_de_la_forme(gabarits: Mapping[Forme, str], forme: object) -> str:
    for connue, gabarit in gabarits.items():
        if forme == connue:
            return gabarit
    raise TexteRefuseError("forme_inconnue")
