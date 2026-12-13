"""L'inventeur d'une recette (spec Cuisiner § 8.5, voie R10) : une envie devient une recette écrite
(`domain.recipes.reading.Written`), que le serveur lit ensuite par ses propres règles et juge
(`domain.recipes.invention.judge`) avant de la montrer.

Un appel au nœud `cuisiner_inventer` (tâche `inventer`), sans outil. L'envie part comme une donnée
(`delimit`), les prénoms du foyer remplacés par un marqueur ; les aliments du stock ne partent que si le
périmètre les demande. Le périmètre et la raison d'une reprise sont écrits par le serveur, hors des
données. Le modèle ne rend que des mots : aucune quantité ni valeur qu'il écrit n'est crue sans être lue
par le serveur.

Les allergies du foyer ne partent jamais : le serveur les vérifie après coup. Une reprise pour un allergène
nomme seulement l'aliment à éviter, sans dire pourquoi, et passe tout de même en classe santé (D5).
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Final
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from popote_api.domain.recipes.invention import Scope, Why
from popote_api.domain.recipes.reading import Written, written_by_model
from popote_api.ia.adaptateurs.base import Message, Role, Text
from popote_api.ia.charge import Provenance, Pseudonyms, delimit, redact_contacts
from popote_api.ia.routeur import Declined, Request, Restart, Served, Structurer, Unavailable
from popote_api.schemas.recipe_drafts import (
    INGREDIENTS_MAX,
    LINE_MAX,
    STEP_TEXT_MAX,
    STEPS_MAX,
    TEXT,
    TITLE_MAX,
)

GRAPH: Final = "inventer_une_recette"
NODE: Final = "cuisiner_inventer"  # sa tâche, `inventer`, vient de `nodes` dans llm-config.yaml
PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "cuisiner" / "inventer.v1.md"

SERVINGS: Final = 4  # la fiche propose 4 parts ; la personne en choisit d'autres ensuite
# Assez pour un frigo bien garni, et l'entrée de la tâche tient : le serveur juge sur tout le stock.
PANTRY_MAX: Final = 60

SCOPES: Final = {
    Scope.FRIDGE: "seulement les aliments de la cuisine du foyer, plus du sel, du poivre, des épices, des "
    "herbes et de l'eau.",
    Scope.PLUS3: "les aliments de la cuisine du foyer, et trois autres aliments au plus, à acheter.",
    Scope.FREE: "libre : n'importe quels aliments courants, à acheter s'il le faut.",
}

Title = Annotated[str, StringConstraints(min_length=1, max_length=TITLE_MAX, pattern=TEXT)]
Line = Annotated[str, StringConstraints(min_length=1, max_length=LINE_MAX, pattern=TEXT)]
StepText = Annotated[str, StringConstraints(min_length=1, max_length=STEP_TEXT_MAX, pattern=TEXT)]


class InventedRecipe(BaseModel):
    """Ce que le modèle peut rendre, dans les bornes d'un brouillon ; aucun nombre à part : le serveur lit
    les quantités et les durées dans les mots."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    title: Title
    ingredients: list[Line] = Field(min_length=1, max_length=INGREDIENTS_MAX)
    steps: list[StepText] = Field(min_length=1, max_length=STEPS_MAX)


@dataclass(frozen=True, slots=True)
class Correction:
    """Pourquoi la proposition précédente n'a pas tenu ; `food_name` : l'aliment en cause, du référentiel."""

    why: Why
    food_name: str | None = None

    def __post_init__(self) -> None:
        if self.why in {Why.ALLERGEN, Why.NEEDS_INGREDIENT} and self.food_name is None:
            raise ValueError("un allergène ou un ingrédient manquant nomme son aliment")


@dataclass(frozen=True, slots=True)
class Brief:
    """`wish` : au plus `WISH_MAX` caractères ; `pantry` : le nom des aliments du stock, ceux qui
    périment d'abord en tête."""

    scope: Scope
    wish: str
    pantry: tuple[str, ...]
    correction: Correction | None = None


@dataclass(frozen=True, slots=True)
class RecipeInventor:
    """L'inventeur de `POST /recipe-inventions`."""

    router: Structurer
    prompt: str = field(default_factory=lambda: PROMPT_PATH.read_text(encoding="utf-8"))

    async def invent(
        self, brief: Brief, *, household_id: UUID, person_id: UUID, member_names: tuple[str, ...]
    ) -> Written | Declined | Unavailable:
        pseudonyms = Pseudonyms(member_names)
        correction = brief.correction
        request = Request(
            graph=GRAPH,
            node=NODE,
            household_id=household_id,
            person_id=person_id,
            turn_id=uuid4(),
            system=self.prompt,
            messages=(Message(Role.USER, (Text(_message(brief, pseudonyms)),)),),
            member_names=member_names,
            carries_health_data=correction is not None and correction.why is Why.ALLERGEN,
        )
        outcome = await self.router.structure(request, InventedRecipe)
        match outcome:
            case Served(value=structured):
                recipe = structured.value
                return written_by_model(
                    pseudonyms.unmask(recipe.title),
                    SERVINGS,
                    map(pseudonyms.unmask, recipe.ingredients),
                    map(pseudonyms.unmask, recipe.steps),
                )
            case Declined() | Restart():
                # Sans tour d'outils, un `Restart` n'arrive pas : il vaut un refus.
                return Declined(outcome.task)
            case Unavailable():
                return outcome


def _message(brief: Brief, pseudonyms: Pseudonyms) -> str:
    wish = pseudonyms.mask(redact_contacts(brief.wish))
    parts = [f"Périmètre : {SCOPES[brief.scope]}"]
    if brief.scope is not Scope.FREE:
        pantry = list(dict.fromkeys(brief.pantry))[:PANTRY_MAX]
        parts.append(f"La cuisine du foyer : {delimit(Provenance.HOUSEHOLD, '\n'.join(pantry))}")
    parts.append(f"L'envie : {delimit(Provenance.MINE, wish, max_chars=None)}")
    if brief.correction is not None:
        parts.append(f"Reprise : {_correction(brief.correction, brief.scope)}")
    return "\n".join(parts)


def _correction(correction: Correction, scope: Scope) -> str:
    food = None if correction.food_name is None else delimit(Provenance.SYSTEM, correction.food_name)
    match correction.why:
        case Why.ALLERGEN:
            return (
                "ta proposition précédente ne convient pas. N'utilise ni cet aliment ni rien qui en "
                f"contient : {food}"
            )
        case Why.NEEDS_INGREDIENT if scope is Scope.FRIDGE:
            return f"ta proposition précédente demande un aliment absent de la cuisine : {food}"
        case Why.NEEDS_INGREDIENT:
            return (
                f"ta proposition précédente demande plus de trois aliments absents de la cuisine, dont {food}"
            )
        case Why.INCOMPLETE:
            return (
                "ta proposition précédente ne se vérifie pas : écris chaque ingrédient avec sa quantité "
                "et un nom d'aliment courant, et chaque étape avec sa durée en minutes."
            )
        case Why.IMPLAUSIBLE:
            return (
                "ta proposition précédente n'est pas vraisemblable pour une part : revois les quantités, "
                f"pour {SERVINGS} personnes."
            )
