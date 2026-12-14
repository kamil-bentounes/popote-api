"""Une passe d'un jeu sur un maillon : chaque cas part sur chaque prompt avant le cas suivant, pour qu'une
passe arrêtée reste appariée.

Le plafond se tient par une réserve : avant chaque cas, le pire coût de ses appels (l'entrée et la sortie
maximales de la tâche, comme le routeur réserve, pour chacun des appels qu'un cas peut faire) doit tenir dans
ce qui reste ; après, l'usage rendu est compté, ou la réserve entière quand le fournisseur ne le rend pas.

L'estimation, elle, est le coût attendu : l'entrée de chaque cas et la sortie prévue de la tâche (`estimate`
de `llm-config.yaml`, son plafond sans prévision), pour chacun des appels de sa réponse attendue. Une passe
s'arrête aussi quand sa dépense passe la limite que l'exécution tire de cette estimation (plan des
évaluations, § 1).
"""

import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from popote_api.ia.adaptateurs.base import Call, ModelClient, ModelError, Usage
from popote_api.ia.evals.cadence import Cadence
from popote_api.ia.evals.jeux import Case, Dataset
from popote_api.ia.evals.sujets import Subject, Tally
from popote_api.ia.llm_config import ChainEntry, LimitUnit, LlmConfig, ThinkingLevel
from popote_api.ia.prix import call_cost_microusd, call_units, estimate_input_tokens, worst_case_microusd

BUDGET_STOP = "plafond"
OVERRUN_STOP = "estimation_depassee"


@dataclass(frozen=True)
class CaseResult:
    case: Case
    measures: Mapping[str, bool]
    cost_microusd: int
    latency_ms: int
    tallies: Mapping[str, Tally] = field(default_factory=dict)


@dataclass(frozen=True)
class Run:
    """La passe d'un prompt ; `spent_microusd` compte aussi l'appel d'un cas écarté."""

    results: tuple[CaseResult, ...]
    spent_microusd: int
    # `None` : le jeu entier est passé ; sinon `plafond`, `estimation_depassee`, ou le code de l'erreur du
    # fournisseur.
    stopped: str | None


def calls(
    dataset: Dataset, subject: Subject, *, config: LlmConfig, link: str, thinking: ThinkingLevel | None
) -> list[Call]:
    """Les appels du jeu, construits avant le premier envoi : un cas illisible ou trop long pour la tâche
    arrête tout avant de rien dépenser."""
    task = config.tasks[subject.task]
    built = []
    for case in dataset.cases:
        try:
            subject.check(case)
        except ValueError as error:
            raise ValueError(f"{case.id} : le sujet {subject.task} ne sait pas le lire") from error
        call = Call(
            link=link,
            system=subject.system(case),
            messages=subject.messages(case),
            max_output_tokens=task.max_output_tokens,
            timeout_seconds=task.timeout_seconds,
            thinking=thinking,
        )
        if estimate_input_tokens(call) > task.max_input_tokens:
            raise ValueError(f"{case.id} : l'entrée dépasse le plafond de la tâche {subject.task}")
        built.append(call)
    return built


def estimate_microusd(
    dataset: Dataset,
    subjects: Sequence[Subject],
    *,
    config: LlmConfig,
    link: str,
    thinking: ThinkingLevel | None,
) -> int:
    """Le coût attendu de la passe. Chaque appel d'un tour d'outils y reprend l'entrée du premier, sans les
    résultats d'outils : la règle du 1,3 fois arrête la passe si l'écart est trop grand. L'audio compte la
    durée maximale de la tâche."""
    prices = config.links[link]
    return sum(
        call_cost_microusd(prices, usage)
        for usage in _expected_usages(dataset, subjects, config=config, link=link, thinking=thinking)
    )


def estimate_units(
    dataset: Dataset,
    subjects: Sequence[Subject],
    *,
    config: LlmConfig,
    link: str,
    thinking: ThinkingLevel | None,
) -> dict[LimitUnit, int]:
    """Ce que la passe attendue prend aux limites de son maillon, de la même façon que `estimate_microusd`."""
    total = dict.fromkeys(LimitUnit, 0)
    for usage in _expected_usages(dataset, subjects, config=config, link=link, thinking=thinking):
        for unit, amount in call_units(config.links[link], usage).items():
            total[unit] += amount
    return total


def _expected_usages(
    dataset: Dataset,
    subjects: Sequence[Subject],
    *,
    config: LlmConfig,
    link: str,
    thinking: ThinkingLevel | None,
) -> Iterator[Usage]:
    """L'usage attendu de chaque appel de la passe."""
    for subject in subjects:
        task = config.tasks[subject.task]
        if task.estimate is None:
            output, reasoning = task.max_output_tokens, 0
        else:
            output = task.estimate.output_tokens
            reasoning = task.estimate.thinking_tokens if thinking is not None else 0
        planned = calls(dataset, subject, config=config, link=link, thinking=thinking)
        for case, call in zip(dataset.cases, planned, strict=True):
            if not subject.calls_model(case):
                continue
            usage = Usage(
                input_tokens=estimate_input_tokens(call),
                output_tokens=output,
                thinking_tokens=reasoning,
                audio_seconds=task.max_audio_seconds or 0,
            )
            for _ in subject.ideal(case):
                yield usage


async def run(
    dataset: Dataset,
    subjects: Sequence[Subject],
    *,
    client: ModelClient,
    config: LlmConfig,
    link: str,
    thinking: ThinkingLevel | None,
    budget: int | None,
    overrun: int | None = None,
    cadence: Cadence | None = None,
) -> tuple[Run, ...]:
    """`budget` en micro-dollars ; `None` seulement en simulé. `overrun` : la dépense de la passe au-delà de
    laquelle aucun cas ne part plus. `cadence` : celle des maillons gratuits, dont l'attente ne compte pas
    dans la latence."""
    if cadence is not None and cadence.paces(link):
        max_audio_seconds = config.tasks[subjects[0].task].max_audio_seconds or 0
        client = cadence.pacing(client, max_audio_seconds=max_audio_seconds)

    def working_clock() -> float:
        """L'horloge sans les attentes de la cadence : la latence reste celle du modèle."""
        return time.monotonic() - (cadence.waited_seconds if cadence is not None else 0.0)

    planned = [calls(dataset, subject, config=config, link=link, thinking=thinking) for subject in subjects]
    per_call = worst_case_microusd(config, subjects[0].task, ChainEntry(link=link, thinking=thinking))
    reserves = [per_call * subject.max_calls for subject in subjects]
    prices = config.links[link]
    results: list[list[CaseResult]] = [[] for _ in subjects]
    spent = [0 for _ in subjects]
    stopped = None
    for index, case in enumerate(dataset.cases):
        calling = [subject.calls_model(case) for subject in subjects]
        needed = sum(reserve for reserve, calls_model in zip(reserves, calling, strict=True) if calls_model)
        if budget is not None and sum(spent) + needed > budget:
            stopped = BUDGET_STOP
            break
        if overrun is not None and sum(spent) > overrun:
            stopped = OVERRUN_STOP
            break
        paired = []
        for position, subject in enumerate(subjects):
            started = working_clock()
            try:
                judged = await subject.judge(client, planned[position][index], case)
            except ModelError as error:
                # L'appel en échec a pu coûter : il compte pour sa réserve.
                spent[position] += reserves[position]
                stopped = error.code
                break
            if not calling[position]:
                cost = 0
            elif judged.usage is None:
                cost = reserves[position]
            else:
                cost = call_cost_microusd(prices, judged.usage)
            spent[position] += cost
            latency = round((working_clock() - started) * 1000)
            paired.append(CaseResult(case, judged.measures, cost, latency, judged.tallies))
        if stopped is not None:
            # Le cas à moitié joué est écarté : les passes restent appariées.
            break
        for bucket, result in zip(results, paired, strict=True):
            bucket.append(result)
    return tuple(Run(tuple(bucket), cost, stopped) for bucket, cost in zip(results, spent, strict=True))
