"""Les modèles du placement des parts (spec § 5.1 ; plan « Semaine et Frigo », S2) : réglage et proposition.

Le réglage est par personne (critère 56). Ses booléens sont stricts : un `1` ou un `"true"` n'est pas une
réponse à « Je remplis quels repas ? ». La proposition ne porte aucun texte rédigé : des codes, des nombres,
des jours, le prénom d'un membre et le nom court d'un plat ; le front compose les phrases.
"""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool

from popote_api.domain.moment import Repas
from popote_api.domain.placement import Freezability, Kind, PortionState
from popote_api.schemas.base import Entree, Sortie


class FillMealsChoice(Entree):
    lunch: StrictBool
    dinner: StrictBool


class PlacementSettingsChoice(Entree):
    fill_meals: FillMealsChoice


class FillMeals(Sortie):
    lunch: bool
    dinner: bool


class PlacementSettings(Sortie):
    fill_meals: FillMeals | None = Field(
        description="Nul tant que la personne n'a pas répondu : le placement remplit alors ses soirs."
    )


class ProposedDish(Sortie):
    dish_id: UUID
    short_name: str


class DefaultMember(Sortie):
    person_id: UUID
    first_name: str


class ProposedAssignment(Sortie):
    day: date
    meal: Repas
    person_id: UUID
    slot_version: int = Field(
        ge=0, description="À rendre telle quelle à l'écriture ; 0 si la case n'existe pas."
    )
    portion_id: UUID
    portion_version: int = Field(ge=1, description="À rendre telle quelle à l'écriture.")
    dish: ProposedDish
    portion_state: PortionState
    kind: Kind = Field(
        description="`own` : la part est pour ce convive ; `none` : pour personne ; `other` : pour un autre."
    )
    for_person_id: UUID | None = Field(
        description="Le membre pour qui la part a été dressée ; nul pour personne."
    )


class FreePortions(Sortie):
    dish: ProposedDish
    state: PortionState
    count: int = Field(ge=1)


class PortionsThatWontLast(Sortie):
    dish: ProposedDish
    count: int = Field(ge=1)
    due_on: date = Field(description="À manger avant ce jour.")
    freezable: Freezability = Field(
        description="« Congèle-les » n'est offert que hors `no` ; `check` : à vérifier sur la recette."
    )


class PlacementProposal(Sortie):
    state: Literal["needs_meals", "ready", "nothing_to_place"] = Field(
        description=(
            "`needs_meals` : la personne connectée n'a pas dit quels repas elle remplit, rien n'est placé ; "
            "`nothing_to_place` : aucun repas vide ne reçoit de part."
        )
    )
    defaults_for: list[DefaultMember] = Field(
        description="Les autres membres sans réglage : leurs soirs sont remplis, sans rien écrire pour eux."
    )
    assignments: list[ProposedAssignment] = Field(description="Repas par repas, dans l'ordre du temps.")
    left_free: list[FreePortions] = Field(
        description="Les parts qu'aucun repas ne prend, par plat et par état."
    )
    wont_last: list[PortionsThatWontLast] = Field(
        description="Parmi elles, celles qui ne tiendront pas jusqu'à leur date, par plat et par date."
    )
    horizon: date = Field(description="Le dernier jour rempli : aujourd'hui + 6.")
    fresh_cursor: str | None = Field(
        description=(
            "Opaque : à rendre tel quel à l'écriture ou à la réponse ; nul sans part neuve, ou quand un seul "
            "plat est placé (sa réponse ne vaut pas pour les autres parts neuves)."
        )
    )
