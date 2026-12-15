"""Le nom d'un aliment dans une phrase de Popote (« Il te manque la courgette, le tofu fumé et l'huile. »)."""

import json
from pathlib import Path

import pytest

from popote_api.domain.recipes.spoken_food import spoken_name

_REPOSITORY = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("name", "spoken"),
    [
        ("Courgette, pulpe et peau, crue", "la courgette"),
        ("Tofu fumé", "le tofu fumé"),
        ("Huile d'olive vierge extra", "l'huile d'olive vierge extra"),
        ("Oeufs de poule, crus", "des oeufs de poule"),
        ("Pâtes sèches, crues", "des pâtes sèches"),
        ("Haricot vert, cru", "le haricot vert"),
        ("Huître creuse, crue", "l'huître creuse"),
        ("Fromage blanc nature ou aux fruits (aliment moyen)", "le fromage blanc nature"),
        ("Riste d'aubergines (aubergines", "la riste d'aubergines"),
        ("Comté", "le comté"),
        ("Gruyère du test", "le gruyère du test"),
    ],
)
def test_a_known_food_is_said_short_with_its_article(name: str, spoken: str) -> None:
    assert spoken_name(name) == spoken


@pytest.mark.parametrize(
    ("name", "spoken"),
    [("Yuzu, zeste", "yuzu"), ("NUTELLA, pâte à tartiner", "NUTELLA"), ("(sans nom)", "(sans nom)")],
)
def test_an_unknown_head_word_keeps_the_short_name_without_an_article(name: str, spoken: str) -> None:
    assert spoken_name(name) == spoken


def test_every_food_of_the_referential_is_said_with_an_article() -> None:
    ciqual = json.loads((_REPOSITORY / "seed" / "ciqual.json").read_text(encoding="utf-8"))
    said = {spoken_name(food["nom"]) for food in ciqual}

    assert [phrase for phrase in said if not phrase.startswith(("le ", "la ", "l'", "des "))] == []
