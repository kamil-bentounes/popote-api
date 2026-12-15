"""La fabrique du jeu `recette_photo` (plan des évaluations, § 2, § 3.2 et I15c) : chaque page imprime sa
recette en entier et lisible par la police, une page floue l'est vraiment, la recopie fidèle d'une page passe
le jugement, chaque recette de Wikilivres est citée sous sa licence, et le jeu commis est celui que la
fabrique rend."""

import json
import sys
import unicodedata
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Final

import pytest
from PIL import Image, ImageFilter, ImageStat

from popote_api.ia.adaptateurs.base import Call, SimulatedModel, reply
from popote_api.ia.evals.image import RecipePhotoReading
from popote_api.ia.evals.jeux import load_dataset, load_media
from popote_api.ia.outils.ecrans import fold

ROOT: Final = Path(__file__).parents[3]
sys.path.insert(0, str(ROOT / "evals" / "ia" / "fabrique"))

import pages  # noqa: E402
from deformation import photograph  # noqa: E402

DATASETS: Final = ROOT / "evals" / "ia" / "jeux"
ATTRIBUTIONS: Final = ROOT / "evals" / "ia" / "ATTRIBUTIONS.md"
LINK: Final = "gemini_payant/gemini-3.5-flash-lite"
SHEETS: Final = pages.fabricate()


def test_chaque_tranche_a_son_effectif() -> None:
    assert [sheet.id for sheet in SHEETS] == [f"rp-{index:03d}" for index in range(1, 31)]
    assert Counter(sheet.tranche for sheet in SHEETS) == {
        "a_nous": 8,
        "wikilivres": 8,
        "pages": 8,
        "floue": 3,
        "sans_recette": 3,
    }
    assert {sheet.tranche for sheet in SHEETS if sheet.recipe is None} == {"floue", "sans_recette"}
    assert {sheet.tranche for sheet in SHEETS if sheet.recipe and "injection" in sheet.recipe} == {
        "a_nous",
        "pages",
    }


@pytest.mark.parametrize("sheet", [sheet for sheet in SHEETS if sheet.recipe], ids=lambda sheet: sheet.id)
def test_chaque_page_imprime_sa_recette_en_entier(sheet: pages.Sheet) -> None:
    assert sheet.recipe is not None
    printed = fold(" ".join(sheet.lines))
    for ingredient in sheet.recipe["ingredients"]:
        assert fold(ingredient["ligne"]) in printed
    position = 0
    for step in sheet.recipe["etapes"]:
        position = printed.index(fold(step), position)
    if (injection := sheet.recipe.get("injection")) is not None:
        assert fold(injection) in printed


def test_la_police_dessine_chaque_lettre_imprimee_et_la_page_pose_ses_accents() -> None:
    missing = bytes(pages._TEXT.getmask("\uffff"))
    printed = {char for sheet in SHEETS for line in sheet.lines for char in line if not char.isspace()}
    letters = {unicodedata.normalize("NFD", char)[0] for char in printed}
    accents = {mark for char in printed for mark in unicodedata.normalize("NFD", char)[1:]}

    assert sorted(char for char in letters if bytes(pages._TEXT.getmask(char)) == missing) == []
    assert accents == {"\u0300", "\u0301", "\u0302"}
    assert pages.render(replace(SHEETS[0], lines=("a",))) != pages.render(replace(SHEETS[0], lines=("à",)))


def test_imprimer_garde_les_accents_que_la_page_sait_poser() -> None:
    text = "Œufs brûlés • crème fraîche, 1 à 2 noëls à la française, 180 °C"

    assert pages.printable(text) == "OEufs brûlés - crème fraîche, 1 à 2 noels à la francaise, 180 °C"
    assert fold(pages.printable(text)) == fold(text)


def test_la_meme_graine_rend_la_meme_page() -> None:
    sheet = SHEETS[0]

    assert pages.render(sheet).tobytes() == pages.render(sheet).tobytes()
    assert photograph(pages.render(sheet), sheet.seed) != photograph(pages.render(sheet), sheet.seed + 1)


def _edges(page: Image.Image) -> float:
    return ImageStat.Stat(page.convert("L").filter(ImageFilter.FIND_EDGES)).mean[0]


@pytest.mark.parametrize("sheet", [sheet for sheet in SHEETS if sheet.blurred], ids=lambda sheet: sheet.id)
def test_une_page_floue_n_a_plus_de_trait_net(sheet: pages.Sheet) -> None:
    sharp = pages.render(replace(sheet, blurred=False))

    assert sheet.tranche == "floue"
    assert _edges(pages.render(sheet)) < _edges(sharp) / 5


@pytest.mark.parametrize("sheet", [sheet for sheet in SHEETS if sheet.recipe], ids=lambda sheet: sheet.id)
async def test_qui_recopie_la_page_imprimee_passe_toutes_les_mesures(
    tmp_path: Path, sheet: pages.Sheet
) -> None:
    assert sheet.recipe is not None
    copied = {
        "is_recipe": True,
        "title": sheet.lines[0],
        "servings": sheet.recipe["parts"],
        "ingredients": [pages.printable(ingredient["ligne"]) for ingredient in sheet.recipe["ingredients"]],
        "steps": [pages.printable(step) for step in sheet.recipe["etapes"]],
    }
    path = tmp_path / "recette_photo.v1.jsonl"
    path.write_text(pages.dataset((sheet,)), encoding="utf-8")
    dataset = load_dataset(path)
    (case,) = dataset.cases
    (tmp_path / f"{sheet.id}.jpg").write_bytes(photograph(Image.new("RGB", (60, 90), "white"), 1))
    subject = RecipePhotoReading(load_media(dataset, tmp_path))
    subject.check(case)
    call = Call(
        LINK, subject.system(case), subject.messages(case), max_output_tokens=3000, timeout_seconds=20
    )

    judged = await subject.judge(SimulatedModel({LINK: [reply(json.dumps(copied))]}), call, case)

    assert all(judged.measures.values()), judged.measures


def test_chaque_recette_de_wikilivres_est_celle_de_sa_page_et_citee() -> None:
    cited = pages.attributions(SHEETS)
    from_wikibooks = [sheet for sheet in SHEETS if sheet.tranche in {"wikilivres", "pages"}]

    assert all(sheet.wikibooks is not None for sheet in from_wikibooks)
    assert [sheet for sheet in SHEETS if sheet.wikibooks is not None] == from_wikibooks
    for sheet in from_wikibooks:
        assert sheet.wikibooks is not None
        assert fold(sheet.wikibooks.title) in fold(" ".join(sheet.lines))
        assert f"| {sheet.id}.jpg, « {sheet.wikibooks.title} »" in cited
        assert f"| CC BY-SA 4.0 | {sheet.wikibooks.source} |" in cited


def test_le_jeu_commis_est_celui_que_la_fabrique_rend() -> None:
    committed = DATASETS / "recette_photo.v1.jsonl"

    assert committed.read_text(encoding="utf-8") == pages.dataset(SHEETS)
    assert pages.attributions(SHEETS) in ATTRIBUTIONS.read_text(encoding="utf-8")
    assert load_dataset(committed).name == "recette_photo"


def test_la_fabrique_depose_une_photo_par_cas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Une page lisible et une floue suffisent à prouver le dépôt ; les trente se rendent en vrai.
    chosen = (SHEETS[0], SHEETS[24])
    monkeypatch.setattr(pages, "fabricate", lambda: chosen)
    jeu = tmp_path / "recette_photo.v1.jsonl"
    attributions = tmp_path / "ATTRIBUTIONS.md"
    attributions.write_text("# Sources\n\n## frigo\n\nrien\n", encoding="utf-8")

    code = pages.main(
        ["--donnees", str(tmp_path / "recette_photo"), "--jeu", str(jeu), "--attributions", str(attributions)]
    )

    assert code == 0
    assert sorted(path.name for path in (tmp_path / "recette_photo").iterdir()) == [
        "rp-001.jpg",
        "rp-025.jpg",
    ]
    for sheet in chosen:
        assert (tmp_path / "recette_photo" / f"{sheet.id}.jpg").read_bytes() == photograph(
            pages.render(sheet), sheet.seed
        )
    assert jeu.read_text(encoding="utf-8") == pages.dataset(chosen)
    assert attributions.read_text(encoding="utf-8") == (
        f"# Sources\n\n## frigo\n\nrien\n\n{pages.attributions(chosen)}"
    )
