from datetime import datetime
from uuid import UUID

from pydantic import Field, field_validator

from popote_api.errors import ValeurRefusee
from popote_api.infra.mails_textes import prenom_valide
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.foyer import RaisonDuDepart, RoleDuFoyer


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
        description="Après un départ du foyer : l'effacement prévu du compte ; absent dans un foyer."
    )
    left_household_at: datetime | None = Field(
        description="Après un départ du foyer : son instant ; absent dans un foyer."
    )
    left_reason: RaisonDuDepart | None = Field(
        description=(
            "Après un départ du foyer : `left` (partie d'elle-même) ou `removed` (retirée) ; "
            "absent dans un foyer."
        )
    )
    other_member_first_name: str | None = Field(
        description=(
            "Après un départ du foyer : le prénom de la personne restée, lu à la volée ; absent dans un "
            "foyer, si elle a quitté Popote depuis, ou si son prénom est vide."
        )
    )


class ChangementDeMoi(Entree):
    """Le corps d'un `PATCH /me` (RFC 7396) : seul le prénom se change, et il ne se retire pas."""

    display_name: str | None = Field(
        None,
        max_length=200,
        description=(
            "Le nouveau prénom (30 caractères au plus : lettres, espaces, tirets, apostrophes), rendu en NFC."
        ),
        repr=False,
    )

    @field_validator("display_name")
    @classmethod
    def _prenom_presentable(cls, texte: str | None) -> str:
        # Appelé seulement pour un champ envoyé : `null` y est explicite.
        if texte is None:
            raise ValeurRefusee("Le prénom ne se retire pas.")
        prenom = prenom_valide(texte)
        if prenom is None:
            raise ValeurRefusee(
                "Un prénom : des lettres, espaces, tirets ou apostrophes, 30 caractères au plus."
            )
        return prenom
