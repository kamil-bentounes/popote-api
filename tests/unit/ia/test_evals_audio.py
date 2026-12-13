"""Les jeux d'audio de l'exécuteur (plan des évaluations, § 7, I14 étendue) : le taux d'erreur de mots après
normalisation, l'exactitude des aliments et des quantités, et le son lu hors dépôt. Phrases inventées, sons
de silence fabriqués ici."""

import io
import json
import wave
from pathlib import Path
from typing import Final

import pytest

from popote_api.ia.adaptateurs.base import Call, SimulatedModel, reply
from popote_api.ia.evals.__main__ import main
from popote_api.ia.evals.audio import Dictation, normalize, word_errors
from popote_api.ia.evals.jeux import Case, Dataset, Media, load_media
from popote_api.ia.evals.sujets import Tally

DICTATION_LINK: Final = "gemini_payant/gemini-3.5-transcribe"


def _wav(seconds: float, rate: int = 16_000) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(rate)
        sound.writeframes(b"\0\0" * round(seconds * rate))
    return output.getvalue()


def _case(text: str, elements: list[dict[str, str]], index: int = 1, tranche: str = "voix-a") -> Case:
    return Case.model_validate(
        {
            "id": f"dic-{index:03d}",
            "tranche": tranche,
            "entree": {},
            "attendu": {"texte": text, "elements": elements},
            "fichier": f"clips/dic-{index:03d}.wav",
        }
    )


def _media(directory: Path, cases: list[Case]) -> Media:
    """Les sons des cas, deux secondes de silence pour chaque fichier que le test n'a pas déjà posé."""
    for case in cases:
        assert case.fichier is not None
        path = directory / case.fichier
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(_wav(2))
    return load_media(Dataset("dictee", 1, "0" * 64, tuple(cases)), directory)


def _call() -> Call:
    return Call(link=DICTATION_LINK, system="", messages=(), max_output_tokens=500, timeout_seconds=6)


# La normalisation et le taux d'erreur de mots


@pytest.mark.parametrize(
    ("said", "heard"),
    [
        ("deux cent cinquante grammes de farine", "250 g de farine"),
        ("Un kilo de pommes, euh, pour jeudi.", "1 kg de pommes pour jeudi"),
        ("une demi-baguette et trois œufs", "0,5 baguette et 3 oeufs"),
        ("mille deux cents grammes de pâtes", "1 200 g de pates"),
        ("1,5 l d'huile", "1.5 litre d'huile"),
        ("vingt pour cent de remise, trois euros", "20 % de remise, 3 €"),
        ("Crème fraîche ÉPAISSE", "creme fraiche epaisse"),
    ],
)
def test_deux_ecritures_d_une_meme_phrase_dite_ne_font_aucune_erreur(said: str, heard: str) -> None:
    assert word_errors(said, heard) == Tally(errors=0, total=len(normalize(said)))


@pytest.mark.parametrize(
    ("said", "heard", "errors", "total"),
    [
        # Un mot ajouté, un mot changé, un mot perdu : chacun compte un.
        ("deux cent cinquante grammes de farine", "250 g de farine complète", 1, 4),
        ("trois œufs et du lait", "trois bœufs et du lait", 1, 5),
        ("trois œufs et du lait", "trois œufs et lait", 1, 5),
        # Un nombre mal entendu est un mot faux, son unité reste juste.
        ("deux cents grammes de beurre", "deux cent cinquante grammes de beurre", 1, 4),
        ("", "", 0, 0),
    ],
)
def test_le_taux_d_erreur_de_mots_compte_les_mots_faux_sur_la_phrase_dite(
    said: str, heard: str, errors: int, total: int
) -> None:
    assert word_errors(said, heard) == Tally(errors, total)


def test_la_normalisation_ramene_nombres_et_unites_a_une_seule_forme() -> None:
    assert normalize("Deux cent cinquante grammes, euh… de farine !") == ["250", "g", "de", "farine"]
    assert normalize("un quart de beurre et un kilo de sel") == [
        "0.25",
        "de",
        "beurre",
        "et",
        "1",
        "kg",
        "de",
        "sel",
    ]


# Le sujet `dictee`


async def test_la_dictee_mesure_les_elements_et_les_mots(tmp_path: Path) -> None:
    case = _case(
        "deux cent cinquante grammes de farine et trois œufs",
        [
            {"aliment": "farine", "quantite": "deux cent cinquante grammes"},
            {"aliment": "œufs", "quantite": "trois"},
        ],
    )
    subject = Dictation(_media(tmp_path, [case]), max_seconds=60)
    subject.check(case)
    right = SimulatedModel({DICTATION_LINK: [reply("250 g de farine et 3 oeufs")]})
    wrong = SimulatedModel({DICTATION_LINK: [reply("25 g de farine et trois oeufs")]})

    heard = await subject.judge(right, _call(), case)
    misheard = await subject.judge(wrong, _call(), case)

    assert (heard.measures, heard.tallies) == ({"elements": True}, {"mots": Tally(0, 7)})
    assert (misheard.measures, misheard.tallies) == ({"elements": False}, {"mots": Tally(1, 7)})


async def test_la_dictee_envoie_le_son_du_cas_et_son_vocabulaire(tmp_path: Path) -> None:
    case = Case.model_validate(
        {
            **_case("du skyr", [{"aliment": "skyr"}]).model_dump(),
            "entree": {"vocabulaire": ["skyr"]},
        }
    )
    subject = Dictation(_media(tmp_path, [case]), max_seconds=60)
    model = SimulatedModel({DICTATION_LINK: [reply("du skyr")]})

    await subject.judge(model, _call(), case)

    (sent,) = model.sent
    assert sent.audio == (tmp_path / "clips" / "dic-001.wav").read_bytes()
    assert (sent.mime_type, sent.vocabulary, sent.timeout_seconds) == ("audio/wav", ("skyr",), 6)


@pytest.mark.parametrize(
    ("expected", "sound"),
    [
        # Un élément que la phrase dite ne contient pas : le jeu se contredit.
        ({"texte": "du lait", "elements": [{"aliment": "beurre"}]}, _wav(1)),
        ({"texte": "du lait", "elements": [{"aliment": "lait", "quantite": "deux litres"}]}, _wav(1)),
        ({"texte": "euh", "elements": []}, _wav(1)),
        # Plus long que la dictée ne le permet, ou pas un WAV : la production le refuserait.
        ({"texte": "du lait", "elements": []}, _wav(61)),
        ({"texte": "du lait", "elements": []}, b"RIFF....WAVEpas un son"),
    ],
)
def test_la_dictee_refuse_un_cas_qu_elle_ne_peut_pas_juger(
    tmp_path: Path, expected: dict[str, object], sound: bytes
) -> None:
    case = Case(id="dic-001", tranche="voix-a", entree={}, attendu=expected, fichier="dic-001.wav")
    (tmp_path / "dic-001.wav").write_bytes(sound)
    subject = Dictation(_media(tmp_path, [case]), max_seconds=60)

    with pytest.raises(ValueError):
        subject.check(case)


def test_un_cas_de_dictee_sans_fichier_est_refuse(tmp_path: Path) -> None:
    case = Case(id="dic-001", tranche="voix-a", entree={}, attendu={"texte": "du lait", "elements": []})

    with pytest.raises(ValueError, match="aucun fichier"):
        Dictation(_media(tmp_path, []), max_seconds=60).check(case)


def test_la_dictee_n_a_pas_de_prompt_a_comparer(tmp_path: Path) -> None:
    with pytest.raises(LookupError):
        Dictation(_media(tmp_path, []), max_seconds=60, prompt=2)


# Le bout en bout, simulé


def test_le_rapport_de_dictee_donne_le_taux_d_erreur_par_voix_sans_contenu(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cases = [
        _case("deux cent cinquante grammes de farine", [{"aliment": "farine"}], 1, "voix-a"),
        _case("un litre de lait entier", [{"aliment": "lait", "quantite": "un litre"}], 2, "voix-b"),
    ]
    jeu = tmp_path / "dictee.v1.jsonl"
    jeu.write_text("\n".join(case.model_dump_json() for case in cases) + "\n", encoding="utf-8")
    donnees = tmp_path / "donnees"
    media = _media(donnees / "dictee", cases)
    rapports = tmp_path / "rapports"

    code = main(
        [
            *("--jeu", str(jeu), "--maillon", DICTATION_LINK, "--simule"),
            *("--donnees", str(donnees), "--rapports", str(rapports)),
            *("--baselines", str(tmp_path / "absente.md")),
        ],
        {},
    )

    assert code == 0, capsys.readouterr().err
    (report,) = rapports.glob("*.json")
    text = report.read_text(encoding="utf-8")
    for forbidden in ("farine", "lait", "grammes"):
        assert forbidden not in text
    content = json.loads(text)
    assert content["tache"] == "transcrire"
    assert content["medias"] == media.sha256
    erreurs = content["passes"][0]["erreurs"]
    assert erreurs["voix-a"]["mots"] == {"erreurs": 0, "total": 4, "taux": 0.0}
    assert erreurs["ensemble"]["mots"] == {"erreurs": 0, "total": 9, "taux": 0.0}


def test_un_jeu_de_dictee_sans_ses_sons_ne_part_pas(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    jeu = tmp_path / "dictee.v1.jsonl"
    jeu.write_text(_case("du lait", [{"aliment": "lait"}]).model_dump_json() + "\n", encoding="utf-8")

    code = main(
        [
            *("--jeu", str(jeu), "--maillon", DICTATION_LINK, "--simule"),
            *("--donnees", str(tmp_path / "donnees"), "--rapports", str(tmp_path / "rapports")),
        ],
        {},
    )

    assert code == 2
    error = capsys.readouterr().err
    assert "1 fichier(s) absent(s)" in error
    assert "fabriquer" in error
    assert not (tmp_path / "rapports").exists()
