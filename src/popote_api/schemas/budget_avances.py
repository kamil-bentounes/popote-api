"""Une avance et ses gestes : « C'est ça », annuler, se faire rembourser, la répéter (B9)."""

from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.errors import ProblemDetails
from popote_api.formats import Instant, Jour, Montant
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.budget_etat import LigneDAvance, Mois, PersonneNommee


class Avance(Sortie):
    id: UUID
    version: int
    state: Literal["pending_confirmation", "confirmed", "cancelled"] = Field(
        description="`pending_confirmation` : dite pour l'autre, rien ne change avant son « C'est ça »."
    )
    mode: Literal["deduct", "reimburse"] = Field(
        description="`deduct` : retirée du prochain virement de qui a payé ; `reimburse` : le joint la rend."
    )
    recurring: bool = Field(description="Recopiée à chaque mois jusqu'à ce qu'on l'arrête.")
    incurred_on: Jour
    counted_month: Mois = Field(description="Le mois où l'avance compte.")
    deduct_month: Mois | None = Field(
        description="Le virement dont elle se retire ; provisoire tant qu'elle attend sa confirmation."
    )
    total: Montant
    payer: PersonneNommee = Field(description="La personne de la place qui a payé.")
    said_by: PersonneNommee | None = Field(description="Qui l'a dite ; nul si son compte n'existe plus.")
    lines: list[LigneDAvance]
    double_payment: bool = Field(description="Une opération du joint a aussi payé une de ses charges.")
    cancelled_at: Instant | None


class RepetitionDAvance(Entree):
    recurring: bool = Field(
        description="Vrai : la recopier chaque mois ; faux : arrêter, dès le mois suivant."
    )


class GesteSurLAvance(Sortie):
    outcome: Literal["done", "already_done"] = Field(
        description="`already_done` : l'avance était déjà dans l'état demandé, rien n'a changé."
    )
    advance: Avance


class ProblemeAvancePerimee(ProblemDetails, Sortie):
    """Le `412` d'une avance : la version courante est dans `current`."""

    current: Avance | None = Field(None, description="L'avance à jour.")
