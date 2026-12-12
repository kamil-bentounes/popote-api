"""Le vocabulaire du plan de cuisine : étapes, liens, dépendances, instance (spec Cuisiner § 10.3).

Une instance est ce que le générateur reçoit : des étapes déjà mises à l'échelle, sans quantité ni
texte. Deux sortes de contraintes d'ordre relient ses étapes :
- une dépendance : l'étape d'après commence après la fin de celle d'avant, à n'importe quel moment ;
- un lien : elle commence en plus au plus `max_gap` minutes après cette fin. Un lancement (la
  cuisson mise en route par le geste d'avant) a un écart nul ; une étape enchaînée ou un geste de
  sortie, l'écart permis par la session.
Une étape a au plus un lien entrant : les liens forment des arbres, que le générateur pose d'un bloc.
"""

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
class Instance:
    steps: tuple[Step, ...]
    links: tuple[Link, ...]
    dependencies: tuple[Dependency, ...]
    cooks: tuple[int, ...]  # les rangs des cuisiniers présents
    appliances: dict[str, int] = field(hash=False)  # appareil allumé -> places
    chain_gap: int
