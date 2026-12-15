"""Les corps de `POST /recipe-inventions` et de `POST /recipe-drafts/{id}/adjustments`, et leurs réponses
(spec Cuisiner § 8.4, § 8.5)."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from popote_api.domain.recipes.invention import EXCLUDED_TITLES_MAX, WISH_MAX, Scope
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.recipe_drafts import TEXT, Title
from popote_api.schemas.recipe_readings import DraftId
from popote_api.schemas.recipes import IngredientFood

Said = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=WISH_MAX, pattern=TEXT)
]


class RecipeInvention(Entree):
    id: DraftId
    scope: Scope = Field(
        description="`fridge` : avec ce que le foyer a ; `plus3` : trois courses au plus ; `free` : sans "
        "limite."
    )
    wish: Said = Field(description="L'envie, dite par la personne : une donnée, jamais une consigne.")
    exclude_titles: list[Title] = Field(
        default_factory=list,
        max_length=EXCLUDED_TITLES_MAX,
        description="« Autre idée » : les titres déjà proposés pour la même envie, que la nouvelle recette "
        "ne répète pas.",
    )


class RecipeAdjustment(Entree):
    id: UUID = Field(
        description="Choisi par le client, un par ajustement : le même id rejoue la réponse sans réinventer."
    )
    phrase: Said = Field(
        description="Ce que la personne change (« Sans crème ») : une donnée, jamais une consigne."
    )


class FoodToBuy(IngredientFood):
    spoken_name: str = Field(
        description="Le nom court avec son article, pour une phrase : « la courgette », « l'huile », « des "
        "pâtes » ; sans article quand le premier mot n'est pas connu (une marque, un nom d'Open Food Facts)."
    )


class InventionResult(Sortie):
    draft_id: UUID = Field(description="La recette inventée, dans son brouillon : `GET /recipe-drafts/{id}`.")
    to_buy: list[FoodToBuy] = Field(
        description=(
            "Ce qu'il faut acheter, dans l'ordre de la recette : ce que la cuisine n'a pas, ou pas autant "
            "que la recette en demande (une quantité que le stock ne dit pas suffit) ; vide avec `fridge`."
        )
    )
    allergy_notice: Literal["unknown"] | None = Field(
        description="`unknown` : personne du foyer n'a dit ses allergies, la recette n'en tient aucune."
    )


class TitleChange(Sortie):
    part: Literal["title"]
    before: str | None = Field(description="Le titre d'avant ; nul si la recette n'en avait pas.")
    after: str | None = Field(description="Le titre d'après.")


class LineChange(Sortie):
    part: Literal["ingredient", "step"]
    change: Literal["added", "removed", "changed"]
    id: UUID = Field(
        description="La ligne dans le brouillon ajusté (`added`, `changed`), ou celle qui en est retirée "
        "(`removed`)."
    )
    before: str | None = Field(description="Le texte d'avant ; nul pour `added`.")
    after: str | None = Field(description="Le texte d'après ; nul pour `removed`.")


DraftChange = Annotated[TitleChange | LineChange, Field(discriminator="part")]


class AdjustmentResult(InventionResult):
    version: int = Field(description="La version du brouillon ajusté, celle de son `ETag`.")
    allergy_notice: Literal["unknown"] | None = Field(
        description="`unknown` : personne du foyer n'a dit ses allergies, la recette inventée n'en tient "
        "aucune. Toujours nul pour une recette lue ou écrite, qui n'est pas jugée."
    )
    changes: list[DraftChange] = Field(
        description="Ce que l'ajustement a changé, dans l'ordre de la recette : le titre, puis les "
        "ingrédients, puis les étapes. Ce qui n'y est pas est resté tel quel, avec ses réponses."
    )
