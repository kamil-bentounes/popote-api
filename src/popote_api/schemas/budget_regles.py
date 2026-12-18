"""Les corps des règles retenues du classement (« Ce que j'ai retenu »)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.schemas.base import Sortie
from popote_api.schemas.budget_etat import PersonneNommee

GenreDeRegle = Literal["post", "fixed", "transfer", "advance_refund", "not_shared", "unplanned", "other"]
OrigineDeRegle = Literal["history", "correction", "model"]
Perimetre = Literal["household", "personal"]


class CibleDeRegle(Sortie):
    kind: GenreDeRegle
    charge_id: UUID | None = Field(description="Le poste ou la charge fixe.")
    charge_label: str | None
    seat_id: UUID | None = Field(description="Pour un virement : la place dont c'est le virement.")
    seat_name: str | None


class RegleRetenue(Sortie):
    id: UUID
    pattern: str = Field(
        description="Le libellé normalisé : minuscules, sans accent, sans date ni référence."
    )
    example_label: str | None = Field(
        description=(
            "Le libellé de la dernière opération que la règle reconnaît, tel que la banque l'écrit, dans son "
            "périmètre : de quoi la nommer à la personne. Nul si aucune opération gardée ne le porte."
        )
    )
    target: CibleDeRegle
    scope: Perimetre = Field(
        description="`household` : elle range le joint ; `personal` : ton compte perso, et lui seul."
    )
    source: OrigineDeRegle = Field(
        description="D'où vient la règle : l'historique, une correction, un modèle."
    )
    created_at: datetime
    created_by: PersonneNommee | None
