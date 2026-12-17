"""Le corps de « Mon compte » : le perso d'une place, par thème, pour le mois dit (B15, D42)."""

from datetime import datetime
from uuid import UUID

from pydantic import Field

from popote_api.formats import Mois, Montant
from popote_api.schemas.base import Sortie
from popote_api.schemas.budget_banque import EtatDuConsentement
from popote_api.schemas.budget_etat import FraicheurDeLaLecture, PersonneNommee
from popote_api.schemas.budget_mise_en_place import Periode
from popote_api.schemas.budget_operations import Operation


class ThemeDuPerso(Sortie):
    theme: int = Field(ge=1, le=7)
    planned: Montant = Field(
        description="Les charges de la place, ramenées au mois, celles dites par l'autre comprises."
    )
    spent: Montant = Field(description="Les opérations validées rangées sur ces charges, avoirs déduits.")
    remaining: Montant = Field(description="Ce qui reste du prévu ; zéro au-delà.")
    over_by: Montant = Field(description="Le dépassement du prévu ; zéro en deçà.")


class ChargeFixeAttendue(Sortie):
    charge_id: UUID
    name: str
    amount: Montant = Field(description="Le montant d'une échéance, pas ramené au mois.")
    period: Periode


class PasPrevu(Sortie):
    total: Montant = Field(
        description="Les opérations validées « Pas prévu », avoirs déduits : positif, dépensé ; négatif, "
        "plus reçu que dépensé."
    )
    count: int


class CompteDuPerso(Sortie):
    id: UUID
    bank_name: str
    last4: str
    consent_state: EtatDuConsentement
    last_ok_read_at: datetime | None = Field(description="La dernière lecture réussie de ce compte.")
    read_state: FraicheurDeLaLecture = Field(
        description="`stale` : la dernière lecture réussie a plus de 24 h."
    )


class MonCompte(Sortie):
    month: Mois
    owner: PersonneNommee
    can_manage: bool = Field(description="Vrai pour le titulaire seul : l'autre lit sans rien ranger.")
    themes: list[ThemeDuPerso] = Field(
        description="Les thèmes qui ont un prévu ou une dépense, dans l'ordre."
    )
    expected_fixed: list[ChargeFixeAttendue] = Field(
        description="Les charges fixes de la place qui tombent ce mois sans opération encore vue."
    )
    unplanned: PasPrevu
    accounts: list[CompteDuPerso] = Field(
        description="Les comptes perso choisis et encore branchés du titulaire."
    )
    latest_operations: list[Operation] = Field(
        description="Les 50 dernières opérations du mois, par date, la plus récente d'abord."
    )
