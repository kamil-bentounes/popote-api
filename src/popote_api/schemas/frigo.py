"""Les modèles de `GET /me/fridge`, `GET /dishes/{id}` et de ses `selections` (spec § 8, § 9 ; S7, S8).

Aucun texte rédigé : des codes, des nombres, des jours, et pour seules chaînes libres le nom d'un plat, celui
d'un produit et son unité. Le front compose les phrases. La bulle et l'urgence d'une part sont des unions
discriminées par `kind` ou `code`. La porte est la tuile « Frigo » d'« Aujourd'hui » : un seul calcul, un seul
modèle.
"""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from popote_api.domain.moment import Repas
from popote_api.schemas.aujourdhui import (
    FREEZABLE,
    AskEaten,
    AskFate,
    ChoreBase,
    DiscardChore,
    Freezable,
    Fridge,
    TakeOutChore,
)
from popote_api.schemas.base import Sortie

Gesture = Literal["eat", "freeze", "take_out", "discard", "correct", "remove"]


class DaysLeft(Sortie):
    code: Literal["days_left", "finish_within"]
    days: int = Field(ge=1, description="Les jours qui restent, aujourd'hui compris.")


class ToDiscardSince(Sortie):
    code: Literal["to_discard"]
    since: date = Field(description="Le jour où la part a cessé d'être bonne.")


class FreezerUntil(Sortie):
    code: Literal["freezer_until"]
    until: date


class UrgencyWord(Sortie):
    code: Literal["last_day_tomorrow", "eat_today", "taken_out_today", "taken_out_yesterday"]


Urgency = Annotated[DaysLeft | ToDiscardSince | FreezerUntil | UrgencyWord, Field(discriminator="code")]


class EatToday(ChoreBase):
    """« Je la mange ce soir » : jamais quand le repas du moment de l'appelant est déjà noté."""

    kind: Literal["eat_today"]


class AllFresh(Sortie):
    kind: Literal["all_fresh", "nothing_to_take_out"]


FridgeBubble = Annotated[
    AskEaten | DiscardChore | TakeOutChore | AskFate | EatToday | AllFresh, Field(discriminator="kind")
]


class TakeOutCount(Sortie):
    count: int = Field(ge=1)
    day: date = Field(description="Le jour où les sortir : la veille de leur premier repas.")


class FridgeDish(Sortie):
    dish_id: UUID
    short_name: str
    image_id: UUID | None = Field(description="La recette dont on montre la photo ; nul sans photo.")
    portions: int = Field(ge=0, description="Les parts encore bonnes, dans ce lieu.")
    to_discard: int = Field(ge=0)
    urgency: Urgency = Field(
        description="Celle de la plus pressée des parts bonnes ; « à jeter » seulement quand toutes le sont."
    )
    take_out: TakeOutCount | None = Field(
        description="Au congélateur : les parts à sortir pour leur premier repas prévu ; nul sinon."
    )
    cooked_on: date | None = Field(
        description="Le jour de cuisson de sa plus ancienne part dans ce lieu ; nul s'il n'est pas connu."
    )


class Product(Sortie):
    product_id: UUID
    version: int = Field(description="Monte à chaque changement ; un changement de stock la renvoie.")
    label: str
    quantity: float | None
    unit: str | None
    due_on: date | None = Field(description="Le jour où il cesse d'être bon ; nul sans date.")
    to_check: bool = Field(description="Sa date est passée : à vérifier.")


class ColdPlace(Sortie):
    dishes: list[FridgeDish] = Field(description="Une carte par plat, les plus pressés d'abord.")
    products: list[Product] = Field(description="Les plus proches de leur date d'abord.")


class Pantry(Sortie):
    products: list[Product]


class Places(Sortie):
    fridge: ColdPlace
    freezer: ColdPlace
    pantry: Pantry


class FridgeView(Sortie):
    server_now: datetime = Field(description="L'horloge de la base, lue une fois pour toute la réponse.")
    door: Fridge = Field(
        description="Le mot de la porte : le calcul de la tuile « Frigo » d'« Aujourd'hui »."
    )
    bubble: FridgeBubble = Field(
        description="La chose à faire du foyer, sinon le plat du jour, sinon tout va."
    )
    places: Places


class DishSummary(Sortie):
    dish_id: UUID
    label: str
    short_name: str
    image_id: UUID | None = Field(description="La recette dont on montre la photo ; nul sans photo.")
    recipe_id: UUID | None
    bought: bool = Field(description="Toutes ses parts ont été achetées toutes prêtes.")
    cooked_on: date | None


class PlannedOn(Sortie):
    day: date
    meal: Repas
    person_id: UUID
    slot_version: int = Field(ge=1)


class Allowed(Sortie):
    eat: bool
    freeze: Freezable = Field(description=FREEZABLE)
    take_out: bool
    discard: bool
    correct: bool
    remove: bool
    ate_expired: bool = Field(description="« Je l'ai mangée » d'une part à jeter.")


class DishPortion(Sortie):
    portion_id: UUID
    version: int = Field(ge=1, description="À rendre telle quelle à tout geste sur cette part.")
    for_person_id: UUID | None = Field(
        description="Le membre pour qui la part a été dressée ; nul pour tous."
    )
    grams: float | None = Field(gt=0, description="Nul pour une part achetée sans poids.")
    kcal: float = Field(ge=0, description="0 quand `values_unknown`.")
    protein_g: float = Field(ge=0, description="0 quand `values_unknown`.")
    values_unknown: bool = Field(
        description="La recette n'avait pas de valeurs au dressage de la part : ses zéros ne disent rien."
    )
    values_estimated: bool = Field(
        description="Les valeurs nutritionnelles de la part sont estimées, pas lues."
    )
    place: Literal["fridge", "freezer"]
    state: Literal["fridge", "freezer", "taken_out", "to_discard"]
    due_on: date
    urgency: Urgency
    planned_on: PlannedOn | None = Field(
        description="Son premier repas prévu, ou le repas passé pas noté auquel elle est liée ; nul sinon."
    )
    cooked_on: date | None = Field(
        description="Son jour de cuisson ; nul s'il n'est pas connu. Aucun repas d'avant ne la prend."
    )
    allowed: Allowed


class DishDetail(Sortie):
    dish: DishSummary
    portions: list[DishPortion] = Field(
        min_length=1,
        description="Ses parts vivantes, les plus pressées d'abord ; à date égale, les libres, puis les "
        "prévues dans l'ordre de leur repas.",
    )


class SelectedPortion(Sortie):
    portion_id: UUID
    version: int = Field(ge=1)
    releases_meal: bool = Field(
        description="« Sortir » retirerait cette part du repas où elle est prévue : sortie, elle serait à "
        "jeter avant. Toujours faux pour les autres gestes, dont la fiche dit elle-même les repas qu'ils "
        "vident.",
    )


class Selection(Sortie):
    portions: list[SelectedPortion] = Field(
        max_length=50,
        description="Les parts que le geste prendrait, dans l'ordre ; vide si aucune ne s'y prête.",
    )
