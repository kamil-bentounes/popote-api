"""La recherche du plan (spec Cuisiner § 10.3 « ce que le plan cherche ») : le générateur essaie des ordres
et des fusions, la recherche garde le meilleur plan.

Trois candidats sont toujours essayés : le plan d'un seul cuisinier, l'ordre du menu et, s'il y en a un,
l'ordre du plan précédent avec ses fusions. Le plan rendu n'est donc jamais plus long que celui d'un seul
cuisinier. Puis viennent des essais en nombre fixé, jamais bornés par l'horloge : des fusions et des ordres
tirés au hasard, puis l'échange de deux étapes voisines du meilleur plan. L'appelant sème le hasard : les
mêmes entrées et la même graine rendent le même plan. Un petit menu passe enfin par la recherche exacte, qui
cherche un plan plus court que le meilleur ou, faute de plan, dit si elle a prouvé qu'il n'y en a pas.
"""

import bisect
import graphlib
from collections import defaultdict
from dataclasses import dataclass
from random import Random
from typing import Final

from popote_api.domain.plan.exact import HORIZON, MAX_BLOCKS, NoPlanReason, exact_plan
from popote_api.domain.plan.fusion import merge, merge_candidates, merged_id
from popote_api.domain.plan.generator import generate
from popote_api.domain.plan.model import Instance, Placement, Plan, precedences
from popote_api.domain.plan.validation import Violation, validate

# Valeurs de départ (décision D1, amendement A6), que la mesure du pire cas remplace.
TRIALS_PER_STEP_AND_COOK: Final = 20
MAX_TRIALS: Final = 600
# La part des essais tirés au hasard ; le reste échange deux étapes voisines du meilleur plan.
RANDOM_SHARE: Final = 0.6
# Le bruit d'une priorité va jusqu'à la moitié du plus long chemin : il départage les chemins proches sans
# faire passer un chemin court devant le plus long.
NOISE_SHARE: Final = 0.5


@dataclass(frozen=True, slots=True, order=True)
class Score:
    """Ce que la recherche rend le plus petit possible, un champ après l'autre (amendement A8)."""

    leave: int  # le dernier instant où un geste ou une surveillance retient quelqu'un
    finish: int  # la fin de la dernière étape
    changed: int  # depuis le plan précédent : étapes d'un autre cuisinier, paires dans l'autre ordre
    idle: int  # les trous de chaque cuisinier entre son premier début et sa dernière fin
    imbalance: int  # l'écart de minutes occupées entre le cuisinier le plus chargé et le moins chargé


@dataclass(frozen=True, slots=True)
class SearchResult:
    plan: Plan | None  # nul : aucun plan trouvé
    sequential: Plan | None  # le plan d'un seul cuisinier, celui de « au lieu de »
    evaluations: int
    no_plan_reason: NoPlanReason | None = None  # nul quand il y a un plan


class InvalidPlan(Exception):
    """Le vérificateur refuse un plan du générateur : une erreur, jamais un « aucun plan »."""

    def __init__(self, violations: list[Violation]) -> None:
        super().__init__(violations)
        self.violations = violations


def search(
    instance: Instance, *, seed: int, previous: Plan | None = None, trials: int | None = None
) -> SearchResult:
    """`trials` : les essais après les candidats obligatoires ; par défaut, proportionnels aux étapes et aux
    cuisiniers, plafonnés."""
    if trials is None:
        trials = min(MAX_TRIALS, TRIALS_PER_STEP_AND_COOK * len(instance.steps) * max(1, len(instance.cooks)))
    rng = Random(seed)  # noqa: S311 : un hasard semé, pour rendre la recherche rejouable
    groups = merge_candidates(instance)
    menu_order = [step.id for step in instance.steps]
    best = _Best(previous)
    sequential = generate(instance, menu_order, restricted_to=frozenset(instance.cooks[:1]))
    best.offer(sequential)
    best.offer(generate(instance, menu_order))
    evaluations = 2
    if previous is not None:
        previous_steps = {step.id for step in previous.instance.steps}
        merges = [merged_id(group) in previous_steps for group in groups]
        best.offer(generate(_merged(instance, groups, merges), _order(previous)))
        evaluations += 1
    random_trials = int(trials * RANDOM_SHARE)
    for trial in range(trials):
        if trial < random_trials or best.plan is None or len(best.plan.placements) < 2:
            candidate = _merged(instance, groups, [rng.random() < 0.5 for _ in groups])
            best.offer(generate(candidate, _noisy_priority(candidate, rng)))
        else:
            order = _order(best.plan)
            index = rng.randrange(len(order) - 1)
            order[index], order[index + 1] = order[index + 1], order[index]
            best.offer(generate(best.plan.instance, order))
    for plan in (best.plan, sequential):
        if plan is not None and (violations := validate(plan)):
            raise InvalidPlan(violations)
    proved_impossible = False
    if len(instance.steps) - len(instance.links) <= MAX_BLOCKS:
        exact = exact_plan(instance, leave_limit=HORIZON if best.plan is None else score(best.plan).leave - 1)
        best.offer(exact.plan)
        proved_impossible = exact.exhausted
    if best.plan is not None:
        return SearchResult(best.plan, sequential, evaluations + trials)
    reason = NoPlanReason.PROVED_IMPOSSIBLE if proved_impossible else NoPlanReason.NOT_FOUND
    return SearchResult(None, sequential, evaluations + trials, reason)


def score(plan: Plan, previous: Plan | None = None) -> Score:
    busy: dict[int, list[Placement]] = {cook: [] for cook in plan.instance.cooks}
    for placement in plan.placements:
        if placement.cook is not None:
            busy.setdefault(placement.cook, []).append(placement)
    minutes = [sum(p.end - p.start for p in placements) for placements in busy.values()]
    return Score(
        leave=max((p.end for p in plan.placements if p.cook is not None), default=0),
        finish=max((p.end for p in plan.placements), default=0),
        changed=0 if previous is None else _changes(plan, previous),
        idle=sum(
            max(p.end for p in placements) - min(p.start for p in placements) - taken
            for placements, taken in zip(busy.values(), minutes, strict=True)
            if placements
        ),
        imbalance=max(minutes, default=0) - min(minutes, default=0),
    )


class _Best:
    """Le meilleur plan offert jusqu'ici ; à score égal, le premier reste."""

    def __init__(self, previous: Plan | None) -> None:
        self._previous = previous
        self._score: Score | None = None
        self.plan: Plan | None = None

    def offer(self, plan: Plan | None) -> None:
        if plan is None:
            return
        candidate = score(plan, self._previous)
        if self._score is None or candidate < self._score:
            self.plan, self._score = plan, candidate


def _changes(plan: Plan, previous: Plan) -> int:
    """Les étapes communes qui changent de cuisinier, plus les paires d'entre elles dans l'autre ordre."""
    rank = {placement.step: index for index, placement in enumerate(sorted(previous.placements, key=_start))}
    cook = {placement.step: placement.cook for placement in previous.placements}
    common = [placement for placement in sorted(plan.placements, key=_start) if placement.step in rank]
    changed = sum(placement.cook != cook[placement.step] for placement in common)
    seen: list[int] = []
    for placement in common:
        changed += len(seen) - bisect.bisect_right(seen, rank[placement.step])
        bisect.insort(seen, rank[placement.step])
    return changed


def _merged(instance: Instance, groups: list[tuple[str, ...]], merges: list[bool]) -> Instance:
    """L'instance où chaque groupe choisi fusionne, s'il le peut encore."""
    for group, chosen in zip(groups, merges, strict=True):
        if chosen:
            instance = merge(instance, group) or instance
    return instance


def _noisy_priority(instance: Instance, rng: Random) -> list[str]:
    """Les étapes dont le plus long chemin restant, allongé d'un bruit, est le plus long d'abord."""
    remaining = _longest_remaining(instance)
    spread = NOISE_SHARE * max(remaining.values(), default=0)
    noisy = {step_id: length + rng.uniform(0, spread) for step_id, length in remaining.items()}
    return sorted(noisy, key=lambda step_id: (-noisy[step_id], step_id))


def _longest_remaining(instance: Instance) -> dict[str, int]:
    """Pour chaque étape, dans l'ordre de l'instance : sa durée et celle du plus long chemin qui la suit."""
    following: dict[str, list[str]] = defaultdict(list)
    sorter: graphlib.TopologicalSorter[str] = graphlib.TopologicalSorter()
    for step in instance.steps:
        sorter.add(step.id)
    for before, after in precedences(instance):
        sorter.add(after, before)
        following[before].append(after)
    durations = {step.id: step.duration for step in instance.steps}
    remaining: dict[str, int] = {}
    for step_id in reversed(list(sorter.static_order())):
        remaining[step_id] = durations[step_id] + max(
            (remaining[after] for after in following[step_id]), default=0
        )
    return {step.id: remaining[step.id] for step in instance.steps}


def _order(plan: Plan) -> list[str]:
    return [placement.step for placement in sorted(plan.placements, key=_start)]


def _start(placement: Placement) -> tuple[int, str]:
    return placement.start, placement.step
