"""`uv run python -m popote_api.ia.evals --jeu evals/ia/jeux/aiguillage.v1.jsonl --maillon <palier/modèle>
--budget-usd 4` : une passe réelle, sous plafond, que `POPOTE_EVAL_REEL=1` autorise ; `--simule` rejoue la
réponse parfaite de chaque cas, sans clé ni réseau ni coût (la CI) ; `--prompt-a 1 --prompt-b 2` compare deux
versions du prompt sur les mêmes cas. Les photos et les sons d'un jeu sont lus sous `--donnees`, jamais
dans le dépôt.

Sortie : 0 accepté (ou B adopté), 1 refusé, 2 départ refusé.
"""

import argparse
import asyncio
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Final

from popote_api.ia.adaptateurs.base import ModelClient, SimulatedModel, Step
from popote_api.ia.assistant import build_clients, close_clients
from popote_api.ia.config import AiSettings, ProviderTier
from popote_api.ia.evals import audio
from popote_api.ia.evals.audio import Dictation
from popote_api.ia.evals.execution import run
from popote_api.ia.evals.image import Labeling
from popote_api.ia.evals.jeux import MEDIA_ROOT, Dataset, DatasetError, Media, load_dataset, load_media
from popote_api.ia.evals.rapport import build_report, compare, read_baselines, verdict, write_report
from popote_api.ia.evals.sujets import Subject, subject_for
from popote_api.ia.llm_config import LlmConfig, ThinkingLevel, load_llm_config, model_id_of, tier_of

REAL_RUN_VARIABLE: Final = "POPOTE_EVAL_REEL"
MICROUSD_PER_USD: Final = 1_000_000
_ACCEPTED, _REFUSED, _NOT_STARTED = 0, 1, 2
# Les sujets qui lisent un fichier du jeu : ils reçoivent son dossier.
_MEDIA_SUBJECTS: Final[Mapping[str, Callable[[Media, int | None, LlmConfig], Subject]]] = {
    "etiquette": lambda media, prompt, config: Labeling(media, prompt),
    # La configuration exige une durée maximale de toute tâche audio.
    "dictee": lambda media, prompt, config: Dictation(
        media, config.tasks[audio.TASK].max_audio_seconds or 0, prompt
    ),
}


class StartRefusedError(Exception):
    pass


def _budget(value: str) -> int:
    try:
        usd = Decimal(value)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError("un montant en dollars, par exemple 4 ou 0.50") from error
    if not usd.is_finite() or usd <= 0:
        raise argparse.ArgumentTypeError("un montant positif")
    return int(usd * MICROUSD_PER_USD)


def _prompt(value: str) -> int:
    match = re.fullmatch(r"v?([1-9]\d*)", value)
    if match is None:
        raise argparse.ArgumentTypeError("une version de prompt, par exemple v2")
    return int(match[1])


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m popote_api.ia.evals", description=__doc__)
    parser.add_argument("--jeu", type=Path, required=True)
    parser.add_argument("--maillon", required=True)
    parser.add_argument("--config", type=Path, help="llm-config.yaml ; celui de l'API par défaut")
    parser.add_argument("--budget-usd", type=_budget, help="le plafond de la passe, A et B ensemble")
    parser.add_argument("--simule", action="store_true")
    parser.add_argument("--reflexion", type=ThinkingLevel, help="celle de la tâche par défaut")
    parser.add_argument("--prompt-a", type=_prompt)
    parser.add_argument("--prompt-b", type=_prompt)
    parser.add_argument("--donnees", type=Path, default=MEDIA_ROOT, help="les fichiers, un dossier par jeu")
    parser.add_argument("--rapports", type=Path, default=Path("evals/ia/rapports"))
    parser.add_argument("--baselines", type=Path, default=Path("evals/ia/baselines.md"))
    return parser


def _check_start(arguments: argparse.Namespace, environ: Mapping[str, str], config: LlmConfig) -> None:
    if not arguments.simule:
        if environ.get(REAL_RUN_VARIABLE) != "1":
            raise StartRefusedError(f"une passe réelle demande {REAL_RUN_VARIABLE}=1")
        if arguments.budget_usd is None:
            raise StartRefusedError("une passe réelle demande --budget-usd")
    if (arguments.prompt_a is None) != (arguments.prompt_b is None):
        raise StartRefusedError("--prompt-a et --prompt-b vont ensemble")
    if arguments.maillon not in config.links:
        raise StartRefusedError(f"{arguments.maillon} n'est pas un maillon de la configuration")


def _thinking(arguments: argparse.Namespace, config: LlmConfig, task: str) -> ThinkingLevel | None:
    """Comme le routeur : celle demandée, sinon celle de la tâche ; aucune pour un modèle sans réflexion."""
    levels = config.models[model_id_of(arguments.maillon)].thinking_levels
    if arguments.reflexion is not None and arguments.reflexion not in levels:
        raise StartRefusedError(f"{arguments.maillon} ne prend pas la réflexion {arguments.reflexion}")
    if not levels:
        return None
    thinking = arguments.reflexion or config.tasks[task].thinking
    if thinking is not None and thinking not in levels:
        raise StartRefusedError(f"{arguments.maillon} ne prend pas la réflexion {thinking} : --reflexion")
    return thinking


def _subjects(
    dataset: Dataset, media: Media, arguments: argparse.Namespace, config: LlmConfig
) -> tuple[Subject, ...]:
    prompts = [arguments.prompt_a, arguments.prompt_b] if arguments.prompt_a is not None else [None]
    try:
        if (build := _MEDIA_SUBJECTS.get(dataset.name)) is not None:
            return tuple(build(media, prompt, config) for prompt in prompts)
        return tuple(subject_for(dataset.name, prompt) for prompt in prompts)
    except FileNotFoundError as error:
        raise StartRefusedError(f"prompt absent : {Path(str(error.filename)).name}") from error
    except LookupError as error:
        raise StartRefusedError(str(error)) from error


def _simulated(dataset: Dataset, subjects: Sequence[Subject], link: str) -> SimulatedModel:
    steps: list[Step] = [
        step
        for case in dataset.cases
        for subject in subjects
        if subject.calls_model(case)
        for step in subject.ideal(case)
    ]
    return SimulatedModel({link: steps})


async def _evaluate(arguments: argparse.Namespace, environ: Mapping[str, str]) -> int:
    config = load_llm_config(arguments.config)
    _check_start(arguments, environ, config)
    try:
        dataset = load_dataset(arguments.jeu)
        media = load_media(dataset, arguments.donnees / dataset.name)
    except (OSError, DatasetError) as error:
        raise StartRefusedError(str(error)) from error
    subjects = _subjects(dataset, media, arguments, config)
    thinking = _thinking(arguments, config, subjects[0].task)
    link = arguments.maillon
    clients: Mapping[ProviderTier, ModelClient] = {}
    if arguments.simule:
        client: ModelClient = _simulated(dataset, subjects, link)
    else:
        clients = build_clients(AiSettings(), config)
        if (found := clients.get(ProviderTier(tier_of(link)))) is None:
            await close_clients(clients.values())
            raise StartRefusedError(f"aucune clé pour le palier {tier_of(link)}")
        client = found
    try:
        runs = await run(
            dataset,
            subjects,
            client=client,
            config=config,
            link=link,
            thinking=thinking,
            budget=arguments.budget_usd,
        )
    except ValueError as error:
        raise StartRefusedError(str(error)) from error
    finally:
        await close_clients(clients.values())
    baseline = read_baselines(arguments.baselines, dataset.name)
    comparison = compare(runs[0], runs[1], baseline) if len(runs) == 2 else None
    accepted, reasons = (
        (comparison.adopted, comparison.reasons) if comparison is not None else verdict(runs[0], baseline)
    )
    started = datetime.now(UTC)
    header = {
        "date": started.isoformat(timespec="seconds"),
        "jeu": {
            "nom": dataset.name,
            "version": dataset.version,
            "empreinte": dataset.sha256,
            "cas": len(dataset.cases),
        },
        "tache": subjects[0].task,
        "maillon": link,
        "reflexion": thinking,
        "config": config.config_version,
        "mode": "simule" if arguments.simule else "reel",
        "budget_microusd": arguments.budget_usd,
    }
    if media.sha256 is not None:
        header["medias"] = media.sha256
    report = build_report(
        header=header,
        prompts=[subject.prompt for subject in subjects],
        runs=runs,
        accepted=accepted,
        reasons=reasons,
        comparison=comparison,
    )
    file_name = f"{dataset.name}.v{dataset.version}-{link.replace('/', '_')}-{started:%Y%m%dT%H%M%SZ}.json"
    path, sha256 = write_report(report, arguments.rapports, file_name)
    print(f"{path} {sha256}")
    print("accepté" if accepted else "refusé : " + " ; ".join(reasons))
    return _ACCEPTED if accepted else _REFUSED


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    arguments = _parser().parse_args(argv)
    try:
        return asyncio.run(_evaluate(arguments, environ))
    except StartRefusedError as error:
        print(f"départ refusé : {error}", file=sys.stderr)
        return _NOT_STARTED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
