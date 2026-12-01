"""Les corps des propositions de changement du budget."""

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from popote_api.formats import Montant
from popote_api.schemas.base import Entree, Sortie

GenreDeProposition = Literal["plan", "review", "leftover", "leftover_rule"]
EtatDeProposition = Literal["open", "accepted", "refused", "withdrawn"]
Reponse = Literal["accept", "refuse"]


class ChangementPropose(Sortie):
    """Un changement : `type` dit lequel (revenu, charge ajoutée, changée ou retirée, règle de partage)."""

    type: Literal["income", "charge_added", "charge_changed", "charge_removed", "share_rule"]
    seat_id: UUID | None = Field(None, description="Pour `income` : la place.")
    before: dict[str, Any] | None = Field(None, description="Ce qui valait avant (charge, règle).")
    after: dict[str, Any] | None = Field(None, description="Ce qui vaudrait après (charge, règle).")
    charge: dict[str, Any] | None = Field(None, description="Pour une charge ajoutée ou retirée.")
    charge_id: UUID | None = None
    before_cents: int | None = None
    after_cents: int | None = None


class VirementPrevu(Sortie):
    seat_id: UUID
    amount: Montant = Field(description="Ce que la place verserait pour ce mois-là.")


class Proposition(Sortie):
    id: UUID
    kind: GenreDeProposition
    state: EtatDeProposition
    author_seat_id: UUID
    author_name: str | None
    i_am_author: bool
    created_at: datetime
    answered_at: datetime | None
    changes: list[ChangementPropose]
    effective_month: date = Field(
        description="Le premier virement pas encore préparé : celui où le changement vaudrait."
    )
    current_transfers: list[VirementPrevu] = Field(
        description="Les virements d'aujourd'hui, sur le dernier budget accepté."
    )
    new_transfers: list[VirementPrevu] = Field(
        description="Ceux que la proposition donnerait ; vide une fois répondue."
    )


class PropositionCourante(Sortie):
    proposal: Proposition | None = Field(description="La proposition de budget ouverte.")
    last_answered: Proposition | None = Field(
        description="La dernière réponse (« Léa a dit non ») ou le dernier retrait."
    )


class ReponseDonnee(Entree):
    answer: Reponse


class PropositionRepondue(Sortie):
    state: EtatDeProposition
