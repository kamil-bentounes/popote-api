"""Le lecteur de la phrase du menu (spec Cuisiner § 6.2, voie S6c2) : « Pas de soupe, plutôt au four » devient
des filtres que le serveur juge (`domain.menu_filters.understand`).

Un appel au nœud `cuisiner_filtres` (tâche `extraire_filtres`), donc pas de `StateGraph`. La phrase part comme
une donnée (`delimit`), les prénoms du foyer remplacés par un marqueur ; le modèle n'a aucun outil et ne rend
qu'une sortie fermée (`PhraseFilters`) : les types de plat d'une énumération, des noms d'aliments, un code
d'appareil, une durée. Une phrase qui dit une contrainte de santé, de soin ou de croyance part en classe D5
(amendement n° 14 du plan IA) : jamais à un palier qui entraîne sur les données ; le lexique est celui de la
garde des faits.
"""

from dataclasses import dataclass, field
from pathlib import Path
from string import Template
from typing import Annotated, Final
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from popote_api.domain.dish_type import DishType
from popote_api.domain.menu_filters import FilterReading
from popote_api.ia.adaptateurs.base import Message, Role, Text
from popote_api.ia.charge import Provenance, Pseudonyms, delimit
from popote_api.ia.outils.sante import HealthLexicon, load_health_lexicon
from popote_api.ia.routeur import Declined, Request, Restart, Served, Structurer, Unavailable

GRAPH: Final = "filtres_du_menu"
NODE: Final = "cuisiner_filtres"  # sa tâche, `extraire_filtres`, vient de `nodes` dans llm-config.yaml
PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "cuisiner" / "filtres.v1.md"

FoodName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class PhraseFilters(BaseModel):
    """Ce que le modèle peut rendre, et rien d'autre ; bornes larges, le serveur juge chaque valeur."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    exclude_dish_types: list[DishType] = Field(max_length=len(DishType))
    exclude_foods: list[FoodName] = Field(max_length=20)
    want_appliance: Annotated[str, StringConstraints(max_length=40)] | None
    max_minutes: int | None


@dataclass(frozen=True, slots=True)
class PhraseFilterReader:
    """Le lecteur de `POST …/menu-proposals` (`api.menu.MenuFilterReader`)."""

    router: Structurer
    prompt: Template = field(default_factory=lambda: Template(PROMPT_PATH.read_text(encoding="utf-8")))
    health: HealthLexicon = field(default_factory=load_health_lexicon)

    async def read(
        self,
        phrase: str,
        *,
        appliances: frozenset[str],
        household_id: UUID,
        person_id: UUID,
        member_names: tuple[str, ...],
    ) -> FilterReading | Unavailable | None:
        pseudonyms = Pseudonyms(member_names)
        request = Request(
            graph=GRAPH,
            node=NODE,
            household_id=household_id,
            person_id=person_id,
            turn_id=uuid4(),
            system=filters_system(self.prompt, appliances),
            messages=(filters_message(phrase, pseudonyms),),
            member_names=member_names,
            carries_health_data=self.health.mentioned_in((phrase,)),
        )
        match await self.router.structure(request, PhraseFilters):
            case Served(value=structured):
                return filter_reading(structured.value, pseudonyms)
            case Unavailable() as unavailable:
                return unavailable
            case Declined() | Restart():
                return None


def filters_system(prompt: Template, appliances: frozenset[str]) -> str:
    return prompt.substitute(appliances=", ".join(f"`{code}`" for code in sorted(appliances)))


def filters_message(phrase: str, pseudonyms: Pseudonyms) -> Message:
    return Message(Role.USER, (Text(delimit(Provenance.MINE, pseudonyms.mask(phrase))),))


def filter_reading(said: PhraseFilters, pseudonyms: Pseudonyms) -> FilterReading:
    return FilterReading(
        dish_types=tuple(dish_type.value for dish_type in said.exclude_dish_types),
        foods=tuple(pseudonyms.unmask(food) for food in said.exclude_foods),
        appliance=said.want_appliance,
        max_minutes=said.max_minutes,
    )
