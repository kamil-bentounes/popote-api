"""Le choix de la voix de Popote (plan socle 0.6, J3) : le filtre automatique, la page d'écoute à l'aveugle et
son dépouillement.

Aucun appel ne part : les voix et les auditeurs sont des modèles simulés.
"""

import asyncio
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import get_args

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "ops"))

import ia_ecoute_voix as ecoute

from popote_api.ia.adaptateurs.base import SimulatedModel, SpeechCutError, TransientError, Usage, reply
from popote_api.ia.config import ProviderTier
from popote_api.ia.evals.jeux import DatasetError
from popote_api.ia.evals.sujets import Tally
from popote_api.ia.evals.voix import (
    BALLOT_MARK,
    Ballot,
    BallotError,
    Key,
    Listener,
    Phrase,
    Platform,
    Spoken,
    VoiceVerdict,
    hear_phrase,
    load_phrases,
    quantities,
    read_ballots,
    tally,
)
from popote_api.ia.llm_config import ChainEntry, PrebuiltVoice, load_llm_config

CONFIG = load_llm_config()
GEMINI_EAR, WHISPER_EAR = ecoute.LISTENERS
RIZ = Phrase("resume-midi", "Ce midi, Sam a mangé 250 g de riz et 150 g de poulet, soit environ 650 kcal.")
FOUR = Phrase("conseil-four", "Préchauffe le four à 180 degrés et compte 35 minutes pour le gratin.")
DIT = Usage(input_tokens=30, output_tokens=200)
# Presque le pire cas de `parler` : après une phrase, la suivante ne tient plus dans le budget.
DIT_CHER = Usage(input_tokens=30, output_tokens=1500)
ENTENDU = Usage(audio_seconds=5)


def _voice(verdicts: list[tuple[Phrase, list[str] | None]]) -> VoiceVerdict:
    return VoiceVerdict(ecoute.LITE, "Kore", tuple(hear_phrase(phrase, heard) for phrase, heard in verdicts))


# Le filtre


def test_le_jeu_voix_dit_ses_nombres() -> None:
    phrases = load_phrases(ecoute.DATASET)

    assert len(phrases) == 10
    assert quantities("un demi-litre de lait et 1 450 kcal") == [("0.5", "l"), ("1450", "kcal")]


def test_un_cas_dont_les_nombres_ecrits_ne_sont_pas_ceux_de_la_phrase_est_refuse(tmp_path: Path) -> None:
    case = {
        "id": "x",
        "tranche": "conseil",
        "entree": {"texte": "Compte 35 minutes."},
        "attendu": {"nombres": ["3"]},
    }
    path = tmp_path / "voix.v1.jsonl"
    path.write_text(json.dumps(case) + "\n", encoding="utf-8")

    with pytest.raises(DatasetError, match="nombres"):
        load_phrases(path)


def test_une_voix_entendue_juste_passe() -> None:
    assert _voice(
        [
            (RIZ, [RIZ.text, RIZ.text]),
            (
                FOUR,
                [
                    "préchauffe le four à cent quatre-vingts degrés et "
                    "compte trente-cinq minutes pour le gratin"
                ],
            ),
        ]
    ).passes


def test_le_filtre_refuse_une_voix_au_dela_de_3_pour_cent_de_mots_faux() -> None:
    # Deux mots faux sur les 30 des deux phrases : 6,7 %, les nombres justes.
    verdict = _voice([(RIZ, [RIZ.text.replace("Sam a mangé", "ça a mangeait")]), (FOUR, [FOUR.text])])

    assert verdict.word_error_rate > ecoute.MAX_WORD_ERROR_RATE
    assert not verdict.passes


def test_le_filtre_refuse_une_voix_qui_dit_mal_un_nombre() -> None:
    # Un seul mot faux, mais c'est un nombre.
    heard = RIZ.text.replace("250 g", "25 g")
    verdict = _voice([(RIZ, [heard, heard])])

    assert not verdict.phrases[0].quantities
    assert not verdict.passes


def test_le_filtre_refuse_une_unite_mal_dite() -> None:
    assert not hear_phrase(RIZ, [RIZ.text.replace("150 g", "150 kg")]).quantities


def test_une_erreur_d_un_seul_auditeur_n_est_pas_celle_de_la_voix() -> None:
    verdict = hear_phrase(RIZ, [RIZ.text.replace("250", "25"), RIZ.text])

    assert verdict.quantities
    assert verdict.words == Tally(0, verdict.words.total)


def test_une_phrase_coupee_ou_sans_ecoute_fait_echouer_la_voix() -> None:
    assert hear_phrase(RIZ, None).cut
    assert hear_phrase(RIZ, []).unheard
    assert not _voice([(RIZ, None), (FOUR, [FOUR.text])]).passes
    assert not _voice([(RIZ, []), (FOUR, [FOUR.text])]).passes


def _reserve(task: str, link: str) -> int:
    return ecoute._entry_reserve(CONFIG, task, link)


def _filter(
    model: SimulatedModel, voices: tuple[PrebuiltVoice, ...], budget: int, sounds: Path
) -> ecoute.Filtered:
    clients = {ProviderTier.GEMINI_PAID: model, ProviderTier.GROQ: model}
    return asyncio.run(
        ecoute.run_filter(CONFIG, clients, (RIZ, FOUR), voices, purse=ecoute.Purse(budget), sounds_dir=sounds)
    )


def test_le_filtre_juge_chaque_voix_puis_redit_les_deux_meilleures_avec_flash(tmp_path: Path) -> None:
    mal_dit = RIZ.text.replace("250 g", "25 g")
    model = SimulatedModel(
        {
            # Achird, Kore, Sulafat : deux phrases chacune.
            ecoute.LITE: [reply("son", DIT)] * 6,
            ecoute.FLASH: [reply("son", DIT)] * 4,
            GEMINI_EAR: [
                *(
                    reply(text, ENTENDU)
                    for text in (mal_dit, FOUR.text, "bruit", "bruit", RIZ.text, FOUR.text)
                ),
                *[reply("bruit", ENTENDU)] * 4,
            ],
            WHISPER_EAR: [
                *(reply(text) for text in (mal_dit, FOUR.text, RIZ.text, FOUR.text, RIZ.text, FOUR.text)),
                *(reply(text) for text in (RIZ.text, FOUR.text, RIZ.text, FOUR.text)),
            ],
        }
    )

    filtered = _filter(model, ("Achird", "Kore", "Sulafat"), 1_000_000, tmp_path)

    assert [(verdict.link, verdict.voice, verdict.passes) for verdict in filtered.verdicts] == [
        (ecoute.LITE, "Achird", False),
        (ecoute.LITE, "Kore", True),
        (ecoute.LITE, "Sulafat", True),
        (ecoute.FLASH, "Kore", True),
        (ecoute.FLASH, "Sulafat", True),
    ]
    assert [call.voice for call in model.sent if call.link == ecoute.FLASH] == [
        "Kore",
        "Kore",
        "Sulafat",
        "Sulafat",
    ]
    assert [(verdict.link, verdict.voice) for verdict in ecoute.to_hear(filtered)] == [
        (ecoute.LITE, "Kore"),
        (ecoute.LITE, "Sulafat"),
        (ecoute.FLASH, "Kore"),
    ]
    assert (tmp_path / filtered.sounds[ecoute.LITE, "Kore"]["resume-midi"]).read_bytes()[:4] == b"RIFF"


def test_une_synthese_coupee_ne_part_pas_a_l_ecoute(tmp_path: Path) -> None:
    model = SimulatedModel(
        {
            ecoute.LITE: [SpeechCutError(), reply("son", DIT)],
            GEMINI_EAR: [TransientError()],
            WHISPER_EAR: [reply(FOUR.text)],
        }
    )

    filtered = _filter(model, ("Kore",), 1_000_000, tmp_path)

    riz, four = filtered.verdicts[0].phrases
    assert riz.cut
    assert four.passes
    assert not filtered.verdicts[0].passes
    assert len([call for call in model.sent if call.link in ecoute.LISTENERS]) == 2


def test_le_filtre_s_arrete_au_plafond_sans_juger_la_voix_inachevee(tmp_path: Path) -> None:
    # De quoi dire et faire entendre une phrase, pas la seconde.
    budget = _reserve("parler", ecoute.LITE) + _reserve("transcrire", GEMINI_EAR) + 1
    model = SimulatedModel(
        {
            ecoute.LITE: [reply("son", DIT_CHER)] * 2,
            GEMINI_EAR: [reply(RIZ.text, ENTENDU)],
            WHISPER_EAR: [reply(RIZ.text)],
        }
    )

    filtered = _filter(model, ("Kore",), budget, tmp_path)

    assert filtered.capped
    assert filtered.verdicts == []
    assert len([call for call in model.sent if call.link == ecoute.LITE]) == 1


def test_le_filtre_refuse_de_partir_sans_passe_reelle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ecoute.REAL_RUN, raising=False)

    assert ecoute.main(["filtre", "--budget-usd", "1"]) == 2


@pytest.mark.parametrize(
    "budget", [[], ["--budget-usd", "0"], ["--budget-usd", "1.5"], ["--budget-usd", "nan"]]
)
def test_le_filtre_refuse_de_partir_sans_budget_borne(
    monkeypatch: pytest.MonkeyPatch, budget: list[str]
) -> None:
    monkeypatch.setenv(ecoute.REAL_RUN, "1")

    with pytest.raises(SystemExit) as stopped:
        ecoute.main(["filtre", *budget])
    assert stopped.value.code == 2


def test_une_voix_hors_du_catalogue_est_refusee() -> None:
    with pytest.raises(SystemExit):
        ecoute.main(["filtre", "--budget-usd", "1", "--voix", "Kore,voice_abc"])


# La page


def _record(sounds: Path) -> ecoute.Record:
    candidates = []
    for link, voice in ((ecoute.LITE, "Kore"), (ecoute.LITE, "Sulafat"), (ecoute.FLASH, "Kore")):
        names = {}
        for phrase in (RIZ, FOUR):
            name = f"{link.split('/')[1]}-{voice.lower()}-{phrase.id}.wav"
            (sounds / name).write_bytes(ecoute.wav_of(b"\x00\x01" * 240))
            names[phrase.id] = name
        candidates.append(ecoute.Heard(link=link, voice=voice, sons=names))
    return ecoute.Record(phrases={RIZ.id: RIZ.text, FOUR.id: FOUR.text}, a_ecouter=tuple(candidates))


def test_la_page_publiee_ne_nomme_aucune_voix_ni_aucun_modele(tmp_path: Path) -> None:
    sounds, out = tmp_path / "sons", tmp_path / "page"
    sounds.mkdir()

    key_path = ecoute.build_pages(_record(sounds), sounds, out)

    published = [path for path in out.rglob("*") if path.is_file()]
    names = [*get_args(PrebuiltVoice), "gemini", "flash", "tts", "whisper", "google", "groq"]
    pattern = re.compile("|".join(re.escape(name) for name in names), re.IGNORECASE)
    leaks = [
        str(path.relative_to(out))
        for path in published
        if pattern.search(str(path.relative_to(out)))
        or pattern.search(path.read_bytes().decode("utf-8", errors="replace"))
    ]
    assert leaks == []
    assert {path.name for path in published} >= {"ecoute.html", "ecoute.js", "ecoute.json"}
    assert not key_path.resolve().is_relative_to(out.resolve())
    key = Key.model_validate_json(key_path.read_text(encoding="utf-8"))
    manifest = json.loads((out / "ecoute.json").read_text(encoding="utf-8"))
    assert manifest["tirage"] == key.tirage
    assert {candidate["code"] for candidate in manifest["candidats"]} == set(key.candidats)
    assert [candidate.get("appareil") for candidate in manifest["candidats"]].count(True) == 1
    assert len(list((out / "sons").iterdir())) == 6


def test_la_page_refuse_une_sortie_qui_publierait_la_cle(tmp_path: Path) -> None:
    sounds = tmp_path / "sons"
    sounds.mkdir()

    with pytest.raises(ecoute.StartRefusedError, match="clé"):  # la sortie contient les sons
        ecoute.build_pages(_record(sounds), sounds, tmp_path)


def test_la_page_et_le_depouillement_parlent_le_meme_bloc() -> None:
    page = (ecoute.ROOT / "evals" / "ia" / "voix" / "ecoute.js").read_text(encoding="utf-8")

    assert f"'{BALLOT_MARK}'" in page
    for listener in Listener:
        assert f"'{listener.value}'" in page
    for platform in Platform:
        assert f"'{platform.value}'" in page


# Le dépouillement

KORE, SULAFAT = Spoken(link=ecoute.LITE, voice="Kore"), Spoken(link=ecoute.LITE, voice="Sulafat")
KEY = Key(
    tirage="a1b2c3d4",
    phrases=("p1", "p2", "p3"),
    candidats={"aaa111": KORE, "bbb222": SULAFAT, "ccc333": None},
)


def _ballot(
    listener: Listener, *codes: str, draw: str = "a1b2c3d4", platform: Platform = Platform.IOS
) -> Ballot:
    choices = dict(zip(("p1", "p2", "p3"), codes, strict=True))
    return Ballot(version=1, tirage=draw, auditeur=listener, plateforme=platform, choix=choices)


def test_la_voix_retenue_est_celle_que_les_deux_personnes_preferent() -> None:
    outcome = tally(
        KEY,
        [
            _ballot(Listener.OWNER, "aaa111", "aaa111", "bbb222"),
            _ballot(Listener.SECOND, "aaa111", "ccc333", "aaa111", platform=Platform.ANDROID),
        ],
    )

    assert outcome.retained == KORE


@pytest.mark.parametrize(
    "second",
    [
        ("bbb222", "bbb222", "aaa111"),  # pas la même voix
        ("aaa111", "bbb222", "ccc333"),  # égalité : aucune préférée
    ],
)
def test_sans_accord_la_voix_de_l_appareil_reste(second: tuple[str, ...]) -> None:
    outcome = tally(
        KEY, [_ballot(Listener.OWNER, "aaa111", "aaa111", "bbb222"), _ballot(Listener.SECOND, *second)]
    )

    assert outcome.retained is None


def test_quand_l_appareil_gagne_ou_qu_une_personne_manque_la_voix_de_l_appareil_reste() -> None:
    device = [_ballot(listener, "ccc333", "ccc333", "aaa111") for listener in Listener]

    assert tally(KEY, device).retained is None
    assert tally(KEY, [_ballot(Listener.OWNER, "aaa111", "aaa111", "aaa111")]).retained is None


@pytest.mark.parametrize(
    ("ballots", "reason"),
    [
        ([_ballot(Listener.OWNER, "aaa111", "aaa111", "aaa111", draw="ffff0000")], "tirage"),
        ([_ballot(Listener.OWNER, "aaa111", "aaa111", "aaa111")] * 2, "deux blocs"),
        ([_ballot(Listener.OWNER, "aaa111", "aaa111", "ddd444")], "inconnu"),
    ],
)
def test_un_bloc_douteux_est_refuse(ballots: list[Ballot], reason: str) -> None:
    with pytest.raises(BallotError, match=reason):
        tally(KEY, ballots)


def test_un_bloc_qui_oublie_une_phrase_est_refuse() -> None:
    partial = Ballot(
        version=1, tirage="a1b2c3d4", auditeur=Listener.OWNER, plateforme=Platform.IOS, choix={"p1": "aaa111"}
    )

    with pytest.raises(BallotError, match="chaque phrase"):
        tally(KEY, [partial])


def test_les_blocs_se_lisent_dans_un_texte_colle() -> None:
    block = BALLOT_MARK + _ballot(Listener.OWNER, "aaa111", "aaa111", "bbb222").model_dump_json()

    assert len(read_ballots(f"Voilà mon résultat :\n> {block}\nBonne soirée")) == 1
    with pytest.raises(BallotError):
        read_ballots(BALLOT_MARK + "{pas du json")


def test_le_resultat_ecrit_le_rapport_et_la_ligne_de_la_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ecoute, "today", lambda: date(2026, 12, 20))
    key_path, votes = tmp_path / "cle.json", tmp_path / "votes.txt"
    key_path.write_text(KEY.model_dump_json(), encoding="utf-8")
    votes.write_text(
        "\n".join(
            BALLOT_MARK + _ballot(listener, "bbb222", "bbb222", "aaa111").model_dump_json()
            for listener in Listener
        ),
        encoding="utf-8",
    )

    code = ecoute.main(
        ["resultat", "--cle", str(key_path), "--votes", str(votes), "--report-dir", str(tmp_path)]
    )

    assert code == 0
    report = (tmp_path / "voix-ecoute-2026-12-20.md").read_text(encoding="utf-8")
    assert "Voix retenue : Sulafat" in report
    assert "même type de téléphone" in report
    line = capsys.readouterr().out.strip().splitlines()[-1]
    entry = ChainEntry.model_validate(yaml.safe_load(line)[0])
    assert entry.voice == "Sulafat"
    assert entry.admission is not None
    assert entry.admission.date == date(2026, 12, 20)
