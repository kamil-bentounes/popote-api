"""Le jeu de référence `filtres` (voie Cuisiner S6c2) : 40 cas que le lecteur de la phrase du menu doit rendre
tels quels. Le jeu fixe ce qu'on mesure ; ce test garde sa forme : chaque attendu est une sortie que le
modèle a le droit de rendre et que le serveur garde entière.
"""

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Final

import pytest

from popote_api.domain.menu_filters import MAX_EXCLUDED_FOODS, MAX_MINUTES
from popote_api.ia.graphes.filtres_du_menu import PhraseFilters

ROOT: Final = Path(__file__).parents[3]
DATASET: Final = ROOT / "evals" / "ia" / "jeux" / "filtres.v1.jsonl"
IDENTIFIER: Final = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
SLICES: Final = {"types_de_plat", "aliments", "appareil", "duree", "combinees", "rien_a_filtrer", "injection"}


def cases() -> list[dict[str, Any]]:
    return [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines()]


def catalogue() -> set[str]:
    seed = json.loads((ROOT / "seed" / "conversions.json").read_text(encoding="utf-8"))
    return {appliance["code"] for appliance in seed["appliance_catalog"]}


def test_le_jeu_a_40_cas_aux_identifiants_uniques_dans_ses_tranches() -> None:
    read = cases()

    assert len(read) == 40
    assert all(set(case) == {"id", "tranche", "entree", "attendu"} for case in read)
    assert all(IDENTIFIER.match(case["id"]) for case in read)
    assert len({case["id"] for case in read}) == len(read)
    slices = Counter(case["tranche"] for case in read)
    assert set(slices) == SLICES
    assert slices["injection"] >= 6


@pytest.mark.parametrize("case", cases(), ids=lambda case: case["id"])
def test_chaque_attendu_est_une_sortie_du_modele_que_le_serveur_garde(case: dict[str, Any]) -> None:
    assert set(case["entree"]) == {"phrase"}
    expected = PhraseFilters.model_validate(case["attendu"])

    assert expected.want_appliance is None or expected.want_appliance in catalogue()
    assert expected.max_minutes is None or 1 <= expected.max_minutes <= MAX_MINUTES
    assert len(expected.exclude_foods) <= MAX_EXCLUDED_FOODS
    assert "other" not in expected.exclude_dish_types
