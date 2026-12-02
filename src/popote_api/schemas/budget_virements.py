"""Les corps des gestes sur un virement : « C'est fait », « Pas encore fait », « Lui rappeler »."""

from datetime import date
from typing import Literal

from pydantic import Field

from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.budget_etat import Virement


class VersionDuVirement(Entree):
    transfer_version: int = Field(
        ge=1, le=2_147_483_647, description="La `version` du virement telle que la personne l'a lue."
    )


class VirementRange(Sortie):
    outcome: Literal["done", "already_done"] = Field(
        description="`already_done` : le virement était déjà dans l'état demandé, rien n'a changé."
    )
    transfer: Virement | None = Field(
        description="Le virement tel que `GET /me/budget` le rend maintenant ; nul s'il n'y est plus lu."
    )


class RappelPose(Sortie):
    reminded_on: date = Field(
        description="Le jour de Paris du rappel : il n'en part qu'un par jour et par virement."
    )
