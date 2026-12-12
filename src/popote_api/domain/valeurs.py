"""Les valeurs d'une quantité d'aliment (règle R15), calculées exactement puis arrondies une fois.

Miroir de l'arrondi SQL de `note_un_repas` (qui fait foi : un appel direct ne doit pas pouvoir forger de
valeurs) ; `tests/unit/vecteurs_valeurs.json` lie les deux.
"""

from decimal import ROUND_HALF_UP, Decimal

_ENTIER = Decimal(1)
_DIXIEME = Decimal("0.1")


def valeurs_pour(kcal_100g: Decimal, protein_100g: Decimal, grammes: Decimal) -> tuple[int, Decimal]:
    """Les kilocalories (entier) et les protéines (au dixième), demi vers le haut (`round` de Postgres)."""
    kcal = (kcal_100g * grammes / 100).quantize(_ENTIER, ROUND_HALF_UP)
    protein_g = (protein_100g * grammes / 100).quantize(_DIXIEME, ROUND_HALF_UP)
    return int(kcal), protein_g
