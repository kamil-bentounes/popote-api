"""Le vérificateur du plan (spec Cuisiner § 10.3 « les contraintes », « le four », « sortir », « enchaîner »).

Il juge le générateur : écrit sans rien lui emprunter, en boucles naïves minute par minute, lent mais lisible.
Deux implémentations de la même règle qui s'accordent valent mieux qu'une seule rapide.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from popote_api.domain.plan.model import Instance, LinkKind, Placement, Plan, Step
from popote_api.domain.plan.scaling import OVEN, PREHEAT, TEMPERATURE_GROUP_GAP
from popote_api.domain.recipes.durations import StepNature

# Entre deux plats voisins dont la température s'écarte de plus de 20 °C, le four change pendant 5 minutes.
OVEN_CHANGE_DEGREES: Final = 20
OVEN_CHANGE_MINUTES: Final = 5


class Rule(StrEnum):
    PLACEMENT = "placement"
    DURATION = "duration"
    COOK = "cook"
    DEPENDENCY = "dependency"
    LINK = "link"
    EXIT = "exit"
    COOK_OVERLAP = "cook_overlap"
    APPLIANCE = "appliance"
    PLACES = "places"
    OVEN_TEMPERATURE = "oven_temperature"
    OVEN_CHANGE = "oven_change"
    OVEN_PREHEAT = "oven_preheat"
    PIN = "pin"


@dataclass(frozen=True, slots=True)
class Violation:
    rule: Rule
    steps: tuple[str, ...]


def validate(plan: Plan) -> list[Violation]:
    """Toutes les règles que le plan enfreint, sans doublon ; une liste vide pour un plan valide."""
    steps = {step.id: step for step in plan.instance.steps}
    placed: dict[str, Placement] = {}
    violations: list[Violation] = []
    for placement in plan.placements:
        if placement.step not in steps or placement.step in placed:
            violations.append(Violation(Rule.PLACEMENT, (placement.step,)))
        else:
            placed[placement.step] = placement
    violations += [
        Violation(Rule.PLACEMENT, (step.id,)) for step in plan.instance.steps if step.id not in placed
    ]
    for checks in (_durations_and_cooks, _orders, _exits, _cooks_overlaps, _appliances, _oven, _pins):
        violations += checks(plan, steps, placed)
    return list(dict.fromkeys(violations))


def _durations_and_cooks(plan: Plan, steps: dict[str, Step], placed: dict[str, Placement]) -> list[Violation]:
    violations = []
    for placement in placed.values():
        step = steps[placement.step]
        if step.duration < 1 or placement.start < 0 or placement.end - placement.start != step.duration:
            violations.append(Violation(Rule.DURATION, (step.id,)))
    for placement in placed.values():
        needs_a_cook = steps[placement.step].nature is not StepNature.ALONE
        if (placement.cook in plan.instance.cooks) != needs_a_cook:
            violations.append(Violation(Rule.COOK, (placement.step,)))
    return violations


def _orders(plan: Plan, steps: dict[str, Step], placed: dict[str, Placement]) -> list[Violation]:
    violations = []
    for dependency in plan.instance.dependencies:
        before, after = placed.get(dependency.before), placed.get(dependency.after)
        if before and after and after.start < before.end:
            violations.append(Violation(Rule.DEPENDENCY, (before.step, after.step)))
    for link in plan.instance.links:
        before, after = placed.get(link.before), placed.get(link.after)
        if before and after and not before.end <= after.start <= before.end + link.max_gap:
            violations.append(Violation(Rule.LINK, (before.step, after.step)))
    return violations


def cookings_without_exit(instance: Instance) -> list[str]:
    """Les cuissons de recette que personne ne sort : ni geste de sortie ni étape enchaînée. Une cuisson en
    cours n'en demande plus : la cuisine sait qui la sort, sa sortie a pu être passée."""
    taken_out = {link.before for link in instance.links if link.kind in (LinkKind.EXIT, LinkKind.CHAINED)}
    taken_out.update(pin.step for pin in instance.pins)
    return [step.id for step in instance.steps if _is_recipe_cooking(step) and step.id not in taken_out]


def _exits(plan: Plan, steps: dict[str, Step], placed: dict[str, Placement]) -> list[Violation]:
    return [Violation(Rule.EXIT, (step,)) for step in cookings_without_exit(plan.instance)]


def _cooks_overlaps(plan: Plan, steps: dict[str, Step], placed: dict[str, Placement]) -> list[Violation]:
    busy = [placement for placement in placed.values() if placement.cook is not None]
    return [
        Violation(Rule.COOK_OVERLAP, _pair(first, second))
        for index, first in enumerate(busy)
        for second in busy[index + 1 :]
        if first.cook == second.cook and _overlap(first, second)
    ]


def _appliances(plan: Plan, steps: dict[str, Step], placed: dict[str, Placement]) -> list[Violation]:
    available = plan.instance.appliances
    violations = [
        Violation(Rule.APPLIANCE, (step.id,))
        for step in plan.instance.steps
        if step.id in placed and step.appliance is not None and step.appliance not in available
    ]
    last_minute = max((placement.end for placement in placed.values()), default=0)
    for appliance, places in available.items():
        for minute in range(last_minute):
            using = [
                placement.step
                for placement in placed.values()
                if steps[placement.step].appliance == appliance and placement.start <= minute < placement.end
            ]
            if sum(steps[step_id].places for step_id in using) > places:
                violations.append(Violation(Rule.PLACES, tuple(sorted(using))))
    return violations


def _oven(plan: Plan, steps: dict[str, Step], placed: dict[str, Placement]) -> list[Violation]:
    return oven_violations(steps, placed)


def oven_violations(steps: dict[str, Step], placed: dict[str, Placement]) -> list[Violation]:
    """Deux étapes du four qui se recouvrent, préchauffages compris, restent à 10 °C l'une de l'autre ;
    deux plats voisins dans le temps à plus de 20 °C d'écart, vers le haut comme vers le bas, sont
    séparés de 5 minutes ; un préchauffage règle le four pour le premier plat qui commence après lui, à
    10 °C au plus de sa température. Seules comptent les étapes posées : la recherche exacte juge ainsi le
    four dès son dernier plat posé."""
    temperatures = {
        step_id: step.temperature
        for step_id in placed
        if (step := steps[step_id]).appliance == OVEN and step.temperature is not None
    }
    heated = [placed[step_id] for step_id in temperatures]

    def gap(first: Placement, second: Placement) -> int:
        return abs(temperatures[first.step] - temperatures[second.step])

    violations = [
        Violation(Rule.OVEN_TEMPERATURE, _pair(first, second))
        for index, first in enumerate(heated)
        for second in heated[index + 1 :]
        if _overlap(first, second) and gap(first, second) > TEMPERATURE_GROUP_GAP
    ]
    dishes = sorted(
        (placement for placement in heated if steps[placement.step].label_code is None), key=_order
    )
    for dish in dishes:
        earlier = [other for other in dishes if other.end <= dish.start]
        latest_end = max((other.end for other in earlier), default=None)
        for previous in (other for other in earlier if other.end == latest_end):
            if gap(previous, dish) > OVEN_CHANGE_DEGREES and dish.start - previous.end < OVEN_CHANGE_MINUTES:
                violations.append(Violation(Rule.OVEN_CHANGE, (previous.step, dish.step)))
        later = [other for other in dishes if other.start >= dish.end]
        earliest_start = min((other.start for other in later), default=None)
        for following in (other for other in later if other.start == earliest_start):
            if (
                gap(dish, following) > OVEN_CHANGE_DEGREES
                and following.start - dish.end < OVEN_CHANGE_MINUTES
            ):
                violations.append(Violation(Rule.OVEN_CHANGE, (dish.step, following.step)))
    for preheat in (placement for placement in heated if steps[placement.step].label_code == PREHEAT):
        later = [dish for dish in dishes if dish.start >= preheat.start]
        earliest_start = min((dish.start for dish in later), default=None)
        violations += [
            Violation(Rule.OVEN_PREHEAT, _pair(preheat, following))
            for following in later
            if following.start == earliest_start and gap(preheat, following) > TEMPERATURE_GROUP_GAP
        ]
    return violations


def _pins(plan: Plan, steps: dict[str, Step], placed: dict[str, Placement]) -> list[Violation]:
    """Une étape en cours commence à l'instant 0, avec le cuisinier qui la tient."""
    return [
        Violation(Rule.PIN, (pin.step,))
        for pin in plan.instance.pins
        if (placement := placed.get(pin.step)) is None or (placement.start, placement.cook) != (0, pin.cook)
    ]


def _is_recipe_cooking(step: Step) -> bool:
    return step.nature is StepNature.ALONE and step.appliance is not None and step.label_code is None


def _overlap(first: Placement, second: Placement) -> bool:
    return first.start < second.end and second.start < first.end


def _pair(first: Placement, second: Placement) -> tuple[str, str]:
    return (first.step, second.step) if first.step < second.step else (second.step, first.step)


def _order(placement: Placement) -> tuple[int, str]:
    return placement.start, placement.step
