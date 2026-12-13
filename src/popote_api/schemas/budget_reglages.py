"""Les réglages du budget (B11, spec Budget § 12, D50) : ce que l'écran « Réglages » dit aux deux.

Les montants et les parts sont calculés par le serveur ; l'écran compose ses phrases à partir d'eux. Aucune
durée de mémoire ne se règle : `memory` est un code, « 1 an ».
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.formats import Montant
from popote_api.schemas.base import Sortie
from popote_api.schemas.budget_banque import EtatDuConsentement
from popote_api.schemas.budget_etat import Mois, PersonneNommee
from popote_api.schemas.budget_mise_en_place import EtatDuPlan
from popote_api.schemas.budget_partage import ReglePartage
from popote_api.schemas.budget_reste import RegleDuReste


class PlanDesReglages(Sortie):
    state: EtatDuPlan = Field(
        description="`paused` : l'un est parti ; le budget reprend quand l'autre arrive."
    )
    version: int


class BanqueDuJoint(Sortie):
    id: UUID
    owner: PersonneNommee = Field(description="Qui l'a branchée.")
    can_manage: bool = Field(description="Seul celui qui l'a branchée la renouvelle ou la débranche.")
    state: EtatDuConsentement
    bank_name: str
    valid_until: datetime | None = Field(description="La fin de l'accès donné à la banque.")
    last4: list[str] = Field(description="Les quatre derniers chiffres des comptes choisis.")


class CompteDeChacun(Sortie):
    id: UUID
    owner: PersonneNommee
    can_manage: bool = Field(description="Vrai pour les siens seulement.")
    state: EtatDuConsentement | None = Field(description="Nul pour celui de l'autre.")
    bank_name: str | None = Field(description="Nul pour celui de l'autre : il ne dit que son existence.")
    valid_until: datetime | None = Field(description="Nul pour celui de l'autre.")
    last4: list[str] = Field(description="Vide pour celui de l'autre.")


class ChargesComptees(Sortie):
    count: int
    monthly: Montant = Field(description="Leur somme par mois.")


class PlaceDesReglages(Sortie):
    seat_id: UUID
    slot: int
    person: PersonneNommee | None = Field(description="Nul pour une place libre, après un départ.")
    income: Montant | None = Field(description="Son revenu net par mois ; nul tant qu'il n'est pas dit.")
    income_editable: bool = Field(
        description=(
            "L'appelant peut changer ce revenu : le sien, ou celui de l'autre tant que l'autre ne l'a pas "
            "confirmé (sinon `revenu_de_l_autre`)."
        )
    )
    share_bps: int | None = Field(
        description=(
            "Sa part des charges à deux, en points de base (les deux font 10 000) ; nulle tant qu'un "
            "revenu manque à la règle."
        )
    )
    personal_charges: ChargesComptees = Field(description="Ses charges « à moi ».")
    recurring_advance_charges: int = Field(
        description="Les charges à deux qu'elle paie elle-même chaque mois, par une avance qui se répète."
    )


class ReglagesDuBudget(Sortie):
    plan: PlanDesReglages
    changes_from: Mois | None = Field(
        description=(
            "Le premier mois qu'un changement de revenu, de partage ou de charge toucherait : le premier "
            "virement pas encore préparé. Nul avant la pose."
        )
    )
    bank: BanqueDuJoint | None = Field(description="La banque du compte joint ; nulle sans banque branchée.")
    personal_accounts: list[CompteDeChacun] = Field(description="Les siens d'abord, puis ceux de l'autre.")
    leftover_rule: RegleDuReste
    share_rule: ReglePartage | None
    memory: Literal["one_year"] = Field(
        description="Ce que Popote garde des opérations lues : un an, sans réglage (D50)."
    )
    shared_charges: ChargesComptees
    seats: list[PlaceDesReglages] = Field(description="Dans l'ordre des places.")
    remembered_rules: int = Field(
        description="Les règles de rangement retenues : celles du foyer et les siennes."
    )
