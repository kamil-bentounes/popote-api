"""Les règles que plusieurs corps de requête partagent : un texte sans caractère de contrôle, le dixième."""

import unicodedata
from typing import Final

from popote_api.errors import ValeurRefusee

# Aucun caractère de contrôle (catégorie Unicode `Cc`, exactement ce que `[[:cntrl:]]` désigne dans la base).
SANS_CONTROLE: Final = r"^[^\x00-\x1f\x7f-\x9f]*$"


def au_dixieme(valeur: float) -> float:
    if round(valeur, 1) != valeur:
        raise ValeurRefusee("Une valeur se donne au dixième au plus.")
    return valeur


def sans_controle(valeur: object) -> object:
    """Retire les caractères de contrôle, puis les blancs du bord ; une autre valeur passe telle quelle."""
    if not isinstance(valeur, str):
        return valeur
    return "".join(c for c in valeur if unicodedata.category(c) != "Cc").strip()
