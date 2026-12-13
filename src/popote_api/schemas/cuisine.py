"""La cuisine du foyer (R5) : ses appareils et son complément, réglés pour tout le foyer."""

from typing import Annotated
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt, ValidationInfo, field_validator

from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.reglages import SettingsPatch

Capacity = Annotated[StrictInt, Field(ge=1, le=8)]


class Appliance(Sortie):
    code: str = Field(description="L'appareil, un code du catalogue ; le front le nomme.")
    owned: bool = Field(description="Le foyer l'a ; tant que la cuisine n'est pas réglée, il a tout.")
    capacity: int | None = Field(description="Ce qu'il cuit à la fois (1 à 8) ; `null` s'il est éteint.")
    default_capacity: int


class Supplement(Sortie):
    food_id: UUID
    name: str = Field(description="Le nom du produit, tel que le foyer l'a écrit.")
    protein_100g: float


class HouseholdKitchen(Sortie):
    version: int = Field(
        description='Celle de `If-Match: "v<version>"` ; 0 tant que la cuisine n\'est pas réglée.'
    )
    configured: bool = Field(description="Le foyer a réglé sa cuisine au moins une fois.")
    appliances: list[Appliance] = Field(
        description="Tout le catalogue, éteints compris, dans l'ordre du code."
    )
    supplement: Supplement | None


class UpdatedKitchen(HouseholdKitchen):
    patch: SettingsPatch


class StaleKitchen(ProblemDetails, Sortie):
    """Le `412` d'une écriture : la cuisine à jour est dans `current`, sa version dans l'`ETag`."""

    current: HouseholdKitchen


class ApplianceChange(Entree):
    owned: StrictBool
    capacity: Capacity | None = Field(
        None, description="Absente ou `null` : l'appareil allumé garde la sienne, ou prend celle par défaut."
    )

    @field_validator("capacity")
    @classmethod
    def _only_when_owned(cls, capacity: int | None, info: ValidationInfo) -> int | None:
        if capacity is not None and info.data.get("owned") is False:
            raise ValeurRefusee("Un appareil éteint n'a pas de capacité.")
        return capacity


class SupplementChange(Entree):
    food_id: UUID | None = Field(
        description="Un produit du foyer qui a des protéines ; `null` : aucun complément."
    )
