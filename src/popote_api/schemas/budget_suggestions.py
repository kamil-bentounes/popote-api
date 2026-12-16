"""Les corps de « Je l'ajoute à tes charges ? » et de « C'était pour le foyer ? » (B15, D43).

Une suggestion ne garde ni le libellé de la banque ni un nom : son nom vient du catalogue, par le code de
l'enseigne reconnue. Le brouillon d'avance n'est qu'une proposition : rien n'est écrit avant que la personne
valide le bloc, tel quel ou modifié.
"""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.errors import ProblemDetails
from popote_api.formats import Jour, Mois, Montant
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.budget_avances import Avance
from popote_api.schemas.budget_mise_en_place import (
    MOIS_DES_ECHEANCES,
    Charge,
    MontantDeCharge,
    Nature,
    Periode,
)
from popote_api.schemas.budget_operations import Operation


class SuggestionDemandee(Entree):
    id: UUID = Field(description="Identifiant tiré par le client : rejouer la demande ne crée rien de plus.")
    operation_id: UUID = Field(description="Une dépense « Pas prévu » de ton compte perso.")


class Suggestion(Sortie):
    id: UUID
    operation_id: UUID
    state: Literal["open", "validated", "dismissed"]
    theme: int | None = Field(ge=1, le=7, description="Le thème de l'enseigne reconnue ; nul : « À nommer ».")
    suggested_code: str | None = Field(description="La pastille du catalogue de l'enseigne reconnue.")
    suggested_name: str | None = Field(
        description="Le nom de cette pastille au catalogue, jamais le libellé."
    )
    charge_id: UUID | None = Field(description="La charge posée, une fois la suggestion validée.")
    month: Mois = Field(description=MOIS_DES_ECHEANCES)


class ChargeDeLaSuggestion(Entree):
    """La charge « à moi » telle que la personne la valide : un poste de sa place."""

    name: str = Field(max_length=80, description="Le nom de la charge, tel que la personne l'écrit.")
    amount: MontantDeCharge
    period: Periode
    theme: int = Field(ge=1, le=7)
    due_month: int | None = Field(
        None, ge=1, le=12, description="Le mois de l'échéance ; obligatoire si la période n'est pas `month`."
    )


class SuggestionValidee(Sortie):
    suggestion: Suggestion
    charge: Charge
    operation: Operation = Field(description="L'opération rangée sur la charge (validée).")


class ReponsePourLeFoyer(Entree):
    answer: Literal["yes", "no"] = Field(description="`yes` : c'était pour le foyer ; `no` : pour moi.")


class ReponseAuLien(Entree):
    answer: Literal["yes", "no"] = Field(
        description="`yes` : c'est mon virement vers le joint ; `no` : une autre dépense."
    )


class BrouillonDAvance(Sortie):
    """Ce que l'écran propose de noter : rien n'est écrit avant la validation du bloc d'avance."""

    charge_id: UUID | None = Field(
        description="La charge du foyer que le libellé évoque ; nulle : à choisir."
    )
    kind: Nature | None = Field(description="La nature de cette charge.")
    amount: Montant = Field(description="Le montant de l'opération.")
    incurred_on: date = Field(description="Le jour de l'opération.")
    payer_seat_id: UUID = Field(description="La place du titulaire, qui a payé.")


class ReponseRendue(Sortie):
    operation: Operation = Field(
        description="L'opération ; rangée ailleurs après `no`, inchangée après `yes`."
    )
    advance_draft: BrouillonDAvance | None = Field(description="Le brouillon du bloc d'avance, après `yes`.")


class AvanceDuBrouillon(Entree):
    """Le bloc d'avance validé : le brouillon de `yes`, que la personne a pu modifier."""

    charge_id: UUID = Field(
        description="La charge à deux avancée ; nulle dans le brouillon : à choisir avant."
    )
    kind: Nature = Field(description="La nature de cette charge.")
    amount: MontantDeCharge = Field(
        description="Au plus le montant de l'opération : une partie seulement peut être pour le foyer."
    )
    incurred_on: Jour = Field(description="Le jour de la dépense, du début du suivi à aujourd'hui.")


class AvanceDepuisLOperation(Sortie):
    advance: Avance = Field(description="L'avance notée, confirmée : elle se retire du prochain virement.")
    operation: Operation = Field(description="L'opération, validée « pour le foyer ».")


class ProblemeDejaPassee(ProblemDetails, Sortie):
    """Le `409` de « Pas deux fois » : `deja_passee` dit le jour où la charge est passée sur le joint."""

    paid_on: Jour | None = Field(None, description="Présent pour `deja_passee`.")
