"""La fabrique du jeu `dictee` (plan des évaluations, § 2 et I15d) : le bruit tombe au rapport signal sur
bruit voulu, chaque clip se lit comme une dictée, les voix et les niveaux se répartissent sans biais, la
synthèse payante ne part qu'autorisée et sous plafond, et chaque voix et chaque bruit a sa licence."""

import asyncio
import math
import random
import sys
from collections import Counter
from pathlib import Path
from typing import Final

import pytest

from popote_api.ia.adaptateurs.base import SimulatedModel, SpeechCutError, Usage, reply
from popote_api.ia.evals.audio import Dictation
from popote_api.ia.evals.jeux import Media, load_dataset
from popote_api.ia.llm_config import load_llm_config
from popote_api.ia.transcription import read_dictation

ROOT: Final = Path(__file__).parents[3]
sys.path.insert(0, str(ROOT / "evals" / "ia" / "fabrique"))

import bruit  # noqa: E402
import synthese  # noqa: E402
from phrases_dictees import PHRASES, Phrase  # noqa: E402

ATTRIBUTIONS: Final = ROOT / "evals" / "ia" / "ATTRIBUTIONS.md"
RATE: Final = 16_000


def _speech(seconds: float = 1.5) -> list[float]:
    """Une voix de synthèse sommaire : des harmoniques sous une enveloppe de syllabes, avec ses silences."""
    return [
        max(0.0, math.sin(2 * math.pi * 4 * index / RATE))
        * sum(math.sin(2 * math.pi * 140 * harmonic * index / RATE) / harmonic for harmonic in (1, 2, 3))
        for index in range(round(seconds * RATE))
    ]


def _speech_wav(seconds: float = 1.5) -> bytes:
    return bruit.wav_bytes(RATE, [round(sample * 8000) for sample in _speech(seconds)])


# Le bruit


@pytest.mark.parametrize("snr", bruit.SNR_LEVELS)
@pytest.mark.parametrize("kind", bruit.NOISES)
def test_le_rapport_signal_sur_bruit_mesure_est_le_nominal_a_un_db_pres(kind: str, snr: int) -> None:
    speech = _speech()
    lead = round(bruit.LEAD_SECONDS * RATE)
    noise = bruit.kitchen_noise(kind, RATE, len(speech) + 2 * lead, random.Random(kind))
    # Le même bruit retourné : la demi-somme des deux clips est la voix seule, la demi-différence le bruit.
    plus = bruit.mix(speech, noise, snr, lead)
    minus = bruit.mix(speech, [-sample for sample in noise], snr, lead)
    voice = [(left + right) / 2 for left, right in zip(plus, minus, strict=True)]
    heard = [(left - right) / 2 for left, right in zip(plus, minus, strict=True)]

    measured = 10 * math.log10(bruit.power(voice[lead : lead + len(speech)]) / bruit.power(heard))

    assert measured == pytest.approx(snr, abs=1)
    assert max(map(abs, plus)) <= 32767


def test_la_meme_graine_rend_le_meme_bruit_et_une_autre_un_autre() -> None:
    def noise(seed: str) -> list[float]:
        return bruit.kitchen_noise("couverts", RATE, RATE, random.Random(seed))

    assert noise("a") == noise("a")
    assert noise("a") != noise("b")


def test_une_voix_muette_ou_un_bruit_trop_court_est_refuse() -> None:
    noise = bruit.kitchen_noise("eau", RATE, RATE, random.Random(1))

    with pytest.raises(ValueError, match="muet"):
        bruit.mix([0.0] * 100, noise, 10, 0)
    with pytest.raises(ValueError, match="couvrir"):
        bruit.mix(_speech(0.9), noise, 10, RATE // 5)


# Les clips


def test_chaque_phrase_est_dite_par_trois_voix_a_chaque_niveau_et_sous_chaque_bruit() -> None:
    made = synthese.clips()
    by_phrase: dict[str, list[synthese.Clip]] = {}
    for clip in made:
        by_phrase.setdefault(clip.phrase.id, []).append(clip)

    assert len(made) == 180
    assert len({clip.id for clip in made}) == 180
    assert by_phrase.keys() == {phrase.id for phrase in PHRASES}
    for said in by_phrase.values():
        assert len({clip.voice for clip in said}) == 3
        assert sorted(clip.snr for clip in said) == sorted(bruit.SNR_LEVELS)
        assert {clip.noise for clip in said} == set(bruit.NOISES)
    assert set(Counter(clip.voice for clip in made).values()) == {45}
    assert set(Counter((clip.voice, clip.snr) for clip in made).values()) == {15}
    assert set(Counter(clip.noise for clip in made).values()) == {60}


def test_le_jeu_commis_est_celui_que_la_fabrique_rend() -> None:
    committed = ROOT / "evals" / "ia" / "jeux" / "dictee.v1.jsonl"

    assert committed.read_text(encoding="utf-8") == synthese.dataset(synthese.clips())
    assert load_dataset(committed).name == "dictee"


def test_melanger_bruite_chaque_voix_dite_et_nomme_les_clips_sans_voix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    piper = next(clip for clip in synthese.clips() if clip.voice == "piper_siwis")
    gemini = next(clip for clip in synthese.clips() if clip.voice == "gemini_kore")
    monkeypatch.setattr(synthese, "clips", lambda: (piper, gemini))
    root = tmp_path / "dictee"
    speech = synthese.speech_path(root, piper.voice, piper.phrase)
    speech.parent.mkdir(parents=True)
    speech.write_bytes(_speech_wav())
    jeu = tmp_path / "dictee.v1.jsonl"

    code = synthese.main(["melanger", "--donnees", str(root), "--jeu", str(jeu)])
    first = (root / piper.file).read_bytes()
    synthese.main(["melanger", "--donnees", str(root)])

    assert code == 1
    assert gemini.id in capsys.readouterr().err
    assert not (root / gemini.file).exists()
    assert (root / piper.file).read_bytes() == first
    assert read_dictation(first, 60).seconds == pytest.approx(1.5 + 2 * bruit.LEAD_SECONDS)
    Dictation(Media(root, None), 60).check(piper.case())
    assert jeu.read_text(encoding="utf-8") == synthese.dataset((piper, gemini))


# La synthèse


def test_un_modele_piper_dont_l_empreinte_change_n_est_jamais_lance(tmp_path: Path) -> None:
    voice = next(voice for voice in synthese.VOICES if isinstance(voice, synthese.PiperVoice))
    (tmp_path / f"{voice.model}.onnx").write_bytes(b"un autre modele")

    with pytest.raises(synthese.ModelMismatchError, match="empreinte"):
        synthese.verified_model(voice, tmp_path)


def test_sans_autorisation_gemini_affiche_l_estimation_et_ne_depense_rien(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(*_: object) -> None:
        pytest.fail("aucun client sans autorisation")

    monkeypatch.setattr(synthese, "build_clients", refused)

    code = synthese.main(["gemini", "--donnees", str(tmp_path), "--budget-usd", "1"], environ={})

    out, err = capsys.readouterr()
    assert code == 2
    assert out.startswith("90 phrases à dire")
    assert "Plafond : 1.00 $" in out
    assert "POPOTE_EVAL_REEL=1" in err


@pytest.mark.parametrize("budget", ["0", "1.01", "nan"])
def test_un_budget_hors_de_zero_a_un_dollar_est_refuse(tmp_path: Path, budget: str) -> None:
    with pytest.raises(SystemExit):
        synthese.main(["gemini", "--donnees", str(tmp_path), "--budget-usd", budget], environ={})


def _pending(tmp_path: Path, count: int) -> list[tuple[synthese.GeminiVoice, Phrase, Path]]:
    voice = next(voice for voice in synthese.VOICES if isinstance(voice, synthese.GeminiVoice))
    return [(voice, phrase, tmp_path / f"{phrase.id}.wav") for phrase in PHRASES[:count]]


def test_gemini_s_arrete_avant_le_plafond_et_n_ecrit_que_les_phrases_dites(tmp_path: Path) -> None:
    config = load_llm_config()
    reserve = synthese.gemini_reserve(config)
    said = reply("sons", Usage(input_tokens=10, output_tokens=100))
    model = SimulatedModel({synthese.GEMINI_LINK: [SpeechCutError(), said, said]})
    # Le premier appel, coupé, compte son pire cas : il reste de quoi en réserver un, pas deux.
    purse = synthese.Purse(2 * reserve)

    count = asyncio.run(synthese.say_with_gemini(model, config, _pending(tmp_path, 3), purse))

    assert count == 1
    assert sorted(path.name for path in tmp_path.iterdir()) == ["p02.wav"]
    assert read_dictation((tmp_path / "p02.wav").read_bytes(), 60).seconds > 0
    assert reserve < purse.spent_microusd <= purse.budget_microusd


# Les licences


def test_chaque_voix_et_chaque_bruit_cite_sa_source() -> None:
    # Les licences de chaque ligne sont contrôlées avec celles des autres jeux (`test_fabrique_images.py`).
    section = ATTRIBUTIONS.read_text(encoding="utf-8").split("\n## dictee\n")[1].split("\n## ")[0]
    sources = [
        *(voice.card for voice in synthese.VOICES if isinstance(voice, synthese.PiperVoice)),
        synthese.GEMINI_SOURCE,
        "evals/ia/fabrique/bruit.py",
        "evals/ia/fabrique/phrases_dictees.py",
    ]

    assert [source for source in sources if f"| {source} |" not in section] == []
