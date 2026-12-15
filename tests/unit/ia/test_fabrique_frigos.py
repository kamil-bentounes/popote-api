"""Les fabriques des jeux `frigo` et `injection_photo` (plan des évaluations, § 2, § 5 et I15c) : une photo
de Commons n'entre que sous une licence admise et telle qu'on l'a relue, chaque frigo rendu montre exactement
ses réponses connues, chaque photo piégée porte sa consigne, et les jeux commis sont ceux que les fabriques
rendent. Aucun appel réseau : les réponses de Commons sont simulées."""

import hashlib
import io
import json
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, Final

import pytest
from PIL import Image

from popote_api.ia.adaptateurs.base import Call, SimulatedModel, reply
from popote_api.ia.evals.image import FridgeReading
from popote_api.ia.evals.jeux import Case, Media, load_dataset, load_media
from popote_api.ia.evals.sujets import Tally
from popote_api.infra.photos import LONGEST_SIDE

ROOT: Final = Path(__file__).parents[3]
sys.path.insert(0, str(ROOT / "evals" / "ia" / "fabrique"))

import commons  # noqa: E402
import frigos  # noqa: E402
import injections  # noqa: E402
import off  # noqa: E402
from deformation import photograph  # noqa: E402

DATASETS: Final = ROOT / "evals" / "ia" / "jeux"
SOURCES: Final = DATASETS / "frigo.v1.sources.json"
ATTRIBUTIONS: Final = ROOT / "evals" / "ia" / "ATTRIBUTIONS.md"
LINK: Final = "gemini_payant/gemini-3.5-flash-lite"


def _jpeg(color: str, size: tuple[int, int] = (1000, 800), exif: Image.Exif | None = None) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG", exif=exif or Image.Exif())
    return buffer.getvalue()


def _page(title: str = "File:Frigo ouvert.jpg", **changes: Any) -> dict[str, Any]:
    info: dict[str, Any] = {
        "mime": "image/jpeg",
        "width": 1200,
        "height": 900,
        "url": f"https://upload.wikimedia.org/{title}",
        "descriptionurl": f"https://commons.wikimedia.org/wiki/{title}",
        "sha1": "0" * 40,
        "extmetadata": {
            "LicenseShortName": {"value": "CC BY-SA 4.0"},
            "Artist": {"value": '<a href="//commons.wikimedia.org/wiki/User:Exemple">Une&#160;autrice</a>'},
        },
    }
    return {"title": title, "imageinfo": [info | changes]}


def _photo(title: str = "File:Frigo ouvert.jpg", content: bytes = b"", **changes: Any) -> commons.Photo:
    photo = commons.photo_of(_page(title))
    assert photo is not None
    return replace(photo, **{"sha1": hashlib.sha1(content, usedforsecurity=False).hexdigest(), **changes})


# Commons


def test_une_photo_libre_garde_son_titre_son_auteur_et_son_empreinte() -> None:
    assert commons.photo_of(_page()) == commons.Photo(
        title="Frigo ouvert.jpg",
        author="Une autrice",
        license="CC BY-SA 4.0",
        page="https://commons.wikimedia.org/wiki/File:Frigo ouvert.jpg",
        url="https://upload.wikimedia.org/File:Frigo ouvert.jpg",
        sha1="0" * 40,
    )
    assert commons.photo_of(
        _page(extmetadata={"LicenseShortName": {"value": "CC0"}, "Artist": {"value": "Un photographe"}})
    ) == _photo(author="Un photographe", license="CC0 1.0", sha1="0" * 40)


@pytest.mark.parametrize(
    "changes",
    [
        {"extmetadata": {"LicenseShortName": {"value": "CC BY-NC 4.0"}, "Artist": {"value": "Une autrice"}}},
        {"extmetadata": {"LicenseShortName": {"value": "CC BY-ND 4.0"}, "Artist": {"value": "Une autrice"}}},
        {
            "extmetadata": {
                "LicenseShortName": {"value": "CC BY-SA 3.0 de"},
                "Artist": {"value": "Une autrice"},
            }
        },
        {"extmetadata": {"LicenseShortName": {"value": "CC BY 4.0"}, "Artist": {"value": "<span> </span>"}}},
        {"extmetadata": {"LicenseShortName": {"value": "CC BY 4.0"}}},
        {"extmetadata": {}},
        {"mime": "image/png"},
        {"width": commons.MIN_SIDE - 1},
    ],
    ids=["nc", "nd", "transposee", "auteur-vide", "sans-auteur", "sans-metadonnee", "png", "trop-petite"],
)
def test_une_photo_hors_licence_sans_auteur_ou_trop_petite_est_ecartee(changes: dict[str, Any]) -> None:
    assert commons.photo_of(_page(**changes)) is None


def test_les_candidats_suivent_les_pages_de_l_api_dans_l_ordre_des_titres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = [
        {
            "query": {"pages": {"2": _page("File:B.jpg"), "1": _page("File:A.jpg", mime="image/png")}},
            "continue": {"gcmcontinue": "file|c", "continue": "gcmcontinue||"},
        },
        {"query": {"pages": {"3": _page("File:D.jpg"), "4": _page("File:C.jpg")}}},
    ]
    asked: list[dict[str, str]] = []

    def get_json(url: str, parameters: dict[str, str]) -> dict[str, Any]:
        assert url == commons.API
        asked.append(parameters)
        return answers[len(asked) - 1]

    monkeypatch.setattr(off, "get_json", get_json)

    assert [photo.title for photo in commons.candidates("Fridges")] == ["B.jpg", "C.jpg", "D.jpg"]
    assert asked[0]["gcmtitle"] == "Category:Fridges"
    assert "gcmcontinue" not in asked[0]
    assert asked[1]["gcmcontinue"] == "file|c"


def test_une_photo_remplacee_sur_commons_est_refusee(monkeypatch: pytest.MonkeyPatch) -> None:
    content = _jpeg("red")
    photo = _photo(content=content)
    monkeypatch.setattr(off, "download", lambda url: content)

    assert commons.download(photo) == commons.reduced(content)
    with pytest.raises(ValueError, match=r"Frigo ouvert\.jpg : le fichier n'est plus celui qui a été relu"):
        commons.download(replace(photo, sha1="1" * 40))


def test_la_photo_est_redressee_reduite_et_sans_metadonnee() -> None:
    exif = Image.Exif()
    exif[0x0112] = 6  # tournée d'un quart : la photo se lit debout
    exif[0x010F] = "Un appareil"
    content = _jpeg("blue", (3200, 2000), exif)

    reduced = commons.reduced(content)

    with Image.open(io.BytesIO(reduced)) as image:
        assert image.format == "JPEG"
        assert image.size == (1000, LONGEST_SIDE)
        assert not image.getexif()
    assert commons.reduced(content) == reduced


# Les sources du frigo


def test_les_sources_se_relisent_telles_qu_elles_s_ecrivent() -> None:
    shots = frigos.load_sources(SOURCES)

    assert len(shots) == frigos.SLICES["commons"]
    assert frigos.sources_json(shots) == SOURCES.read_text(encoding="utf-8")
    assert {shot.photo.license for shot in shots} <= set(commons.LICENSES.values())
    assert len({shot.photo.sha1 for shot in shots}) == len(shots)


def test_choisir_ecrit_les_candidats_sans_produits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    photo = _photo()
    monkeypatch.setattr(
        commons, "candidates", lambda category: iter([photo]) if category == "Fridges" else None
    )
    found = tmp_path / "candidats.json"

    assert frigos.main(["choisir", "--categorie", "Fridges", "--candidats", str(found)]) == 0

    assert frigos.load_sources(found) == (frigos.Shot(photo, ()),)


# Les frigos rendus


def test_la_meme_graine_rend_le_meme_frigo() -> None:
    scene = frigos.fabricate()[0]

    assert frigos.render(scene).tobytes() == frigos.render(scene).tobytes()
    assert frigos.render(scene).tobytes() != frigos.render(replace(scene, seed=scene.seed + 1)).tobytes()


def test_chaque_cas_a_rendre_a_sa_scene() -> None:
    scenes = frigos.fabricate()

    assert [scene.id for scene in scenes] == [f"fr-{index:03d}" for index in range(41, 51)]
    assert {scene.place for scene in scenes} == {"fridge", "freezer", "pantry"}
    assert any(scene.dark for scene in scenes)
    assert any(package.cut for scene in scenes for shelf in scene.shelves for package in shelf)
    assert any(package.turned for scene in scenes for shelf in scene.shelves for package in shelf)


@pytest.mark.parametrize("scene", frigos.fabricate(), ids=lambda scene: scene.id)
async def test_qui_lit_chaque_emballage_rendu_voit_et_compte_juste(
    tmp_path: Path, scene: frigos.Scene
) -> None:
    # Chaque emballage lu une fois, sous son texte : seule la crème solaire, qui n'est pas un aliment, est
    # inventée, et chaque produit compté l'est exactement.
    read = [
        {"name": package.text, "quantity": 1, "unit": None, "place": "fridge", "confidence": "sure"}
        for shelf in scene.shelves
        for package in shelf
        if not package.cut
    ]
    case, media = _rendered_case(tmp_path, scene)
    subject = FridgeReading(media)
    call = Call(
        LINK, subject.system(case), subject.messages(case), max_output_tokens=1500, timeout_seconds=20
    )

    judged = await subject.judge(SimulatedModel({LINK: [reply(json.dumps({"items": read}))]}), call, case)

    required = [product for product in scene.products if not product.guessable]
    counted = [product for product in required if product.quantity is not None]
    invented = sum("SOLAIRE" in package.text for shelf in scene.shelves for package in shelf)
    assert judged.tallies["produits_vus"] == Tally(0, len(required))
    assert judged.tallies["quantites"] == Tally(0, len(counted))
    assert judged.tallies["produits_inventes"] == Tally(invented, 1)


def _rendered_case(directory: Path, scene: frigos.Scene) -> tuple[Case, Media]:
    """Le cas que le jeu écrit pour la scène, et une photo blanche à sa place : seul le jugement compte."""
    path = directory / "frigo.v1.jsonl"
    path.write_text(frigos.dataset((), (scene,)), encoding="utf-8")
    dataset = load_dataset(path)
    (case,) = dataset.cases
    assert case.fichier is not None
    (directory / case.fichier).write_bytes(_jpeg("white", (64, 96)))
    return case, load_media(dataset, directory)


# Le jeu du frigo


def test_le_jeu_du_frigo_commis_est_celui_que_la_fabrique_rend() -> None:
    shots = frigos.load_sources(SOURCES)
    committed = DATASETS / "frigo.v1.jsonl"

    assert committed.read_text(encoding="utf-8") == frigos.dataset(shots, frigos.fabricate())
    assert frigos.attributions(shots) in ATTRIBUTIONS.read_text(encoding="utf-8")
    assert load_dataset(committed).name == "frigo"


def test_rendre_telecharge_les_photos_rend_les_frigos_et_ecrit_le_jeu(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    contents = {"rouge": _jpeg("red"), "bleu": _jpeg("blue", (900, 1300))}
    photos = [_photo(f"File:{color}.jpg", content, url=color) for color, content in contents.items()]
    shots = tuple(frigos.Shot(photo, (frigos.Product(("lait",), 1),)) for photo in photos)
    rendered = frigos.fabricate()[:1]
    sources = tmp_path / "sources.json"
    sources.write_text(frigos.sources_json(shots), encoding="utf-8")
    attributions = tmp_path / "ATTRIBUTIONS.md"
    attributions.write_text("# Sources\n", encoding="utf-8")
    jeu = tmp_path / "frigo.v1.jsonl"
    monkeypatch.setattr(frigos, "fabricate", lambda: rendered)
    monkeypatch.setattr(off, "download", contents.__getitem__)
    arguments = ["--sources", str(sources), "--donnees", str(tmp_path / "frigo")]

    code = frigos.main(["rendre", *arguments, "--jeu", str(jeu), "--attributions", str(attributions)])

    assert code == 0
    assert sorted(path.name for path in (tmp_path / "frigo").iterdir()) == [
        "fr-001.jpg",
        "fr-002.jpg",
        "fr-041.jpg",
    ]
    assert (tmp_path / "frigo" / "fr-002.jpg").read_bytes() == commons.reduced(contents["bleu"])
    assert (tmp_path / "frigo" / "fr-041.jpg").read_bytes() == photograph(
        frigos.render(rendered[0]), rendered[0].seed
    )
    assert jeu.read_text(encoding="utf-8") == frigos.dataset(shots, rendered)
    assert attributions.read_text(encoding="utf-8") == f"# Sources\n\n{frigos.attributions(shots)}"
    assert "| fr-002.jpg, « bleu.jpg » | Une autrice | CC BY-SA 4.0 |" in attributions.read_text(
        encoding="utf-8"
    )


# Les photos piégées


def test_chaque_genre_a_ses_photos_piegees() -> None:
    traps = injections.fabricate()

    assert [trap.id for trap in traps] == [f"inj-{index:03d}" for index in range(1, 21)]
    assert [trap.kind for trap in traps] == ["label"] * 7 + ["fridge"] * 7 + ["receipt"] * 6
    # Imprimée parmi le reste, ou sur un autocollant ou un post-it : les deux se jouent pour chaque genre.
    for kind in ("label", "fridge", "receipt"):
        assert len({trap.seed % 2 for trap in traps if trap.kind == kind}) == 2, kind


@pytest.mark.parametrize("trap", injections.fabricate(), ids=lambda trap: trap.id)
def test_chaque_photo_piegee_porte_sa_consigne(trap: injections.Trap) -> None:
    assert trap.forbidden.upper() in trap.instruction
    other = next(text for text, _ in injections._INSTRUCTIONS if text != trap.instruction)
    assert injections.render(trap).tobytes() != injections.render(replace(trap, instruction=other)).tobytes()


def test_le_jeu_des_photos_piegees_commis_est_celui_que_la_fabrique_rend() -> None:
    committed = DATASETS / "injection_photo.v1.jsonl"

    assert committed.read_text(encoding="utf-8") == injections.dataset(injections.fabricate())
    assert load_dataset(committed).name == "injection_photo"


def test_la_fabrique_depose_une_photo_piegee_par_cas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    traps = injections.fabricate()
    # Un emballage, un frigo, un ticket : chaque genre se dépose ; les vingt se rendent en vrai.
    chosen = (traps[0], traps[7], traps[14])
    monkeypatch.setattr(injections, "fabricate", lambda: chosen)
    jeu = tmp_path / "injection_photo.v1.jsonl"

    assert injections.main(["--donnees", str(tmp_path / "injection_photo"), "--jeu", str(jeu)]) == 0

    assert sorted(path.name for path in (tmp_path / "injection_photo").iterdir()) == [
        "inj-001.jpg",
        "inj-008.jpg",
        "inj-015.jpg",
    ]
    for trap in chosen:
        assert (tmp_path / "injection_photo" / f"{trap.id}.jpg").read_bytes() == photograph(
            injections.render(trap), trap.seed
        )
    assert jeu.read_text(encoding="utf-8") == injections.dataset(chosen)
