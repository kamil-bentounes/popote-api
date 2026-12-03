"""Les corps de `POST /budget/bank-readings` et de `GET /budget/bank-readings/{id}`.

Aucun montant, libellé ni solde : une lecture dit combien elle a rangé, pas ce qu'elle a lu.
"""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.schemas.base import Entree, Sortie

IssueDeLecture = Literal["running", "ok", "partial", "unreachable", "rate_limited", "lost_access", "failed"]


class LectureDemandee(Entree):
    id: UUID = Field(
        description="L'identifiant de la lecture, tiré par le client : le rejouer rend la même lecture."
    )
    connection_id: UUID
    account_id: UUID | None = Field(
        None,
        description="Un seul compte (un perso) ; absent : tout le consentement.",
    )


class LectureRendue(Sortie):
    id: UUID
    connection_id: UUID
    account_id: UUID | None
    outcome: IssueDeLecture = Field(
        description="`running` : en cours ; `partial` : coupée à 8 pages, la suite vient après."
    )
    started_at: datetime
    finished_at: datetime | None
    new_operations: int = Field(
        description="Les opérations rangées par cette lecture, hors celles déjà vues."
    )
    pending: int = Field(description="Les opérations en attente de la banque, à relire plus tard.")
    pages: int
    with_person: bool = Field(
        description="Vrai si les en-têtes de la personne sont partis : la lecture ne compte pas au quota."
    )
