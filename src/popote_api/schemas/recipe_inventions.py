"""Les corps de `POST /recipe-inventions` et de `POST /recipe-drafts/{id}/adjustments`, et leurs réponses
(spec Cuisiner § 8.5)."""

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


class InventionResult(Sortie):
    draft_id: UUID = Field(description="La recette inventée, dans son brouillon : `GET /recipe-drafts/{id}`.")
    to_buy: list[IngredientFood] = Field(
        description="Ce qu'il faut acheter, dans l'ordre de la recette ; vide avec `fridge`."
    )
    allergy_notice: Literal["unknown"] | None = Field(
        description="`unknown` : personne du foyer n'a dit ses allergies, la recette n'en tient aucune."
    )


class AdjustmentResult(InventionResult):
    version: int = Field(description="La version du brouillon ajusté, celle de son `ETag`.")
