"""Le reste du mois (B10, B11, spec Budget § 10, D45) : la question du foyer, sa règle, la réponse proposée.

Les parts sont calculées par le serveur, à l'euro inférieur, sur la règle du dernier mois accumulé ; l'écran
compose « Il reste 60 € » et les trois réponses à partir des montants rendus ici.
"""

from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.errors import ProblemDetails
from popote_api.formats import Mois, Montant
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.budget_etat import PersonneNommee


class PartDuResteCourant(Sortie):
    seat_id: UUID
    slot: int
    person: PersonneNommee
    amount: Montant = Field(description="Sa part du reste, arrondie à l'euro inférieur.")
    taken: Montant = Field(
        description=(
            "« Le reprendre » décidé : ce qu'un débit étiqueté « Reprise du reste » a repris, la part "
            "entière ou rien ; zéro sinon."
        )
    )


ChoixDuReste = Literal["take", "cushion", "deduct"]
RegleDuReste = Literal["ask", "take", "cushion", "deduct"]


class RefusDuReste(Sortie):
    id: UUID = Field(
        description=(
            "La proposition refusée : celle que la bulle de son auteur désigne (`proposal_refused`) tant qu'il"
            " ne l'a pas lue."
        )
    )
    by: PersonneNommee = Field(description="Qui a dit non.")
    choice: ChoixDuReste = Field(description="La réponse refusée.")


class QuestionDuReste(Sortie):
    id: UUID
    version: int = Field(
        description=(
            "Grandit à chaque proposition, réponse ou retrait, et quand un autre point validé s'y ajoute."
        )
    )
    state: Literal["to_decide", "proposed", "decided"] = Field(
        description=(
            "`decided` : la réponse est acceptée et l'argent attend encore sur le joint (une part à "
            "reprendre, ou un virement déduit dont le mois n'a pas commencé)."
        )
    )
    months: list[Mois] = Field(description="Les mois bouclés dont le reste s'est accumulé, dans l'ordre.")
    amount: Montant
    shares: list[PartDuResteCourant] = Field(
        description="Vide au-delà d'un million d'euros : le reste ne se partage pas, il se décide autrement."
    )
    to_cushion: Montant = Field(
        description=(
            "Ce que l'arrondi des parts ne distribue pas : il irait au coussin avec « Le reprendre » "
            "ou « Le déduire »."
        )
    )
    deduct_month: Mois = Field(
        description="Le premier virement pas encore préparé, que « Le déduire » viserait."
    )
    proposer: PersonneNommee | None = Field(description="L'auteur de la proposition ouverte.")
    proposal_id: UUID | None = Field(description="La proposition ouverte, que l'autre accepte ou refuse.")
    proposed_choice: ChoixDuReste | None = Field(
        description="La réponse que la proposition ouverte demande d'accepter ; nulle hors de `proposed`."
    )
    proposed_always: bool | None = Field(
        description=(
            "« Toujours pareil » : acceptée, la réponse proposée devient aussi la règle du foyer ; nul hors "
            "de `proposed`."
        )
    )
    choice: ChoixDuReste | None = Field(description="La réponse acceptée, une fois décidé.")
    by_rule: bool = Field(description="Décidé seul, par la règle du foyer, sans proposition.")
    effective_month: Mois | None = Field(description="« Le déduire » décidé : le virement qui baisse.")
    last_refusal: RefusDuReste | None = Field(
        description="Le dernier « non » à une proposition de cette question, tant qu'elle est à décider."
    )


class RegleProposee(Sortie):
    id: UUID = Field(description="La proposition, que l'autre accepte ou refuse.")
    rule: RegleDuReste = Field(description="La règle proposée.")
    proposer: PersonneNommee


class RegleRefusee(Sortie):
    id: UUID = Field(description="La proposition refusée, dont l'auteur prend acte (`acknowledgements`).")
    rule: RegleDuReste = Field(description="La règle que l'autre a refusée.")


class PartVerseeAuCoussin(Sortie):
    seat_id: UUID
    slot: int
    person: PersonneNommee
    amount: Montant = Field(description="Ce que la place n'a pas repris, versé au coussin.")


class PartsNonReprises(Sortie):
    month: Mois = Field(description="Le mois du point qui les a versées au coussin.")
    shares: list[PartVerseeAuCoussin] = Field(description="Une ligne par place qui n'a pas tout repris.")


class ResteCourant(Sortie):
    leftover: QuestionDuReste | None = Field(description="Nul sans question ouverte.")
    rule: RegleDuReste = Field(
        description="La règle « Le reste du mois » du foyer ; `ask` : on demande. Elle vaut au point suivant."
    )
    rule_proposal: RegleProposee | None = Field(
        description="Le changement de règle qui attend la réponse de l'autre ; nul sinon."
    )
    rule_refusal: RegleRefusee | None = Field(
        description=(
            "Le « non » de l'autre à ma dernière proposition de règle, tant que je n'en ai pas pris acte et "
            "qu'aucune proposition sur le reste ne l'a suivie ; nul sinon."
        )
    )
    untaken_to_cushion: PartsNonReprises | None = Field(
        description=(
            "« Le reprendre » : les parts que personne n'a reprises avant le dernier point validé, versées "
            "au coussin ; lisible jusqu'au point suivant, nul sinon."
        )
    )


class ChangementDeRegle(Entree):
    rule: RegleDuReste = Field(
        description=(
            "`ask` : on demande à chaque fois ; `take`, `cushion`, `deduct` : la réponse donnée seule au "
            "point suivant."
        )
    )


class ReponseProposee(Entree):
    choice: ChoixDuReste = Field(
        description="`take` : le reprendre ; `cushion` : le garder en coussin ; `deduct` : le déduire."
    )
    always: bool = Field(description="« Toujours pareil » : acceptée, la réponse devient la règle du foyer.")


class ProblemeRestePerime(ProblemDetails, Sortie):
    """Le `412` du reste : la question à sa version courante, dans `current`."""

    current: ResteCourant | None = Field(None, description="Le reste à jour.")
