#!/usr/bin/env python3
"""Mesure la latence de la voix, maillon par maillon, et le réveil du conteneur (socle 0.6, J4 ; V2, V5, L1).

Chaque maillon des chaînes `transcrire`, `repondre_directe` et `parler` est appelé directement, sans le
routeur, `--turns` fois (30 par défaut), avec un appel de la forme que le routeur lui enverrait :
- transcription : la durée jusqu'au texte entier du clip (`--clip`, la fin de phrase d'une personne) ;
- réponse : la durée jusqu'au premier morceau de texte, sous la consigne de `repondre` ;
- voix : la durée jusqu'au premier paquet de son d'une phrase courte.
Le rapport donne p50 et p95 (rang le plus proche) de chaque maillon. `--wake-url` y ajoute le réveil réel du
conteneur, la durée de la première requête faite au conteneur arrêté : c'est ce que la personne sentira à la
première phrase de la journée, aucune instance ne restant allumée (décision du 13/11).

La passe se fait sur l'essai, conteneur chaud, et elle est payante : elle refuse de démarrer sans
`POPOTE_EVAL_REEL=1` et sans `--budget-usd` (0,40 $ au plus). Avant chaque appel, le pire cas du maillon
(`prix.worst_case_microusd`) est réservé : la mesure s'arrête au plafond plutôt que de le dépasser. Un appel
en échec compte son pire cas, son prix réel n'étant pas connu.

Usage :
    set -a; . ~/.config/popote/secrets.env; set +a
    POPOTE_EVAL_REEL=1 uv run python ops/ia_mesure_latence.py --budget-usd 0.40 --clip phrase.wav \\
        --wake-url https://<essai>/api/readyz

Environnement : les clés des fournisseurs (`POPOTE_GEMINI_API_KEY_PAYANT`, `POPOTE_GROQ_API_KEY`…, celles de
`ia.config.AiSettings`) ; un palier sans clé est dit « sans clé » dans le rapport. Aucune n'est affichée.
Sortie : `evals/ia/rapports/latence-<date>.md` (`--report-dir`). Codes de sortie : 0 rapport écrit, 2 refus
d'un garde-fou, clip illisible ou réveil manqué (avant tout appel payant).
"""

import argparse
import asyncio
import math
import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Final

import httpx

from popote_api.ia.adaptateurs.base import (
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
from popote_api.ia.graphes import repondre
from popote_api.ia.llm_config import (
    ChainEntry,
    LlmConfig,
    PrebuiltVoice,
    load_llm_config,
    model_id_of,
    tier_of,
)
from popote_api.ia.prix import call_cost_microusd, worst_case_microusd

REAL_RUN: Final = "POPOTE_EVAL_REEL"
BUDGET_CAP_USD: Final = 0.40  # le plafond de la passe que le plan accorde
MICRODOLLARS_PER_DOLLAR: Final = 1_000_000
TURNS: Final = 30
TRANSCRIBE: Final = "transcrire"
ANSWER: Final = "repondre_directe"
SPEAK: Final = "parler"
TASKS: Final = (TRANSCRIBE, ANSWER, SPEAK)
QUESTION: Final = "Qu'est-ce que je peux cuisiner ce soir avec des œufs et des épinards ?"
SENTENCE: Final = "C'est noté : une omelette aux épinards ce soir."
# La première mesure précède le choix de la voix (J3) : la durée jusqu'au premier son n'en dépend pas.
MEASURE_VOICE: Final[PrebuiltVoice] = "Kore"
WAKE_TIMEOUT_SECONDS: Final = 120.0
REPORT_DIR: Final = Path(__file__).resolve().parents[1] / "evals" / "ia" / "rapports"

type Clock = Callable[[], float]


@dataclass
class Line:
    task: str
    link: str
    missing_client: bool = False
    durations_ms: list[float] = field(default_factory=list)
    errors: int = 0


@dataclass(frozen=True)
class Report:
    lines: tuple[Line, ...]
    budget_microusd: int
    spent_microusd: int
    # Vrai : le pire cas de l'appel suivant aurait dépassé le budget, et la mesure s'est arrêtée là.
    capped: bool


class WakeFailed(Exception):
    """La première requête n'a pas rendu 200 : sa durée ne dit rien du réveil."""


def percentile(durations: Sequence[float], rank: int) -> float:
    ordered = sorted(durations)
    return ordered[max(1, math.ceil(rank / 100 * len(ordered))) - 1]


def _call(
    config: LlmConfig, task_name: str, entry: ChainEntry, clip: bytes, clip_type: str
) -> Call | TranscriptionCall:
    task = config.tasks[task_name]
    if task_name == TRANSCRIBE:
        return TranscriptionCall(entry.link, clip, clip_type, task.timeout_seconds)
    shape = task.variants[entry.variant] if entry.variant is not None else task
    model = config.models[model_id_of(entry.link)]
    speaks = task_name == SPEAK
    return Call(
        link=entry.link,
        system="" if speaks else repondre.PROMPT_PATH.read_text(encoding="utf-8"),
        messages=(Message(Role.USER, (Text(SENTENCE if speaks else QUESTION),)),),
        max_output_tokens=shape.max_output_tokens,
        timeout_seconds=task.timeout_seconds,
        thinking=(entry.thinking or task.thinking) if model.thinking_levels else None,
        voice=(entry.voice or MEASURE_VOICE) if speaks else None,
    )


async def _first_event(
    client: ModelClient, call: Call | TranscriptionCall, task_name: str, clock: Clock
) -> tuple[float, Result]:
    """L'instant du premier événement utile, et le résultat qui porte l'usage."""
    if isinstance(call, TranscriptionCall):
        result = await client.transcribe(call)
        return clock(), result
    first: float | None = None
    last: Result | None = None
    events = client.speak(call) if task_name == SPEAK else client.stream(call)
    async for event in events:
        if isinstance(event, Result):
            last = event
        elif first is None:
            first = clock()
    if last is None:
        msg = f"{call.link} a fini sans résultat"
        raise RuntimeError(msg)
    return (clock() if first is None else first), last


async def measure(
    config: LlmConfig,
    clients: Mapping[ProviderTier, ModelClient],
    *,
    clip: bytes,
    clip_type: str,
    budget_microusd: int,
    turns: int,
    clock: Clock = time.perf_counter,
) -> Report:
    lines: list[Line] = []
    spent = 0
    for task_name in TASKS:
        for entry in config.chains[task_name]:
            client = clients.get(ProviderTier(tier_of(entry.link)))
            line = Line(task_name, entry.link, missing_client=client is None)
            lines.append(line)
            if client is None:
                continue
            reserve = worst_case_microusd(config, task_name, entry)
            call = _call(config, task_name, entry, clip, clip_type)
            for _ in range(turns):
                if spent + reserve > budget_microusd:
                    return Report(tuple(lines), budget_microusd, spent, capped=True)
                start = clock()
                try:
                    first, result = await _first_event(client, call, task_name, clock)
                except ModelError:
                    line.errors += 1
                    spent += reserve
                    continue
                line.durations_ms.append(round((first - start) * 1000, 3))
                spent += call_cost_microusd(config.links[entry.link], result.usage, batch=entry.batch)
    return Report(tuple(lines), budget_microusd, spent, capped=False)


async def wake_ms(
    url: str, *, clock: Clock = time.perf_counter, transport: httpx.AsyncBaseTransport | None = None
) -> float:
    async with httpx.AsyncClient(transport=transport, timeout=WAKE_TIMEOUT_SECONDS) as client:
        start = clock()
        response = await client.get(url)
        end = clock()
    if response.status_code != httpx.codes.OK:
        msg = f"la première requête a rendu {response.status_code}"
        raise WakeFailed(msg)
    return round((end - start) * 1000, 3)


def _dollars(microusd: int) -> str:
    return f"{microusd / MICRODOLLARS_PER_DOLLAR:.4f} $".replace(".", ",")


def _milliseconds(value: float) -> str:
    return f"{round(value):,}".replace(",", " ")


def markdown(report: Report, *, wake_ms: float | None, day: date) -> str:
    rows = []
    for line in report.lines:
        if line.missing_client:
            rows.append(f"| {line.task} | {line.link} | sans clé | | | |")
        elif line.durations_ms:
            p50, p95 = percentile(line.durations_ms, 50), percentile(line.durations_ms, 95)
            rows.append(
                f"| {line.task} | {line.link} | {len(line.durations_ms)} | {_milliseconds(p50)} "
                f"| {_milliseconds(p95)} | {line.errors} |"
            )
        else:
            rows.append(f"| {line.task} | {line.link} | 0 | | | {line.errors} |")
    wake = (
        "non mesuré"
        if wake_ms is None
        else f"{_milliseconds(wake_ms)} ms (la première requête au conteneur arrêté ; c'est ce que la "
        "personne sentira à la première phrase de la journée)"
    )
    capped = (
        [
            "",
            "Plafond atteint : le pire cas de l'appel suivant aurait dépassé le budget, la mesure s'est "
            "arrêtée là.",
        ]
        if report.capped
        else []
    )
    return "\n".join(
        [
            f"# Latence de la voix, {day:%d/%m/%Y}",
            "",
            "Essai, conteneur chaud, chaque maillon appelé sans le routeur (`ops/ia_mesure_latence.py`). "
            "Transcription : jusqu'au texte entier ; réponse : jusqu'au premier morceau de texte ; voix : "
            "jusqu'au premier paquet de son.",
            f"Budget {_dollars(report.budget_microusd)}, dépensé {_dollars(report.spent_microusd)}.",
            *capped,
            "",
            "| Tâche | Maillon | Tours | p50 (ms) | p95 (ms) | Erreurs |",
            "|---|---|---|---|---|---|",
            *rows,
            "",
            f"Réveil du conteneur : {wake}.",
            "",
        ]
    )


def _budget(value: str) -> int:
    dollars = float(value)
    if not (math.isfinite(dollars) and 0 < dollars <= BUDGET_CAP_USD):
        msg = f"un budget de plus de 0 et d'au plus {BUDGET_CAP_USD} $"
        raise argparse.ArgumentTypeError(msg)
    return math.floor(dollars * MICRODOLLARS_PER_DOLLAR)


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--budget-usd", type=_budget, required=True, dest="budget_microusd")
    parser.add_argument("--clip", type=Path, required=True, help="la phrase dite, pour la transcription")
    parser.add_argument("--clip-type", default="audio/wav")
    parser.add_argument(
        "--turns", type=int, choices=range(1, TURNS + 1), default=TURNS, metavar=f"1..{TURNS}"
    )
    parser.add_argument("--wake-url", help="l'adresse de `readyz` sur l'essai, conteneur arrêté")
    parser.add_argument("--report-dir", type=Path, default=REPORT_DIR)
    return parser.parse_args(argv)


def today() -> date:
    return date.today()


async def _run(arguments: argparse.Namespace, clip: bytes) -> tuple[Report, float | None]:
    # Le réveil d'abord : la première requête trouve le conteneur arrêté, la mesure le laisse chaud.
    wake = await wake_ms(arguments.wake_url) if arguments.wake_url else None
    config = load_llm_config()
    clients = build_clients(AiSettings(), config)
    try:
        report = await measure(
            config,
            clients,
            clip=clip,
            clip_type=arguments.clip_type,
            budget_microusd=arguments.budget_microusd,
            turns=arguments.turns,
        )
    finally:
        await close_clients(clients.values())
    return report, wake


def main(argv: Sequence[str] | None = None) -> int:
    if os.environ.get(REAL_RUN) != "1":
        print(f"Passe réelle et payante : {REAL_RUN}=1 la permet.", file=sys.stderr)
        return 2
    arguments = _arguments(argv)
    try:
        clip = arguments.clip.read_bytes()
    except OSError as error:
        print(f"Le clip ne se lit pas : {error.strerror}.", file=sys.stderr)
        return 2
    try:
        report, wake = asyncio.run(_run(arguments, clip))
    except (WakeFailed, httpx.HTTPError) as error:
        print(f"Le réveil ne se mesure pas : {error}. Rien n'a été dépensé.", file=sys.stderr)
        return 2
    arguments.report_dir.mkdir(parents=True, exist_ok=True)
    path = arguments.report_dir / f"latence-{today():%Y-%m-%d}.md"
    path.write_text(markdown(report, wake_ms=wake, day=today()), encoding="utf-8")
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
