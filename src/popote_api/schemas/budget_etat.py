"""Le corps de `GET /me/budget` : l'état du Budget en une lecture (B1) et la tuile.

Aucun texte rédigé : chaque chaîne est un code d'une énumération fermée, un prénom, un nom de charge ou de
banque, un jour ou un mois. L'écran compose ses phrases ; la base choisit la situation (la bulle, la tuile).
"""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from popote_api.formats import Jour, Mois, Montant
from popote_api.schemas.base import Sortie
from popote_api.schemas.budget_mise_en_place import Etape

EtatDuPlan = Literal["not_posed", "drafting", "posed", "paused"]
GenreDeProposition = Literal["plan", "review", "leftover", "leftover_rule"]
SituationDeLaBulle = Literal[
    "bank_access_expiring",
    "bank_access_stopped",
    "share_to_confirm",
    "plan_change_to_answer",
    "proposal_refused",
    "paused",
    "month_review",
    "transfer_due",
    "transfer_announced",
    "transfer_received_other_pending",
    "to_sort",
    "bank_unreachable",
    "all_sorted",
]
ModeDuBloc = Literal["finish", "on_account", "whole_month", "not_started"]
NoteDuBloc = Literal[
    "awaiting_both_transfers", "missing_other_transfer", "other_paid_missing_mine", "both_received_covered"
]
EtatDuBloc = Literal["ok", "negative", "no_balance_yet"]
FraicheurDeLaLecture = Literal["fresh", "stale", "none"]
EtatDuVirement = Literal[
    "to_pay", "announced", "received", "partly_received", "late", "tied", "to_confirm", "waiting_for_partner"
]
EtatDeLaBanque = Literal[
    "none", "choosing_account", "reading", "connected", "unreachable", "expiring", "stopped"
]


class PersonneNommee(Sortie):
    first_name: str | None = Field(description="Le prénom ; nul si la place n'a jamais été nommée.")
    is_me: bool


class MiseEnPlace(Sortie):
    state: EtatDuPlan
    started: bool = Field(
        description="Faux tant que le budget posé n'a pas commencé : le 1er virement est à venir."
    )
    step: Etape | None
    theme: int | None
    tracking_from: date | None
    transfers_from: date | None


class Partenaire(Sortie):
    joined: bool = Field(description="Faux tant que l'autre n'a pas rejoint le foyer.")
    first_name: str | None


class MaPart(Sortie):
    state: Literal["accepted", "to_confirm"]
    amount: Montant | None = Field(
        description="Ma part par mois, à l'euro supérieur ; nulle sans règle ni revenu."
    )


class PropositionAFaire(Sortie):
    id: UUID
    kind: GenreDeProposition
    created_at: datetime
    author: PersonneNommee


class LigneDAvance(Sortie):
    kind: Literal["post", "fixed"] = Field(description="Un poste, ou une charge fixe.")
    charge_id: UUID | None = Field(description="Nul si la charge a été retirée depuis : son nom reste.")
    label: str = Field(description="Le nom de la charge quand l'avance a été dite.")
    amount: Montant


class AvanceAConfirmer(Sortie):
    id: UUID
    version: int
    incurred_on: Jour
    mode: Literal["deduct", "reimburse"] = Field(
        description="`deduct` : retirée de mon prochain virement ; `reimburse` : le joint me rembourse."
    )
    said_by: PersonneNommee = Field(description="Qui l'a dite pour moi.")
    total: Montant
    lines: list[LigneDAvance]


class CarteDAvances(Sortie):
    person: PersonneNommee
    advanced: Montant = Field(description="Ses avances confirmées du mois.")
    next_month: Mois | None = Field(
        description=(
            "Le mois du virement dont elles se retirent ; nul si toutes se font rembourser, et en pause,"
            " où aucun virement ne se calcule."
        )
    )
    next_transfer: Montant | None = Field(description="Ce virement, avances retirées ; nul sans mois.")


class DoublePaiement(Sortie):
    """« Payée deux fois ? » : une charge fixe avancée est aussi passée sur le joint le même mois."""

    operation_id: UUID
    operation_version: int = Field(description="La version de l'opération, pour trancher.")
    op_date: Jour
    paid: Montant = Field(description="Ce que le joint a payé.")
    advance_id: UUID
    incurred_on: Jour = Field(description="Le jour de l'avance.")
    advanced: Montant = Field(description="Ce que la ligne de l'avance a payé.")
    charge_id: UUID | None = Field(description="Nul si la charge a été retirée depuis : son nom reste.")
    label: str = Field(description="Le nom de la charge quand l'avance a été dite.")
    payer: PersonneNommee = Field(description="La personne de la place qui a avancé.")
    can_answer: bool = Field(description="Vrai pour le payeur et pour celui qui a dit l'avance.")


class AFaireParMoi(Sortie):
    proposal: PropositionAFaire | None = Field(
        description="La proposition de l'autre que je dois accepter ou refuser."
    )
    advances_to_confirm: list[AvanceAConfirmer] = Field(
        description="Les avances que l'autre a dites pour moi : rien ne change avant mon « C'est ça »."
    )


class Bulle(Sortie):
    situation: SituationDeLaBulle
    amount: Montant | None = Field(
        description="Pour `transfer_due` et `transfer_announced` : ce qui reste à verser ; "
        "d'un virement reçu en partie, ce qui manque."
    )
    count: int | None
    days: int | None
    other_already_paid: bool
    months: int | None = Field(description="Combien de mois restent à boucler, pour `month_review`.")
    month: Mois | None
    late: bool
    since: Literal["prepared", "month_start"] | None = Field(
        description="Pour `transfer_due` : le virement est préparé (dès le 29) ou attendu (dès le 1er)."
    )
    proposal_id: UUID | None = Field(
        description="Pour `proposal_refused` : la proposition refusée, détaillée dans `last_answered` de "
        "`GET /budget/proposals/current` (budget) ou dans `rule_refusal` de "
        "`GET /budget/leftovers/current` (règle du reste) ; `POST /budget/proposals/{id}/acknowledgements` "
        "la dit lue."
    )


class ReserveDuMois(Sortie):
    charge_id: UUID
    label: str
    due_month: Mois = Field(
        description="Le mois de la prochaine échéance (le mois courant pour une charge mensuelle)."
    )
    amount: Montant


class Reserves(Sortie):
    total: Montant
    items: list[ReserveDuMois]


class ManqueDEcheance(Sortie):
    charge_id: UUID
    label: str
    amount: Montant


class AFinir(Sortie):
    mode: ModeDuBloc
    state: EtatDuBloc
    note: NoteDuBloc | None = Field(
        description=(
            "Du 1er au 5 avec une banque, les virements reçus ; en mode `finish`, le virement du mois "
            "qui manque encore. Nulle sinon."
        )
    )
    starts_on: date | None = Field(description="Pour `not_started` : le jour où le budget commence.")
    amount: Montant | None = Field(
        description="Pour finir le mois, ou la somme reçue au début du mois ; nul avant et sans solde."
    )
    per_day: Montant | None
    balance: Montant | None = Field(description="Le solde comptable, ou le solde estimé sans banque.")
    balance_kind: str | None = Field(description="Le type de solde rendu par la banque, ou `estimated`.")
    pending_debit: Montant | None
    reserved: Reserves
    cushion: Montant
    shortfalls: list[ManqueDEcheance] = Field(
        description="Ce que les charges posées en cours de cycle ajoutent aux virements de ce mois."
    )
    partial: bool = Field(description="Vrai si la dernière lecture n'a pas lu tous les comptes.")
    read_at: datetime | None
    read_state: FraicheurDeLaLecture


class CreditADepartager(Sortie):
    operation_id: UUID = Field(
        description=(
            "Le crédit : « C'est le tien ? » y répond par "
            "`POST /budget/operations/{id}/transfer-attributions`."
        )
    )
    date: Jour
    my_answer: Literal["mine", "not_mine"] | None = Field(
        description="Ce que la personne qui lit a déjà répondu ; nulle tant qu'elle n'a pas répondu."
    )


class PersonneDuVirement(PersonneNommee):
    color_slot: int | None = Field(
        ge=1, le=6, description="Sa couleur dans le foyer ; nulle pour une place sans personne."
    )


class Virement(Sortie):
    id: UUID | None = Field(description="Nul tant que le virement n'est qu'une prévision.")
    version: int | None
    seat_id: UUID = Field(
        description="La place du virement : « le mien » l'envoie à `transfer-attributions`."
    )
    forecast: bool = Field(description="Vrai avant le 29 : le montant est recalculé si le budget change.")
    calendar: Literal["forecast", "prepared", "open"]
    month: Mois
    person: PersonneDuVirement
    amount: Montant
    shortfalls: list[ManqueDEcheance] = Field(
        description=(
            "Ce que les charges posées en cours de cycle ajoutent aux virements de ce mois, selon le"
            " partage : le manque entier de chaque charge, déjà compté dans `amount`."
        )
    )
    state: EtatDuVirement
    tied_credits: list[CreditADepartager] = Field(
        description=(
            "Pour `tied` : les crédits du même montant que rien ne départage, du plus ancien au plus "
            "récent ; vide sinon."
        )
    )
    announced_at: datetime | None
    announced_source: Literal["declared", "personal_auto", "personal_validation"] | None
    received: Montant
    received_on: date | None
    reminded_today: bool = Field(
        description=(
            "Vrai si « Lui rappeler » est déjà parti aujourd'hui (jour de Paris) pour ce virement : un seul"
            " rappel par jour, le suivant est refusé (`429 rappel_deja_envoye`). Faux pour une prévision."
        )
    )


class Calendrier(Sortie):
    state: Literal["forecast", "prepared", "open"] = Field(
        description="Où en est le mois que les lignes montrent."
    )
    prepared_on: date | None
    next_prepare_on: date


class ChargeFixe(Sortie):
    charge_id: UUID
    label: str
    passed: bool


class ChargesFixes(Sortie):
    passed: int
    total: int
    items: list[ChargeFixe]


class Poste(Sortie):
    charge_id: UUID
    label: str
    spent: Montant = Field(
        description="Ce mois-ci ; pour un poste qui ne tombe pas chaque mois, depuis l'échéance d'avant."
    )
    planned: Montant = Field(
        description=(
            "L'enveloppe : la mensualité ; pour un poste qui ne tombe pas chaque mois, ce que le joint a "
            "réuni pour lui depuis l'échéance d'avant, et son montant entier le mois de l'échéance."
        )
    )
    over_by: Montant | None
    due_month: Mois | None = Field(
        description="Le mois de la prochaine échéance d'un poste qui ne tombe pas chaque mois ; nul sinon."
    )


class ARanger(Sortie):
    count: int = Field(
        description="Le compteur : les opérations du foyer et les miennes (jamais celles de l'autre)."
    )
    pending_at_bank: int
    household: int
    personal_mine: int


class MisDeCote(Sortie):
    total: Montant
    leftover_to_decide: Montant
    to_take: Montant
    to_deduct: Montant
    prepaid_transfers: Montant


class PartDuReste(Sortie):
    person: PersonneNommee
    amount: Montant


class Reste(Sortie):
    state: Literal["none", "to_decide", "proposed", "decided"]
    months: list[Mois]
    amount: Montant | None
    shares: list[PartDuReste]
    choice: Literal["take", "cushion", "deduct"] | None
    proposer: PersonneNommee | None
    proposed_choice: Literal["take", "cushion", "deduct"] | None = Field(
        description="La réponse que la proposition ouverte demande d'accepter ; nulle hors de `proposed`."
    )
    proposed_always: bool | None = Field(
        description=(
            "« Toujours pareil » : acceptée, elle devient aussi la règle du foyer ; nul hors de `proposed`."
        )
    )
    effective_month: Mois | None
    rule: Literal["ask", "take", "cushion", "deduct"]


class ComptePersoDeMoi(Sortie):
    connected: bool
    to_sort: int
    read_state: FraicheurDeLaLecture


class ComptePersoDeLAutre(Sortie):
    connected: bool


class ComptesPerso(Sortie):
    any_connected: bool
    mine: ComptePersoDeMoi
    partner: ComptePersoDeLAutre


class Point(Sortie):
    month: Mois
    state: Literal["not_due", "due", "done", "defaulted"]
    defaulted: bool
    reason: Literal["review", "leftover"]
    figures_read_at: datetime | None


class ConsentementBancaire(Sortie):
    account_use: Literal["joint", "personal"]
    owner: PersonneNommee | None
    state: EtatDeLaBanque
    valid_until: datetime | None
    read_state: FraicheurDeLaLecture


class Banque(Sortie):
    state: EtatDeLaBanque
    bank_name: str | None
    granted_by: PersonneNommee | None
    valid_until: datetime | None
    access_days_left: int | None
    can_take_over: bool
    unreachable_since: datetime | None
    consents: list[ConsentementBancaire]


class TuilePasPosee(Sortie):
    state: Literal["not_set"]


class TuileEnPause(Sortie):
    state: Literal["paused"]


class TuileBanque(Sortie):
    state: Literal["bank_access"]
    reason: Literal["renew", "stopped"]


class TuilePart(Sortie):
    state: Literal["share_to_confirm"]
    reason: Literal["share", "change"]


class TuilePoint(Sortie):
    state: Literal["monthly_review"]
    month: Mois


class TuileVirement(Sortie):
    state: Literal["transfer_due"]
    amount_cents: int = Field(
        description="Ce qui reste à verser ; d'un virement reçu en partie, ce qui manque."
    )
    late: bool


class TuileARanger(Sortie):
    state: Literal["to_sort"]
    count: int


class TuileBanquePerimee(Sortie):
    state: Literal["bank_stale"]


class TuilePasCommencee(Sortie):
    state: Literal["not_started"]
    starts_on: date | None


class TuileRestant(Sortie):
    state: Literal["remaining"]
    remaining_cents: int | None = Field(
        description="Négatif quand il manque ; nul au début du mois et sans solde."
    )
    month: Mois


Tuile = Annotated[
    TuilePasPosee
    | TuileEnPause
    | TuileBanque
    | TuilePart
    | TuilePoint
    | TuileVirement
    | TuileARanger
    | TuileBanquePerimee
    | TuilePasCommencee
    | TuileRestant,
    Field(discriminator="state"),
]


class EtatDuBudget(Sortie):
    today: date
    month: Mois
    days_left: int
    currency: Literal["EUR"]
    setup: MiseEnPlace
    partner: Partenaire
    my_share: MaPart | None = Field(description="Nul tant que le budget n'est pas posé.")
    pending_for_me: AFaireParMoi
    double_payments: list[DoublePaiement] = Field(
        description="Les doubles paiements à trancher, du plus ancien au plus récent."
    )
    bubble: Bulle | None = Field(description="La chose à faire ; nulle tant que le budget n'est pas posé.")
    to_finish: AFinir | None = Field(description="Le bloc du haut ; nul tant que le budget n'est pas posé.")
    transfers: list[Virement] = Field(
        description="Les virements du mois, le mien d'abord ; vide avant leur début."
    )
    late_transfers: list[Virement] = Field(
        description=(
            "Les virements des mois passés pas arrivés (`late`, `partly_received` et, avec la banque,"
            " `announced` ; sans banque, l'annonce tient lieu de reçu), du plus ancien mois au plus récent,"
            " le mien d'abord : ils restent dus et ne s'ajoutent pas au virement suivant."
        )
    )
    next_transfers: list[Virement] = Field(description="Ceux du mois suivant : une prévision jusqu'au 29.")
    transfers_focus: Literal["current", "next"] = Field(description="Dès le 29 : `next`.")
    calendar: Calendrier
    month_paid: bool
    advances: list[CarteDAvances] = Field(
        description="Une carte par personne qui a avancé ce mois-ci, la mienne d'abord."
    )
    posts: list[Poste]
    fixed: ChargesFixes
    to_sort: ARanger
    set_aside: MisDeCote
    leftover: Reste
    personal: ComptesPerso
    review: Point
    bank: Banque
    tile: Tuile
