from datetime import datetime
from uuid import UUID

from pydantic import Field

from popote_api.schemas.base import Sortie
from popote_api.schemas.foyer import RoleDuFoyer


class FoyerResume(Sortie):
    id: UUID
    name: str


class Moi(Sortie):
    """La personne connectée, telle qu'elle se voit : de quoi afficher son nom, son foyer et son adresse."""

    id: UUID
    email: str | None = Field(description="L'adresse de connexion ; absente si le compte n'en a pas.")
    display_name: str | None = Field(description="Le prénom affiché ; absent sans profil.")
    household: FoyerResume | None = Field(description="Le foyer de la personne ; absent sans profil.")
    role: RoleDuFoyer | None = Field(description="Le rôle dans le foyer ; absent sans profil.")
    scheduled_deletion_at: datetime | None = Field(
        default=None,
        description="Réservé : rempli quand la sortie du foyer existe (0.4ter F3) ; absent d'ici là.",
    )
    left_household_at: datetime | None = Field(
        default=None,
        description="Réservé : rempli quand la sortie du foyer existe (0.4ter F3) ; absent d'ici là.",
    )
    left_reason: str | None = Field(
        default=None,
        description="Réservé : rempli quand la sortie du foyer existe (0.4ter F3) ; absent d'ici là.",
    )
    other_member_first_name: str | None = Field(
        default=None,
        description="Réservé : rempli quand la sortie du foyer existe (0.4ter F3) ; absent d'ici là.",
    )
