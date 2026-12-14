"""Lire un ticket de caisse, le corriger, l'enregistrer (plan Cuisiner C8c)."""

from typing import Annotated, Self
from uuid import UUID

from pydantic import Field, model_validator

from popote_api.domain.receipt import Lines, Store, TotalCents
from popote_api.domain.receipt_draft import DraftLine
from popote_api.errors import ValeurRefusee
from popote_api.formats import Instant
from popote_api.schemas.base import Entree, Sortie


class ReceiptDraft(Sortie):
    """Le ticket lu, nettoyé : ni numéro de carte, ni de fidélité, ni code-barres."""

    id: UUID
    version: int
    expires_at: Instant = Field(
        description="Sept jours après la lecture ; au-delà, le brouillon n'existe plus."
    )
    receipt_id: UUID | None = Field(description="Le ticket enregistré ; nul avant « Enregistrer ».")
    store: str | None
    total_cents: int | None
    needs_check: bool = Field(
        description="La somme des lignes s'écarte du total de plus de 2 %, ou l'un des deux manque."
    )
    lines: list[DraftLine]


class ReceiptDraftChange(Entree):
    """Le corps d'un `PATCH` (RFC 7396) : un champ absent ne change pas ; `lines` les remplace toutes."""

    store: Store | None = None
    total_cents: TotalCents | None = None
    lines: Lines | None = None

    @model_validator(mode="after")
    def _lines_stay(self) -> Self:
        if "lines" in self.model_fields_set and self.lines is None:
            raise ValeurRefusee("Les lignes ne se retirent pas : envoie une liste, vide au besoin.")
        return self


class ReceiptSaving(Entree):
    draft_id: UUID
    version: Annotated[int, Field(ge=1)] = Field(description="La version du brouillon relu.")


class SavedReceipt(Sortie):
    receipt_id: UUID
