"""Les modèles de `GET /me/review` : le bilan des derniers jours (spec § 7 ; plan « Semaine et Frigo », W9).

Des nombres, des jours et des codes : le front compose les phrases. Un jour se juge contre l'objectif
valable ce jour-là ; `goal` est nul les jours où aucun n'était réglé.
"""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import Field

from popote_api.domain.review import ReviewPhrase
from popote_api.schemas.aujourdhui import Streak
from popote_api.schemas.base import Sortie

ReviewPeriod = Literal["last_7_days", "last_28_days"]


class ReviewGoal(Sortie):
    energy_kcal: int
    protein_g: int


class ReviewedDay(Sortie):
    day: date
    complete: bool = Field(
        description="Le midi et le soir notés (mangé ou « rien »), et le jour pas marqué : il compte."
    )
    marked: bool = Field(description="« Je ne note pas ce jour » : le jour reste incomplet.")
    energy_kcal: int = Field(ge=0)
    protein_g: int = Field(ge=0)
    goal: ReviewGoal | None = Field(description="L'objectif valable ce jour-là ; nul si aucun n'était réglé.")
    in_goals: bool | None = Field(
        description="L'énergie sous l'objectif et les protéines au moins à l'objectif ; nul si le jour "
        "n'est pas jugé (incomplet, ou sans objectif)."
    )


class ReviewAverages(Sortie):
    energy_kcal: int | None = Field(description="La moyenne des jours complets, à 10 kcal ; nulle sans eux.")
    protein_g: int | None = Field(description="La moyenne des jours complets, au gramme ; nulle sans eux.")
    goal: ReviewGoal | None = Field(
        description="L'objectif des jours jugés ; nul s'il a changé dans la période ou sans jour jugé."
    )
    variable_goal: bool = Field(description="L'objectif a changé dans la période : « objectif variable ».")


class ReviewInGoals(Sortie):
    days: int = Field(ge=0, description="Les jours dans leurs objectifs.")
    out_of: int = Field(ge=0, description="Les jours complets qui avaient un objectif.")


class Review(Sortie):
    person_id: UUID
    period: ReviewPeriod
    days: list[ReviewedDay] = Field(description="Les jours de la période, du plus ancien à hier.")
    complete_days: int = Field(ge=0)
    averages: ReviewAverages
    in_goals: ReviewInGoals
    streak: Streak
    discarded: int = Field(ge=0, description="Les parts du foyer jetées dans la période.")
    phrase: ReviewPhrase = Field(description="La phrase de Popote, la première qui convient (spec § 7).")
    server_now: datetime
