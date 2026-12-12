"""Le reste du mois (B10, spec Budget § 10, D45) : la question ouverte du foyer et sa règle.

Les parts sont calculées par le serveur, à l'euro inférieur, sur la règle du dernier mois accumulé ; l'écran
compose « Il reste 60 € » et les trois réponses à partir des montants rendus ici.
"""

from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.formats import Montant
from popote_api.schemas.base import Sortie
from popote_api.schemas.budget_etat import Mois, PersonneNommee


class PartDuResteCourant(Sortie):
    seat_id: UUID
    slot: int
    person: PersonneNommee
    amount: Montant = Field(description="Sa part du reste, arrondie à l'euro inférieur.")


class QuestionDuReste(Sortie):
    id: UUID
    version: int = Field(description="Grandit quand un autre point validé s'ajoute à la question.")
    state: Literal["to_decide", "proposed"]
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
    proposer: PersonneNommee | None
    proposal_id: UUID | None = Field(description="La proposition ouverte, que l'autre accepte ou refuse.")


class ResteCourant(Sortie):
    leftover: QuestionDuReste | None = Field(description="Nul sans question ouverte.")
    rule: Literal["ask", "take", "cushion", "deduct"] = Field(
        description="La règle « Le reste du mois » du foyer ; `ask` : on demande."
    )
