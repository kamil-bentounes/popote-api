"""Les modèles de `/me/chore-resolutions` : régler la chose à faire, annuler ce règlement (P2).

`public.regle_une_chose` (0459) vérifie de nouveau les bornes : la route refuse d'abord, pour qu'un corps hors
contrat soit un `422` lisible et jamais une erreur de la base.
"""

from datetime import datetime
from typing import Final, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.schemas.aujourdhui import Chore, Fridge
from popote_api.schemas.base import Entree, Sortie

PARTS_MAX: Final = 50


class ChoreResolution(Entree):
    kind: Literal["discard", "take_out"] = Field(
        description="`discard` : « Jeté » ; `take_out` : « Je les sors »."
    )
    portion_ids: list[UUID] = Field(
        min_length=1,
        max_length=PARTS_MAX,
        json_schema_extra={"uniqueItems": True},
        description=(
            "`chore.portion_ids` lus dans `GET /me/today`, sans doublon. Une part qui n'est plus à régler, "
            "d'un autre foyer ou inconnue est ignorée et comptée dans `skipped`. Les parts d'un seul plat."
        ),
    )
    confirmed_not_eaten: bool = Field(
        False,
        description=(
            "`discard` : vrai quand la personne a répondu « Non » à « Tu l'as mangée ? » ; sans lui, une "
            "part encore liée à un repas passé pas noté est ignorée."
        ),
    )

    @model_validator(mode="after")
    def _sans_doublon(self) -> Self:
        if len(set(self.portion_ids)) != len(self.portion_ids):
            raise ValeurRefusee("Une part ne se donne qu'une fois.")
        return self


class ChoreWorlds(Sortie):
    fridge: Fridge


class ChorePatch(Sortie):
    """Les clés de `GET /me/today` qu'une chose réglée change, pour le jour et le repas courants."""

    chore: Chore | None = Field(description="La chose suivante ; nulle s'il n'y en a plus.")
    worlds: ChoreWorlds
    server_now: datetime = Field(description="L'instant de la réponse, en UTC.")


class ChorePatchWithOutcome(ChorePatch):
    outcome: Literal["done", "partly_done", "already_done"] = Field(
        description=(
            "`partly_done` : des parts réglées, d'autres ignorées ; `already_done` : rien à régler (déjà "
            "réglé, par l'autre membre par exemple), ou annulation déjà faite."
        )
    )


class ChoreResolved(Sortie):
    resolved: int = Field(ge=0, le=PARTS_MAX)
    skipped: int = Field(ge=0, le=PARTS_MAX)
    resolution_id: UUID | None = Field(
        description="Le règlement à annuler, « Jeté » comme « Je les sors » ; nul quand rien n'a été réglé."
    )
    undo_until: datetime | None = Field(
        description="L'instant du serveur jusqu'auquel le règlement s'annule ; nul comme `resolution_id`."
    )
    patch: ChorePatchWithOutcome


class DiscardCancelled(Sortie):
    restored: int = Field(
        ge=0,
        le=PARTS_MAX,
        description=(
            "Les parts remises dans leur état d'avant le règlement ; une part changée depuis ne l'est pas. "
            "Une annulation rejouée rend le même nombre, sans effet."
        ),
    )
    patch: ChorePatchWithOutcome


class ProblemeDesChoses(ProblemDetails, Sortie):
    """Un `409` rend l'état à jour : le front le fusionne, sans relecture."""

    today: ChorePatch | None = Field(None, description="Absent pour `requete_en_cours`.")
