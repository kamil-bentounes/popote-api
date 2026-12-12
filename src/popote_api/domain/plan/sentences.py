"""Ce que le plan dit de lui-même (spec Cuisiner § 10.2 « ce que le plan montre ») : des phrases prises dans
une liste fermée, remplies de codes et de nombres, « au lieu de » et le goulot. L'écran compose le texte ;
un cuisinier y est un rang, jamais un prénom.
"""

import itertools
from dataclasses import dataclass, replace
from typing import Final

from popote_api.domain.plan.bounds import bounds, earliest_ends
from popote_api.domain.plan.model import Instance, Plan, Step
from popote_api.domain.plan.scaling import OVEN
from popote_api.domain.plan.search import SearchResult, score, search
from popote_api.domain.recipes.durations import StepNature

MAX_SENTENCES: Final = 3
# En dessous, « au lieu de » ne vaut pas d'être dit ; une place de plus non plus.
INSTEAD_OF_MIN_GAIN: Final = 10
BOTTLENECK_MIN_GAIN: Final = 5
# La session ne prend pas d'appareil de plus de places : le goulot ne propose pas l'impossible.
MAX_APPLIANCE_PLACES: Final = 8


@dataclass(frozen=True, slots=True)
class Merged:
    recipes: tuple[str, ...]
    gesture: str
    food: str


@dataclass(frozen=True, slots=True)
class OvenChain:
    recipes: tuple[str, str]


@dataclass(frozen=True, slots=True)
class DuringCooking:
    cooking_recipe: str
    working_recipe: str


@dataclass(frozen=True, slots=True)
class SharedWork:
    cooks: tuple[int, ...]
    minutes: tuple[int, ...]  # celles de chaque cuisinier de `cooks`


@dataclass(frozen=True, slots=True)
class LongestFirst:
    recipe: str


type Sentence = Merged | OvenChain | DuringCooking | SharedWork | LongestFirst


@dataclass(frozen=True, slots=True)
class Bottleneck:
    appliance: str
    places: int
    places_plus_one: int
    gain_minutes: int


def sentences(instance: Instance, plan: Plan) -> tuple[Sentence, ...]:
    """Ce que le plan a gagné, dans l'ordre de la spec, trois phrases au plus. `instance` : celle que la
    recherche a reçue, avant les fusions ; `plan` : le plan qu'elle a retenu."""
    menu = list(dict.fromkeys(step.recipes[0] for step in instance.steps if len(step.recipes) == 1))
    steps = {step.id: step for step in plan.instance.steps}
    found = [
        _merged(instance, plan, menu),
        _oven_chain(plan, steps),
        _during_cooking(plan, steps),
        _shared_work(plan),
        _longest_first(instance, plan, steps, menu),
    ]
    return tuple(sentence for sentence in found if sentence is not None)[:MAX_SENTENCES]


def instead_of(result: SearchResult) -> int | None:
    """Le `leave` du plan d'un seul cuisinier, s'il y en a un et que le plan rendu gagne assez sur lui."""
    if result.plan is None or result.sequential is None:
        return None
    sequential = score(result.sequential).leave
    return sequential if sequential - score(result.plan).leave >= INSTEAD_OF_MIN_GAIN else None


def bottleneck(instance: Instance, plan: Plan, *, seed: int) -> Bottleneck | None:
    """L'appareil le plus chargé parmi ceux qui sont pleins à un moment du plan, si une place de plus fait
    gagner assez. `plan` est celui que la recherche a rendu pour `instance` et `seed`, avec ses essais par
    défaut : elle est rejouée de même, l'appareil élargi."""
    steps = {step.id: step for step in plan.instance.steps}
    loads = bounds(plan.instance).appliance_load
    full = [name for name, places in instance.appliances.items() if _is_full(plan, steps, name, places)]
    if not full:
        return None
    appliance = max(full, key=lambda name: (loads[name], name))
    places = instance.appliances[appliance]
    if places >= MAX_APPLIANCE_PLACES:
        return None
    wider = search(replace(instance, appliances={**instance.appliances, appliance: places + 1}), seed=seed)
    if wider.plan is None:
        return None
    gain = score(plan).leave - score(wider.plan).leave
    return Bottleneck(appliance, places, places + 1, gain) if gain >= BOTTLENECK_MIN_GAIN else None


def _merged(instance: Instance, plan: Plan, menu: list[str]) -> Merged | None:
    """La fusion retenue qui sert le plus de recettes : une étape du plan absente de l'instance reçue."""
    received = {step.id for step in instance.steps}
    merges = [
        Merged(tuple(sorted(step.recipes, key=menu.index)), step.gesture, step.food)
        for step in plan.instance.steps
        if step.id not in received and step.gesture is not None and step.food is not None
    ]
    return max(merges, key=lambda merged: len(merged.recipes), default=None)


def _oven_chain(plan: Plan, steps: dict[str, Step]) -> OvenChain | None:
    """Deux plats de recettes différentes, l'un après l'autre au four ; les plus tôt."""
    dishes = sorted(
        (
            placement
            for placement in plan.placements
            if steps[placement.step].appliance == OVEN
            and _is_recipe_step(steps[placement.step], StepNature.ALONE)
        ),
        key=lambda placement: placement.start,
    )
    for first, second in itertools.pairwise(dishes):
        if second.start >= first.end and steps[first.step].recipes != steps[second.step].recipes:
            return OvenChain((steps[first.step].recipes[0], steps[second.step].recipes[0]))
    return None


def _during_cooking(plan: Plan, steps: dict[str, Step]) -> DuringCooking | None:
    """Le plus long geste d'une recette posé tout entier pendant la cuisson d'une autre."""
    cookings = [
        placement
        for placement in plan.placements
        if steps[placement.step].appliance is not None
        and _is_recipe_step(steps[placement.step], StepNature.ALONE)
    ]
    gestures = [
        placement for placement in plan.placements if _is_recipe_step(steps[placement.step], StepNature.HANDS)
    ]
    pairs = [
        (gesture.start - gesture.end, gesture.start, gesture.step, cooking.start, cooking.step)
        for gesture in gestures
        for cooking in cookings
        if cooking.start <= gesture.start
        and gesture.end <= cooking.end
        and steps[gesture.step].recipes != steps[cooking.step].recipes
    ]
    if not pairs:
        return None
    *_, gesture_step, _, cooking_step = min(pairs)
    return DuringCooking(steps[cooking_step].recipes[0], steps[gesture_step].recipes[0])


def _shared_work(plan: Plan) -> SharedWork | None:
    minutes = dict.fromkeys(plan.instance.cooks, 0)
    for placement in plan.placements:
        if placement.cook is not None:
            minutes[placement.cook] += placement.end - placement.start
    if sum(taken > 0 for taken in minutes.values()) < 2:
        return None
    return SharedWork(tuple(minutes), tuple(minutes.values()))


def _longest_first(
    instance: Instance, plan: Plan, steps: dict[str, Step], menu: list[str]
) -> LongestFirst | None:
    """La recette la plus longue, commencée la première alors que le menu la met plus loin. Sa longueur est
    la fin au plus tôt de sa dernière étape, préchauffage compris."""
    if len(menu) < 2:
        return None
    ends = earliest_ends(instance)
    length = dict.fromkeys(menu, 0)
    for step in instance.steps:
        if len(step.recipes) == 1:
            length[step.recipes[0]] = max(length[step.recipes[0]], ends[step.id])
    longest = max(menu, key=lambda recipe: length[recipe])
    first_start = {
        recipe: min(
            placement.start for placement in plan.placements if recipe in steps[placement.step].recipes
        )
        for recipe in menu
    }
    if longest == menu[0] or first_start[longest] > min(first_start.values()):
        return None
    return LongestFirst(longest)


def _is_full(plan: Plan, steps: dict[str, Step], appliance: str, places: int) -> bool:
    """À un moment du plan, l'appareil n'a plus la place de son plus petit plat."""
    on_it = [
        placement
        for placement in plan.placements
        if steps[placement.step].places > 0 and steps[placement.step].appliance == appliance
    ]
    smallest = min((steps[placement.step].places for placement in on_it), default=0)
    return any(
        places
        - sum(steps[other.step].places for other in on_it if other.start <= placement.start < other.end)
        < smallest
        for placement in on_it
    )


def _is_recipe_step(step: Step, nature: StepNature) -> bool:
    """Une étape d'une seule recette, de sa main : ni geste ajouté par le plan, ni fusion."""
    return step.nature is nature and step.label_code is None and len(step.recipes) == 1
