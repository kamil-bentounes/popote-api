"""La fusion de gestes identiques de recettes différentes (spec Cuisiner § 10.3 « la fusion »).

Une fusion est un choix : `merge` rend une autre instance et laisse l'originale valable ; la recherche garde
celle qui donne le meilleur plan.
"""

import math
from collections.abc import Sequence
from dataclasses import replace
from fractions import Fraction
from typing import Final

from popote_api.domain.plan.model import Instance, Step, steps_in_cycles
from popote_api.domain.recipes.durations import StepNature

# La mise en place ne se paie qu'une fois : chaque étape sauf la plus longue économise sa moitié, plafonnée.
_SETUP_SAVED_MAX: Final = Fraction(5, 2)


def merged_duration(durations: Sequence[int]) -> int:
    others = sorted(durations)[:-1]
    saved = sum(min(Fraction(duration, 2), _SETUP_SAVED_MAX) for duration in others)
    return math.ceil(sum(durations) - saved)


def merge_candidates(instance: Instance) -> list[tuple[str, ...]]:
    """Les groupes d'étapes qui peuvent fusionner, une par recette, dans l'ordre de l'instance."""
    groups: dict[tuple[str, str, str | None], dict[str, str]] = {}
    pinned = {pin.step for pin in instance.pins}
    for step in instance.steps:
        if _mergeable(step) and step.id not in pinned and step.gesture is not None and step.food is not None:
            groups.setdefault((step.gesture, step.food, step.cut), {}).setdefault(step.recipes[0], step.id)
    return [tuple(sorted(group.values())) for group in groups.values() if len(group) > 1]


_MERGED_PREFIX: Final = "fusion:"


def merged_id(group: tuple[str, ...]) -> str:
    return _MERGED_PREFIX + "+".join(sorted(group))


def merged_from(step_id: str) -> tuple[str, ...]:
    """Les étapes dont une étape est faite : celles d'une fusion, triées, ou l'étape elle-même."""
    return tuple(step_id.removeprefix(_MERGED_PREFIX).split("+"))


def merge(instance: Instance, group: tuple[str, ...]) -> Instance | None:
    """L'instance où les étapes du groupe n'en font qu'une, ou None si la fusion crée une boucle ou donne
    deux liens entrants à l'étape fusionnée (les liens doivent rester des arbres)."""
    members = set(group)
    merged_step_id = merged_id(group)
    originals = [step for step in instance.steps if step.id in members]
    merged = replace(
        originals[0],
        id=merged_step_id,
        recipes=tuple(sorted({recipe for step in originals for recipe in step.recipes})),
        duration=merged_duration([step.duration for step in originals]),
    )

    def renamed(step_id: str) -> str:
        return merged_step_id if step_id in members else step_id

    links = tuple(
        replace(link, before=renamed(link.before), after=renamed(link.after)) for link in instance.links
    )
    if sum(link.after == merged_step_id for link in links) > 1:
        return None
    result = replace(
        instance,
        steps=tuple(
            merged if step is originals[0] else step
            for step in instance.steps
            if step is originals[0] or step.id not in members
        ),
        links=links,
        dependencies=tuple(
            replace(dependency, before=renamed(dependency.before), after=renamed(dependency.after))
            for dependency in instance.dependencies
        ),
    )
    return None if steps_in_cycles(result) else result


def _mergeable(step: Step) -> bool:
    # Une cuisson ou une étape sur un appareil ne se fusionne jamais ; une étape déjà fusionnée non plus.
    return step.nature is StepNature.HANDS and step.appliance is None and len(step.recipes) == 1
