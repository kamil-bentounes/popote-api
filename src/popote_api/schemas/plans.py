from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.schemas.base import Entree, Sortie

CrewSource = Literal["session", "last_session", "default"]
PLACES = "Ce qu'il prend à la fois : des plats pour le four, des feux pour les plaques ; 1 à 8."


class MemberCook(Entree):
    """Un membre du foyer qui cuisine."""

    person_id: UUID


class GuestCook(Entree):
    """« + Quelqu'un d'autre » : un cuisinier sans compte, par son prénom."""

    name: str = Field(
        min_length=1, max_length=40, description="Sans les blancs qui l'entourent, 1 à 40 caractères."
    )


class ApplianceChoice(Entree):
    code: str = Field(
        min_length=1, max_length=40, description="Un code du catalogue des appareils, une fois au plus."
    )
    places: int = Field(ge=1, le=8, description=PLACES)
    available: bool = Field(description="Un appareil éteint n'est pas utilisé ; il garde ses places.")


class CrewChange(Entree):
    cooks: list[MemberCook | GuestCook] = Field(
        min_length=1, max_length=4, description="Dans l'ordre de l'écran ; un membre une fois au plus."
    )
    appliances: list[ApplianceChoice] = Field(description="Un appareil absent de la liste est éteint.")


class CrewCook(Sortie):
    person_id: UUID | None = Field(description="Le membre du foyer ; nul pour un cuisinier sans compte.")
    name: str | None = Field(description="Le prénom d'un cuisinier sans compte ; nul pour un membre.")


class CrewAppliance(Sortie):
    code: str
    places: int = Field(description=PLACES)
    available: bool


class Crew(Sortie):
    """Qui cuisine et avec quoi : le catalogue entier des appareils, allumés ou non."""

    version: int = Field(description='La version de la session, à rendre dans `If-Match: "v<version>"`.')
    source: CrewSource = Field(
        description=(
            "`session` : l'équipage posé sur cette session ; `last_session` : celui de la dernière session "
            "du foyer, sans les membres partis ; `default` : toi seul, avec le four et les plaques."
        )
    )
    cooks: list[CrewCook]
    appliances: list[CrewAppliance]


JobState = Literal["queued", "running", "done", "failed", "superseded"]
JobErrorCode = Literal["trop_gros", "calcul_abandonne", "calcul_trop_long", "entree_invalide"]


class PlanRequest(Entree):
    job_id: UUID = Field(
        description=(
            "L'identifiant du travail, choisi par le client : renvoyer la demande avec le même identifiant "
            "désigne le même travail."
        )
    )


class PlanJob(Sortie):
    """Un calcul de plan : en file, en cours, fini, échoué, ou remplacé par celui d'entrées plus récentes."""

    id: UUID
    state: JobState = Field(
        description=(
            "`superseded` : le menu ou l'équipage a changé pendant le calcul ; une nouvelle demande "
            "le refait."
        )
    )
    error_code: JobErrorCode | None = Field(description="La raison d'un travail `failed` ; nul sinon.")
    plan_version: str | None = Field(description="La version du plan posé par un travail `done` ; nul sinon.")


class CurrentPlan(Sortie):
    """Le plan courant répond déjà aux entrées de la session : aucun calcul n'est lancé."""

    plan_version: str
