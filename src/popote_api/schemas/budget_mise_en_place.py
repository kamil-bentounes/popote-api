"""Les corps de la mise en place du Budget : places, revenus, charges, brouillon, accord et catalogue.

Les montants sont des `Montant` (centimes entiers, euro). Les libellés et les prénoms sont des données :
ils ressortent tels qu'ils sont entrés, jamais interprétés.
"""

from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import AfterValidator, Field, ValidationInfo, field_validator

from popote_api.domain.budget.catalogue import CODES, CODES_DES_OUBLIS
from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.formats import Mois, Montant
from popote_api.infra.mails_textes import prenom_valide
from popote_api.schemas.base import Entree, Sortie

Portee = Literal["shared", "seat"]
Periode = Literal["month", "quarter", "year"]
Nature = Literal["fixed", "post"]
EtatDuPlan = Literal["drafting", "posed", "paused"]
Etape = Literal["incomes", "charges", "share", "bank"]
Resultat = Literal["created", "already_exists"]

REVENU_MAX_CENTIMES = 9_999_900
MONTANT_MAX_CENTIMES = 9_999_900


def _un_prenom(texte: str) -> str:
    prenom = prenom_valide(texte)
    if prenom is None:
        raise ValeurRefusee("Ce prénom n'est pas accepté : des lettres, des espaces, des tirets, 30 au plus.")
    return prenom


def _un_revenu(montant: Montant) -> Montant:
    if not 0 <= montant.amount_cents <= REVENU_MAX_CENTIMES or montant.amount_cents % 100:
        raise ValeurRefusee("Un revenu se dit en euros entiers, de 0 à 99 999 € par mois.")
    return montant


def _un_montant_de_charge(montant: Montant) -> Montant:
    if not 1 <= montant.amount_cents <= MONTANT_MAX_CENTIMES:
        raise ValeurRefusee("Une charge va de 0,01 à 99 999 €.")
    return montant


def _un_code_du_catalogue(code: str | None) -> str | None:
    if code is not None and code not in CODES:
        raise ValeurRefusee("Ce code ne figure pas au catalogue.")
    return code


Prenom = Annotated[str, Field(max_length=100), AfterValidator(_un_prenom)]
Revenu = Annotated[Montant, AfterValidator(_un_revenu)]
MontantDeCharge = Annotated[Montant, AfterValidator(_un_montant_de_charge)]
CodeDeCharge = Annotated[str | None, Field(max_length=40), AfterValidator(_un_code_du_catalogue)]


class PlaceDemandee(Entree):
    """La place de l'autre, qui n'a pas encore rejoint le foyer."""

    id: UUID = Field(
        description="Identifiant tiré par le client : rejouer la demande ne crée pas de seconde place."
    )
    display_name: Prenom = Field(description="Le prénom de l'autre.")


class RevenuDit(Entree):
    amount: Revenu = Field(description="Le revenu mensuel net, en euros entiers, de 0 à 99 999 €.")


class ChargeDite(Entree):
    id: UUID = Field(description="Identifiant tiré par le client.")
    scope: Portee = Field(description="`shared` : à deux ; `seat` : à une place (`owner_seat_id`).")
    owner_seat_id: UUID | None = Field(None, description="La place, pour une charge `seat` ; absente sinon.")
    label: str = Field(max_length=80, description="Le nom de la charge, tel que la personne l'écrit.")
    code: CodeDeCharge = Field(None, description="La pastille du catalogue, si la charge en vient.")
    theme: int = Field(ge=1, le=7)
    amount: MontantDeCharge
    period: Periode
    due_month: int | None = Field(
        None, ge=1, le=12, description="Le mois de l'échéance ; obligatoire si la période n'est pas `month`."
    )
    nature: Nature
    from_forgotten: bool = Field(
        False,
        description=(
            "Posée depuis la carte « On oublie souvent » : `code` est alors l'un de ses oublis, et la carte "
            "la garde (`forgotten` du brouillon). Une charge qui change de mains garde ce qu'elle était."
        ),
    )

    @field_validator("from_forgotten")
    @classmethod
    def _un_oubli_de_la_carte(cls, vient_des_oublis: bool, info: ValidationInfo) -> bool:
        if vient_des_oublis and info.data.get("code") not in CODES_DES_OUBLIS:
            raise ValeurRefusee("Seuls les oublis fréquents se posent depuis leur carte.")
        return vient_des_oublis


class ChangementDeCharge(Entree):
    """Un JSON Merge Patch : une clé absente ne change rien, `due_month: null` efface l'échéance."""

    label: str | None = Field(None, max_length=80)
    theme: int | None = Field(None, ge=1, le=7)
    amount: MontantDeCharge | None = None
    period: Periode | None = None
    due_month: int | None = Field(None, ge=1, le=12)
    nature: Nature | None = None


class ChangementDuBrouillon(Entree):
    """Un JSON Merge Patch du brouillon : l'étape et le thème où la personne en est ; `null` les efface."""

    step: Etape | None = None
    theme: int | None = Field(None, ge=1, le=7)


class AccordDonne(Entree):
    plan_version: int = Field(
        ge=1, description="La version du récapitulatif que la personne a sous les yeux."
    )


class SuiteDuChangement(Sortie):
    """Ce que devient un changement du plan sur un budget posé : accepté d'office, ou proposé à l'autre."""

    proposal_id: UUID | None = Field(
        description="La proposition ouverte pour l'autre ; nulle quand le changement n'en demande pas."
    )
    auto_accepted: bool = Field(
        description="Vrai si le changement vaut accord d'office (seul le virement de son auteur change) ;"
        " faux quand une proposition attend, ou que le budget n'est pas encore posé."
    )


class Charge(Sortie):
    id: UUID
    scope: Portee
    owner_seat_id: UUID | None
    label: str
    code: str | None
    theme: int
    amount: Montant
    monthly: Montant = Field(
        description="Sa part d'un mois : le montant divisé par 1, 3 ou 12 selon la période,"
        " au centime supérieur, comme dans les totaux."
    )
    period: Periode
    due_month: int | None
    nature: Nature
    version: int = Field(description='La version de la charge : `If-Match: "v<version>"` pour la changer.')

    @classmethod
    def depuis_la_base(cls, ligne: dict[str, Any]) -> "Charge":
        return cls(
            id=ligne["id"],
            scope=ligne["scope"],
            owner_seat_id=ligne["owner_seat_id"],
            label=ligne["label"],
            code=ligne["code"],
            theme=ligne["theme"],
            amount=Montant(amount_cents=ligne["amount_cents"], currency="EUR"),
            monthly=Montant(amount_cents=ligne["monthly_cents"], currency="EUR"),
            period=ligne["period"],
            due_month=ligne["due_month"],
            nature=ligne["nature"],
            version=ligne["version"],
        )


class ChargePosee(Charge, SuiteDuChangement):
    outcome: Resultat = Field(description="`created`, ou `already_exists` : la même charge existait déjà.")


class ChargeCorrigee(Charge, SuiteDuChangement):
    pass


class Place(Sortie):
    id: UUID
    slot: int
    display_name: str | None = Field(description="Le prénom ; nul si la place est vide après un départ.")
    is_me: bool
    color_slot: int | None = Field(
        ge=1,
        le=6,
        description="La couleur de sa personne dans le foyer ; nulle pour une place sans personne.",
    )
    linked: bool = Field(description="Faux tant que l'autre n'a pas rejoint le foyer.")
    income: Montant | None
    income_confirmed: bool
    income_editable: bool = Field(
        description="L'appelant peut changer ce revenu : le sien, ou, s'il a ouvert le brouillon,"
        " celui de l'autre tant que l'autre ne l'a pas confirmé (sinon `revenu_de_l_autre`)."
    )
    share_accepted: bool


class PlaceCreee(Sortie):
    id: UUID
    slot: int
    display_name: str
    linked: bool


class TotalDePlace(Sortie):
    seat_id: UUID
    own: Montant = Field(description="Les charges de cette place seule, par mois.")


class Totaux(Sortie):
    shared: Montant = Field(description="Les charges à deux, par mois.")
    seats: list[TotalDePlace]


class Oubli(Sortie):
    code: str
    label: str
    theme: int
    period: Periode
    nature: Nature
    annual_first: bool


MOIS_DES_ECHEANCES = (
    "Le mois courant du foyer, à Paris : la prochaine échéance d'une charge par trimestre ou par an "
    "se choisit parmi ce mois-ci et les suivants du cycle (3 ou 12 mois)."
)


class Setup(Sortie):
    """Le brouillon du budget : ce que la personne reprend sur n'importe quel appareil."""

    state: EtatDuPlan
    plan_version: int = Field(description='`If-Match: "v<plan_version>"` pour écrire dans le brouillon.')
    step: Etape | None
    theme: int | None
    share_rule: Literal["income", "half", "custom"] | None
    month: Mois = Field(description=MOIS_DES_ECHEANCES)
    places: list[Place]
    charges: list[Charge]
    totals: Totaux
    forgotten: list[Oubli] = Field(
        description=(
            "La carte « On oublie souvent » : les oublis fréquents qu'aucune charge du foyer ne pose "
            "ailleurs (ceux posés depuis la carte y restent), les annuelles d'abord."
        )
    )


class RevenuPose(SuiteDuChangement):
    seat_id: UUID
    income: Montant
    plan_version: int


class BrouillonAvance(Sortie):
    plan_version: int
    step: Etape | None
    theme: int | None


class AccordRendu(Sortie):
    already_accepted: bool = Field(
        description="Vrai si la personne avait déjà dit « D'accord » : rien ne change."
    )
    transfers_from: date | None = Field(
        description="Le 1er jour où les virements commencent, une fois les deux d'accord."
    )


class PastilleDuCatalogue(Sortie):
    code: str
    label: str
    period: Periode
    nature: Nature
    credit_code: str | None
    also_in: list[int] = Field(description="Les autres thèmes où la pastille s'affiche.")


class ThemeDuCatalogue(Sortie):
    number: int
    label: str
    pastilles: list[PastilleDuCatalogue]


class Catalogue(Sortie):
    themes: list[ThemeDuCatalogue]
    forgotten: list[Oubli]


class ProblemePlanPerime(ProblemDetails, Sortie):
    """Le `409` d'une écriture du plan : `plan_perime` rend le brouillon à jour, que le client recharge sans
    second appel ; les autres refus du même statut (en pause, pas encore posé…) n'en ont pas."""

    draft: Setup | None = Field(None, description="Présent pour `plan_perime`.")


class ProblemeChargeExistante(ProblemDetails, Sortie):
    """Le `409` d'une charge : `charge_existe` rend celle qui existe déjà, pour la modifier."""

    outcome: Literal["exists_other_amount"] | None = Field(None, description="Présent pour `charge_existe`.")
    existing: Charge | None = Field(None, description="Présente pour `charge_existe`.")


class ProblemeChargePerimee(ProblemDetails, Sortie):
    """Le `412` d'une charge : la version courante est dans `current`."""

    current: Charge | None = Field(None, description="La charge à jour.")
