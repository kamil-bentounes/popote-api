"""Les bornes basses d'un plan (spec Cuisiner § 10.3 « près du meilleur ») : à taille réelle, l'optimum ne se
prouve pas, mais aucun plan ne passe sous ces bornes. Elles se calculent sur l'instance du plan, fusions
comprises : une fusion raccourcit les gestes, la borne de l'instance d'avant ne tiendrait plus.
"""

import graphlib
from collections import defaultdict
from dataclasses import dataclass
from math import ceil

from popote_api.domain.plan.model import Instance, precedences
from popote_api.domain.recipes.durations import StepNature

_HELD = (StepNature.HANDS, StepNature.WATCH)


@dataclass(frozen=True, slots=True)
class Bounds:
    critical_path: int  # le plus long chemin d'étapes qui s'attendent : sous la fin
    held_path: int  # le plus long de ces chemins qui finit par un geste ou une surveillance : sous `leave`
    hands_per_cook: int  # les minutes de gestes et de surveillance, partagées entre les cuisiniers
    appliance_load: dict[str, int]  # par appareil, ses minutes de plats partagées entre ses places

    @property
    def leave(self) -> int:
        return max(self.held_path, self.hands_per_cook)

    @property
    def finish(self) -> int:
        return max(self.critical_path, self.leave, *self.appliance_load.values())


def bounds(instance: Instance) -> Bounds:
    ends = _earliest_ends(instance)
    held = [step for step in instance.steps if step.nature in _HELD]
    load: dict[str, int] = defaultdict(int)
    for step in instance.steps:
        if step.appliance is not None:
            load[step.appliance] += step.duration * step.places
    return Bounds(
        critical_path=max(ends.values(), default=0),
        held_path=max((ends[step.id] for step in held), default=0),
        hands_per_cook=ceil(sum(step.duration for step in held) / max(1, len(instance.cooks))),
        appliance_load={name: ceil(load[name] / places) for name, places in instance.appliances.items()},
    )


def _earliest_ends(instance: Instance) -> dict[str, int]:
    """Pour chaque étape, la fin la plus tôt possible : sa durée et celle du plus long chemin qui y mène."""
    preceding: dict[str, list[str]] = defaultdict(list)
    sorter: graphlib.TopologicalSorter[str] = graphlib.TopologicalSorter()
    for step in instance.steps:
        sorter.add(step.id)
    for before, after in precedences(instance):
        sorter.add(after, before)
        preceding[after].append(before)
    durations = {step.id: step.duration for step in instance.steps}
    ends: dict[str, int] = {}
    for step_id in sorter.static_order():
        ends[step_id] = durations[step_id] + max((ends[before] for before in preceding[step_id]), default=0)
    return ends
