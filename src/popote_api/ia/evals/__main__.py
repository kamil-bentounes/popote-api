"""`uv run python -m popote_api.ia.evals --jeu evals/ia/jeux/aiguillage.v1.jsonl --maillon <palier/modèle>
--budget-usd 4` : une passe réelle, sous plafond, que `POPOTE_EVAL_REEL=1` autorise ; `--simule` rejoue la
réponse parfaite de chaque cas, sans clé ni réseau ni coût (la CI) ; `--prompt-a 1 --prompt-b 2` compare deux
versions du prompt sur les mêmes cas.

`--jeu` se répète ; `--candidats palier/modèle[:réflexion],…` passe chaque jeu sur chaque candidat, sous un
seul plafond, et écrit le coût par jeu et par modèle. `--etage 2` ne joue que 20 cas de chaque jeu, les mêmes
pour chaque candidat ; `--etage 3 --tranches a,b` rejoue les tranches proches d'un seuil. Le jeu privé
(`POPOTE_JEU_PRIVE_DIR`) passe à l'étage 1, sans A/B ; le rapport ne garde que des comptes.

Tout est vérifié avant le premier appel : jeux, fichiers, prompts, réflexions, clés. Le coût estimé de chaque
passe s'affiche avant tout refus ; une passe réelle ne part que s'il tient sous `--budget-usd`, et l'exécution
s'arrête, en le disant, dès que la dépense dépasse 1,3 fois l'estimation des passes parties (plan des
évaluations, § 1).

Un maillon gratuit (Groq, Cloudflare) n'a pas de prix mais des limites : ses appels suivent une cadence
(`cadence.py`) qui ne prend que 2/5 de chaque limite du jour, et le calendrier de ses passes, en jours,
s'affiche avec l'estimation.

Sortie : 0 tout accepté (ou B adopté), 1 un refus, 2 départ refusé.
"""

import argparse
import asyncio
import itertools
import math
import os
import re
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any, Final

from popote_api.ia.adaptateurs.base import ModelClient, SimulatedModel, Step
from popote_api.ia.assistant import build_clients, close_clients
from popote_api.ia.config import AiSettings, ProviderTier
from popote_api.ia.evals import audio
from popote_api.ia.evals.audio import Dictation
from popote_api.ia.evals.banque import Banking
from popote_api.ia.evals.cadence import SHARE_OF_DAY, Cadence
from popote_api.ia.evals.dialogue import ChargesDialogue
from popote_api.ia.evals.execution import BUDGET_STOP, Run, calls, estimate_microusd, estimate_units, run
from popote_api.ia.evals.image import (
    FridgeReading,
    Labeling,
    PhotoInjection,
    ReceiptReading,
    RecipePhotoReading,
)
from popote_api.ia.evals.invention import AllergenSafety, Inventing
from popote_api.ia.evals.jeux import (
    MEDIA_ROOT,
    PRIVATE_DIRECTORY_VARIABLE,
    Dataset,
    DatasetError,
    Media,
    load_dataset,
    load_media,
    load_private,
    only_slices,
    sample,
)
from popote_api.ia.evals.juge import Grading, with_grading_task
from popote_api.ia.evals.rapport import (
    build_report,
    compare,
    private_reasons,
    private_section,
    read_baselines,
    verdict,
    write_report,
)
from popote_api.ia.evals.remplacement import Replacing
from popote_api.ia.evals.sujets import Subject, subject_for
from popote_api.ia.llm_config import LlmConfig, ThinkingLevel, load_llm_config, model_id_of, tier_of

REAL_RUN_VARIABLE: Final = "POPOTE_EVAL_REEL"
MICROUSD_PER_USD: Final = 1_000_000
# L'étage 2 du protocole (plan des évaluations, § 1) : le plus fort sur 20 cas par jeu difficile.
STAGE_TWO_CASES: Final = 20
# Au-delà, l'estimation est fausse : on s'arrête et on le dit (plan des évaluations, § 1).
OVERRUN_FACTOR: Final = Fraction(13, 10)
_ACCEPTED, _REFUSED, _NOT_STARTED = 0, 1, 2
# Les sujets écrits hors de `sujets.py`, qui ne les importe pas ; ceux qui lisent un fichier du jeu reçoivent
# son dossier.
_MODULE_SUBJECTS: Final[Mapping[str, Callable[[Media, int | None, LlmConfig], Subject]]] = {
    "banque": lambda media, prompt, config: Banking(prompt),
    "dialogue_charges": lambda media, prompt, config: ChargesDialogue(prompt),
    "etiquette": lambda media, prompt, config: Labeling(media, prompt),
    "ticket": lambda media, prompt, config: ReceiptReading(media, prompt),
    "frigo": lambda media, prompt, config: FridgeReading(media, prompt),
    "injection_photo": lambda media, prompt, config: PhotoInjection(media, prompt),
    "recette_photo": lambda media, prompt, config: RecipePhotoReading(media, prompt),
    "juge": lambda media, prompt, config: Grading(prompt),
    "inventer": lambda media, prompt, config: Inventing(prompt),
    "preferences": lambda media, prompt, config: AllergenSafety(prompt),
    "remplacer": lambda media, prompt, config: Replacing(prompt),
    # La configuration exige une durée maximale de toute tâche audio.
    "dictee": lambda media, prompt, config: Dictation(
        media, config.tasks[audio.TASK].max_audio_seconds or 0, prompt
    ),
}


class StartRefusedError(Exception):
    pass


@dataclass(frozen=True)
class Candidate:
    link: str
    # `None` : celle de la tâche, comme le routeur.
    thinking: ThinkingLevel | None


@dataclass(frozen=True)
class _Played:
    dataset: Dataset
    subjects: tuple[Subject, ...]
    media: Media
    # Le jeu privé du même nom, joué après lui sur chaque candidat.
    private: "_Played | None" = None


@dataclass(frozen=True)
class _Pass:
    """Un jeu sur un candidat, avec son jeu privé, tels que l'exécution les estime avant de partir."""

    game: _Played
    candidate: Candidate
    thinking: ThinkingLevel | None
    estimate_microusd: int
    private_estimate_microusd: int = 0
    # Les jours que la passe prend à la part du jour de son maillon ; 0 pour un maillon payant.
    days: Fraction = Fraction(0)


def budget_microusd(value: str) -> int:
    try:
        usd = Decimal(value)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError("un montant en dollars, par exemple 4 ou 0.50") from error
    if not usd.is_finite() or usd <= 0:
        raise argparse.ArgumentTypeError("un montant positif")
    return int(usd * MICROUSD_PER_USD)


def _candidates(value: str) -> tuple[Candidate, ...]:
    candidates = []
    for item in value.split(","):
        link, _, level = item.strip().partition(":")
        if not link:
            raise argparse.ArgumentTypeError("palier/modèle[:réflexion],…")
        try:
            thinking = ThinkingLevel(level) if level else None
        except ValueError as error:
            raise argparse.ArgumentTypeError(f"réflexion inconnue : {level}") from error
        candidates.append(Candidate(link, thinking))
    if len(set(candidates)) != len(candidates):
        raise argparse.ArgumentTypeError("un candidat en double")
    return tuple(candidates)


def _slices(value: str) -> frozenset[str]:
    slices = frozenset(item.strip() for item in value.split(",") if item.strip())
    if not slices:
        raise argparse.ArgumentTypeError("une tranche au moins, par exemple injection,portee")
    return slices


def _prompt(value: str) -> int:
    match = re.fullmatch(r"v?([1-9]\d*)", value)
    if match is None:
        raise argparse.ArgumentTypeError("une version de prompt, par exemple v2")
    return int(match[1])


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m popote_api.ia.evals", description=__doc__)
    parser.add_argument("--jeu", type=Path, action="append", required=True)
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--maillon")
    target.add_argument("--candidats", type=_candidates, help="palier/modèle[:réflexion],…")
    parser.add_argument("--config", type=Path, help="llm-config.yaml ; celui de l'API par défaut")
    parser.add_argument("--budget-usd", type=budget_microusd, help="le plafond de toute l'exécution")
    parser.add_argument("--simule", action="store_true")
    parser.add_argument(
        "--reflexion", type=ThinkingLevel, help="avec --maillon ; celle de la tâche par défaut"
    )
    parser.add_argument("--prompt-a", type=_prompt)
    parser.add_argument("--prompt-b", type=_prompt)
    parser.add_argument("--etage", type=int, choices=(1, 2, 3), default=1)
    parser.add_argument("--tranches", type=_slices, help="les tranches de l'étage 3")
    parser.add_argument("--donnees", type=Path, default=MEDIA_ROOT, help="les fichiers, un dossier par jeu")
    parser.add_argument("--rapports", type=Path, default=Path("evals/ia/rapports"))
    parser.add_argument("--baselines", type=Path, default=Path("evals/ia/baselines.md"))
    return parser


def _check_start(arguments: argparse.Namespace, config: LlmConfig) -> None:
    if (arguments.prompt_a is None) != (arguments.prompt_b is None):
        raise StartRefusedError("--prompt-a et --prompt-b vont ensemble")
    if arguments.prompt_a is not None and (len(arguments.jeu) > 1 or len(_candidates_of(arguments)) > 1):
        raise StartRefusedError("--prompt-a et --prompt-b comparent deux prompts sur un jeu et un maillon")
    if arguments.reflexion is not None and arguments.candidats is not None:
        raise StartRefusedError("--reflexion va avec --maillon ; avec --candidats, maillon:réflexion")
    if (arguments.etage == 3) != (arguments.tranches is not None):
        raise StartRefusedError("--tranches va avec --etage 3, et l'étage 3 avec --tranches")
    for candidate in _candidates_of(arguments):
        if candidate.link not in config.links:
            raise StartRefusedError(f"{candidate.link} n'est pas un maillon de la configuration")


def _check_real_start(arguments: argparse.Namespace, environ: Mapping[str, str], estimate: int) -> None:
    if environ.get(REAL_RUN_VARIABLE) != "1":
        raise StartRefusedError(f"une passe réelle demande {REAL_RUN_VARIABLE}=1")
    if arguments.budget_usd is None:
        raise StartRefusedError("une passe réelle demande --budget-usd")
    if estimate > arguments.budget_usd:
        raise StartRefusedError(
            f"le coût estimé, {usd(estimate)}, dépasse le plafond de {usd(arguments.budget_usd)}"
        )


def _candidates_of(arguments: argparse.Namespace) -> tuple[Candidate, ...]:
    if arguments.candidats is not None:
        return tuple(arguments.candidats)
    return (Candidate(arguments.maillon, arguments.reflexion),)


def _thinking(candidate: Candidate, config: LlmConfig, task: str) -> ThinkingLevel | None:
    """Comme le routeur : celle demandée, sinon celle de la tâche ; aucune pour un modèle sans réflexion."""
    levels = config.models[model_id_of(candidate.link)].thinking_levels
    if candidate.thinking is not None and candidate.thinking not in levels:
        raise StartRefusedError(f"{candidate.link} ne prend pas la réflexion {candidate.thinking}")
    if not levels:
        return None
    thinking = candidate.thinking or config.tasks[task].thinking
    if thinking is not None and thinking not in levels:
        raise StartRefusedError(f"{candidate.link} ne prend pas la réflexion {thinking} : --reflexion")
    return thinking


def _subjects(
    name: str, media: Media, prompts: Sequence[int | None], config: LlmConfig
) -> tuple[Subject, ...]:
    try:
        if (build := _MODULE_SUBJECTS.get(name)) is not None:
            return tuple(build(media, prompt, config) for prompt in prompts)
        return tuple(subject_for(name, prompt) for prompt in prompts)
    except FileNotFoundError as error:
        raise StartRefusedError(f"prompt absent : {Path(str(error.filename)).name}") from error
    except LookupError as error:
        raise StartRefusedError(str(error)) from error


def _staged(dataset: Dataset, arguments: argparse.Namespace) -> Dataset:
    if arguments.etage == 2:
        return sample(dataset, STAGE_TWO_CASES)
    if arguments.etage == 3:
        return only_slices(dataset, arguments.tranches)
    return dataset


def _load(arguments: argparse.Namespace, environ: Mapping[str, str], config: LlmConfig) -> list[_Played]:
    prompts = [arguments.prompt_a, arguments.prompt_b] if arguments.prompt_a is not None else [None]
    # Le jeu privé mesure le modèle retenu sur l'usage réel : ni tirage, ni comparaison de prompts.
    private_root = environ.get(PRIVATE_DIRECTORY_VARIABLE)
    with_private = private_root is not None and arguments.etage == 1 and arguments.prompt_a is None
    played = []
    try:
        for path in arguments.jeu:
            dataset = _staged(load_dataset(path), arguments)
            media = load_media(dataset, arguments.donnees / dataset.name)
            private = None
            if with_private and (found := load_private(Path(str(private_root)), dataset.name)) is not None:
                private_media = load_media(found, Path(str(private_root)) / dataset.name)
                # Des sujets à part : un cas privé peut porter l'identifiant d'un cas public.
                private = _Played(found, _subjects(found.name, private_media, [None], config), private_media)
            played.append(_Played(dataset, _subjects(dataset.name, media, prompts, config), media, private))
    except (OSError, DatasetError) as error:
        raise StartRefusedError(str(error)) from error
    # Le nom d'un rapport tient au nom et à la version du jeu : deux fois le même, l'un écraserait l'autre.
    if len({(game.dataset.name, game.dataset.version) for game in played}) != len(played):
        raise StartRefusedError("un jeu en double")
    return played


def _preflight(
    played: Sequence[_Played], candidates: Sequence[Candidate], config: LlmConfig, cadence: Cadence
) -> list[_Pass]:
    """Chaque appel de l'exécution, construit avant le premier envoi ; les passes dans leur ordre."""
    passes = []
    for game, candidate in itertools.product(played, candidates):
        thinking = _thinking(candidate, config, game.subjects[0].task)
        estimates, days = [], Fraction(0)
        for checked in (game, game.private):
            if checked is None:
                continue
            try:
                estimates.append(
                    estimate_microusd(
                        checked.dataset,
                        checked.subjects,
                        config=config,
                        link=candidate.link,
                        thinking=thinking,
                    )
                )
                if cadence.paces(candidate.link):
                    _check_paced(checked, candidate.link, thinking, config, cadence)
                    units = estimate_units(
                        checked.dataset,
                        checked.subjects,
                        config=config,
                        link=candidate.link,
                        thinking=thinking,
                    )
                    days += cadence.days(candidate.link, units)
            except ValueError as error:
                if checked is game.private:
                    # Le message nommerait le cas.
                    raise StartRefusedError(
                        f"{checked.dataset.name} (jeu privé) : un cas que le sujet ne sait pas lire"
                    ) from None
                raise StartRefusedError(str(error)) from error
        passes.append(
            _Pass(
                game,
                candidate,
                thinking,
                estimate_microusd=estimates[0],
                private_estimate_microusd=sum(estimates[1:]),
                days=days,
            )
        )
    return passes


def _check_paced(
    game: _Played, link: str, thinking: ThinkingLevel | None, config: LlmConfig, cadence: Cadence
) -> None:
    """Un appel qu'une limite du maillon ne laisserait jamais partir arrête tout avant de partir."""
    for subject in game.subjects:
        max_audio_seconds = config.tasks[subject.task].max_audio_seconds or 0
        for call in calls(game.dataset, subject, config=config, link=link, thinking=thinking):
            if (exceeded := cadence.exceeded(link, cadence.worst(call, max_audio_seconds))) is not None:
                raise StartRefusedError(f"{_pass_name(game, link, thinking)} : un appel de {exceeded}")


def _announce(passes: Sequence[_Pass], budget: int | None) -> int:
    """L'estimation de chaque passe et leur somme, affichées avant tout refus : la somme est rendue."""
    for planned in passes:
        name = _pass_name(planned.game, planned.candidate.link, planned.thinking)
        print(f"estimé {name} : {usd(planned.estimate_microusd)}")
        if (private := planned.game.private) is not None:
            private_name = _pass_name(private, planned.candidate.link, planned.thinking)
            print(f"estimé {private_name} : {usd(planned.private_estimate_microusd)}")
    paced = [planned for planned in passes if planned.days]
    for planned in paced:
        name = _pass_name(planned.game, planned.candidate.link, planned.thinking)
        print(f"calendrier {name} : {_days(planned.days)}")
    if paced:
        # Les passes partent l'une après l'autre : leurs jours s'ajoutent.
        total_days = sum((planned.days for planned in paced), Fraction(0))
        print(f"calendrier : {_days(total_days)} au moins, à {SHARE_OF_DAY} de chaque limite du jour")
    total = sum(planned.estimate_microusd + planned.private_estimate_microusd for planned in passes)
    ceiling = f", plafond {usd(budget)}" if budget is not None else ""
    # Le refus qui suit part sur la sortie d'erreur : l'estimation le précède, même à travers un tube.
    print(f"coût estimé : {usd(total)}, arrêt au-delà de {usd(overrun_limit(total))}{ceiling}", flush=True)
    return total


def overrun_limit(estimate: int) -> int:
    return math.ceil(OVERRUN_FACTOR * estimate)


def _pass_name(game: _Played, link: str, thinking: ThinkingLevel | None) -> str:
    private = " (jeu privé)" if game.dataset.version is None else ""
    return f"{game.dataset.name}{private} {link} {thinking or 'sans réflexion'}"


def _days(days: Fraction) -> str:
    written = f"{days:.1f}"
    unit = "jours" if Fraction(written) >= 2 else "jour"
    return f"{written.replace('.', ',')} {unit}"


def _simulated(dataset: Dataset, subjects: Sequence[Subject], link: str) -> SimulatedModel:
    steps: list[Step] = [
        step
        for case in dataset.cases
        for subject in subjects
        if subject.calls_model(case)
        for step in subject.ideal(case)
    ]
    return SimulatedModel({link: steps})


@dataclass
class _Execution:
    """Ce que les passes d'une exécution partagent : un plafond, une estimation, un horodatage, les clients
    réels."""

    arguments: argparse.Namespace
    config: LlmConfig
    clients: Mapping[ProviderTier, ModelClient]
    # `None` en simulé : rien n'y part vers un fournisseur.
    cadence: Cadence | None
    started: datetime
    estimate_microusd: int
    spent_microusd: int = 0
    # L'estimation des seules passes parties : la dépense se mesure à elle, au fil de l'exécution.
    started_estimate_microusd: int = 0
    costs: list[dict[str, Any]] = field(default_factory=list)

    def remaining(self) -> int | None:
        budget: int | None = self.arguments.budget_usd
        return None if budget is None else budget - self.spent_microusd

    def overran(self) -> bool:
        return self.spent_microusd > overrun_limit(self.started_estimate_microusd)

    async def play(self, game: _Played, planned: _Pass, estimate: int, report: str) -> tuple[Run, ...]:
        self.started_estimate_microusd += estimate
        link = planned.candidate.link
        client = (
            self.clients[ProviderTier(tier_of(link))]
            if self.clients
            else _simulated(game.dataset, game.subjects, link)
        )
        runs = await run(
            game.dataset,
            game.subjects,
            client=client,
            config=self.config,
            link=link,
            thinking=planned.thinking,
            budget=self.remaining(),
            overrun=overrun_limit(self.started_estimate_microusd) - self.spent_microusd,
            cadence=self.cadence,
        )
        cost = sum(played.spent_microusd for played in runs)
        self.spent_microusd += cost
        self.costs.append(
            {
                "jeu": game.dataset.name,
                "prive": game.dataset.version is None,
                "maillon": link,
                "reflexion": planned.thinking,
                "estimation_microusd": estimate,
                "cout_microusd": cost,
                "cas_joues": len(runs[0].results),
                "arret": runs[0].stopped,
                "rapport": report,
            }
        )
        return runs


async def _evaluate_pass(execution: _Execution, planned: _Pass) -> bool:
    """Un jeu sur un candidat, puis son jeu privé : un rapport, et `True` s'il est accepté."""
    arguments, config = execution.arguments, execution.config
    game, candidate, thinking = planned.game, planned.candidate, planned.thinking
    dataset = game.dataset
    file_name = (
        f"{dataset.name}.v{dataset.version}-{candidate.link.replace('/', '_')}-{thinking or 'sans-reflexion'}"
        f"-etage{arguments.etage}-{execution.started:%Y%m%dT%H%M%SZ}.json"
    )
    runs = await execution.play(game, planned, planned.estimate_microusd, file_name)
    baseline = read_baselines(arguments.baselines, dataset.name)
    comparison = compare(runs[0], runs[1], baseline) if len(runs) == 2 else None
    accepted, reasons = (
        (comparison.adopted, comparison.reasons) if comparison is not None else verdict(runs[0], baseline)
    )
    private = None
    if game.private is not None and runs[0].stopped is None:
        (secret,) = await execution.play(game.private, planned, planned.private_estimate_microusd, file_name)
        cases = len(game.private.dataset.cases)
        private = private_section(secret, cases)
        reasons = [*reasons, *private_reasons(secret, cases, baseline)]
        accepted = accepted and not reasons
        print(f"jeu privé : {cases} cas")
    header: dict[str, Any] = {
        "date": execution.started.isoformat(timespec="seconds"),
        "jeu": {
            "nom": dataset.name,
            "version": dataset.version,
            "empreinte": dataset.sha256,
            "cas": len(dataset.cases),
        },
        "etage": arguments.etage,
        "tranches": sorted(arguments.tranches) if arguments.tranches is not None else None,
        "tache": game.subjects[0].task,
        "maillon": candidate.link,
        "reflexion": thinking,
        "config": config.config_version,
        "mode": "simule" if arguments.simule else "reel",
        "budget_microusd": arguments.budget_usd,
    }
    if game.media.sha256 is not None:
        header["medias"] = game.media.sha256
    report = build_report(
        header=header,
        prompts=[subject.prompt for subject in game.subjects],
        runs=runs,
        accepted=accepted,
        reasons=reasons,
        comparison=comparison,
        private=private,
    )
    path, sha256 = write_report(report, arguments.rapports, file_name)
    print(f"{path} {sha256}")
    print("accepté" if accepted else "refusé : " + " ; ".join(reasons))
    return accepted


def _write_costs(execution: _Execution) -> None:
    """Le coût par jeu et par modèle, à côté des rapports : la ligne de dépense de l'étage."""
    budget = execution.arguments.budget_usd
    summary = {
        "date": execution.started.isoformat(timespec="seconds"),
        "budget_microusd": budget,
        "estimation_microusd": execution.estimate_microusd,
        "cout_microusd": execution.spent_microusd,
        "passes": execution.costs,
    }
    directory = execution.arguments.rapports / "couts"
    path, _ = write_report(summary, directory, f"couts-{execution.started:%Y%m%dT%H%M%SZ}.json")
    for cost in execution.costs:
        private = " (jeu privé)" if cost["prive"] else ""
        print(
            f"coût {cost['jeu']}{private} {cost['maillon']} {cost['reflexion'] or 'sans réflexion'} : "
            f"{usd(cost['cout_microusd'])}"
        )
    ceiling = f" sur {usd(budget)}" if budget is not None else ""
    print(f"coût total : {usd(execution.spent_microusd)}{ceiling} ({path})")


def usd(microusd: int) -> str:
    return f"{Decimal(microusd) / MICROUSD_PER_USD:.4f} $"


async def _real_clients(
    candidates: Sequence[Candidate], config: LlmConfig
) -> Mapping[ProviderTier, ModelClient]:
    clients = build_clients(AiSettings(), config)
    if missing := sorted({tier_of(candidate.link) for candidate in candidates} - set(clients)):
        await close_clients(clients.values())
        raise StartRefusedError(f"aucune clé pour le palier {', '.join(missing)}")
    return clients


async def _evaluate(arguments: argparse.Namespace, environ: Mapping[str, str]) -> int:
    config = with_grading_task(load_llm_config(arguments.config))
    _check_start(arguments, config)
    candidates = _candidates_of(arguments)
    played = _load(arguments, environ, config)
    cadence = Cadence(config)
    passes = _preflight(played, candidates, config, cadence)
    estimate = _announce(passes, arguments.budget_usd)
    if not arguments.simule:
        _check_real_start(arguments, environ, estimate)
    clients = {} if arguments.simule else await _real_clients(candidates, config)
    execution = _Execution(
        arguments, config, clients, None if arguments.simule else cadence, datetime.now(UTC), estimate
    )
    verdicts = []
    try:
        for planned in passes:
            verdicts.append(await _evaluate_pass(execution, planned))
            if execution.costs[-1]["arret"] == BUDGET_STOP:
                break
            if execution.overran():
                print(
                    f"estimation dépassée : {usd(execution.spent_microusd)} dépensés pour "
                    f"{usd(execution.started_estimate_microusd)} estimés, arrêt"
                )
                break
    finally:
        await close_clients(clients.values())
    _write_costs(execution)
    # Une passe que le plafond ou l'estimation dépassée a empêchée ne vaut pas acceptation.
    complete = len(verdicts) == len(passes) and not execution.overran()
    return _ACCEPTED if complete and all(verdicts) else _REFUSED


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    arguments = _parser().parse_args(argv)
    try:
        return asyncio.run(_evaluate(arguments, environ))
    except StartRefusedError as error:
        print(f"départ refusé : {error}", file=sys.stderr)
        return _NOT_STARTED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], os.environ))
