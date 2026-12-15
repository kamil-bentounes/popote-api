"""L'inventeur d'une recette (spec Cuisiner § 8.5, voie R10) : une envie devient une recette écrite
(`domain.recipes.reading.Written`), que le serveur lit ensuite par ses propres règles et juge
(`domain.recipes.invention.judge`) avant de la montrer. Ajuster, c'est la même demande avec la recette à
changer et ce que la personne y change ; « Autre idée », la même avec les titres déjà proposés.

Un appel au nœud `cuisiner_inventer` (tâche `inventer`), sans outil. L'envie, la recette à ajuster et les
titres partent comme des données (`delimit`), les prénoms du foyer remplacés par un marqueur ; les aliments
du stock ne partent que si le périmètre les demande. Le périmètre et la raison d'une reprise sont écrits par
le serveur, hors des données. Le modèle ne rend que des mots : aucune quantité ni valeur qu'il écrit n'est
crue sans être lue par le serveur. Une demande trop longue pour la tâche ne part pas : la recette à ajuster
est alors « trop grande ».

Les allergies du foyer ne partent jamais : le serveur les vérifie après coup. Une reprise pour un allergène
nomme seulement l'aliment à éviter, sans dire pourquoi, et passe tout de même en classe santé (D5). Les
goûts du foyer (végétarien, « plus protéiné ») partent, écrits par le serveur : ce ne sont pas des données
de santé, et le modèle ne peut pas les deviner. Le serveur revérifie ensuite le régime végétarien comme une
allergie ; « plus protéiné » n'est qu'une préférence.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Final
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from popote_api.domain.recipes.invention import Scope, Why
from popote_api.domain.recipes.reading import Failure, Written, written_by_model
from popote_api.domain.tastes import Tastes
from popote_api.ia.adaptateurs.base import InputTooLongError, Message, Role, Text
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
PROMPT_PATH: Final = Path(__file__).parents[1] / "prompts" / "cuisiner" / "inventer.v6.md"

SERVINGS: Final = 4  # la fiche propose 4 parts ; la personne en choisit d'autres ensuite
# Assez pour un frigo bien garni, et l'entrée de la tâche tient : le serveur juge sur tout le stock.
PANTRY_MAX: Final = 60

SCOPES: Final = {
    Scope.FRIDGE: "seulement les aliments de la cuisine du foyer, plus du sel, du poivre, des épices, des "
    "herbes et de l'eau.",
    Scope.PLUS3: "les aliments de la cuisine du foyer, et trois autres aliments au plus, à acheter.",
    Scope.FREE: "libre : n'importe quels aliments courants, à acheter s'il le faut.",
}

VEGETARIAN: Final = (
    "Le foyer est végétarien : ni viande, ni poisson, ni fruits de mer, ni ce qui en est fait (bouillon, "
    "fond, gélatine, sauce au poisson)."
)
MORE_PROTEIN: Final = "Le foyer préfère les plats riches en protéines, quand l'envie le permet."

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
    """Pourquoi la proposition précédente n'a pas tenu ; `food_name` : l'aliment en cause, du référentiel ;
    `unread` : la ligne ou l'étape, écrite par le modèle, que le serveur n'a pas pu lire."""

    why: Why
    food_name: str | None = None
    unread: str | None = None

    def __post_init__(self) -> None:
        if self.why in {Why.ALLERGEN, Why.DIET, Why.NEEDS_INGREDIENT} and self.food_name is None:
            raise ValueError("un allergène, le régime ou un ingrédient manquant nomme son aliment")


@dataclass(frozen=True, slots=True)
class Brief:
    """`wish` : l'envie, ou ce que la personne change à `adjusting`, au plus `WISH_MAX` caractères ;
    `pantry` : le nom des aliments du stock, ceux qui périment d'abord en tête ; `excluded_titles` : les
    recettes déjà proposées pour la même envie, au plus `EXCLUDED_TITLES_MAX` ; `tastes` : ceux du
    foyer."""

    scope: Scope
    wish: str
    pantry: tuple[str, ...]
    correction: Correction | None = None
    adjusting: Written | None = None
    excluded_titles: tuple[str, ...] = ()
    tastes: Tastes = field(default_factory=Tastes)


@dataclass(frozen=True, slots=True)
class RecipeInventor:
    """L'inventeur de `POST /recipe-inventions`."""

    router: Structurer
    prompt: str = field(default_factory=lambda: PROMPT_PATH.read_text(encoding="utf-8"))

    async def invent(
        self, brief: Brief, *, household_id: UUID, person_id: UUID, member_names: tuple[str, ...]
    ) -> Written | Declined | Unavailable | Failure:
        pseudonyms = Pseudonyms(member_names)
        correction = brief.correction
        request = Request(
            graph=GRAPH,
            node=NODE,
            household_id=household_id,
            person_id=person_id,
            turn_id=uuid4(),
            system=self.prompt,
            messages=(Message(Role.USER, (Text(brief_message(brief, pseudonyms)),)),),
            member_names=member_names,
            carries_health_data=correction is not None and correction.why is Why.ALLERGEN,
        )
        try:
            outcome = await self.router.structure(request, InventedRecipe)
        except InputTooLongError:
            return Failure.TOO_LARGE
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


def brief_message(brief: Brief, pseudonyms: Pseudonyms) -> str:
    """La demande telle qu'elle part au modèle."""

    def said(origin: Provenance, text: str) -> str:
        # Borné par l'entrée de la tâche, pas par `delimit` : une donnée n'est jamais tronquée en silence.
        return delimit(origin, pseudonyms.mask(redact_contacts(text)), max_chars=None)

    parts = [f"Périmètre : {SCOPES[brief.scope]}"]
    if brief.tastes.vegetarian:
        parts.append(VEGETARIAN)
    if brief.tastes.more_protein:
        parts.append(MORE_PROTEIN)
    if brief.scope is not Scope.FREE:
        pantry = list(dict.fromkeys(brief.pantry))[:PANTRY_MAX]
        parts.append(f"La cuisine du foyer : {delimit(Provenance.HOUSEHOLD, '\n'.join(pantry))}")
    if brief.adjusting is None:
        parts.append(f"L'envie : {said(Provenance.MINE, brief.wish)}")
    else:
        parts.append(f"La recette à ajuster : {said(Provenance.HOUSEHOLD, recipe_text(brief.adjusting))}")
        parts.append(f"L'ajustement : {said(Provenance.MINE, brief.wish)}")
    if brief.excluded_titles:
        parts.append(f"Déjà proposées : {said(Provenance.MINE, '\n'.join(brief.excluded_titles))}")
    if brief.correction is not None:
        parts.append(f"Reprise : {_correction(brief.correction, brief.scope)}")
    return "\n".join(parts)


def recipe_text(written: Written) -> str:
    """La recette telle que le modèle la lit : ses étapes numérotées, pour qu'on puisse dire « l'étape 3 »."""
    ingredients = "\n".join(f"- {line}" for line in written.lines)
    steps = "\n".join(f"{number}. {step}" for number, step in enumerate(written.steps, start=1))
    title = "" if written.title is None else f"{written.title}\n\n"
    return f"{title}Ingrédients :\n{ingredients}\n\nÉtapes :\n{steps}"


def _correction(correction: Correction, scope: Scope) -> str:
    food = None if correction.food_name is None else delimit(Provenance.SYSTEM, correction.food_name)
    match correction.why:
        case Why.ALLERGEN:
            return (
                "ta proposition précédente ne convient pas. N'utilise ni cet aliment ni rien qui en "
                f"contient : {food}"
            )
        case Why.DIET:
            return (
                "ta proposition précédente contient de la viande ou du poisson, que le foyer ne mange pas : "
                f"{food}"
            )
        case Why.NEEDS_INGREDIENT if scope is Scope.FRIDGE:
            return (
                "ta proposition précédente demande un aliment absent de la cuisine, ou plus qu'elle n'en a : "
                f"{food}"
            )
        case Why.NEEDS_INGREDIENT:
            return (
                "ta proposition précédente demande plus de trois aliments absents de la cuisine, ou plus "
                f"qu'elle n'en a, dont {food}"
            )
        case Why.INCOMPLETE:
            unread = (
                ""
                if correction.unread is None
                else f" (je n'ai pas pu lire {delimit(Provenance.GENERATED, correction.unread)})"
            )
            return (
                f"ta proposition précédente ne se vérifie pas{unread} : écris chaque ingrédient avec sa "
                "quantité et un nom d'aliment courant, et chaque étape avec sa durée en minutes."
            )
        case Why.IMPLAUSIBLE:
            return (
                "ta proposition précédente n'est pas vraisemblable pour une part : revois les quantités, "
                f"pour {SERVINGS} personnes."
            )
