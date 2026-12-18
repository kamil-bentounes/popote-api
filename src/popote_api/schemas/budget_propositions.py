"""Les corps des propositions de changement du budget."""

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import Field

from popote_api.formats import Mois, Montant
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.budget_etat import ManqueDEcheance

GenreDeProposition = Literal["plan", "review", "leftover", "leftover_rule"]
EtatDeProposition = Literal["open", "accepted", "refused", "withdrawn"]
Reponse = Literal["accept", "refuse"]


class PartDeLaHausse(Sortie):
    seat_id: UUID
    amount_cents: int = Field(description="Ce que la place verse en plus, à l'euro supérieur.")


class ChangementPropose(Sortie):
    """Un changement : `type` dit lequel (revenu, charge ajoutée, changée ou retirée, partage, manque)."""

    type: Literal["income", "charge_added", "charge_changed", "charge_removed", "share_rule", "shortfall"]
    seat_id: UUID | None = Field(None, description="Pour `income` : la place.")
    before: dict[str, Any] | None = Field(None, description="Ce qui valait avant (charge, règle).")
    after: dict[str, Any] | None = Field(None, description="Ce qui vaudrait après (charge, règle).")
    charge: dict[str, Any] | None = Field(None, description="Pour une charge ajoutée ou retirée.")
    charge_id: UUID | None = None
    before_cents: int | None = None
    after_cents: int | None = None
    month: Mois | None = Field(None, description="Pour `shortfall` : le mois bouclé dont le point manque.")
    amount_cents: int | None = Field(None, description="Pour `shortfall` : le manque.")
    shares: list[PartDeLaHausse] | None = Field(
        None, description="Pour `shortfall` (« Verser plus ») : ce que chacun verse en plus."
    )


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
    answer_seen_at: datetime | None = Field(
        description=(
            "Quand l'auteur a lu le refus (`POST /budget/proposals/{id}/acknowledgements`) ; nulle tant "
            "qu'il ne l'a pas lu, et pour une proposition qui n'est pas refusée."
        )
    )
    changes: list[ChangementPropose]
    effective_month: date = Field(
        description="Le premier virement pas encore préparé : celui où le changement vaudrait."
    )
    current_transfers: list[VirementPrevu] = Field(
        description="Les virements d'aujourd'hui, sur le dernier budget accepté."
    )
    new_transfers: list[VirementPrevu] = Field(
        description=(
            "Ceux que la proposition donnerait ; vide une fois répondue, et pour une hausse du point "
            "(`shortfall` : ses `shares` s'ajoutent au virement visé)."
        )
    )
    new_shortfalls: list[ManqueDEcheance] = Field(
        description=(
            "Ce que les charges posées en cours de cycle ajoutent aux `new_transfers` de ce mois-là ; "
            "vide avec eux."
        )
    )


class PropositionCourante(Sortie):
    proposal: Proposition | None = Field(description="La proposition de budget ouverte.")
    last_answered: Proposition | None = Field(
        description=(
            "La dernière réponse (« Léa a dit non ») ou le dernier retrait, depuis que le budget en cours"
            " est validé ; nulle en pause et au brouillon."
        )
    )


class ReponseDonnee(Entree):
    answer: Reponse


class PropositionRepondue(Sortie):
    state: EtatDeProposition
