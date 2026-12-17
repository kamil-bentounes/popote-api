"""Les modèles du détail d'un jour (`GET /days/{day}`, W10) et de ses lignes (`/meal-lines`, W14) ; spec § 6,
plan « Semaine et Frigo ».

Des codes et des nombres : le front compose les phrases. Le repas d'un bloc a la forme d'une case de la
semaine ; chaque ligne dit d'où viennent ses valeurs et, quand elle vient d'une saisie, de quoi la changer.
"""

from datetime import date, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, StrictInt, model_validator

from popote_api.errors import ProblemDetails, ValeurRefusee
from popote_api.schemas.base import Entree, Sortie
from popote_api.schemas.plats import ReleasedMeal
from popote_api.schemas.repas import LOST_AGAIN_MEALS, MealPatch, Proteines, Quantity
from popote_api.schemas.semaine import MealSlot


class LineQuantity(Sortie):
    amount: float = Field(gt=0)
    unit: str = Field(description="`g`, ou l'unité de l'aliment (`pot`, `tranche`...).")


class DayLine(Sortie):
    line_id: UUID = Field(description="La part mangée, ou la ligne écrite (l'extra de l'ancienne appli).")
    kind: Literal["portion", "food", "free"]
    provenance: Literal["portion", "known_food", "estimate"] = Field(
        description=(
            "D'où viennent les valeurs : une part, un produit connu, une estimation (une ligne libre, que "
            "`estimated` dit exacte une fois ses vraies valeurs données)."
        )
    )
    label: str = Field(description="Tel qu'il a été noté ; celui d'un aliment dit déjà sa quantité.")
    quantity: LineQuantity | None = Field(description="Nulle pour une part, ou si rien n'a été dit.")
    kcal: int = Field(ge=0)
    protein_g: float = Field(ge=0, description="En grammes, au dixième.")
    estimated: bool
    values_unknown: bool = Field(
        description=(
            "Une part d'une recette sans valeurs au dressage : `kcal` et `protein_g` valent 0, faute de "
            "les savoir."
        )
    )
    entry_id: UUID | None = Field(description="La saisie qui a noté la ligne ; nulle pour l'ancienne appli.")
    line_version: int | None = Field(ge=1, description="À rendre à tout changement de la ligne.")
    editable: bool = Field(description="La ligne vient d'une saisie et le jour se change encore.")


class NotedLine(DayLine):
    """Une ligne notée par une saisie : elle a sa saisie et sa version."""

    entry_id: UUID
    line_version: int = Field(ge=1, description="À rendre à tout changement de la ligne.")


class DayGoal(Sortie):
    energy_kcal: int
    protein_g: int


class DayGauges(Sortie):
    energy_kcal: int = Field(ge=0)
    protein_g: int = Field(ge=0)
    goal: DayGoal | None = Field(description="L'objectif valable ce jour-là ; nul si aucun n'était réglé.")


class NothingEntry(Sortie):
    """La saisie « rien mangé » d'un repas : `POST /me/meal-entries/{entry_id}/cancellations` la retire."""

    id: UUID
    version: int = Field(ge=1, description="À rendre comme `entry_version`.")


class MealBlock(Sortie):
    meal: MealSlot
    nothing_entry: NothingEntry | None = Field(
        description=(
            "Le repas noté « rien », quand c'est sa dernière saisie et que le jour se change encore ; nulle "
            "sinon, et pour un « rien » de l'ancienne appli."
        )
    )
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


class LineValues(Entree):
    """Les vraies valeurs d'une ligne libre, aux bornes de sa saisie (`Free`)."""

    kcal: int = Field(ge=0, le=5000)
    protein_g: Proteines = Field(description="En grammes, au dixième.")


class LineChange(Entree):
    """La quantité de la ligne, ou ses vraies valeurs : l'une ou les autres, jamais les deux."""

    quantity: Quantity | None = Field(
        None, description="En grammes, ou dans l'unité de la ligne (`quantity.unit`) ; 5 kg au plus en tout."
    )
    values: LineValues | None = Field(
        None,
        description=(
            "« estimé » → « Je les donne » : les vraies valeurs d'une ligne libre, qui n'est plus "
            "estimée ; sa quantité reste."
        ),
    )

    @model_validator(mode="after")
    def _l_une_ou_les_autres(self) -> Self:
        if (self.quantity is None) == (self.values is None):
            raise ValeurRefusee("Une quantité ou des valeurs : l'une ou les autres.")
        return self


class LineChanged(Sortie):
    line: NotedLine
    gauges: DayGauges = Field(description="Les jauges du jour de la ligne.")
    patch: MealPatch = Field(description="Le morceau d'« Aujourd'hui » à jour, au moment de la réponse.")


class ProblemeDeLignePerimee(ProblemDetails, Sortie):
    """Le `412` d'une ligne : la ligne à jour est dans `current`."""

    current: NotedLine | None = Field(None, description="La ligne à jour.")


class LineRemoval(Entree):
    # `p_line_version` est un `integer` de la base : au-delà, la base refuserait la valeur.
    line_version: Annotated[StrictInt, Field(ge=1, le=2**31 - 1)] = Field(
        description="La version lue : `line_version` de la ligne dans `GET /days/{day}`."
    )


class RestoredPortion(Sortie):
    portion_id: UUID
    dish_id: UUID
    version: int = Field(ge=1)
    taken_out: bool = Field(
        description="Elle est sortie (décongelée, au frigo) : une part du congélateur ne revient jamais "
        "au congélateur."
    )
    due_on: date = Field(description="Le dernier jour où elle se mange.")


class LineRemoved(Sortie):
    removed: Literal["line", "entry"] = Field(
        description="`entry` : c'était la seule ligne de sa saisie, ou la part mangée du repas, et la saisie "
        "est annulée ; `line` : la ligne seule est partie."
    )
    restored_portion: RestoredPortion | None = Field(
        description="La part mangée qui revient au frigo, à son état d'avant (sortie si elle venait du "
        "congélateur) ; nulle sinon."
    )
    ask_discarded: bool = Field(
        description=(
            "La date de la part revenue est passée : « Tu l'as jetée ? » "
            "(Oui : `POST /dishes/{dish_id}/discards`)."
        )
    )
    lost_meals: list[ReleasedMeal] = Field(description=LOST_AGAIN_MEALS)
    patch: MealPatch = Field(description="Le morceau d'« Aujourd'hui » à jour, au moment de la réponse.")
