"""L'oracle de la grille : le plus petit `leave` de tous les plans valides, sur les minutes entières.

Il ne doit rien à la recherche de production : il avance minute après minute et, à chaque minute, essaie de
lancer ou non chaque étape prête, avec chaque cuisinier libre. Tout plan aux débuts entiers est ainsi
atteint ; `validate` juge chaque plan complet. Il ne coupe que ce qui ne peut plus mener à un plan valide
sous sa limite. Exponentiel : réservé aux petits cas (au plus 5 blocs, une dizaine d'étapes de 1 à 6
minutes, un horizon de 24).
"""

import itertools
from collections import defaultdict

from popote_api.domain.plan.fusion import merge, merge_candidates
from popote_api.domain.plan.model import Instance, Placement, Plan, Step, precedences
from popote_api.domain.plan.scaling import OVEN, TEMPERATURE_GROUP_GAP
from popote_api.domain.plan.validation import validate
from popote_api.domain.recipes.durations import StepNature

HORIZON = 24


def exact_grid(instance: Instance) -> int | None:
    """Le plus petit `leave` d'un plan valide fini avant `HORIZON`, fusions comprises ; None sans plan."""
    best: int | None = None
    for merged in all_merges(instance):
        found = _Minutes(merged, HORIZON if best is None else best - 1).best_leave()
        if found is not None:
            best = found
    return best


def all_merges(instance: Instance) -> list[Instance]:
    """L'instance sous chaque choix de fusions, une seule fois chacune."""
    groups = merge_candidates(instance)
    instances: dict[tuple[str, ...], Instance] = {}
    for chosen in itertools.product((False, True), repeat=len(groups)):
        merged = instance
        for group, take in zip(groups, chosen, strict=True):
            if take:
                merged = merge(merged, group) or merged
        instances.setdefault(tuple(step.id for step in merged.steps), merged)
    return list(instances.values())


class _Minutes:
    def __init__(self, instance: Instance, leave_limit: int) -> None:
        self._instance = instance
        self._steps = {step.id: step for step in instance.steps}
        self._waits_for: dict[str, list[str]] = defaultdict(list)
        for before, after in precedences(instance):
            self._waits_for[after].append(before)
        self._incoming = {link.after: link for link in instance.links}
        self._placed: dict[str, Placement] = {}
        self._leave_limit = leave_limit
        self._best: int | None = None

    def best_leave(self) -> int | None:
        self._minute(0)
        return self._best

    def _minute(self, minute: int) -> None:
        if len(self._placed) == len(self._steps):
            self._judge()
            return
        waiting = [step for step in self._instance.steps if step.id not in self._placed]
        if any(self._too_late(step, minute) for step in waiting) or not self._cooks_have_time(
            waiting, minute
        ):
            return
        ready = [
            step
            for step in waiting
            if all(
                before in self._placed and self._placed[before].end <= minute
                for before in self._waits_for[step.id]
            )
        ]
        self._decide(minute, ready, 0)

    def _too_late(self, step: Step, minute: int) -> bool:
        end = minute + step.duration
        if end > HORIZON or (step.nature is not StepNature.ALONE and end > self._leave_limit):
            return True
        link = self._incoming.get(step.id)
        return (
            link is not None
            and link.before in self._placed
            and minute > self._placed[link.before].end + link.max_gap
        )

    def _cooks_have_time(self, waiting: list[Step], minute: int) -> bool:
        """Les gestes qui attendent tiennent-ils dans le temps libre des cuisiniers d'ici la limite ?"""
        free_from = dict.fromkeys(self._instance.cooks, minute)
        for placement in self._placed.values():
            if placement.cook is not None:
                free_from[placement.cook] = max(free_from[placement.cook], placement.end)
        work = sum(step.duration for step in waiting if step.nature is not StepNature.ALONE)
        return work <= sum(self._leave_limit - start for start in free_from.values())

    def _decide(self, minute: int, ready: list[Step], index: int) -> None:
        """Lance ou non chaque étape prête à cette minute, puis passe à la suivante."""
        if index == len(ready):
            self._minute(minute + 1)
            return
        step = ready[index]
        end = minute + step.duration
        if self._appliance_has_room(step, minute):
            for cook in self._free_cooks(step, minute):
                self._placed[step.id] = Placement(step.id, cook, minute, end)
                self._decide(minute, ready, index + 1)
                del self._placed[step.id]
        self._decide(minute, ready, index + 1)

    def _free_cooks(self, step: Step, minute: int) -> list[int | None]:
        """De ceux qui n'ont encore rien fait, le premier seul : ils se valent."""
        if step.nature is StepNature.ALONE:
            return [None]
        working = {placement.cook for placement in self._placed.values() if placement.cook is not None}
        first_idle = [cook for cook in self._instance.cooks if cook not in working][:1]
        return [
            cook
            for cook in [*sorted(working), *first_idle]
            if not any(
                placement.cook == cook and placement.end > minute for placement in self._placed.values()
            )
        ]

    def _appliance_has_room(self, step: Step, minute: int) -> bool:
        """Tout ce qui tourne a commencé avant : la charge de l'appareil ne monte plus qu'aux débuts à venir,
        qui se mesurent à leur tour."""
        if step.appliance is None:
            return True
        running = [
            self._steps[placement.step]
            for placement in self._placed.values()
            if placement.end > minute and self._steps[placement.step].appliance == step.appliance
        ]
        capacity = self._instance.appliances.get(step.appliance, 0)
        if sum(other.places for other in running) + step.places > capacity:
            return False
        return (
            step.appliance != OVEN
            or step.temperature is None
            or all(
                other.temperature is None
                or abs(other.temperature - step.temperature) <= TEMPERATURE_GROUP_GAP
                for other in running
            )
        )

    def _judge(self) -> None:
        placements = tuple(
            sorted(self._placed.values(), key=lambda placement: (placement.start, placement.step))
        )
        leave = max((placement.end for placement in placements if placement.cook is not None), default=0)
        if leave <= self._leave_limit and not validate(Plan(self._instance, placements)):
            self._best = leave
            self._leave_limit = leave - 1
