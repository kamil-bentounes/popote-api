"""Le coût d'une session par la banque : les opérations proposées, « Oui », « Non » et les courses par part
(spec Cuisiner § 13).

Aucun montant ne se dit à voix haute : chaque réponse qui en porte un le marque `speakable: false`, que
l'assistant lit pour sa synthèse.
"""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.errors import ProblemDetails
from popote_api.schemas.base import Entree, Sortie

NEVER: Literal[False] = False
NOT_SPEAKABLE = "Toujours faux : un montant ne se dit jamais à voix haute."


class CostCandidate(Sortie):
    operation_id: UUID
    day: date = Field(description="Le jour de l'opération.")
    merchant_code: str | None = Field(description="Le marchand, tel que le Budget le range.")
    amount_cents: int = Field(description="Ce qui a été payé, en centimes.")


class CostCandidates(Sortie):
    items: list[CostCandidate] = Field(
        description="Trois au plus, les plus récentes d'abord. Vide tant que le Budget n'est pas branché : "
        "l'écran ne pose pas la question."
    )
    speakable: Literal[False] = Field(NEVER, description=NOT_SPEAKABLE)


class SessionCost(Sortie):
    cents_per_part: int | None = Field(
        description="Ce qui a été payé ÷ les parts retenues, en centimes ; nul sans opération rattachée "
        "(la carte de fin ne montre pas de prix)."
    )
    approximate: bool = Field(
        description="« environ » : la sortie payée portait autre chose que la session (une ligne ajoutée à "
        "la main, ou un article d'une autre session)."
    )
    speakable: Literal[False] = Field(NEVER, description=NOT_SPEAKABLE)


class CostLinkRequest(Entree):
    operation_id: UUID
    session_id: UUID | None = Field(
        default=None,
        description="La session choisie après un `409 session_a_preciser` ; absente, celle de l'URL.",
    )


class CostRefusal(Entree):
    operation_id: UUID


class LinkedOperation(Sortie):
    session_id: UUID = Field(description="La session à laquelle l'opération est rattachée.")
    cost: SessionCost


class SessionToChoose(Sortie):
    id: UUID
    day: date = Field(description="Le jour de la session (« C'est pour dimanche »).")


class SessionsToChoose(ProblemDetails, Sortie):
    """Le `409` d'un rattachement ; `session_a_preciser` y ajoute les sessions qui couraient le jour de
    l'achat, celle de l'URL comprise.
    """

    sessions: list[SessionToChoose] | None = Field(None, description="Seulement pour `session_a_preciser`.")
