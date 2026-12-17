"""Le point du mois (B10, spec Budget § 10) : prévu contre dépensé, le reste ou le manque, et les choix.

Aucun texte rédigé : l'écran compose « Il manque 48 € » ou « Chiffres lus le 30 à 21 h » à partir des
montants et des instants rendus ici. Les montants des choix sont calculés par le serveur.
"""

from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.errors import ProblemDetails
from popote_api.formats import Instant, Mois, Montant
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.budget_etat import PersonneNommee


class PosteDuPoint(Sortie):
    charge_id: UUID
    label: str
    planned: Montant = Field(description="Le prévu du mois figé ; 0 pour un poste posé depuis.")
    spent: Montant = Field(description="Le dépensé validé du joint et les avances confirmées du mois.")
    gap: Montant = Field(description="Dépensé moins prévu : positif, le poste a dépassé.")
    due_month: Mois | None = Field(
        description=(
            "Pour un poste qui ne tombe pas chaque mois, sa prochaine échéance. Avant ce mois-là, sa "
            "mensualité est mise de côté (prévu et dépensé valent la mensualité) ; ce mois-là, le prévu est "
            "le montant entier et le dépensé tout ce qui en est sorti depuis l'échéance d'avant. Nul sinon."
        )
    )


class ChargesFixesDuPoint(Sortie):
    planned: Montant
    counted: Montant = Field(
        description=(
            "Ce que le point en retient : une charge qui ne tombe pas chaque mois compte pour sa mensualité, "
            "jamais pour son débit ; une charge mensuelle pas encore passée compte 0 avec la banque, son "
            "montant sans banque."
        )
    )


class PartDuManque(Sortie):
    seat_id: UUID
    slot: int
    person: PersonneNommee
    amount: Montant = Field(description="Sa part du manque, arrondie à l'euro supérieur.")


class VerserPlus(Sortie):
    target_month: Mois = Field(description="Le premier virement pas encore préparé, que la hausse viserait.")
    shares: list[PartDuManque]


class ChoixDuManque(Sortie):
    pay_more: VerserPlus | None = Field(description="Nul sans manque.")
    cover_from_cushion: bool = Field(
        description="Vrai seulement s'il y a un manque et que le coussin le couvre."
    )


class DecisionDuManque(Sortie):
    choice: Literal["cover_from_cushion", "pay_more"]
    amount: Montant = Field(description="Le manque au moment de la décision.")
    decided_by: PersonneNommee | None
    proposal_id: UUID | None = Field(description="La proposition de « Verser plus », que l'autre accepte.")
    proposal_state: Literal["open", "accepted", "refused", "withdrawn"] | None
    effective_month: Mois | None = Field(
        description="Le mois du virement où « Verser plus » s'ajoute ; nul tant que l'autre n'a pas accepté."
    )


class VirementQuiManque(Sortie):
    person: PersonneNommee
    amount: Montant = Field(description="Ce qui manque du virement : son montant moins ce qui en est reçu.")


class PointDuMois(Sortie):
    month: Mois
    version: int = Field(description='À rendre en `If-Match: "v<version>"` pour décider ou valider.')
    state: Literal["due", "done"]
    validated_at: Instant | None
    validated_by: PersonneNommee | None
    figures_read_at: Instant | None = Field(
        description="De quand datent les chiffres : la dernière lecture du joint, figée à la validation."
    )
    figures_outdated: bool = Field(
        description="Pas validé, et le joint n'a pas été lu depuis la fin du mois : « Actualiser »."
    )
    to_sort_count: int = Field(description="Les opérations du foyer encore à ranger, jusqu'à la fin du mois.")
    missing_transfers: list[VirementQuiManque] = Field(
        description=(
            "Les virements du mois pas arrivés (sans banque : ni arrivés ni annoncés), le mien d'abord."
            " Tant qu'il en manque un, le point attend : il ne se décide ni ne se valide (`409"
            " virement_manquant`)."
        )
    )
    posts: list[PosteDuPoint]
    fixed: ChargesFixesDuPoint
    other: Montant = Field(description="Les autres dépenses à deux, nettes.")
    planned: Montant
    spent: Montant
    leftover: Montant
    shortfall: Montant
    cushion: Montant = Field(
        description="Le coussin au centime ; pas validé, il compte déjà `untaken_to_cushion`."
    )
    set_aside: Montant = Field(
        description="Le reste mis de côté jusqu'à sa reprise, sa déduction ou sa décision."
    )
    untaken_to_cushion: Montant = Field(
        description=(
            "Ce qu'un « Le reprendre » accepté avant la fin du mois n'a pas repris : ce point le verse au"
            " coussin (l'y a versé, une fois validé)."
        )
    )
    decision: DecisionDuManque | None
    choices: ChoixDuManque


class DecisionDemandee(Entree):
    choice: Literal["cover_from_cushion", "pay_more"]


class ProblemePointPerime(ProblemDetails, Sortie):
    """Le `412` du point : il est dans `current`, à sa version courante."""

    current: PointDuMois | None = Field(None, description="Le point à jour.")
