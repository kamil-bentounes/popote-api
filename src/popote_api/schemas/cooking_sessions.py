from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.errors import ValeurRefusee
from popote_api.schemas.base import Entree, Sortie

SessionState = Literal[
    "menu", "shopping", "ready", "cooking", "paused", "to_store", "stored", "stopped", "cancelled"
]
TargetServings = Annotated[int, Field(ge=1, le=40, description="Les parts voulues, de 1 à 40.")]
RecipeServings = Annotated[int, Field(ge=1, le=20, description="Les parts de cette recette, de 1 à 20.")]
DAY = "« C'est pour dimanche » : un jour de Paris, pas passé ; nul, la session est pour le jour où elle naît."


class SessionCreation(Entree):
    id: UUID = Field(description="Choisi par le client : renvoyer le même identifiant relit la même session.")
    target_servings: TargetServings
    day: date | None = Field(None, description=DAY)
    reuse: bool = Field(
        True,
        description="Vrai : un menu déjà ouvert du foyer est proposé (`409 session_au_menu_existe`) au lieu "
        "d'en ouvrir un autre.",
    )


class SessionChange(Entree):
    """Le corps d'un `PATCH` (RFC 7396) : un champ absent ne change pas."""

    target_servings: TargetServings | None = None
    day: date | None = Field(None, description=DAY)

    @model_validator(mode="after")
    def _the_target_stays(self) -> "SessionChange":
        if "target_servings" in self.model_fields_set and self.target_servings is None:
            raise ValeurRefusee("Les parts voulues ne se retirent pas.")
        return self


class RecipeRetention(Entree):
    recipe_id: UUID
    servings: RecipeServings


class RecipeServingsChange(Entree):
    """Le corps d'un `PATCH` (RFC 7396) : les parts, seul champ, ne se retirent pas."""

    servings: RecipeServings


class SessionRecipe(Sortie):
    """Une recette retenue, dans l'ordre du menu."""

    recipe_id: UUID
    title: str | None = Field(description="Le titre au moment où elle a été retenue.")
    image_id: UUID | None = Field(description="L'identifiant de la photo du plat ; nul sans photo.")
    servings: int = Field(description="Les parts retenues, de 1 à 20.")
    recipe_servings: int | None = Field(
        description="Les parts que la recette écrit ; nul si elle n'en écrit pas ou n'existe plus."
    )


class CookingSession(Sortie):
    id: UUID
    version: int = Field(description='La version, à rendre dans `If-Match: "v<version>"`.')
    state: SessionState
    target_servings: int
    retained_servings: int = Field(description="La somme des parts retenues.")
    day: date | None = Field(description=DAY)
    created_on: date = Field(description="Le jour de Paris où la session est née.")
    recipes: list[SessionRecipe]
