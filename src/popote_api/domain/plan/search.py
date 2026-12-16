"""La recherche du plan (spec Cuisiner § 10.3 « ce que le plan cherche ») : le générateur essaie des ordres
et des fusions, la recherche garde le meilleur plan.

Trois candidats sont toujours essayés : le plan d'un seul cuisinier, l'ordre du menu et, s'il y en a un,
l'ordre du plan précédent avec ses fusions. Le plan rendu n'est donc jamais plus long que celui d'un seul
cuisinier. Puis viennent des essais, bornés par un budget d'unités de travail et jamais par l'horloge : des
fusions et des ordres tirés au hasard, puis l'échange de deux étapes voisines du meilleur plan. Un essai
abandonne dès qu'il retient un cuisinier plus longtemps que le meilleur plan. L'appelant sème le hasard : les
mêmes entrées et la même graine rendent le même plan. Un petit menu passe par la recherche exacte, qui
cherche un plan plus court que le meilleur ou, faute de plan, dit si elle a prouvé qu'il n'y en a pas. Le
meilleur plan donne enfin à un autre cuisinier chaque étape qu'il ferait au même instant pour un meilleur
score : aucun essai ne change le cuisinier d'une étape sans en changer l'ordre.
"""

import bisect
import graphlib
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, replace
from random import Random
from typing import Final

from popote_api.domain.plan.exact import HORIZON, MAX_BLOCKS, MAX_EXACT_STEPS, NoPlanReason, exact_plan
from popote_api.domain.plan.fusion import merge, merge_candidates, merged_id
from popote_api.domain.plan.generator import Budget, generate
from popote_api.domain.plan.model import Instance, Placement, Plan, precedences
from popote_api.domain.plan.validation import Violation, validate

# Fixés par la mesure du pire cas (docs/plan-de-cuisine.md, « Le pire cas »).
UNITS_PER_STEP: Final = 2000
MAX_TRIALS: Final = 600
# La part des essais permis et des unités que prennent les essais au hasard ; le reste échange deux étapes
# voisines du meilleur plan.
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
    instance: Instance,
    *,
    seed: int,
    previous: Plan | None = None,
    units: int | None = None,
    check_every_plan: bool = False,
) -> SearchResult:
    """`units` : le budget des essais ; par défaut, proportionnel aux étapes. Les candidats obligatoires ne
    le dépensent pas et ne sont jamais abandonnés : le plan rendu n'est jamais plus long que le leur, quel
    que soit le budget. `check_every_plan` (les tests) : juger chaque plan offert, pas seulement les deux
    plans rendus."""
    budget = Budget(UNITS_PER_STEP * len(instance.steps) if units is None else units)
    units_for_swaps = budget.left * (1 - RANDOM_SHARE)
    rng = Random(seed)  # noqa: S311 : un hasard semé, pour rendre la recherche rejouable
    groups = merge_candidates(instance)
    menu_order = [step.id for step in instance.steps]
    best = _Best(previous, check_every_plan)
    sequential = generate(instance, menu_order, restricted_to=frozenset(instance.cooks[:1]))
    best.offer(sequential)
    best.offer(generate(instance, menu_order))
    evaluations = 2
    if previous is not None:
        previous_steps = {step.id for step in previous.instance.steps}
        merges = [merged_id(group) in previous_steps for group in groups]
        best.offer(generate(_merged(instance, groups, merges), _order(previous)))
        evaluations += 1
    trials = 0
    while trials < MAX_TRIALS and budget.left > 0:
        leave_limit = None if best.plan is None else score(best.plan).leave
        at_random = trials < int(MAX_TRIALS * RANDOM_SHARE) and budget.left > units_for_swaps
        if at_random or best.plan is None or len(best.plan.placements) < 2:
            candidate = _merged(instance, groups, [rng.random() < 0.5 for _ in groups])
            plan = generate(
                candidate, _noisy_priority(candidate, rng), leave_limit=leave_limit, budget=budget
            )
        else:
            order = _order(best.plan)
            index = rng.randrange(len(order) - 1)
            order[index], order[index + 1] = order[index + 1], order[index]
            plan = generate(best.plan.instance, order, leave_limit=leave_limit, budget=budget)
        if previous is not None and plan is not None:
            budget.left -= len(plan.placements)  # le coût de `changed`, qui parcourt les étapes du plan
        best.offer(plan)
        trials += 1
    proved_impossible = False
    if len(instance.steps) <= MAX_EXACT_STEPS and len(instance.steps) - len(instance.links) <= MAX_BLOCKS:
        exact = exact_plan(instance, leave_limit=HORIZON if best.plan is None else score(best.plan).leave - 1)
        best.offer(exact.plan)
        proved_impossible = exact.exhausted
    retained = None if best.plan is None else _handed_over(best.plan, previous)
    for plan in (retained, sequential):
        if plan is not None and (violations := validate(plan)):
            raise InvalidPlan(violations)
    if retained is not None:
        return SearchResult(retained, sequential, evaluations + trials)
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

    def __init__(self, previous: Plan | None, check_every_plan: bool) -> None:
        self._previous = previous
        self._check_every_plan = check_every_plan
        self._score: Score | None = None
        self.plan: Plan | None = None

    def offer(self, plan: Plan | None) -> None:
        if plan is None:
            return
        if self._check_every_plan and (violations := validate(plan)):
            raise InvalidPlan(violations)
        candidate = score(plan, self._previous)
        if self._score is None or candidate < self._score:
            self.plan, self._score = plan, candidate


def _handed_over(plan: Plan, previous: Plan | None) -> Plan:
    """Le plan où une étape après l'autre passe à un autre cuisinier, tant que l'échange améliore le score :
    les instants ne bougent pas, un trou se ferme ou le travail se partage mieux."""
    current = score(plan, previous)
    improved = True
    while improved:
        improved = False
        for candidate in _handovers(plan):
            if (candidate_score := score(candidate, previous)) < current:
                plan, current, improved = candidate, candidate_score, True
                break
    return plan


def _handovers(plan: Plan) -> Iterator[Plan]:
    """Chaque plan où une étape va à un autre cuisinier, libre pendant toute l'étape ; une étape épinglée
    garde le sien."""
    pinned = {pin.step for pin in plan.instance.pins}
    for index, placement in enumerate(plan.placements):
        if placement.cook is None or placement.step in pinned:
            continue
        for cook in plan.instance.cooks:
            if cook != placement.cook and not any(
                other.cook == cook and other.start < placement.end and placement.start < other.end
                for other in plan.placements
            ):
                placements = list(plan.placements)
                placements[index] = replace(placement, cook=cook)
                yield replace(plan, placements=tuple(placements))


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
