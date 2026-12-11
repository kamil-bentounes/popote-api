from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.schemas.base import Sortie

RoleDuFoyer = Literal["owner", "member"]


class MembreDuFoyerLu(Sortie):
    id: UUID
    first_name: str | None = Field(description="Le prénom ; absent quand il est vide.")
    role: RoleDuFoyer
    is_me: bool = Field(description="Vrai pour la personne qui lit, et pour elle seule.")


class Foyer(Sortie):
    """Le foyer de la personne connectée : son nom, ses places et ses membres (le responsable d'abord)."""

    id: UUID
    name: str
    seats: int = Field(description="Le nombre de membres d'un foyer.")
    members: list[MembreDuFoyerLu]
