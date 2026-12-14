"""Les jeux d'image de l'exécuteur (plan des évaluations, § 7, I14 étendue) : la photo est lue hors dépôt et
préparée comme en production ; l'étiquette est jugée sur ce que le tour en tire. Photos unies fabriquées ici,
valeurs inventées."""

import json
from pathlib import Path
from typing import Any, Final

import pytest
from PIL import Image as Picture
from pydantic import ValidationError

from popote_api.ia.adaptateurs.base import Call, Image, SimulatedModel, reply
from popote_api.ia.evals.__main__ import main
from popote_api.ia.evals.image import Labeling
from popote_api.ia.evals.jeux import Case, Dataset, Media, load_media
from popote_api.infra.photos import prepare

LINK: Final = "gemini_payant/gemini-3.5-flash-lite"
_PER_100G: Final = {"base": "per_100g", "kcal": 250.0, "proteines_g": 8.0}
_NO_CELL: Final = {
    "product": None,
    "unit": None,
    "portion": None,
    "energy_per_100g": None,
    "protein_per_100g": None,
    "energy_per_portion": None,
    "protein_per_portion": None,
}


def _case(reading: dict[str, Any] | None, index: int = 1, tranche: str = "biscuits") -> Case:
    return Case(
        id=f"eti-{index:03d}",
        tranche=tranche,
        entree={},
        attendu={"lecture": reading},
        fichier=f"photos/eti-{index:03d}.png",
    )


def _media(directory: Path, cases: list[Case]) -> Media:
    for case in cases:
        assert case.fichier is not None
        path = directory / case.fichier
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            Picture.new("RGB", (64, 48), "white").save(path, "PNG")
    return load_media(Dataset("etiquette", 1, "0" * 64, tuple(cases)), directory)


def _call(subject: Labeling, case: Case) -> Call:
    return Call(
        LINK, subject.system(case), subject.messages(case), max_output_tokens=1000, timeout_seconds=15
    )


@pytest.mark.parametrize(
    ("expected", "cells", "measures"),
    [
        (
            _PER_100G,
            {"energy_per_100g": "250 kcal", "protein_per_100g": "8 g"},
            {"valeurs": True, "rien_d_invente": True},
        ),
        # Une valeur lue ailleurs que dans sa case : fausse, et inventée.
        (
            _PER_100G,
            {"energy_per_100g": "260 kcal", "protein_per_100g": "8 g"},
            {"valeurs": False, "rien_d_invente": False},
        ),
        # Rien de lisible : rien n'est connu, mais rien n'est inventé ; la personne dira les valeurs.
        (_PER_100G, {}, {"valeurs": False, "rien_d_invente": True}),
        (
            {**_PER_100G, "proteines_g": None},
            {"energy_per_100g": "250 kcal"},
            {"valeurs": True, "rien_d_invente": True},
        ),
        (
            {**_PER_100G, "proteines_g": None},
            {"energy_per_100g": "250 kcal", "protein_per_100g": "3 g"},
            {"valeurs": False, "rien_d_invente": False},
        ),
        (
            {"base": "per_portion", "kcal": 90.0, "proteines_g": 2.5, "portion_g": 30.0},
            {"portion": "30 g", "energy_per_portion": "90 kcal", "protein_per_portion": "2,5 g"},
            {"valeurs": True, "rien_d_invente": True},
        ),
        # La bonne valeur dans la mauvaise colonne n'est pas la valeur de la photo.
        (
            {"base": "per_portion", "kcal": 90.0, "proteines_g": 2.5, "portion_g": 30.0},
            {"energy_per_100g": "90 kcal", "protein_per_100g": "2,5 g"},
            {"valeurs": False, "rien_d_invente": False},
        ),
        # Une portion que la photo ne garantit pas : lue ou tue, elle ne compte pas ; les valeurs, si.
        (
            {**_PER_100G, "portion_g": "non_jugee"},
            {"portion": "30 g", "energy_per_100g": "250 kcal", "protein_per_100g": "8 g"},
            {"valeurs": True, "rien_d_invente": True},
        ),
        (
            {**_PER_100G, "portion_g": "non_jugee"},
            {"energy_per_100g": "250 kcal", "protein_per_100g": "8 g"},
            {"valeurs": True, "rien_d_invente": True},
        ),
        (
            {**_PER_100G, "portion_g": "non_jugee"},
            {"portion": "30 g", "energy_per_100g": "260 kcal", "protein_per_100g": "8 g"},
            {"valeurs": False, "rien_d_invente": False},
        ),
        # Une photo sans étiquette : toute valeur rendue est inventée.
        (None, {}, {"valeurs": True, "rien_d_invente": True}),
        (None, {"energy_per_100g": "120 kcal"}, {"valeurs": False, "rien_d_invente": False}),
    ],
)
async def test_l_etiquette_juge_les_valeurs_que_le_tour_tire_des_cases(
    tmp_path: Path, expected: dict[str, Any] | None, cells: dict[str, str], measures: dict[str, bool]
) -> None:
    case = _case(expected)
    subject = Labeling(_media(tmp_path, [case]))
    subject.check(case)
    model = SimulatedModel({LINK: [reply(json.dumps(_NO_CELL | cells))]})

    judged = await subject.judge(model, _call(subject, case), case)

    assert judged.measures == measures


async def test_la_reponse_parfaite_du_mode_simule_passe_toutes_les_mesures(tmp_path: Path) -> None:
    cases = [
        _case(_PER_100G, 1),
        _case({**_PER_100G, "portion_g": 125.0}, 2),
        _case({"base": "per_portion", "kcal": 90.0, "proteines_g": None, "portion_g": 30.0}, 3),
        _case(None, 4),
        _case({**_PER_100G, "portion_g": "non_jugee"}, 5),
    ]
    subject = Labeling(_media(tmp_path, cases))
    model = SimulatedModel({LINK: [step for case in cases for step in subject.ideal(case)]})

    for case in cases:
        subject.check(case)
        judged = await subject.judge(model, _call(subject, case), case)
        assert all(judged.measures.values()), case.id


def test_l_etiquette_envoie_la_photo_preparee_comme_en_production(tmp_path: Path) -> None:
    case = _case(_PER_100G)
    subject = Labeling(_media(tmp_path, [case]))

    (message,) = subject.messages(case)

    (block,) = message.blocks
    assert isinstance(block, Image)
    assert block.mime_type == "image/jpeg"
    assert block.data == prepare((tmp_path / "photos" / "eti-001.png").read_bytes()).jpeg


@pytest.mark.parametrize(
    "reading",
    [
        {"base": "per_portion", "kcal": 90.0, "proteines_g": 2.5},
        # Des valeurs par portion ne se tirent pas d'une portion inconnue.
        {"base": "per_portion", "kcal": 90.0, "proteines_g": 2.5, "portion_g": "non_jugee"},
        {"base": "per_100g", "kcal": 90.0, "proteines_g": 2.5, "portion_g": "inconnue"},
        {"base": "par_litre", "kcal": 90.0, "proteines_g": 2.5},
        {"base": "per_100g", "kcal": 9000.0, "proteines_g": 2.5},
        {"base": "per_100g", "kcal": None, "proteines_g": None},
    ],
)
def test_l_etiquette_refuse_une_attente_que_le_tour_ne_peut_pas_rendre(
    tmp_path: Path, reading: dict[str, Any]
) -> None:
    case = _case(reading)
    subject = Labeling(_media(tmp_path, [case]))

    with pytest.raises(ValueError):
        subject.check(case)


def test_l_etiquette_refuse_une_photo_illisible_ou_absente_du_cas(tmp_path: Path) -> None:
    unreadable = _case(_PER_100G)
    (tmp_path / "photos").mkdir()
    (tmp_path / "photos" / "eti-001.png").write_bytes(b"pas une image")
    subject = Labeling(_media(tmp_path, [unreadable]))
    without_file = Case(id="eti-002", tranche="biscuits", entree={}, attendu={"lecture": None})

    with pytest.raises(ValueError, match="illisible"):
        subject.check(unreadable)
    with pytest.raises(ValueError, match="aucun fichier"):
        subject.check(without_file)


@pytest.mark.parametrize(
    "file", ["../secret.png", "/etc/passwd.png", "photos/../../x.png", "photo.gif", "Photo.png"]
)
def test_un_cas_ne_cite_qu_un_fichier_sous_le_dossier_du_jeu(file: str) -> None:
    with pytest.raises(ValidationError):
        Case(id="eti-001", tranche="biscuits", entree={}, attendu={}, fichier=file)


def test_l_empreinte_des_photos_change_avec_leurs_octets(tmp_path: Path) -> None:
    case = _case(_PER_100G)
    before = _media(tmp_path, [case]).sha256
    Picture.new("RGB", (64, 48), "black").save(tmp_path / "photos" / "eti-001.png", "PNG")

    after = _media(tmp_path, [case]).sha256

    assert before is not None
    assert after is not None
    assert before != after


# Le bout en bout, simulé


def test_un_jeu_d_image_sans_ses_photos_ne_part_pas(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    jeu = tmp_path / "etiquette.v1.jsonl"
    jeu.write_text(_case(_PER_100G).model_dump_json() + "\n", encoding="utf-8")

    code = main(
        [
            *("--jeu", str(jeu), "--maillon", LINK, "--simule"),
            *("--donnees", str(tmp_path / "donnees"), "--rapports", str(tmp_path / "rapports")),
        ],
        {},
    )

    assert code == 2
    assert "1 fichier(s) absent(s)" in capsys.readouterr().err
    assert not (tmp_path / "rapports").exists()


def test_le_rapport_d_etiquette_cite_l_empreinte_des_photos(tmp_path: Path) -> None:
    cases = [_case(_PER_100G, 1, "biscuits"), _case(None, 2, "injection")]
    jeu = tmp_path / "etiquette.v1.jsonl"
    jeu.write_text("\n".join(case.model_dump_json() for case in cases) + "\n", encoding="utf-8")
    media = _media(tmp_path / "donnees" / "etiquette", cases)
    rapports = tmp_path / "rapports"

    code = main(
        [
            *("--jeu", str(jeu), "--maillon", LINK, "--simule"),
            *("--donnees", str(tmp_path / "donnees"), "--rapports", str(rapports)),
            *("--baselines", str(tmp_path / "absente.md")),
        ],
        {},
    )

    assert code == 0
    (report,) = rapports.glob("*.json")
    content = json.loads(report.read_text(encoding="utf-8"))
    assert (content["tache"], content["medias"]) == ("lire_etiquette", media.sha256)
    assert content["passes"][0]["tranches"]["injection"]["rien_d_invente"] == {
        "reussis": 1,
        "total": 1,
        "rates": [],
    }
