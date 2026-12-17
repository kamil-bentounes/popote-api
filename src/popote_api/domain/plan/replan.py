"""Le recalcul du plan en cours de cuisine (spec Cuisiner § 10.3, tâche S13).

La cuisine s'est écartée du plan : on replanifie ce qui reste, à partir de maintenant. Les entrées sont
celles que rend `cuisiner_lit_les_entrees` pour un travail `replan` : les étapes pas encore finies, telles
que le plan courant les a posées, et pour celles en cours (`remaining` non nul) les minutes qui leur restent.
Une étape en cours est épinglée à l'instant 0, avec le cuisinier qui la tient ; s'il est parti, elle repart
de zéro chez un autre. Le plan d'avant départage les plans aussi courts : les cartes bougent le moins
possible.
"""

from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from uuid import UUID

from popote_api.domain.plan.computation import ErrorCode, JobFailure, posed
from popote_api.domain.plan.fingerprint import fingerprint, inputs_hash, plan_seed, replan_version
from popote_api.domain.plan.model import Dependency, Instance, Link, LinkKind, Pin, Placement, Plan, Step
from popote_api.domain.plan.scaling import LIGHT_OVEN, DependencyCycle, PlanRefusal, PlanTooBig, check_size
from popote_api.domain.plan.search import search
from popote_api.domain.plan.validation import cookings_without_exit
from popote_api.domain.recipes.durations import StepNature


def compute_replan(inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Le plan de ce qui reste, ou `JobFailure` : `sans_plan` quand aucun plan ne le tient, et la cuisine
    garde alors le sien."""
    instance, previous = residual(inputs)
    if not instance.cooks or not instance.steps:
        raise JobFailure(ErrorCode.INVALID_INPUT)
    try:
        check_size(instance)
    except PlanTooBig as refusal:
        raise JobFailure(ErrorCode.TOO_BIG) from refusal
    except DependencyCycle as refusal:
        raise JobFailure(ErrorCode.INVALID_INPUT) from refusal
    except PlanRefusal as refusal:  # un appareil devenu indisponible, ou trop petit pour ce qui y cuit
        raise JobFailure(ErrorCode.NO_PLAN) from refusal
    seed = plan_seed(
        UUID(inputs["session_id"]), inputs_hash(fingerprint(instance), inputs["previous_version"])
    )
    result = search(instance, seed=seed, previous=previous)
    if result.plan is None and (waiting := _waiting_launches(instance)) is not None:
        instance = waiting
        result = search(instance, seed=seed, previous=previous)
    if result.plan is None:
        raise JobFailure(ErrorCode.NO_PLAN)
    return posed(instance, replan_version(result.plan), seed, result)


def _waiting_launches(instance: Instance) -> Instance | None:
    """L'instance où une cuisson lancée par une étape en cours peut l'attendre (son lien de lancement devient
    une dépendance), nulle si aucune étape en cours ne lance rien.

    Une étape en cours finit à une minute fixée par la cuisine ; ce qu'elle lance, qui commençait pile à sa
    fin, peut ne plus le pouvoir (le four, pas encore allumé, ne sera chaud qu'après). Plutôt que garder un
    plan faux, ce qui est préparé attend la cuisson. Le recalcul ne s'en sert que faute d'un plan sans
    attente.
    """
    held = {pin.step for pin in instance.pins}
    waiting = [link for link in instance.links if link.kind is LinkKind.LAUNCH and link.before in held]
    if not waiting:
        return None
    return replace(
        instance,
        links=tuple(link for link in instance.links if link not in waiting),
        dependencies=instance.dependencies + tuple(Dependency(link.before, link.after) for link in waiting),
    )


def residual(inputs: Mapping[str, Any]) -> tuple[Instance, Plan]:
    """L'instance de ce qui reste, et le plan d'avant sur ses étapes. Un lien ou une dépendance vers une
    étape finie tombe ; une étape en cours n'en a plus aucun."""
    cooks = tuple(inputs["cooks"])
    rows = inputs["steps"]
    remaining = {row["id"] for row in rows}
    pins = {row["id"]: _pin(row) for row in rows if _is_held(row, cooks)}
    steps, links, dependencies, placements = [], [], [], []
    for row in rows:
        duration = row["remaining"] if row["id"] in pins else row["duration"]
        if duration < 1:
            raise JobFailure(ErrorCode.INVALID_INPUT)
        # Sans aliment ni geste : une étape restante ne fusionne pas, la fusion s'est jouée au premier plan.
        steps.append(
            Step(
                id=row["id"],
                recipes=tuple(row["recipe_ids"]),
                label_code=row["label_code"],
                nature=StepNature(row["nature"]),
                duration=duration,
                appliance=row["appliance"],
                temperature=row["temperature"],
                places=row["places"],
            )
        )
        placements.append(Placement(row["id"], row["cook"], row["start"], row["start"] + row["duration"]))
        if row["id"] in pins:
            # Une carte ne se donne qu'une fois ce qu'elle attend fini : sinon les entrées se contredisent.
            if remaining.intersection(row["depends_on"]):
                raise JobFailure(ErrorCode.INVALID_INPUT)
            continue
        link = row["link"]
        linked_to = link["before"] if link is not None and link["before"] in remaining else None
        if linked_to is not None:
            links.append(Link(linked_to, row["id"], LinkKind(link["kind"]), link["max_gap"]))
        # Un allumage du four n'attend les plats d'une autre température que dans l'ordre du plan qui l'a
        # posé : le recalcul choisit de nouveau quel plat passe d'abord.
        waits_for = () if row["label_code"] == LIGHT_OVEN else row["depends_on"]
        dependencies += [
            Dependency(before, row["id"])
            for before in waits_for
            if before in remaining and before != linked_to
        ]
    instance = Instance(
        steps=tuple(steps),
        links=tuple(links),
        dependencies=tuple(dependencies),
        cooks=cooks,
        appliances=dict(inputs["appliances"]),
        chain_gap=inputs["chain_gap"],
        pins=tuple(pins.values()),
    )
    # Une cuisson pas commencée dont la sortie a été passée : aucun plan valide ne la porte.
    if cookings_without_exit(instance):
        raise JobFailure(ErrorCode.INVALID_INPUT)
    return instance, Plan(instance, tuple(placements))


def _is_held(row: Mapping[str, Any], cooks: tuple[int, ...]) -> bool:
    """En cours, et tenue : par un cuisinier encore là, ou par personne pour une étape « sans toi »."""
    if row["remaining"] is None:
        return False
    return row["nature"] == StepNature.ALONE or row["cook"] in cooks


def _pin(row: Mapping[str, Any]) -> Pin:
    return Pin(row["id"], None if row["nature"] == StepNature.ALONE else row["cook"])
