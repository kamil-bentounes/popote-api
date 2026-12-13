"""« Ce que je mange » : les goûts et les allergies de chacun (amendement n° 14)."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BeforeValidator, Field, StrictBool

from popote_api.domain.allergens import Allergen
from popote_api.schemas.base import Entree, Sortie


class MemberAllergies(Sortie):
    consented: bool = Field(
        description=(
            "Faux : la personne n'a rien dit, le filtre ne sait pas. Vrai avec une liste vide : elle n'a "
            "aucune allergie."
        )
    )
    allergens: list[Allergen] = Field(description="Dans l'ordre du règlement UE 1169/2011, annexe II.")


class MemberFood(Sortie):
    member_id: UUID
    first_name: str | None = Field(description="Du texte, jamais du HTML ; nul s'il est vide.")
    is_me: bool
    vegetarian: bool
    more_protein: bool
    allergies: MemberAllergies


class HouseholdFoodPreferences(Sortie):
    members: list[MemberFood] = Field(description="Le responsable d'abord, puis par ancienneté.")


class TasteChange(Entree):
    enabled: StrictBool


def _explicit(value: object) -> object:
    # `Literal[True]` seul prendrait `1` pour un accord ; l'accord à une donnée de santé est le booléen `true`
    # et rien d'autre.
    if value is not True:
        raise ValueError("L'accord explicite est le booléen true.")
    return value


class AllergiesDeclaration(Entree):
    allergens: list[Allergen] = Field(
        max_length=len(Allergen), description="Remplace la liste ; vide : aucune allergie."
    )
    consent: Annotated[Literal[True], BeforeValidator(_explicit)] = Field(
        description=(
            "L'accord explicite de la personne, redonné à chaque enregistrement : ses allergies partent au "
            "fournisseur du modèle pour lui proposer des recettes."
        )
    )
