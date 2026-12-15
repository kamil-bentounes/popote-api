"""Ce que Popote a retenu du foyer et de la personne (R5, G10a, G9b) : le lire, l'oublier, annuler l'oubli."""

from datetime import datetime
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import Field

from popote_api.ia.faits import Category, Value
from popote_api.pagination import Page
from popote_api.schemas.base import Entree, Sortie

Genre = Literal[
    "unit_weight", "ingredient_word", "step_duration", "aisle_order", "household_fact", "fact", "habit"
]
# Le motif d'un genre déclaré en base (0294) ; un genre que l'API ne décrit pas encore y répond aussi.
GENRE_PATTERN: Final = r"^[a-z][a-z_]{0,39}$"
Scope = Literal["household", "person"]
# La portée de `private.retenu_genre` (0540), que l'intégration compare à celle-ci.
SCOPE_BY_GENRE: Final[dict[str, Scope]] = {
    "unit_weight": "household",
    "ingredient_word": "household",
    "step_duration": "household",
    "aisle_order": "household",
    "household_fact": "household",
    "fact": "person",
    "habit": "person",
}
FACT_GENRES: Final = frozenset({"household_fact", "fact"})


class RememberedGenre(Sortie):
    genre: Genre
    scope: Scope = Field(
        description="À qui il a été appris : `household`, tout le foyer le lit et l'oublie ; `person`, la "
        "personne seule."
    )
    count: int = Field(description="Le nombre de choses retenues ; un genre vide n'est pas rendu.")
    can_forget_all: bool = Field(description="« Tout oublier » est permis pour ce genre.")


class Remembered(Sortie):
    total: int
    genres: list[RememberedGenre] = Field(description="Les genres non vides, dans l'ordre d'affichage.")


class UnitWeight(Sortie):
    """« Un pot de yaourt, c'est 125 g » : le poids d'une pièce ou d'un contenant, pesé ou dit."""

    id: UUID
    genre: Literal["unit_weight"]
    scope: Scope
    food_id: UUID
    food_name: str = Field(description="Le nom du produit, tel que le foyer l'a écrit.")
    unit: str
    grams: float
    kind: Literal["piece", "container"]
    in_use: bool = Field(description="Une recette du foyer s'en sert : l'oublier change ses quantités.")


class IngredientWord(Sortie):
    """« La crème, c'est celle-ci » : l'aliment que le foyer a choisi pour un mot de ses recettes."""

    id: UUID
    genre: Literal["ingredient_word"]
    scope: Scope
    term: str = Field(description="Le mot, sous sa forme comparable (sans accent ni majuscule).")
    word: str = Field(
        description=(
            "Le mot tel que le foyer l'a écrit la dernière fois, blancs resserrés : c'est lui qu'on affiche. "
            "Un mot appris avant qu'on garde son écriture le rend sous sa forme comparable."
        )
    )
    food_id: UUID
    food_name: str = Field(description="Le nom du produit, tel que le foyer l'a écrit.")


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


class _RememberedFact(Sortie):
    id: UUID
    scope: Scope
    version: int = Field(description='À rendre dans `If-Match: "v<version>"` pour corriger le fait.')
    category: Category
    food_id: UUID | None = Field(description="L'aliment de référence d'un goût ; `null` sinon.")
    value: Value | None = Field(description="La valeur d'une habitude, du matériel ou du rythme.")
    label: str = Field(description="Le fait dit par le serveur (« N'aime pas : champignon de Paris »).")
    review_at: datetime = Field(description="L'écran demande alors « Toujours vrai ? ».")


class HouseholdFact(_RememberedFact):
    """Un fait que l'assistant a retenu pour tout le foyer (« Matériel : four »)."""

    genre: Literal["household_fact"]


class PersonalFact(_RememberedFact):
    """Un fait que l'assistant a retenu de la personne seule (« N'aime pas : champignon de Paris »)."""

    genre: Literal["fact"]


class RememberedHabit(Sortie):
    """Une habitude d'« Aujourd'hui » de la personne, à noter d'un geste."""

    id: UUID
    genre: Literal["habit"]
    scope: Scope
    version: int
    name: str
    foods: list[str] = Field(description="Les noms de ses lignes, dans leur ordre.")


AnyItem = (
    UnitWeight | IngredientWord | StepDurations | AisleOrder | HouseholdFact | PersonalFact | RememberedHabit
)
RememberedItem = Annotated[AnyItem, Field(discriminator="genre")]
ITEM_BY_GENRE: Final[dict[str, type[AnyItem]]] = {
    "unit_weight": UnitWeight,
    "ingredient_word": IngredientWord,
    "step_duration": StepDurations,
    "aisle_order": AisleOrder,
    "household_fact": HouseholdFact,
    "fact": PersonalFact,
    "habit": RememberedHabit,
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


class ForgettingAboutMeRequest(Entree):
    id: UUID = Field(
        description="Choisi par le client : c'est lui qu'on annule ; rejoué dans les 15 s, le même oubli."
    )
