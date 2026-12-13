"""Ce que Popote a retenu du foyer (R5, G10a) : le lire, l'oublier, annuler l'oubli."""

from datetime import datetime
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import Field

from popote_api.pagination import Page
from popote_api.schemas.base import Entree, Sortie

Genre = Literal["unit_weight", "step_duration", "aisle_order"]
# Le motif d'un genre déclaré en base (0294) ; un genre que l'API ne décrit pas encore y répond aussi.
GENRE_PATTERN: Final = r"^[a-z][a-z_]{0,39}$"
Scope = Literal["household"]


class RememberedGenre(Sortie):
    genre: Genre
    scope: Scope = Field(description="À qui il a été appris : tout le foyer le lit et l'oublie.")
    count: int = Field(description="Le nombre de choses retenues ; un genre vide n'est pas rendu.")
    can_forget_all: bool = Field(description="« Tout oublier » est permis pour ce genre.")


class Remembered(Sortie):
    total: int
    genres: list[RememberedGenre] = Field(description="Les genres non vides, dans l'ordre d'affichage.")


class UnitWeight(Sortie):
    """« Un pot de yaourt, c'est 125 g » : le poids d'une pièce ou d'un contenant, appris des pesées."""

    id: UUID
    genre: Literal["unit_weight"]
    scope: Scope
    food_id: UUID
    food_name: str = Field(description="Le nom du produit, tel que le foyer l'a écrit.")
    unit: str
    grams: float
    kind: Literal["piece", "container"]
    in_use: bool = Field(description="Une recette du foyer s'en sert : l'oublier change ses quantités.")


class StepDurations(Sortie):
    """Les durées d'étapes observées en cuisinant : une seule ligne, qui s'oublie d'un coup."""

    id: UUID
    genre: Literal["step_duration"]
    scope: Scope
    observations: int


class AisleOrder(Sortie):
    """L'ordre des rayons d'un magasin, appris en cochant les courses."""

    id: UUID = Field(description="Le magasin.")
    genre: Literal["aisle_order"]
    scope: Scope
    store_name: str
    aisles: list[str] = Field(description="Les rayons, dans l'ordre du parcours.")


RememberedItem = Annotated[UnitWeight | StepDurations | AisleOrder, Field(discriminator="genre")]
ITEM_BY_GENRE: Final[dict[str, type[UnitWeight | StepDurations | AisleOrder]]] = {
    "unit_weight": UnitWeight,
    "step_duration": StepDurations,
    "aisle_order": AisleOrder,
}


class RememberedPage(Page[RememberedItem], Sortie):
    """Une page d'un genre : ses choses n'ont que les champs de ce genre."""


class ForgettingRequest(Entree):
    id: UUID = Field(
        description="Choisi par le client : c'est lui qu'on annule ; rejoué dans les 15 s, le même oubli."
    )
    genre: str = Field(pattern=GENRE_PATTERN)
    item_id: UUID | None = Field(
        description="La chose à oublier ; `null` : tout le genre, s'il le permet (`can_forget_all`)."
    )


class Forgetting(Sortie):
    id: UUID
    count: int = Field(description="Le nombre de choses oubliées.")
    undo_until: datetime = Field(description="L'oubli s'annule jusqu'à cet instant (10 s).")
