#!/usr/bin/env python3
"""Choisit la voix de Popote (socle 0.6, J3) : filtre automatique, page d'écoute à l'aveugle, dépouillement.

Trois temps, dans l'ordre :
1. `filtre` (payant) : chaque voix candidate (`--voix`, par défaut la liste courte de l'étude, docs/ia.md)
   dit les phrases du jeu `voix` avec `gemini-3.8-flash-lite-tts` ; `gemini-3.5-transcribe` et Whisper
   (`groq/whisper-large-v3`) les ré-écoutent (`popote_api.ia.evals.voix`). Les deux meilleures voix qui
   passent sont redites par `gemini-3.8-flash-tts`. Les sons vont dans `evals/ia/donnees/voix/<date>/`
   (`--sons`, jamais commis), avec `filtre.json` ; le rapport dans `evals/ia/rapports/voix-filtre-<date>.md`.
2. `pages` (gratuit) : le dossier à publier (`--sortie`) : `ecoute.html` et les sons des candidats retenus
   par le filtre (deux voix de `flash-lite`, une de `flash`) plus la voix de l'appareil, sous des codes
   tirés au hasard. La clé (code → voix) s'écrit à côté de `filtre.json`, jamais dans le dossier publié :
   la page ne peut nommer aucune voix ni aucun modèle.
3. `resultat` (gratuit) : lit les blocs « POPOTE-ECOUTE v1 » copiés depuis la page par les deux personnes du
   foyer (`--votes`, un fichier hors dépôt), écrit `evals/ia/rapports/voix-ecoute-<date>.md` et dit la ligne
   de `llm-config.yaml` à écrire, ou que la voix de l'appareil reste.

Le filtre refuse de démarrer sans `POPOTE_EVAL_REEL=1` et sans `--budget-usd` (1 $ au plus ; la passe par
défaut coûte de l'ordre de 0,30 $). Avant chaque appel, son pire cas est réservé : la passe s'arrête au
plafond plutôt que de le dépasser, et une voix inachevée n'est pas jugée. Un appel en échec compte son pire
cas.

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a
    POPOTE_EVAL_REEL=1 uv run python ops/ia_ecoute_voix.py filtre --budget-usd 1
    uv run python ops/ia_ecoute_voix.py pages --filtre evals/ia/donnees/voix/<date>/filtre.json \\
        --sortie /tmp/popote-ecoute
    npx wrangler pages deploy /tmp/popote-ecoute --project-name popote-ecoute-voix
    uv run python ops/ia_ecoute_voix.py resultat --cle evals/ia/donnees/voix/<date>/cle-<tirage>.json \\
        --votes ~/votes-voix.txt

Codes de sortie : 0 fait ; 1 rien à écouter (aucune voix ne passe) ou blocs de votes refusés ; 2 refus d'un
garde-fou, avant tout appel payant.
"""

import argparse
import asyncio
import hashlib
import io
import json
import math
import os
import secrets
import shutil
import sys
import wave
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Final, get_args

from pydantic import BaseModel, ConfigDict, ValidationError

from popote_api.ia.adaptateurs.base import (
    AudioChunk,
    Call,
    Message,
    ModelClient,
    ModelError,
    Result,
    Role,
    Text,
    TranscriptionCall,
)
from popote_api.ia.assistant import build_clients, close_clients
from popote_api.ia.config import AiSettings, ProviderTier
from popote_api.ia.evals.jeux import DatasetError
from popote_api.ia.evals.voix import (
    MAX_WORD_ERROR_RATE,
    BallotError,
    Key,
    Listener,
    Outcome,
    Phrase,
    PhraseVerdict,
    Spoken,
    VoiceVerdict,
    hear_phrase,
    load_phrases,
    ranked,
    read_ballots,
    tally,
)
from popote_api.ia.llm_config import LlmConfig, PrebuiltVoice, load_llm_config, model_id_of, tier_of
from popote_api.ia.prix import call_cost_microusd, worst_case_microusd
from popote_api.ia.transcription import WAV_MIME_TYPE

REAL_RUN: Final = "POPOTE_EVAL_REEL"
BUDGET_CAP_USD: Final = 1.0
MICRODOLLARS_PER_DOLLAR: Final = 1_000_000
SPEAK: Final = "parler"
TRANSCRIBE: Final = "transcrire"
LITE: Final = "gemini_payant/gemini-3.8-flash-lite-tts"
FLASH: Final = "gemini_payant/gemini-3.8-flash-tts"
LISTENERS: Final = ("gemini_payant/gemini-3.5-transcribe", "groq/whisper-large-v3")
# Ce que la page fait écouter : deux voix de `flash-lite`, une de `flash` (annexe des évaluations, § 3.3).
LITE_VOICES: Final = 2
FLASH_VOICES: Final = 1
# Les voix de `flash-lite` redites par `flash`, les meilleures : `flash` coûte une fois et demie plus.
FLASH_TRIED: Final = 2
# L'étude du 14/12/2026 (docs/ia.md) : les voix que le catalogue décrit posées et claires.
SHORTLIST: Final[tuple[PrebuiltVoice, ...]] = (
    "Sulafat",
    "Achird",
    "Vindemiatrix",
    "Achernar",
    "Iapetus",
    "Erinome",
    "Despina",
    "Algieba",
    "Callirrhoe",
    "Schedar",
)
SAMPLE_RATE: Final = 24_000
ROOT: Final = Path(__file__).resolve().parents[1]
DATASET: Final = ROOT / "evals" / "ia" / "voix" / "voix.v1.jsonl"
PAGE_FILES: Final = (
    ROOT / "evals" / "ia" / "voix" / "ecoute.html",
    ROOT / "evals" / "ia" / "voix" / "ecoute.js",
)
SOUNDS_DIR: Final = ROOT / "evals" / "ia" / "donnees" / "voix"
REPORT_DIR: Final = ROOT / "evals" / "ia" / "rapports"
RECORD: Final = "filtre.json"


class StartRefusedError(Exception):
    pass


class _OutOfBudgetError(Exception):
    """Le pire cas de l'appel suivant dépasserait le budget."""


@dataclass
class Purse:
    budget_microusd: int
    spent_microusd: int = 0

    def reserve(self, amount: int) -> None:
        if self.spent_microusd + amount > self.budget_microusd:
            raise _OutOfBudgetError


@dataclass
class Filtered:
    verdicts: list[VoiceVerdict] = field(default_factory=list)
    # Pour chaque voix jugée, le fichier du son de chaque phrase dite.
    sounds: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)
    capped: bool = False


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Heard(_Closed):
    link: str
    voice: PrebuiltVoice
    sons: dict[str, str]


class Record(_Closed):
    """Ce que le filtre laisse à `pages` : les phrases et les voix à faire écouter, avec leurs sons."""

    phrases: dict[str, str]
    a_ecouter: tuple[Heard, ...]


def _entry_reserve(config: LlmConfig, task: str, link: str) -> int:
    entry = next(entry for entry in config.chains[task] if entry.link == link)
    return worst_case_microusd(config, task, entry)


async def _speak(
    client: ModelClient, config: LlmConfig, link: str, voice: PrebuiltVoice, text: str, purse: Purse
) -> bytes | None:
    """Le son de la phrase, `None` si la voix ne l'a pas dite en entier."""
    reserve = _entry_reserve(config, SPEAK, link)
    purse.reserve(reserve)
    task = config.tasks[SPEAK]
    call = Call(
        link=link,
        system="",
        messages=(Message(Role.USER, (Text(text),)),),
        max_output_tokens=task.max_output_tokens,
        timeout_seconds=task.timeout_seconds,
        voice=voice,
    )
    pcm = bytearray()
    result: Result | None = None
    try:
        async for event in client.speak(call):
            if isinstance(event, AudioChunk):
                pcm += event.pcm
            else:
                result = event
    except ModelError:
        purse.spent_microusd += reserve
        return None
    purse.spent_microusd += (
        reserve if result is None else call_cost_microusd(config.links[link], result.usage)
    )
    return bytes(pcm) or None


async def _transcribe(
    client: ModelClient, config: LlmConfig, link: str, wav: bytes, purse: Purse
) -> str | None:
    reserve = _entry_reserve(config, TRANSCRIBE, link)
    purse.reserve(reserve)
    call = TranscriptionCall(link, wav, WAV_MIME_TYPE, config.tasks[TRANSCRIBE].timeout_seconds)
    try:
        result = await client.transcribe(call)
    except ModelError:
        purse.spent_microusd += reserve
        return None
    purse.spent_microusd += call_cost_microusd(config.links[link], result.usage)
    return result.text


def wav_of(pcm: bytes) -> bytes:
    """PCM 16 bits, 24 kHz, mono (`AudioChunk`) dans l'enveloppe que les modèles de dictée lisent."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(SAMPLE_RATE)
        sound.writeframes(pcm)
    return buffer.getvalue()


async def _judge_voice(
    clients: Mapping[ProviderTier, ModelClient],
    config: LlmConfig,
    link: str,
    voice: PrebuiltVoice,
    phrases: Sequence[Phrase],
    purse: Purse,
    sounds_dir: Path,
) -> tuple[VoiceVerdict, dict[str, str]]:
    verdicts: list[PhraseVerdict] = []
    sounds: dict[str, str] = {}
    for phrase in phrases:
        pcm = await _speak(clients[ProviderTier(tier_of(link))], config, link, voice, phrase.text, purse)
        if pcm is None:
            verdicts.append(hear_phrase(phrase, None))
            continue
        wav = wav_of(pcm)
        name = f"{model_id_of(link)}-{voice.lower()}-{phrase.id}.wav"
        (sounds_dir / name).write_bytes(wav)
        sounds[phrase.id] = name
        heard = [
            text
            for listener in LISTENERS
            if (
                text := await _transcribe(
                    clients[ProviderTier(tier_of(listener))], config, listener, wav, purse
                )
            )
            is not None
        ]
        verdicts.append(hear_phrase(phrase, heard))
    return VoiceVerdict(link, voice, tuple(verdicts)), sounds


async def run_filter(
    config: LlmConfig,
    clients: Mapping[ProviderTier, ModelClient],
    phrases: Sequence[Phrase],
    voices: Sequence[PrebuiltVoice],
    *,
    purse: Purse,
    sounds_dir: Path,
) -> Filtered:
    filtered = Filtered()

    async def judge(link: str, voice: PrebuiltVoice) -> None:
        verdict, sounds = await _judge_voice(clients, config, link, voice, phrases, purse, sounds_dir)
        filtered.verdicts.append(verdict)
        filtered.sounds[link, voice] = sounds

    try:
        for voice in voices:
            await judge(LITE, voice)
        for best in ranked(filtered.verdicts)[:FLASH_TRIED]:
            await judge(FLASH, best.voice)
    except _OutOfBudgetError:
        filtered.capped = True
    return filtered


def to_hear(filtered: Filtered) -> tuple[VoiceVerdict, ...]:
    best = ranked(filtered.verdicts)
    return (
        *[verdict for verdict in best if verdict.link == LITE][:LITE_VOICES],
        *[verdict for verdict in best if verdict.link == FLASH][:FLASH_VOICES],
    )


def _percent(value: float) -> str:
    return f"{value * 100:.1f} %".replace(".", ",")


def _dollars(microusd: int) -> str:
    return f"{microusd / MICRODOLLARS_PER_DOLLAR:.4f} $".replace(".", ",")


def filter_report(
    filtered: Filtered, purse: Purse, phrases: Sequence[Phrase], dataset_sha: str, day: date
) -> str:
    rows = []
    for verdict in filtered.verdicts:
        phrases_heard = verdict.phrases
        errors = sum(phrase.words.errors for phrase in phrases_heard)
        total = sum(phrase.words.total for phrase in phrases_heard)
        cells = (
            verdict.link,
            verdict.voice,
            f"{errors}/{total}",
            _percent(float(verdict.word_error_rate)),
            f"{sum(phrase.quantities for phrase in phrases_heard)}/{len(phrases_heard)}",
            str(sum(phrase.cut for phrase in phrases_heard)),
            str(sum(phrase.unheard for phrase in phrases_heard)),
            "passe" if verdict.passes else "refusée",
        )
        rows.append(f"| {' | '.join(cells)} |")
    heard = to_hear(filtered)
    listening = (
        [f"À l'écoute (avec la voix de l'appareil) : {', '.join(f'{v.voice} ({v.link})' for v in heard)}."]
        if heard
        else ["Aucune voix ne passe : la voix de l'appareil reste, il n'y a rien à écouter."]
    )
    capped = (
        [
            "",
            "Plafond atteint : le pire cas de l'appel suivant aurait dépassé le budget ; la voix en "
            "cours n'est pas jugée.",
        ]
        if filtered.capped
        else []
    )
    return "\n".join(
        [
            f"# Filtre des voix de Popote, {day:%d/%m/%Y}",
            "",
            f"Jeu `voix` v1 ({len(phrases)} phrases, sha256 `{dataset_sha}`), dit par chaque voix et "
            f"ré-écouté par {' et '.join(f'`{link}`' for link in LISTENERS)} (`ops/ia_ecoute_voix.py "
            "filtre`). Une phrase garde la meilleure des deux écoutes. Une voix passe si son taux d'erreur "
            f"de mots est d'au plus {_percent(float(MAX_WORD_ERROR_RATE))}, si chaque nombre est entendu "
            "avec son unité et si aucune phrase n'est coupée ni restée sans écoute.",
            f"Budget {_dollars(purse.budget_microusd)}, dépensé {_dollars(purse.spent_microusd)}.",
            *capped,
            "",
            "| Maillon | Voix | Mots faux | Taux | Nombres justes | Coupées | Sans écoute | Verdict |",
            "|---|---|---|---|---|---|---|---|",
            *rows,
            "",
            *listening,
            "",
        ]
    )


def record_of(filtered: Filtered, phrases: Sequence[Phrase]) -> Record:
    return Record(
        phrases={phrase.id: phrase.text for phrase in phrases},
        a_ecouter=tuple(
            Heard(link=verdict.link, voice=verdict.voice, sons=filtered.sounds[verdict.link, verdict.voice])
            for verdict in to_hear(filtered)
        ),
    )


def _code(taken: set[str], size: int) -> str:
    while (code := secrets.token_hex(size)) in taken:
        pass
    taken.add(code)
    return code


def build_pages(record: Record, sounds_dir: Path, out: Path) -> Path:
    """Écrit le dossier à publier et rend le chemin de la clé, écrite à côté des sons, hors du dossier."""
    # Une sortie vide ne peut pas contenir les sons, ni donc la clé écrite à côté d'eux.
    if out.exists() and any(out.iterdir()):
        raise StartRefusedError(f"{out} n'est pas vide : la clé ou d'anciens sons y seraient publiés")
    taken: set[str] = set()
    draw = _code(taken, 4)
    key_path = sounds_dir / f"cle-{draw}.json"
    (out / "sons").mkdir(parents=True)
    candidates: list[dict[str, object]] = []
    key: dict[str, Spoken | None] = {}
    for heard in record.a_ecouter:
        code = _code(taken, 3)
        key[code] = Spoken(link=heard.link, voice=heard.voice)
        published = {}
        for phrase, name in heard.sons.items():
            file = f"sons/{_code(taken, 8)}.wav"
            shutil.copyfile(sounds_dir / name, out / file)
            published[phrase] = file
        candidates.append({"code": code, "sons": published})
    device = _code(taken, 3)
    key[device] = None
    candidates.append({"code": device, "appareil": True})
    secrets.SystemRandom().shuffle(candidates)
    manifest = {
        "version": 1,
        "tirage": draw,
        "phrases": [{"id": phrase, "texte": text} for phrase, text in record.phrases.items()],
        "candidats": candidates,
    }
    (out / "ecoute.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    for page in PAGE_FILES:
        shutil.copyfile(page, out / page.name)
    key_path.write_text(
        Key(tirage=draw, phrases=tuple(record.phrases), candidats=key).model_dump_json(indent=1),
        encoding="utf-8",
    )
    return key_path


def _name(key: Key, code: str | None) -> str:
    if code is None:
        return "aucune (égalité)"
    spoken = key.candidats[code]
    return "la voix de l'appareil" if spoken is None else f"{spoken.voice} ({spoken.link})"


def _decision(outcome: Outcome) -> str:
    if outcome.retained is not None:
        retained = outcome.retained
        return f"Voix retenue : {retained.voice} sur `{retained.link}`, la préférée des deux personnes."
    if missing := [listener.value for listener in Listener if listener not in outcome.ballots]:
        reason = f"écoute incomplète (manque : {', '.join(missing)})"
    elif None in outcome.favorites.values():
        reason = "une personne n'a pas de voix préférée (égalité)"
    elif len(set(outcome.favorites.values())) > 1:
        reason = "les deux personnes ne préfèrent pas la même voix"
    else:
        reason = "la voix de l'appareil est la préférée des deux personnes"
    return f"La voix de l'appareil reste : {reason}. `llm-config.yaml` ne change pas."


def listening_report(key: Key, outcome: Outcome, day: date) -> str:
    listeners = [listener for listener in Listener if listener in outcome.ballots]
    people = [
        f"| {listener.value} | {outcome.ballots[listener].plateforme.value} "
        f"| {_name(key, outcome.favorites[listener])} |"
        for listener in listeners
    ]
    choices = [
        f"| {phrase} | "
        + " | ".join(_name(key, outcome.ballots[listener].choix[phrase]) for listener in listeners)
        + " |"
        for phrase in key.phrases
    ]
    platforms = {outcome.ballots[listener].plateforme for listener in listeners}
    same_phone = (
        ["", "Les deux écoutes viennent du même type de téléphone : la voix n'est pas vérifiée sur l'autre."]
        if len(listeners) == len(Listener) and len(platforms) == 1
        else []
    )
    return "\n".join(
        [
            f"# Écoute à l'aveugle de la voix de Popote, {day:%d/%m/%Y}",
            "",
            f"Tirage `{key.tirage}`, {len(key.phrases)} phrases, {len(key.candidats)} candidats sans nom, "
            "dans un ordre tiré pour chaque phrase (`ops/ia_ecoute_voix.py`). La voix retenue est celle que "
            "les deux personnes préfèrent ; sinon, la voix de l'appareil reste.",
            "",
            "| Personne | Téléphone | Voix préférée |",
            "|---|---|---|",
            *people,
            *same_phone,
            "",
            "| Phrase | " + " | ".join(listener.value for listener in listeners) + " |",
            "|---|" + "---|" * len(listeners),
            *choices,
            "",
            _decision(outcome),
            "",
        ]
    )


def config_line(retained: Spoken, report_sha: str, day: date) -> str:
    return (
        f"- {{link: {retained.link}, voice: {retained.voice}, "
        f"admission: {{report: {report_sha}, level: equivalent, date: {day.isoformat()}}}}}"
    )


def _budget(value: str) -> int:
    dollars = float(value)
    if not (math.isfinite(dollars) and 0 < dollars <= BUDGET_CAP_USD):
        msg = f"un budget de plus de 0 et d'au plus {BUDGET_CAP_USD} $"
        raise argparse.ArgumentTypeError(msg)
    return math.floor(dollars * MICRODOLLARS_PER_DOLLAR)


def _voices(value: str) -> tuple[PrebuiltVoice, ...]:
    known: tuple[PrebuiltVoice, ...] = get_args(PrebuiltVoice)
    voices = tuple(item.strip() for item in value.split(",") if item.strip())
    if unknown := [voice for voice in voices if voice not in known]:
        raise argparse.ArgumentTypeError(f"hors des 30 voix préconstruites : {', '.join(unknown)}")
    if not voices or len(set(voices)) != len(voices):
        raise argparse.ArgumentTypeError("une liste de voix, sans doublon")
    return tuple(voice for voice in known if voice in voices)


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("filtre", help="payant : dire, ré-écouter, garder les voix justes")
    run.add_argument("--budget-usd", type=_budget, required=True, dest="budget_microusd")
    run.add_argument("--voix", type=_voices, default=SHORTLIST, dest="voices")
    run.add_argument("--sons", type=Path, dest="sounds_dir", help="par défaut evals/ia/donnees/voix/<date>")
    run.add_argument("--report-dir", type=Path, default=REPORT_DIR)
    pages = commands.add_parser("pages", help="gratuit : le dossier à publier, sans aucun nom")
    pages.add_argument("--filtre", type=Path, required=True, dest="record")
    pages.add_argument("--sortie", type=Path, required=True, dest="out")
    result = commands.add_parser("resultat", help="gratuit : le dépouillement des deux écoutes")
    result.add_argument("--cle", type=Path, required=True, dest="key")
    result.add_argument("--votes", type=Path, required=True)
    result.add_argument("--report-dir", type=Path, default=REPORT_DIR)
    return parser.parse_args(argv)


def today() -> date:
    return date.today()


async def _filter(
    arguments: argparse.Namespace, phrases: Sequence[Phrase], sounds_dir: Path
) -> tuple[Filtered, Purse]:
    config = load_llm_config()
    clients = build_clients(AiSettings(), config)
    try:
        needed = {ProviderTier(tier_of(link)) for link in (LITE, FLASH, *LISTENERS)}
        if missing := sorted(tier.value for tier in needed - clients.keys()):
            raise StartRefusedError(f"sans clé : {', '.join(missing)}")
        purse = Purse(arguments.budget_microusd)
        filtered = await run_filter(
            config, clients, phrases, arguments.voices, purse=purse, sounds_dir=sounds_dir
        )
    finally:
        await close_clients(clients.values())
    return filtered, purse


def _write_report(directory: Path, name: str, content: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(content, encoding="utf-8")
    return path


def _main_filter(arguments: argparse.Namespace) -> int:
    if os.environ.get(REAL_RUN) != "1":
        print(f"Passe réelle et payante : {REAL_RUN}=1 la permet.", file=sys.stderr)
        return 2
    phrases = load_phrases(DATASET)
    sounds_dir = arguments.sounds_dir or SOUNDS_DIR / f"{today():%Y-%m-%d}"
    sounds_dir.mkdir(parents=True, exist_ok=True)
    try:
        filtered, purse = asyncio.run(_filter(arguments, phrases, sounds_dir))
    except StartRefusedError as error:
        print(f"Départ refusé : {error}. Rien n'a été dépensé.", file=sys.stderr)
        return 2
    dataset_sha = hashlib.sha256(DATASET.read_bytes()).hexdigest()
    report = filter_report(filtered, purse, phrases, dataset_sha, today())
    print(_write_report(arguments.report_dir, f"voix-filtre-{today():%Y-%m-%d}.md", report))
    record = record_of(filtered, phrases)
    (sounds_dir / RECORD).write_text(record.model_dump_json(indent=1), encoding="utf-8")
    print(sounds_dir / RECORD)
    return 0 if record.a_ecouter else 1


def _main_pages(arguments: argparse.Namespace) -> int:
    record = Record.model_validate_json(arguments.record.read_text(encoding="utf-8"))
    if not record.a_ecouter:
        print(
            "Aucune voix ne passe le filtre : la voix de l'appareil reste, rien à écouter.", file=sys.stderr
        )
        return 1
    try:
        key_path = build_pages(record, arguments.record.parent, arguments.out)
    except StartRefusedError as error:
        print(f"Refusé : {error}.", file=sys.stderr)
        return 2
    print(f"Dossier à publier : {arguments.out}")
    print(f"Clé, à garder hors du dossier publié : {key_path}")
    return 0


def _main_result(arguments: argparse.Namespace) -> int:
    key = Key.model_validate_json(arguments.key.read_text(encoding="utf-8"))
    try:
        outcome = tally(key, read_ballots(arguments.votes.read_text(encoding="utf-8")))
    except BallotError as error:
        print(f"Votes refusés : {error}.", file=sys.stderr)
        return 1
    report = listening_report(key, outcome, today())
    path = _write_report(arguments.report_dir, f"voix-ecoute-{today():%Y-%m-%d}.md", report)
    print(path)
    if outcome.retained is None:
        print("La voix de l'appareil reste : llm-config.yaml ne change pas.")
    else:
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        print(
            "Dans llm-config.yaml, chaîne `parler` : remplacer le maillon par cette ligne, puis monter "
            "config_version :"
        )
        print(config_line(outcome.retained, sha, today()))
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    arguments = _arguments(argv)
    try:
        return {"filtre": _main_filter, "pages": _main_pages, "resultat": _main_result}[arguments.command](
            arguments
        )
    except (OSError, DatasetError, ValidationError) as error:
        print(f"Lecture impossible : {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
