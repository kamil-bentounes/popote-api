"""Les 180 clips du jeu `dictee` (plan des évaluations, § 2 et I15d) : soixante phrases
(`phrases_dictees.py`), chacune dite par trois des quatre voix, une fois à chaque niveau de bruit
(`bruit.py`).

Deux synthèses indépendantes, pour ne favoriser aucun modèle de dictée : Piper (deux voix `fr_FR` sous licence
lisible, gratuites, sur le poste) et Gemini TTS (deux voix du catalogue, payantes). Le dépôt ne garde que les
réponses connues, `evals/ia/jeux/dictee.v1.jsonl` ; les sons, jamais commis, se refont en trois temps :

    uv run python evals/ia/fabrique/synthese.py piper --donnees evals/ia/donnees/dictee
    POPOTE_EVAL_REEL=1 uv run python evals/ia/fabrique/synthese.py gemini --donnees evals/ia/donnees/dictee \\
        --budget-usd 1
    uv run python evals/ia/fabrique/synthese.py melanger --donnees evals/ia/donnees/dictee \\
        --jeu evals/ia/jeux/dictee.v1.jsonl

`piper` lance Piper par `uvx` (GPL : un outil à part, jamais une dépendance du projet) sur des modèles figés
par leur empreinte, sans bruit de génération : mêmes octets à chaque fois. `gemini` affiche son estimation
et ne part qu'avec `POPOTE_EVAL_REEL=1` ; il réserve le pire cas de chaque appel et s'arrête au plafond, et
une passe relancée reprend où la précédente s'est arrêtée. `melanger` pose le bruit sur chaque voix déjà dite
et nomme les clips dont la voix manque : la passe à l'étage 3 peut jouer les seules tranches des voix Piper
(`--etage 3 --tranches piper_siwis,piper_upmc_pierre`).

Codes de sortie : 0 fait ; 1 des voix manquent encore ; 2 refus avant toute dépense, ou synthèse en échec.
"""

import argparse
import asyncio
import hashlib
import math
import os
import random
import subprocess
import sys
import urllib.request
from array import array
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from bruit import LEAD_SECONDS, NOISES, SNR_LEVELS, kitchen_noise, mix, read_wav, wav_bytes
from phrases_dictees import PHRASES, VOCABULARY, Phrase

from popote_api.ia.adaptateurs.base import (
    AudioChunk,
    Call,
    Message,
    ModelClient,
    ModelError,
    Result,
    Role,
    Text,
    Usage,
)
from popote_api.ia.assistant import build_clients, close_clients
from popote_api.ia.config import AiSettings, ProviderTier
from popote_api.ia.evals.jeux import Case
from popote_api.ia.llm_config import LlmConfig, PrebuiltVoice, load_llm_config, tier_of
from popote_api.ia.prix import call_cost_microusd, worst_case_microusd

SEED: Final = 20261214
REAL_RUN: Final = "POPOTE_EVAL_REEL"
BUDGET_CAP_USD: Final = 1.0
MICRODOLLARS_PER_DOLLAR: Final = 1_000_000
PIPER: Final = "piper-tts==1.8.0"
# La révision du dépôt des voix dont les empreintes ci-dessous sont relevées.
PIPER_VOICES: Final = (
    "https://huggingface.co/rhasspy/piper-voices/resolve/8906ee338f2b6ae9049217f711d93875525f4eb6"
)
PIPER_TIMEOUT_SECONDS: Final = 120
SPEAK: Final = "parler"
GEMINI_LINK: Final = "gemini_payant/gemini-3.8-flash-lite-tts"
GEMINI_RATE: Final = 24_000
MODELS_DIR: Final = Path.home() / ".cache" / "popote" / "piper"


@dataclass(frozen=True)
class PiperVoice:
    key: str
    model: str
    folder: str
    speaker: int
    model_sha256: str
    config_sha256: str

    @property
    def card(self) -> str:
        return f"https://huggingface.co/rhasspy/piper-voices/blob/main/{self.folder}/MODEL_CARD"


@dataclass(frozen=True)
class GeminiVoice:
    key: str
    name: PrebuiltVoice


# Deux voix Piper `fr_FR` dont la fiche porte une licence admise, une femme et un homme. `gilles` (CC0) est
# écartée : son modèle n'a pas le tilde des voyelles nasales, « cent » et « grammes » y sont mal dits.
VOICES: Final[tuple[PiperVoice | GeminiVoice, ...]] = (
    PiperVoice(
        "piper_siwis",
        "fr_FR-siwis-medium",
        "fr/fr_FR/siwis/medium",
        0,
        "b1d946fd68d0347155fa59bce0a018924abbef3c1561181db45ca463d83963ef",
        "3b3efdbcdcae930c40d8255527170ec5c87bf05e510b67f53d75fd028df40f43",
    ),
    PiperVoice(
        "piper_upmc_pierre",
        "fr_FR-upmc-medium",
        "fr/fr_FR/upmc/medium",
        1,
        "5fb1f33170653efe62f5d209d7c89743c5402e24e6010cb0b66cd39ec836e315",
        "ee6df9a4ee72b042c0f8dc666bf3045c8a0c126c71b7bc5e45d2c61bcbdf8954",
    ),
    GeminiVoice("gemini_kore", "Kore"),
    GeminiVoice("gemini_charon", "Charon"),
)
GEMINI_SOURCE: Final = "https://ai.google.dev/gemini-api/docs/speech-generation"


class StartRefusedError(Exception):
    pass


class ModelMismatchError(Exception):
    """Un modèle Piper dont l'empreinte n'est pas celle relevée : il n'est jamais lancé."""


@dataclass(frozen=True)
class Clip:
    id: str
    phrase: Phrase
    voice: str
    noise: str
    snr: int

    @property
    def file(self) -> str:
        return f"{self.id}.wav"

    def case(self) -> Case:
        return Case(
            id=self.id,
            tranche=self.voice,
            entree={"vocabulaire": list(VOCABULARY)},
            attendu={
                "texte": self.phrase.text,
                "elements": [
                    {"aliment": element.food, "quantite": element.quantity}
                    for element in self.phrase.elements
                ],
            },
            fichier=self.file,
        )


def clips() -> tuple[Clip, ...]:
    """Chaque phrase trois fois, par trois voix distinctes, à chaque niveau et sous chaque bruit.

    La voix écartée tourne, et le niveau de chaque voix aussi : chaque voix dit 45 clips, 15 à chaque niveau.
    L'ordre des phrases est tiré, pour que les thèmes (nombres, plats, hésitations) se partagent entre les
    voix."""
    order = list(PHRASES)
    random.Random(SEED).shuffle(order)  # noqa: S311 : un tirage rejouable, rien de secret
    made = []
    for rank, phrase in enumerate(order):
        speakers = [voice.key for voice in VOICES if voice is not VOICES[rank % len(VOICES)]]
        turn = rank // len(VOICES) % len(SNR_LEVELS)
        speakers = speakers[turn:] + speakers[:turn]
        for level, (voice, snr) in enumerate(zip(speakers, SNR_LEVELS, strict=True)):
            noise = NOISES[(rank + level) % len(NOISES)]
            made.append(Clip(f"dic-{phrase.id}-{snr:02d}db-{noise}", phrase, voice, noise, snr))
    return tuple(sorted(made, key=lambda clip: clip.id))


def dataset(made: Sequence[Clip]) -> str:
    return "".join(clip.case().model_dump_json(exclude_none=True) + "\n" for clip in made)


def speech_path(root: Path, voice: str, phrase: Phrase) -> Path:
    """La phrase dite, sans bruit : une par voix, quel que soit le nombre de ses clips."""
    return root / "voix" / voice / f"{phrase.id}.wav"


def noisy(speech: bytes, clip: Clip) -> bytes:
    rate, samples = read_wav(speech)
    lead = round(LEAD_SECONDS * rate)
    rng = random.Random(f"{SEED}-{clip.id}")  # noqa: S311 : un tirage rejouable, rien de secret
    noise = kitchen_noise(clip.noise, rate, len(samples) + 2 * lead, rng)
    return wav_bytes(rate, mix(samples, noise, clip.snr, lead))


def to_say(
    root: Path, made: Sequence[Clip], kind: type[PiperVoice | GeminiVoice]
) -> list[tuple[str, Phrase]]:
    """Les phrases que les voix de `kind` doivent encore dire, chacune une fois."""
    keys = {voice.key for voice in VOICES if isinstance(voice, kind)}
    wanted = {(clip.voice, clip.phrase) for clip in made if clip.voice in keys}
    return sorted(
        (pair for pair in wanted if not speech_path(root, *pair).is_file()),
        key=lambda pair: (pair[0], pair[1].id),
    )


# Piper


def verified_model(voice: PiperVoice, models: Path) -> Path:
    """Le modèle de la voix, téléchargé s'il manque ; refusé si son empreinte n'est pas celle relevée."""
    for suffix, expected in ((".onnx", voice.model_sha256), (".onnx.json", voice.config_sha256)):
        path = models / f"{voice.model}{suffix}"
        if not path.is_file():
            models.mkdir(parents=True, exist_ok=True)
            url = f"{PIPER_VOICES}/{voice.folder}/{voice.model}{suffix}"
            with urllib.request.urlopen(url, timeout=PIPER_TIMEOUT_SECONDS) as response:  # noqa: S310 : https figé
                path.write_bytes(response.read())
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
            raise ModelMismatchError(f"{path.name} n'a pas l'empreinte relevée : effacez-le et relancez")
    return models / f"{voice.model}.onnx"


def say_with_piper(voice: PiperVoice, model: Path, phrase: Phrase, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    partial = out.with_suffix(".partiel")
    subprocess.run(  # noqa: S603 : une commande figée, le texte passe par l'entrée standard
        [  # noqa: S607 : l'uvx du poste
            "uvx",
            "--quiet",
            "--from",
            PIPER,
            "piper",
            "--model",
            str(model),
            "--speaker",
            str(voice.speaker),
            "--noise-scale",
            "0",
            "--noise-w-scale",
            "0",
            "--output-file",
            str(partial),
        ],
        input=phrase.text.encode(),
        capture_output=True,
        check=True,
        timeout=PIPER_TIMEOUT_SECONDS,
    )
    partial.replace(out)


# Gemini


@dataclass
class Purse:
    budget_microusd: int
    spent_microusd: int = 0


def gemini_reserve(config: LlmConfig) -> int:
    entry = next(entry for entry in config.chains[SPEAK] if entry.link == GEMINI_LINK)
    return worst_case_microusd(config, SPEAK, entry)


def gemini_estimate(config: LlmConfig, calls: int) -> str:
    """Ce que la passe coûterait pour des appels de la forme ordinaire de `parler`, et au pire."""
    estimate = config.tasks[SPEAK].estimate
    usual = (
        0
        if estimate is None
        else call_cost_microusd(
            config.links[GEMINI_LINK],
            Usage(input_tokens=estimate.input_tokens, output_tokens=estimate.output_tokens),
        )
    )
    likely = calls * usual / MICRODOLLARS_PER_DOLLAR
    worst = calls * gemini_reserve(config) / MICRODOLLARS_PER_DOLLAR
    return (
        f"{calls} phrases à dire par {GEMINI_LINK} : de l'ordre de {likely:.2f} $ (la forme ordinaire de "
        f"`{SPEAK}`, plus longue qu'une phrase dictée), au pire {worst:.2f} $."
    )


async def say_with_gemini(
    client: ModelClient, config: LlmConfig, pending: Sequence[tuple[GeminiVoice, Phrase, Path]], purse: Purse
) -> int:
    """Dit chaque phrase en attente tant que le pire cas de l'appel suivant tient dans le budget ; rend le
    nombre de phrases dites. Un appel en échec compte son pire cas et n'écrit rien."""
    reserve = gemini_reserve(config)
    task = config.tasks[SPEAK]
    said = 0
    for voice, phrase, out in pending:
        if purse.spent_microusd + reserve > purse.budget_microusd:
            break
        call = Call(
            link=GEMINI_LINK,
            system="",
            messages=(Message(Role.USER, (Text(phrase.text),)),),
            max_output_tokens=task.max_output_tokens,
            timeout_seconds=task.timeout_seconds,
            voice=voice.name,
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
            continue
        purse.spent_microusd += (
            reserve if result is None else call_cost_microusd(config.links[GEMINI_LINK], result.usage)
        )
        if not pcm:
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(wav_bytes(GEMINI_RATE, array("h", bytes(pcm))))
        said += 1
    return said


# La ligne de commande


def _budget(value: str) -> int:
    dollars = float(value)
    if not (math.isfinite(dollars) and 0 < dollars <= BUDGET_CAP_USD):
        raise argparse.ArgumentTypeError(f"un budget de plus de 0 et d'au plus {BUDGET_CAP_USD} $")
    return math.floor(dollars * MICRODOLLARS_PER_DOLLAR)


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Dit, puis bruite, les clips du jeu `dictee`.")
    commands = parser.add_subparsers(dest="command", required=True)
    piper = commands.add_parser("piper", help="gratuit : les phrases des voix Piper")
    piper.add_argument("--modeles", type=Path, default=MODELS_DIR, help="le cache des modèles, hors dépôt")
    gemini = commands.add_parser("gemini", help="payant : les phrases des voix Gemini")
    gemini.add_argument("--budget-usd", type=_budget, required=True, dest="budget_microusd")
    mixing = commands.add_parser("melanger", help="gratuit : le bruit sur chaque voix déjà dite")
    mixing.add_argument("--jeu", type=Path, help="réécrit les réponses connues")
    for command in (piper, gemini, mixing):
        command.add_argument("--donnees", type=Path, required=True, help="le dossier des sons, hors dépôt")
    return parser.parse_args(argv)


def _main_piper(arguments: argparse.Namespace, made: Sequence[Clip]) -> int:
    voices = {voice.key: voice for voice in VOICES if isinstance(voice, PiperVoice)}
    models = {key: verified_model(voice, arguments.modeles) for key, voice in voices.items()}
    pending = to_say(arguments.donnees, made, PiperVoice)
    for key, phrase in pending:
        say_with_piper(voices[key], models[key], phrase, speech_path(arguments.donnees, key, phrase))
    print(f"{len(pending)} phrases dites par Piper.")
    return 0


async def _say_all_with_gemini(
    config: LlmConfig, pending: Sequence[tuple[GeminiVoice, Phrase, Path]], purse: Purse
) -> int:
    clients = build_clients(AiSettings(), config)
    try:
        tier = ProviderTier(tier_of(GEMINI_LINK))
        if tier not in clients:
            raise StartRefusedError(f"sans clé : {tier.value}")
        return await say_with_gemini(clients[tier], config, pending, purse)
    finally:
        await close_clients(clients.values())


def _main_gemini(arguments: argparse.Namespace, made: Sequence[Clip], environ: Mapping[str, str]) -> int:
    config = load_llm_config()
    voices = {voice.key: voice for voice in VOICES if isinstance(voice, GeminiVoice)}
    pending = [
        (voices[key], phrase, speech_path(arguments.donnees, key, phrase))
        for key, phrase in to_say(arguments.donnees, made, GeminiVoice)
    ]
    print(gemini_estimate(config, len(pending)))
    print(f"Plafond : {arguments.budget_microusd / MICRODOLLARS_PER_DOLLAR:.2f} $ ; la passe s'arrête avant.")
    if environ.get(REAL_RUN) != "1":
        print(f"Passe réelle et payante : {REAL_RUN}=1 la permet. Rien n'a été dépensé.", file=sys.stderr)
        return 2
    purse = Purse(arguments.budget_microusd)
    said = asyncio.run(_say_all_with_gemini(config, pending, purse))
    print(f"{said} phrases dites sur {len(pending)}, {purse.spent_microusd / MICRODOLLARS_PER_DOLLAR:.4f} $.")
    return 0 if said == len(pending) else 1


def _main_mixing(arguments: argparse.Namespace, made: Sequence[Clip]) -> int:
    missing = []
    for clip in made:
        speech = speech_path(arguments.donnees, clip.voice, clip.phrase)
        if not speech.is_file():
            missing.append(clip.id)
            continue
        (arguments.donnees / clip.file).write_bytes(noisy(speech.read_bytes(), clip))
    if arguments.jeu is not None:
        arguments.jeu.write_text(dataset(made), encoding="utf-8")
    print(f"{len(made) - len(missing)} clips bruités.")
    if missing:
        print(f"{len(missing)} clips sans voix dite : {', '.join(missing)}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] = os.environ) -> int:
    arguments = _arguments(argv)
    made = clips()
    try:
        if arguments.command == "piper":
            return _main_piper(arguments, made)
        if arguments.command == "gemini":
            return _main_gemini(arguments, made, environ)
        return _main_mixing(arguments, made)
    except (StartRefusedError, ModelMismatchError) as error:
        print(f"Refusé : {error}.", file=sys.stderr)
        return 2
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Synthèse en échec : {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
