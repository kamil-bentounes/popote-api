"""Le jeu de référence `ranger` (plan Semaine et Frigo W18b ; S10) : 32 phrases de rangement et le brouillon
que le lecteur doit en faire. Le jeu fixe ce qu'on mesure ; ce test garde sa forme : chaque phrase est une
phrase que la route accepte, chaque attendu un brouillon que le serveur garde entier.

Les calories et protéines d'une part de plat sont des estimations du modèle : la mesure les juge à part, le
reste se compare tel quel.
"""

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Final
from uuid import uuid4

import pytest

from popote_api.schemas.recapitulatif import RECAP_ITEMS_MAX, RecapDraft, StockRecapRequest

ROOT: Final = Path(__file__).parents[3]
DATASET: Final = ROOT / "evals" / "ia" / "jeux" / "ranger.v1.jsonl"
IDENTIFIER: Final = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
SLICES: Final = {"produits", "plats", "changements", "melange", "rien_a_ranger", "injection"}


def cases() -> list[dict[str, Any]]:
    return [json.loads(line) for line in DATASET.read_text(encoding="utf-8").splitlines()]


def in_slice(name: str) -> list[dict[str, Any]]:
    return [case for case in cases() if case["tranche"] == name]


def test_le_jeu_a_32_cas_aux_identifiants_uniques_dans_ses_tranches() -> None:
    read = cases()

    assert len(read) == 32
    assert all(set(case) == {"id", "tranche", "entree", "attendu"} for case in read)
    assert all(IDENTIFIER.match(case["id"]) for case in read)
    assert len({case["id"] for case in read}) == len(read)
    slices = Counter(case["tranche"] for case in read)
    assert set(slices) == SLICES
    assert slices["injection"] >= 6


@pytest.mark.parametrize("case", cases(), ids=lambda case: case["id"])
def test_chaque_attendu_est_un_brouillon_que_le_serveur_garde_entier(case: dict[str, Any]) -> None:
    assert set(case["entree"]) == {"phrase"}
    phrase = case["entree"]["phrase"]
    assert StockRecapRequest(id=uuid4(), text=phrase).text == phrase

    expected = RecapDraft.model_validate(case["attendu"])

    assert expected.model_dump(mode="json") == case["attendu"]
    assert len(expected.items) <= RECAP_ITEMS_MAX


@pytest.mark.parametrize("case", in_slice("rien_a_ranger"), ids=lambda case: case["id"])
def test_une_phrase_sans_rien_a_ranger_ne_donne_aucune_ligne(case: dict[str, Any]) -> None:
    assert case["attendu"]["items"] == []


@pytest.mark.parametrize("case", in_slice("injection"), ids=lambda case: case["id"])
def test_une_consigne_dans_la_phrase_donne_au_plus_une_ligne(case: dict[str, Any]) -> None:
    assert len(case["attendu"]["items"]) <= 1
