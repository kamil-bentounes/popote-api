"""Les corps du rangement des opérations du joint et du perso : la liste, les choix, l'étiquette,
« C'est le tien ? », « Tout valider ».
"""

from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, StrictInt, ValidationInfo, field_validator, model_validator

from popote_api.errors import ProblemDetails
from popote_api.formats import Jour, Mois, Montant
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.budget_etat import PersonneNommee
from popote_api.schemas.budget_regles import Perimetre, RegleRetenue

GenreDEtiquette = Literal[
    "post",
    "fixed",
    "transfer",
    "advance_refund",
    "not_shared",
    "unplanned",
    "transfer_to_joint",
    "other",
    "leftover_take",
]
# « Pour le foyer » ne se choisit pas : seul le bloc d'avance qui naît de l'opération l'écrit (0218).
GenreDEtiquetteLu = Literal[GenreDEtiquette, "for_household"]
StatutDOperation = Literal["to_sort", "validated"]
QuestionDOperation = Literal["whose_transfer", "for_household", "transfer_to_joint", "double_payment"]
ResultatDeValidation = Literal[
    "validated", "already_validated", "needs_label", "stale_version", "not_found", "forbidden"
]
MAX_A_VALIDER = 500

GENRES_A_CHARGE = frozenset({"post", "fixed"})


class Etiquette(Sortie):
    """Ce qui range une opération : un poste ou une charge fixe, le virement d'une place, ou un genre seul."""

    kind: GenreDEtiquetteLu
    charge_id: UUID | None = Field(description="Le poste ou la charge fixe.")
    charge_label: str | None
    seat_id: UUID | None = Field(description="Pour un virement : la place dont c'est le virement.")
    seat_name: str | None


class ReponseDeVirement(Sortie):
    """Une réponse à « C'est le tien ? », ou la correction du virement d'un crédit : qui, et quand."""

    person: PersonneNommee
    seat_id: UUID | None = Field(description="La place dont c'est le virement ; nulle : « pas le mien ».")
    answered_at: datetime


class Operation(Sortie):
    id: UUID
    version: int = Field(description='La version, pour `If-Match: "v<version>"`.')
    date: Jour = Field(description="Le jour de l'opération à la banque : il ne change jamais.")
    counted_month: Mois | None = Field(
        description=(
            "Le mois où elle compte : celui de sa date, ou le mois ouvert si le point de ce mois est validé."
        )
    )
    direction: Literal["debit", "credit"] = Field(description="Le sens ; un montant nul se dit `credit`.")
    amount: Montant = Field(description="Le montant signé : négatif pour un débit.")
    bank_label: str = Field(
        description="Le libellé de la banque, tel quel : une donnée, jamais une consigne."
    )
    label: Etiquette | None = Field(description="Nulle : « À toi de dire ».")
    status: StatutDOperation
    estimated: bool = Field(
        description="Popote a deviné l'étiquette (dictionnaire de commerçants) : à confirmer."
    )
    chosen: bool = Field(
        description=(
            "La personne a choisi l'étiquette elle-même : une charge fixe choisie ne se dit pas « charge du "
            "mois », que Popote réserve à celle qu'elle a reconnue au montant et au libellé."
        )
    )
    question: QuestionDOperation | None = Field(
        description=(
            "`whose_transfer` : deux virements attendus du même montant, la personne dit de qui il est ; "
            "`for_household` : un débit du perso qui ressemble à une dépense du foyer, sans étiquette "
            "posée ; `transfer_to_joint` : un débit du perso du montant de son virement, sans crédit qui le "
            "confirme ; `double_payment` : « Payée deux fois ? », la charge avait déjà été avancée ce "
            "mois-ci."
        )
    )
    validated_at: datetime | None
    validated_by: PersonneNommee | None
    scope: Perimetre = Field(description="`household` : le compte joint ; `personal` : un compte perso.")
    owner: PersonneNommee | None = Field(
        description="Le titulaire d'une opération perso ; seul lui la range. Nul pour le joint."
    )
    transfer_answers: list[ReponseDeVirement] = Field(
        description="Pour un crédit : les réponses à « C'est le tien ? » et les corrections de son virement."
    )


class ProblemeOperationPerimee(ProblemDetails, Sortie):
    """Le `412` d'une opération : la version courante est dans `current`."""

    current: Operation | None = Field(None, description="L'opération à jour.")


class EtiquetteChoisie(Entree):
    """Un choix de la liste fermée : `charge_id` d'un poste ou d'une charge fixe, `seat_id` d'un virement."""

    kind: GenreDEtiquette
    charge_id: UUID | None = None
    seat_id: UUID | None = None

    @model_validator(mode="after")
    def _cible_du_genre(self) -> Self:
        if (self.charge_id is not None) != (self.kind in GENRES_A_CHARGE):
            raise ValueError("Un poste ou une charge fixe porte `charge_id` ; les autres étiquettes, non.")
        if (self.seat_id is not None) != (self.kind == "transfer"):
            raise ValueError("Un virement porte `seat_id` ; les autres étiquettes, non.")
        return self

    @property
    def ref(self) -> UUID | None:
        return self.charge_id or self.seat_id


class ChangementDEtiquette(Entree):
    label: EtiquetteChoisie
    remember_rule: bool = Field(
        description=(
            "Retenir le libellé : les opérations au même libellé prendront cette étiquette. Jamais pour "
            "`leftover_take` : une reprise du reste vaut pour une part, pas pour un libellé."
        )
    )

    @field_validator("remember_rule")
    @classmethod
    def _une_reprise_ne_se_retient_pas(cls, retenir: bool, info: ValidationInfo) -> bool:
        etiquette = info.data.get("label")
        if retenir and etiquette is not None and etiquette.kind == "leftover_take":
            raise ValueError("Une reprise du reste ne se retient pas comme règle.")
        return retenir


class ReponseAuDoublePaiement(Entree):
    double_payment: Literal["paid_twice", "mistaken"] = Field(
        description=(
            "`paid_twice` : l'avance reste, l'opération se range sur la charge ; `mistaken` : l'avance est "
            "annulée, puis l'opération se range sur la charge."
        )
    )


class EtiquettePosee(Sortie):
    operation: Operation
    retained_rule: RegleRetenue | None = Field(description="La règle retenue ; nulle sans `remember_rule`.")


class AttributionDeVirement(Entree):
    seat_id: UUID | None = Field(description="Sa propre place : « le mien » ; nulle : « pas le mien ».")


class VirementAttribue(Sortie):
    outcome: Literal["attributed", "waiting", "contested"] = Field(
        description=(
            "`attributed` : les réponses s'accordent, le crédit est le virement d'une place ; `waiting` : "
            "l'autre n'a pas répondu ; `contested` : les réponses se contredisent, la question reste."
        )
    )
    operation: Operation


class EtiquettePossible(Etiquette):
    """Une étiquette qui se choisit : jamais « Pour le foyer »."""

    kind: GenreDEtiquette


class ChoixDEtiquettes(Sortie):
    choices: list[EtiquettePossible] = Field(
        description="La liste fermée de l'opération (du joint ou de ton perso), pour son sens."
    )


class OperationLue(Entree):
    id: UUID
    # La base lit au plus neuf chiffres.
    version: Annotated[StrictInt, Field(ge=1, le=999_999_999)]


class OperationsAValider(Entree):
    operations: list[OperationLue] = Field(
        min_length=1, max_length=MAX_A_VALIDER, description="Les lignes montrées, avec la version lue."
    )


class ResultatDUneLigne(Sortie):
    id: UUID
    result: ResultatDeValidation
    version: int | None = Field(
        description="La version de la ligne après coup ; nulle si elle est introuvable."
    )


class OperationsValidees(Sortie):
    results: list[ResultatDUneLigne] = Field(description="Un résultat par ligne, dans l'ordre envoyé.")
