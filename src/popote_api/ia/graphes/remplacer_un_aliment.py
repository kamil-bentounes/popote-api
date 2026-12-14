"""Le remplaçant nommé par le modèle (spec Cuisiner § 9.4 ; plan IA, tâche `remplacer`) : « Pas trouvé », puis
« Remplacer », pour un aliment que la table des voisins ne connaît pas. La table décide seule des aliments
qu'elle nomme ; le modèle n'est appelé qu'au-delà.

Un appel au nœud `cuisiner_remplacer` (tâche `remplacer`), sans outil. Le nom de l'aliment et les titres des
recettes partent comme des données (`delimit`), les prénoms du foyer remplacés par un marqueur. Les allergies
ne partent jamais : le serveur revérifie chaque nom rendu (allergies, régime végétarien, quantité) avant de le
proposer (`public.cuisiner_retient_un_remplacant`, 0623). Les goûts du foyer partent, écrits par le serveur,
comme pour inventer. Le modèle ne rend que des noms et des rapports de poids bornés.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from popote_api.domain.tastes import Tastes
from popote_api.ia.adaptateurs.base import Message, Role, Text
from popote_api.ia.charge import Provenance, Pseudonyms, delimit
from popote_api.ia.graphes.inventer_une_recette import VEGETARIAN
from popote_api.ia.outils.sante import HealthLexicon, load_health_lexicon
from popote_api.ia.routeur import Declined, Request, Restart, Served, Structurer, Unavailable

GRAPH: Final = "remplacer_un_aliment"
NODE: Final = "cuisiner_remplacer"  # sa tâche, `remplacer`, vient de `nodes` dans llm-config.yaml
PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "cuisiner" / "remplacer.v1.md"

CANDIDATES_MAX: Final = 3  # le serveur garde le premier sûr : assez pour passer une allergie qu'il ne dit pas
RATIO_MIN: Final = 0.25
RATIO_MAX: Final = 4
_CENT: Final = Decimal("0.01")

WEIGHED: Final = "Les recettes le pèsent en grammes : un autre poids est possible."
COUNTED: Final = "Les recettes le comptent à la pièce ou au volume : garde le rapport 1."
MORE_PROTEIN: Final = "À choix égal, le foyer préfère le remplaçant le plus riche en protéines."

FoodName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class Candidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: FoodName
    ratio: float = Field(ge=RATIO_MIN, le=RATIO_MAX)


class Candidates(BaseModel):
    """Ce que le modèle peut rendre, et rien d'autre : le serveur reconnaît chaque nom et le revérifie."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    candidates: list[Candidate] = Field(max_length=CANDIDATES_MAX)


@dataclass(frozen=True, slots=True)
class Question:
    """`food` : le nom de l'aliment au référentiel ; `weighed` : chaque recette le demande en grammes ;
    `recipes` : leurs titres."""

    food: str
    weighed: bool
    recipes: tuple[str, ...]
    tastes: Tastes


@dataclass(frozen=True, slots=True)
class Suggestion:
    """Un nom d'aliment, et son poids pour un poids de l'aliment remplacé, au centième."""

    name: str
    ratio: Decimal


@dataclass(frozen=True, slots=True)
class FoodReplacer:
    """Le remplaceur de `POST /shopping-lines/{line_key}/replacement-proposals`."""

    router: Structurer
    prompt: str = field(default_factory=lambda: PROMPT_PATH.read_text(encoding="utf-8"))
    health: HealthLexicon = field(default_factory=load_health_lexicon)

    async def name(
        self, question: Question, *, household_id: UUID, person_id: UUID, member_names: tuple[str, ...]
    ) -> tuple[Suggestion, ...] | Unavailable:
        """Les remplaçants nommés, le meilleur d'abord ; aucun si le modèle refuse."""
        pseudonyms = Pseudonyms(member_names)
        request = Request(
            graph=GRAPH,
            node=NODE,
            household_id=household_id,
            person_id=person_id,
            turn_id=uuid4(),
            system=self.prompt,
            messages=(Message(Role.USER, (Text(question_message(question, pseudonyms)),)),),
            member_names=member_names,
            carries_health_data=self.health.mentioned_in((question.food, *question.recipes)),
        )
        match await self.router.structure(request, Candidates):
            case Served(value=structured):
                return tuple(
                    Suggestion(pseudonyms.unmask(candidate.name), Decimal(candidate.ratio).quantize(_CENT))
                    for candidate in structured.value.candidates
                )
            case Unavailable() as unavailable:
                return unavailable
            case Declined() | Restart():
                # Sans tour d'outils, un `Restart` n'arrive pas : il vaut un refus.
                return ()


def question_message(question: Question, pseudonyms: Pseudonyms) -> str:
    parts = [
        f"L'aliment introuvable : {delimit(Provenance.SYSTEM, question.food)}",
        WEIGHED if question.weighed else COUNTED,
        f"Les recettes : {delimit(Provenance.HOUSEHOLD, pseudonyms.mask('\n'.join(question.recipes)))}",
    ]
    if question.tastes.vegetarian:
        parts.append(VEGETARIAN)
    if question.tastes.more_protein:
        parts.append(MORE_PROTEIN)
    return "\n".join(parts)
