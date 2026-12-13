"""Le vocabulaire du plan de cuisine : étapes, liens, dépendances, instance (spec Cuisiner § 10.3).

Une instance est ce que le générateur reçoit : des étapes déjà mises à l'échelle, sans quantité ni
texte. Deux sortes de contraintes d'ordre relient ses étapes :
- une dépendance : l'étape d'après commence après la fin de celle d'avant, à n'importe quel moment ;
- un lien : elle commence en plus au plus `max_gap` minutes après cette fin. Un lancement (la
  cuisson mise en route par le geste d'avant) a un écart nul ; une étape enchaînée ou un geste de
  sortie, l'écart permis par la session.
Une étape a au plus un lien entrant : les liens forment des arbres, que le générateur pose d'un bloc.
Une épingle tient une étape en cours quand le plan est recalculé : elle commence à l'instant 0, avec son
cuisinier, et ne fusionne pas.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from enum import StrEnum

from popote_api.domain.recipes.durations import StepNature


class LinkKind(StrEnum):
    LAUNCH = "launch"
    CHAINED = "chained"
    EXIT = "exit"


@dataclass(frozen=True, slots=True)
class Step:
    id: str
    recipes: tuple[str, ...]
    label_code: str | None  # nul pour une étape de recette, qui garde son texte
    nature: StepNature
    duration: int
    appliance: str | None
    temperature: int | None
    places: int
    food: str | None = None
    gesture: str | None = None
    cut: str | None = None


@dataclass(frozen=True, slots=True)
class Link:
    before: str
    after: str
    kind: LinkKind
    max_gap: int


@dataclass(frozen=True, slots=True)
class Dependency:
    before: str
    after: str


@dataclass(frozen=True, slots=True)
class Pin:
    step: str
    cook: int | None  # nul pour une étape « sans toi »


@dataclass(frozen=True, slots=True)
class Instance:
    steps: tuple[Step, ...]
    links: tuple[Link, ...]
    dependencies: tuple[Dependency, ...]
    cooks: tuple[int, ...]  # les rangs des cuisiniers présents
    appliances: dict[str, int] = field(hash=False)  # appareil allumé -> places
    chain_gap: int
    pins: tuple[Pin, ...] = ()


@dataclass(frozen=True, slots=True)
class Placement:
    step: str
    cook: int | None  # nul pour une étape « sans toi » : elle ne retient personne
    start: int  # en minutes depuis le début du plan
    end: int


@dataclass(frozen=True, slots=True)
class Plan:
    instance: Instance  # celle d'où sort le plan, fusions comprises
    placements: tuple[Placement, ...]


def precedences(instance: Instance) -> list[tuple[str, str]]:
    """Chaque contrainte d'ordre, lien ou dépendance, en paire (avant, après)."""
    return [(link.before, link.after) for link in instance.links] + [
        (dependency.before, dependency.after) for dependency in instance.dependencies
    ]


def steps_in_cycles(instance: Instance) -> list[Step]:
    """Les étapes prises dans une boucle, dans l'ordre de l'instance : ce qui reste quand on retire de
    proche en proche les étapes sans prédécesseur, puis celles sans successeur (Kahn dans les deux sens)."""
    edges = precedences(instance)
    remaining = {step.id for step in instance.steps}
    for forward in (True, False):
        pending = {step: 0 for step in remaining}
        following: dict[str, list[str]] = defaultdict(list)
        for before, after in edges:
            source, target = (before, after) if forward else (after, before)
            if source in remaining and target in remaining:
                pending[target] += 1
                following[source].append(target)
        free = [step for step, count in pending.items() if count == 0]
        while free:
            step = free.pop()
            remaining.discard(step)
            for target in following[step]:
                pending[target] -= 1
                if pending[target] == 0:
                    free.append(target)
    return [step for step in instance.steps if step.id in remaining]
