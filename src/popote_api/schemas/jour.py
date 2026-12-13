"""Les modèles de `GET /days/{day}` : le détail d'un jour (spec § 6 ; plan « Semaine et Frigo », W10).

Des codes et des nombres : le front compose les phrases. Le repas d'un bloc a la forme d'une case de la
semaine ; chaque ligne dit d'où viennent ses valeurs et, quand elle vient d'une saisie, de quoi la changer.
"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.schemas.base import Sortie
from popote_api.schemas.semaine import MealSlot


class LineQuantity(Sortie):
    amount: float = Field(gt=0)
    unit: str = Field(description="`g`, ou l'unité de l'aliment (`pot`, `tranche`...).")


class DayLine(Sortie):
    line_id: UUID = Field(description="La part mangée, ou la ligne écrite (l'extra de l'ancienne appli).")
    kind: Literal["portion", "food", "free"]
    provenance: Literal["portion", "known_food", "estimate"] = Field(
        description="D'où viennent les valeurs : une part, un produit connu, une estimation."
    )
    label: str = Field(description="Tel qu'il a été noté ; celui d'un aliment dit déjà sa quantité.")
    quantity: LineQuantity | None = Field(description="Nulle pour une part, ou si rien n'a été dit.")
    kcal: int = Field(ge=0)
    protein_g: float = Field(ge=0, description="En grammes, au dixième.")
    estimated: bool
    entry_id: UUID | None = Field(description="La saisie qui a noté la ligne ; nulle pour l'ancienne appli.")
    line_version: int | None = Field(ge=1, description="À rendre à tout changement de la ligne.")
    editable: bool = Field(description="La ligne vient d'une saisie et le jour se change encore.")


class DayGoal(Sortie):
    energy_kcal: int
    protein_g: int


class DayGauges(Sortie):
    energy_kcal: int = Field(ge=0)
    protein_g: int = Field(ge=0)
    goal: DayGoal | None = Field(description="L'objectif valable ce jour-là ; nul si aucun n'était réglé.")


class MealBlock(Sortie):
    meal: MealSlot
    lines: list[DayLine] = Field(
        description="La part mangée, puis les extras dans l'ordre où ils ont été notés."
    )


class RestBlock(Sortie):
    lines: list[DayLine] = Field(description="Le petit-déjeuner, puis la collation.")


class DayBlocks(Sortie):
    lunch: MealBlock
    dinner: MealBlock
    rest: RestBlock


class Day(Sortie):
    person_id: UUID
    day: date
    future: bool
    editable: bool = Field(description="Jusqu'à 7 jours en arrière : le jour se change encore.")
    complete: bool = Field(
        description="Le midi et le soir notés (mangé ou « rien »), et le jour pas marqué : il compte."
    )
    marked: bool = Field(description="« Je ne note pas ce jour ».")
    gauges: DayGauges | None = Field(description="Nulles pour un jour à venir.")
    blocks: DayBlocks
    server_now: datetime
