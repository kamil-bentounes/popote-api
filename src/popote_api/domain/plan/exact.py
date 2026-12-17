"""La recherche exacte : une recherche en profondeur sur la grille des minutes, pour les menus
d'au plus six blocs et 24 étapes.

Le générateur pose chaque bloc d'un coup, au plus tôt : il manque les plans où une étape attend une minute de
plus pour laisser passer le geste d'un autre bloc. Sur un petit menu, la recherche exacte essaie chaque
minute de début et chaque cuisinier de chaque étape, sous chaque choix de fusions, et fait juger chaque plan
complet par `validate`. Un budget d'unités la borne sans horloge ; seule une recherche qui a tout essayé
prouve qu'aucun plan ne passe sous sa limite.
"""

import graphlib
import itertools
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from popote_api.domain.plan.fusion import merge, merge_candidates
from popote_api.domain.plan.model import Instance, Placement, Plan, Step, precedences
from popote_api.domain.plan.scaling import OVEN, TEMPERATURE_GROUP_GAP, oven_temperature
from popote_api.domain.plan.validation import Rule, cookings_without_exit, oven_violations, validate
from popote_api.domain.recipes.durations import StepNature

MAX_BLOCKS: Final = 6
# Une unité coûte plus cher à chaque étape de plus : 250 000 unités prenaient 5 s sur 10 étapes, 50 s sur 144
# (docs/plan-de-cuisine.md, « Le pire cas »). Les cas de référence qu'elle améliore en ont au plus 10.
MAX_EXACT_STEPS: Final = 24
HORIZON: Final = 120
# Une unité : un début et un cuisinier essayés pour une étape, ou un plan complet jugé. Le cas de référence
# que seule la recherche exacte ramène sous les 5 % en demande 133 000 ; à 250 000, le pire cas prenait
# 38,7 s sur le conteneur d'essai, au-delà des 30 s (docs/plan-de-cuisine.md, « Le pire cas »).
UNITS: Final = 150_000


class NoPlanReason(StrEnum):
    PROVED_IMPOSSIBLE = "proved_impossible"  # aucun plan de moins de `HORIZON` minutes
    NOT_FOUND = "not_found"  # la recherche s'est arrêtée avant d'avoir tout essayé


@dataclass(frozen=True, slots=True)
class ExactResult:
    plan: Plan | None  # le plan au plus petit `leave` trouvé sous la limite
    exhausted: bool  # tout a été essayé : sans plan, aucun ne passe sous la limite


def exact_plan(instance: Instance, *, leave_limit: int) -> ExactResult:
    """Le plan au plus petit `leave`, au plus `leave_limit`, fini avant `HORIZON`."""
    progress = _Progress(leave_limit)
    try:
        for merged in _merge_choices(instance):
            _Grid(merged, progress).explore()
    except _OutOfUnits:
        return ExactResult(progress.best, exhausted=False)
    return ExactResult(progress.best, exhausted=True)


def _merge_choices(instance: Instance) -> Iterator[Instance]:
    """L'instance sous chaque choix de fusions, une seule fois chacune."""
    groups = merge_candidates(instance)
    seen: set[tuple[str, ...]] = set()
    for chosen in itertools.product((False, True), repeat=len(groups)):
        merged = instance
        for group, take in zip(groups, chosen, strict=True):
            if take:
                merged = merge(merged, group) or merged
        key = tuple(step.id for step in merged.steps)
        if key not in seen:
            seen.add(key)
            yield merged


class _OutOfUnits(Exception):
    pass


class _Progress:
    """Ce que partagent les choix de fusions : le meilleur plan, la limite qu'il fixe, les unités."""

    def __init__(self, leave_limit: int) -> None:
        self.best: Plan | None = None
        self.leave_limit = leave_limit
        self._units_left = UNITS

    def spend(self) -> None:
        self._units_left -= 1
        if self._units_left < 0:
            raise _OutOfUnits

    def offer(self, plan: Plan) -> None:
        leave = max((p.end for p in plan.placements if p.cook is not None), default=0)
        if leave <= self.leave_limit and not validate(plan):
            self.best = plan
            self.leave_limit = leave - 1


class _Grid:
    def __init__(self, instance: Instance, progress: _Progress) -> None:
        sorter: graphlib.TopologicalSorter[str] = graphlib.TopologicalSorter()
        for step in instance.steps:
            sorter.add(step.id)
        self._waits_for: dict[str, list[str]] = defaultdict(list)
        for before, after in precedences(instance):
            sorter.add(after, before)
            self._waits_for[after].append(before)
        self._instance = instance
        self._progress = progress
        self._steps = {step.id: step for step in instance.steps}
        self._order = [self._steps[step_id] for step_id in sorter.static_order()]
        self._incoming = {link.after: link for link in instance.links}
        self._pins = {pin.step: pin.cook for pin in instance.pins}
        self._last_dish = max(
            (index for index, step in enumerate(self._order) if _is_dish(step)), default=None
        )
        self._placed: dict[str, Placement] = {}

    def explore(self) -> None:
        if not cookings_without_exit(self._instance) and all(
            self._fits_its_appliance(step) for step in self._instance.steps
        ):
            self._place(0)

    def _fits_its_appliance(self, step: Step) -> bool:
        """Sans quoi aucun début ne convient : inutile d'essayer les autres étapes avant de le voir."""
        return step.appliance is None or step.places <= self._instance.appliances.get(step.appliance, -1)

    def _place(self, index: int) -> None:
        if index == len(self._order):
            self._progress.spend()
            placements = sorted(self._placed.values(), key=lambda p: (p.start, p.step))
            self._progress.offer(Plan(self._instance, tuple(placements)))
            return
        if not self._may_beat_the_limit(index):
            return
        step = self._order[index]
        for start in self._starts(step):
            end = start + step.duration
            if step.nature is not StepNature.ALONE and end > self._progress.leave_limit:
                return
            if not self._appliance_accepts(step, start, end):
                self._progress.spend()
                continue
            for cook in self._free_cooks(step, start, end):
                self._progress.spend()
                self._placed[step.id] = Placement(step.id, cook, start, end)
                if index != self._last_dish or self._oven_changes_in_time():
                    self._place(index + 1)
                del self._placed[step.id]

    def _may_beat_the_limit(self, index: int) -> bool:
        """Les gestes qui restent tiennent-ils sous la limite ? Aucun ne finit avant la fin au plus tôt de ce
        qu'il attend, et ensemble ils ne dépassent pas le temps que les cuisiniers ont encore."""
        ends = {step_id: placement.end for step_id, placement in self._placed.items()}
        remaining = 0
        for step in self._order[index:]:
            ends[step.id] = (
                max((ends[before] for before in self._waits_for[step.id]), default=0) + step.duration
            )
            if step.nature is not StepNature.ALONE:
                if ends[step.id] > self._progress.leave_limit:
                    return False
                remaining += step.duration
        taken = sum(p.end - p.start for p in self._placed.values() if p.cook is not None)
        return taken + remaining <= len(self._instance.cooks) * self._progress.leave_limit

    def _oven_changes_in_time(self) -> bool:
        """Tous les plats posés, et les préchauffages qu'ils attendent avant eux, l'écart entre deux plats
        voisins et le premier plat après un préchauffage ne peuvent plus changer : un plan qui les manque se
        coupe ici plutôt qu'à chacune de ses feuilles. Plus tôt, un plat à venir pourrait encore
        s'intercaler entre eux."""
        return not any(
            violation.rule in (Rule.OVEN_CHANGE, Rule.OVEN_PREHEAT)
            for violation in oven_violations(self._steps, self._placed)
        )

    def _starts(self, step: Step) -> range:
        earliest = max((self._placed[before].end for before in self._waits_for[step.id]), default=0)
        if step.id in self._pins:
            return range(earliest, 1)
        latest = HORIZON - step.duration
        if (link := self._incoming.get(step.id)) is not None:
            latest = min(latest, self._placed[link.before].end + link.max_gap)
        return range(earliest, latest + 1)

    def _free_cooks(self, step: Step, start: int, end: int) -> list[int | None]:
        """Les cuisiniers libres ; de ceux qui n'ont encore rien fait, le premier seul : ils se valent.
        Celui qui tient une étape en cours ne vaut pas les autres : il compte d'emblée parmi ceux qui ont
        à faire."""
        if step.nature is StepNature.ALONE:
            return [None]
        if step.id in self._pins:
            candidates = [self._pins[step.id]]
        else:
            working = {
                cook
                for cook in [*self._pins.values(), *(p.cook for p in self._placed.values())]
                if cook is not None
            }
            first_idle = [cook for cook in self._instance.cooks if cook not in working][:1]
            candidates = [*sorted(working), *first_idle]
        return [
            cook
            for cook in candidates
            if not any(p.cook == cook and p.start < end and start < p.end for p in self._placed.values())
        ]

    def _appliance_accepts(self, step: Step, start: int, end: int) -> bool:
        if step.appliance is None:
            return True
        capacity = self._instance.appliances[step.appliance]
        sharing = [
            p
            for p in self._placed.values()
            if self._steps[p.step].appliance == step.appliance and p.start < end and start < p.end
        ]
        # La charge ne monte qu'au début d'une étape : il suffit de la mesurer à ces instants.
        for instant in {start} | {p.start for p in sharing if p.start > start}:
            taken = sum(self._steps[p.step].places for p in sharing if p.start <= instant < p.end)
            if taken + step.places > capacity:
                return False
        temperature = oven_temperature(step)
        if temperature is None:
            return True
        return all(
            (other := oven_temperature(self._steps[p.step])) is None
            or abs(other - temperature) <= TEMPERATURE_GROUP_GAP
            for p in sharing
        )


def _is_dish(step: Step) -> bool:
    """Un plat qui cuit au four à sa température, préchauffage exclu : ce que juge le changement du four."""
    return step.appliance == OVEN and step.temperature is not None and step.label_code is None
