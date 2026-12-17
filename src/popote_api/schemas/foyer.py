from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.errors import ProblemDetails
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.reglages import SettingsPatch

RoleDuFoyer = Literal["owner", "member"]
RaisonDuDepart = Literal["left", "removed"]


class MembreDuFoyerLu(Sortie):
    id: UUID
    first_name: str | None = Field(description="Le prénom ; absent quand il est vide.")
    role: RoleDuFoyer
    is_me: bool = Field(description="Vrai pour la personne qui lit, et pour elle seule.")
    color_slot: int = Field(ge=1, le=6, description="Sa couleur, de 1 à 6, unique dans le foyer.")


class HouseholdName(Sortie):
    custom_name: str | None = Field(
        description="Le nom choisi par un membre, tel qu'il l'a écrit ; nul tant qu'aucun n'est choisi."
    )
    name_version: int = Field(
        description='La version du nom, à renvoyer dans `If-Match: "v<name_version>"` pour le changer.'
    )


class Foyer(HouseholdName):
    """Le foyer de la personne connectée : son nom, ses places et ses membres (le responsable d'abord)."""

    id: UUID
    name: str = Field(description="Le nom choisi, ou « Mon foyer » quand il est effacé (ancienne appli).")
    seats: int = Field(description="Le nombre de membres d'un foyer.")
    members: list[MembreDuFoyerLu]


class HouseholdNameChange(Entree):
    """Le corps d'un `PATCH /household` (RFC 7396) : le nom, ou `null` pour l'effacer."""

    custom_name: str | None = Field(
        description=(
            "1 à 40 caractères une fois rendu en NFC et sans blancs autour ; ni caractère de contrôle, ni "
            "marque bidi ou invisible, ni lien."
        ),
    )


class HouseholdRenamed(HouseholdName):
    patch: SettingsPatch


class StaleHouseholdName(ProblemDetails, Sortie):
    """Le `412` d'un renommage : le nom a changé depuis sa lecture ; le nom courant est dans `current`."""

    current: HouseholdName


class ColorChange(Entree):
    color_slot: int = Field(ge=1, le=6, description="La couleur, de 1 à 6.")
    expected_color_slot: int | None = Field(
        default=None,
        ge=1,
        le=6,
        description="La couleur du membre que l'écran a lue : si elle a changé depuis, rien n'est écrit.",
    )


class MemberColor(Sortie):
    member_id: UUID
    color_slot: int = Field(ge=1, le=6)


class ColorsSet(Sortie):
    colors: list[MemberColor] = Field(description="La couleur de chaque membre du foyer, par identifiant.")
    patch: SettingsPatch


class ColorTaken(ProblemDetails, Sortie):
    """Le `409` d'une couleur, avec la grille du foyer dans `colors`.

    `couleur_prise` : l'autre membre l'a ; `couleur_changee` : la couleur lue a changé depuis.
    """

    colors: list[MemberColor]


class DepartDuFoyer(Sortie):
    """Le départ de la personne : son compte reste 30 jours, puis s'efface."""

    left_at: datetime = Field(description="L'instant du départ.")
    scheduled_deletion_at: datetime = Field(
        description="L'effacement prévu du compte : 720 heures après le départ."
    )
