"""Les corps du partage et de la validation du Budget."""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.errors import ProblemDetails
from popote_api.formats import Montant
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.budget_mise_en_place import SuiteDuChangement

ReglePartage = Literal["income", "half", "custom"]
Incompletude = Literal[
    "revenu_manquant",
    "place_de_l_autre_manquante",
    "aucune_charge_a_deux",
    "regle_manquante",
    "revenus_nuls",
    "parts_manquantes",
    "echeance_manquante",
]


class PartDeLaRegle(Sortie):
    seat_id: UUID
    slot: int
    share: Montant = Field(description="Ce que la place verse par mois, à l'euro supérieur.")
    effort_percent: int | None = Field(
        description=(
            "La part de son revenu que cela représente ; nulle sans revenu. Pour `income`, la même"
            " pour chacun : les charges à deux sur la somme des revenus, et non sa part arrondie."
        )
    )


class RegleDePartage(Sortie):
    rule: ReglePartage
    available: bool = Field(
        description=(
            "Faux pour `income` quand les deux revenus valent 0, et pour toutes en pause :"
            " rien ne se pose à un seul."
        )
    )
    sum: Montant | None = Field(description="La somme des parts : le total versé sur le compte joint.")
    parts: list[PartDeLaRegle]


class OptionsDePartage(Sortie):
    total: Montant = Field(description="Les charges à deux, par mois.")
    custom_bps: int | None = Field(description="La part de la première place pour `custom`, redite.")
    rules: list[RegleDePartage]


class PartageDit(Entree):
    rule: ReglePartage
    custom_bps: int | None = Field(
        None,
        ge=-2_147_483_648,
        le=2_147_483_647,
        description="Pour `custom` : la part de la première place, de 0 à 10 000 (centièmes de pour cent).",
    )


class PartageChoisi(SuiteDuChangement):
    share_rule: ReglePartage
    plan_version: int


class ValidationDemandee(Entree):
    plan_version: int = Field(
        ge=1, le=2_147_483_647, description="La version du récapitulatif que la personne a sous les yeux."
    )


class BudgetPose(Sortie):
    state: Literal["posed"]
    plan_version: int
    tracking_from: date = Field(description="Le 1er du mois où les opérations commencent à se ranger.")
    transfers_from: date = Field(
        description="Le 1er du mois du premier virement ; revu à l'accord de l'autre."
    )


class ProblemeBudgetIncomplet(ProblemDetails, Sortie):
    """Le `422` de la validation : `budget_incomplet` dit tout ce qui manque pour poser le budget ; un corps
    mal formé (`donnees_invalides`) dit le champ en cause dans `errors`."""

    reasons: list[Incompletude] | None = Field(None, description="Présent pour `budget_incomplet`.")
