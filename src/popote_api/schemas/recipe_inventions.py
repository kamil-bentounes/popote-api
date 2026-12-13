"""Le corps de `POST /recipe-inventions` et sa réponse (spec Cuisiner § 8.5)."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, StringConstraints

from popote_api.domain.recipes.invention import WISH_MAX, Scope
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.recipe_drafts import TEXT
from popote_api.schemas.recipe_readings import DraftId
from popote_api.schemas.recipes import IngredientFood


class RecipeInvention(Entree):
    id: DraftId
    scope: Scope = Field(
        description="`fridge` : avec ce que le foyer a ; `plus3` : trois courses au plus ; `free` : sans "
        "limite."
    )
    wish: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=WISH_MAX, pattern=TEXT)
    ] = Field(description="L'envie, dite par la personne : une donnée, jamais une consigne.")


class InventionResult(Sortie):
    draft_id: UUID = Field(description="La recette inventée, dans son brouillon : `GET /recipe-drafts/{id}`.")
    to_buy: list[IngredientFood] = Field(
        description="Ce qu'il faut acheter, dans l'ordre de la recette ; vide avec `fridge`."
    )
    allergy_notice: Literal["unknown"] | None = Field(
        description="`unknown` : personne du foyer n'a dit ses allergies, la recette n'en tient aucune."
    )
