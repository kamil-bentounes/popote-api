"""Les valeurs d'une quantité d'aliment (R15), liées au SQL de `note_un_repas` par les mêmes vecteurs d'or."""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from popote_api.domain.valeurs import valeurs_pour

VECTEURS = json.loads((Path(__file__).parent / "vecteurs_valeurs.json").read_text())["vecteurs"]


@pytest.mark.parametrize("vecteur", VECTEURS, ids=[v["cas"] for v in VECTEURS])
def test_vecteurs_d_or(vecteur: dict[str, Any]) -> None:
    kcal, protein_g = valeurs_pour(
        Decimal(vecteur["kcal_100g"]), Decimal(vecteur["protein_100g"]), Decimal(vecteur["grams"])
    )
    assert kcal == vecteur["kcal"]
    assert str(protein_g) == vecteur["protein_g"]
