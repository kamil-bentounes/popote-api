"""Le calcul d'un plan depuis les entrées d'une session (spec Cuisiner § 10.3), tel que le travailleur le fait
tourner dans un processus à part : sans base, sans réseau, et le même résultat pour les mêmes entrées.

Les entrées sont celles que rend `cuisiner_entrees_de_la_session` ; le résultat est le plan que prend
`cuisiner_pose_le_plan`, instantané complet, ou l'échec du travail. La route qui met le travail en file refuse
d'abord les menus qu'aucun calcul ne planifierait (`check_before_queueing`).
"""

import signal
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import asdict
from decimal import Decimal
from enum import StrEnum
from types import FrameType
from typing import Any, Final
from uuid import UUID

from popote_api.domain.plan.bounds import bounds
from popote_api.domain.plan.fingerprint import fingerprint, inputs_hash, plan_seed
from popote_api.domain.plan.fusion import merged_from, named_food, written_cut
from popote_api.domain.plan.model import Instance, Link, Placement, Plan, Step, precedences
from popote_api.domain.plan.scaling import (
    LIGHT_OVEN,
    TEMPERATURE_GROUP_GAP,
    PlanRefusal,
    PlanTooBig,
    Recipe,
    RecipeStep,
    check_size,
    oven_temperature,
    retain,
)
from popote_api.domain.plan.search import SearchResult, score, search
from popote_api.domain.plan.sentences import (
    DuringCooking,
    LongestFirst,
    Merged,
    OvenChain,
    SharedWork,
    bottleneck,
    instead_of,
    sentences,
)
from popote_api.domain.recipes.durations import (
    ScaleRule,
    StepNature,
    default_scale_rule,
    nature_from_load_type,
)
from popote_api.domain.recipes.step_reading import meanwhile_steps

_PHRASE_CODES: Final = {
    Merged: "merged",
    OvenChain: "oven_chain",
    DuringCooking: "during_cooking",
    SharedWork: "shared_work",
    LongestFirst: "longest_first",
}


class ErrorCode(StrEnum):
    """Les échecs que le travailleur écrit sur le travail ; `calcul_abandonne` est celui de la base."""

    TOO_BIG = "trop_gros"
    TOO_LONG = "calcul_trop_long"
    INVALID_INPUT = "entree_invalide"
    NO_PLAN = "sans_plan"  # un recalcul sans plan : la cuisine garde le sien


class JobFailure(Exception):
    def __init__(self, code: ErrorCode) -> None:
        super().__init__(code)
        self.code = code


class MissingRecipes(PlanRefusal):
    def __init__(self, recipe_ids: tuple[str, ...]) -> None:
        super().__init__(recipe_ids)
        self.recipe_ids = recipe_ids  # dans l'ordre du menu


class MissingDurations(PlanRefusal):
    def __init__(self, steps: tuple[tuple[str, int], ...]) -> None:
        super().__init__(steps)
        self.steps = steps  # (recette, rang), dans l'ordre du menu


def compute(inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Le plan des entrées, ou `JobFailure` : trop gros, ou des entrées qu'aucun plan ne peut lire. La route
    refuse ces menus avant la file ; un travail qui en lit un échoue, il n'est jamais repris."""
    instance = _instance(inputs)
    if not instance.cooks or not instance.steps:
        raise JobFailure(ErrorCode.INVALID_INPUT)
    try:
        check_size(instance)
    except PlanTooBig as refusal:
        raise JobFailure(ErrorCode.TOO_BIG) from refusal
    except PlanRefusal as refusal:
        raise JobFailure(ErrorCode.INVALID_INPUT) from refusal
    version = fingerprint(instance)
    seed = plan_seed(UUID(inputs["session_id"]), inputs_hash(version, None))
    return posed(instance, version, seed, search(instance, seed=seed))


def compute_within(
    computation: Callable[[Mapping[str, Any]], dict[str, Any]], inputs: Mapping[str, Any], seconds: float
) -> dict[str, Any]:
    """`computation` (`compute`, ou le recalcul), arrêté en `calcul_trop_long` au-delà de `seconds`. La
    recherche est bornée en essais, pas en temps : la garde ne sert qu'à ne jamais pendre. Elle tient dans le
    processus du calcul, qui reste utilisable ; elle prend le signal d'alarme, et ne s'appelle donc que du fil
    principal."""

    def stop(_signal: int, _frame: FrameType | None) -> None:
        raise JobFailure(ErrorCode.TOO_LONG)

    previous = signal.signal(signal.SIGALRM, stop)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        return computation(inputs)
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def plan_version(inputs: Mapping[str, Any]) -> str | None:
    """La version du plan que le calcul poserait pour ces entrées, sans le chercher ; nulle pour des entrées
    qu'aucun calcul ne lit, qu'aucun plan posé n'a donc pour version."""
    try:
        return fingerprint(_instance(inputs))
    except JobFailure:
        return None


def missing_recipes(inputs: Mapping[str, Any]) -> tuple[str, ...]:
    """Les recettes du menu qui n'existent plus, dans l'ordre du menu."""
    return tuple(item["recipe_id"] for item in inputs["menu"] if item["recipe"] is None)


def check_before_queueing(inputs: Mapping[str, Any]) -> None:
    """Le refus d'un menu qu'aucun calcul ne planifierait : `MissingRecipes`, celui de `check_size`, puis
    `MissingDurations`. La taille, les appareils et les boucles ne lisent aucune durée : une durée manquante y
    vaut une minute. Des entrées que le calcul ne lirait pas pour une autre raison passent : leur travail
    échoue en `entree_invalide`."""
    if gone := missing_recipes(inputs):
        raise MissingRecipes(gone)
    try:
        menu = [_retained(item, minutes_if_missing=Decimal(1)) for item in inputs["menu"]]
    except JobFailure:
        return
    check_size(retain(menu, cooks=tuple(inputs["cooks"]), appliances=inputs["appliances"]))
    missing = tuple(
        (item["recipe_id"], step["rank"])
        for item in inputs["menu"]
        for step in item["recipe"]["steps"]
        if step["minutes"] is None
    )
    if missing:
        raise MissingDurations(missing)


def _instance(inputs: Mapping[str, Any]) -> Instance:
    menu = [_retained(item, minutes_if_missing=None) for item in inputs["menu"]]
    return retain(
        menu, cooks=tuple(inputs["cooks"]), appliances=inputs["appliances"], learned=_learned(inputs)
    )


def _learned(inputs: Mapping[str, Any]) -> dict[str, Decimal]:
    return {
        f"{item['recipe_id']}:{step['rank']}": Decimal(step["household_minutes"])
        for item in inputs["menu"]
        for step in item["recipe"]["steps"]
        if step["household_minutes"] is not None
    }


def _retained(item: Mapping[str, Any], *, minutes_if_missing: Decimal | None) -> tuple[Recipe, int]:
    recipe = item["recipe"]
    if recipe is None or recipe["yield_servings"] is None:
        raise JobFailure(ErrorCode.INVALID_INPUT)
    meanwhile = meanwhile_steps([step["text"] for step in recipe["steps"]])
    steps = tuple(
        _recipe_step(step, recipe["foods"], minutes_if_missing, during)
        for step, during in zip(recipe["steps"], meanwhile, strict=True)
    )
    return Recipe(item["recipe_id"], recipe["yield_servings"], steps), item["servings"]


def _recipe_step(
    step: Mapping[str, Any], foods: Mapping[str, str], minutes_if_missing: Decimal | None, meanwhile: bool
) -> RecipeStep:
    # Une nature inconnue (« je ne sais pas » d'une recette du foyer) se planifie comme un geste des mains :
    # le plan le plus prudent, qui garde un cuisinier sur l'étape plutôt que de la laisser se faire seule.
    nature = nature_from_load_type(step["load_type"]) or StepNature.HANDS
    # Le JSON lu rend un `numeric` en flottant : sa forme courte est le décimal écrit en base.
    minutes = minutes_if_missing if step["minutes"] is None else Decimal(str(step["minutes"]))
    if minutes is None:
        raise JobFailure(ErrorCode.INVALID_INPUT)
    scale_rule = default_scale_rule(nature) if step["scale_rule"] is None else ScaleRule(step["scale_rule"])
    return RecipeStep(
        rank=step["rank"],
        nature=nature,
        minutes=minutes,
        scale_rule=scale_rule,
        appliance=step["appliance"],
        temperature=step["temperature"],
        chained=step["chained"],
        depends_on=tuple(step["depends_on"]),
        food=step["food"] or named_food(step["text"], foods),
        gesture=step["gesture"],
        cut=step["cut"] or written_cut(step["text"]),
        hands=None if step["hands_minutes"] is None else Decimal(str(step["hands_minutes"])),
        meanwhile=meanwhile,
    )


def posed(instance: Instance, version: str, seed: int, result: SearchResult) -> dict[str, Any]:
    """Le plan que pose `cuisiner_pose_le_plan` : la recherche, ses phrases et ses bornes, en JSON."""
    common: dict[str, Any] = {
        "version": version,
        "chain_gap": instance.chain_gap,
        "sequential_min": instead_of(result),
    }
    if result.plan is None:
        return common | {
            "leave_min": None,
            "finish_min": None,
            "steps": [],
            "phrases": [],
            "bottleneck": None,
            "bounds": None,
            "no_plan_reason": result.no_plan_reason,
        }
    plan_score = score(result.plan)
    found = bottleneck(instance, result.plan, seed=seed)
    return common | {
        "leave_min": plan_score.leave,
        "finish_min": plan_score.finish,
        "steps": _steps(result.plan),
        "phrases": [
            {"code": _PHRASE_CODES[type(phrase)]} | _fields(phrase)
            for phrase in sentences(instance, result.plan)
        ],
        "bottleneck": None if found is None else _fields(found),
        # Sur l'instance du plan rendu, fusions comprises : une fusion raccourcit les gestes.
        "bounds": _fields(bounds(result.plan.instance)),
        "no_plan_reason": None,
    }


def _steps(plan: Plan) -> list[dict[str, Any]]:
    steps = {step.id: step for step in plan.instance.steps}
    waits_for: dict[str, set[str]] = defaultdict(set)
    for before, after in [*precedences(plan.instance), *_oven_changes(plan)]:
        waits_for[after].add(before)
    placements = sorted(
        plan.placements,
        key=lambda placement: (placement.start, placement.cook is None, placement.cook or 0, placement.step),
    )
    incoming = {link.after: link for link in plan.instance.links}
    return [
        _step(steps[placement.step], placement, waits_for[placement.step], incoming.get(placement.step))
        for placement in placements
    ]


def _oven_changes(plan: Plan) -> list[tuple[str, str]]:
    """Chaque plat cuit avant un allumage du four à une autre température, en paire (plat, allumage) : la
    cuisine donne une carte dès que ce qu'elle attend est fini, et seul le plan posé dit quel plat passe
    d'abord au four. Sans elles, « Allumer le four » à 220 °C viendrait pendant le gratin à 150 °C. Le plan
    allume le four pendant la dernière minute du plat d'avant : la cuisine, elle, attend qu'il soit cuit."""
    steps = {step.id: step for step in plan.instance.steps}
    lights = [
        (placement, temperature)
        for placement in plan.placements
        if (step := steps[placement.step]).label_code == LIGHT_OVEN
        and (temperature := step.temperature) is not None
    ]
    dishes = [
        (placement, temperature)
        for placement in plan.placements
        if steps[placement.step].label_code is None
        and (temperature := oven_temperature(steps[placement.step])) is not None
    ]
    return [
        (dish.step, light.step)
        for light, lit_to in lights
        for dish, cooked_at in dishes
        if dish.end <= light.end and abs(cooked_at - lit_to) > TEMPERATURE_GROUP_GAP
    ]


def _step(step: Step, placement: Placement, waits_for: set[str], link: Link | None) -> dict[str, Any]:
    return {
        "id": step.id,
        "recipe_ids": list(step.recipes),
        "label_code": step.label_code,
        "nature": step.nature,
        "appliance": step.appliance,
        "temperature": step.temperature,
        "food": step.food,
        "gesture": step.gesture,
        "cut": step.cut,
        "cook": placement.cook,
        "start": placement.start,
        "duration": placement.end - placement.start,
        # Ce que la cuisine relit sans le calcul : l'ordre des étapes, les étapes de recette d'une fusion, et
        # de quoi recalculer ce qui reste (les places prises, le lien qui tient l'étape à la précédente).
        "places": step.places,
        "link": None if link is None else {"before": link.before, "kind": link.kind, "max_gap": link.max_gap},
        "depends_on": sorted(waits_for),
        "origin_step_ids": list(merged_from(step.id)),
    }


def _fields(value: Any) -> dict[str, Any]:
    """Les champs d'un résultat, ses n-uplets en listes : le plan rendu est celui que la base relit."""
    return {key: list(field) if isinstance(field, tuple) else field for key, field in asdict(value).items()}
