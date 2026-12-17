"""Le titre d'une recette lue par un lien, sans ce que le site y a collé : portage de `titrePropre`
(`worker/src/partage/texte.ts`), rejoué contre ses réponses (`tests/fixtures/generees/titres.json`)."""

import json
from pathlib import Path

import pytest

from popote_api.domain.recipes.titles import clean_title

_REPOSITORY = Path(__file__).resolve().parents[2]
_TITLES = json.loads(
    (_REPOSITORY / "tests" / "fixtures" / "generees" / "titres.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize(("written", "clean"), [(title["titre"], title["propre"]) for title in _TITLES])
def test_un_titre_se_nettoie_comme_dans_l_original(written: str, clean: str) -> None:
    assert clean_title(written) == clean
