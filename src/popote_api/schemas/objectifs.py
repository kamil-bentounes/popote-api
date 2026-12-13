"""Les modèles des objectifs (R2) : les siens, la part d'un repas, et ceux de l'autre membre en lecture seule.

Un objectif est daté en jours de Paris : `effective_from` est le premier jour où il vaut.
"""

from datetime import date

from pydantic import Field

from popote_api.schemas.aujourdhui import Gauge
from popote_api.schemas.base import Sortie


class GoalBound(Sortie):
    min: int
    max: int
    step: int = Field(description="Une valeur admise est `min` plus un multiple du pas.")


class GoalBounds(Sortie):
    energy_kcal: GoalBound = Field(description="En kcal par jour.")
    protein_g: GoalBound = Field(description="En grammes par jour.")


class DatedGoal(Sortie):
    energy_kcal: int
    protein_g: int
    effective_from: date = Field(description="Le premier jour de Paris où il vaut.")


class PerMeal(Sortie):
    """La part d'un repas : 35 % du jour, l'énergie arrondie à 10 kcal, les protéines au gramme."""

    energy_kcal: int
    protein_g: int


class MyGoals(Sortie):
    bounds: GoalBounds
    current: DatedGoal | None = Field(description="Celui qui vaut aujourd'hui ; nul avant le premier.")
    pending: DatedGoal | None = Field(description="Le changement enregistré, encore à venir ; nul sinon.")
    latest: DatedGoal | None = Field(
        description="Le dernier enregistré, celui en attente d'abord : ce que « Comme avant » remet."
    )
    per_meal: PerMeal | None = Field(description="La part d'un repas du dernier ; nulle sans objectif.")
    first_time: bool = Field(description="Vrai tant qu'aucun objectif n'a été enregistré dans ce foyer.")
    effective_from_next: date = Field(
        description="Le jour où vaudrait un objectif enregistré maintenant : aujourd'hui la première fois, "
        "demain ensuite."
    )
    version: str = Field(description="Change dès que l'objectif courant ou celui en attente change.")


class GoalPreview(Sortie):
    per_meal: PerMeal


class MemberDay(Sortie):
    day: date = Field(description="Le jour de Paris des deux jauges.")
    energy: Gauge = Field(description="En kcal.")
    protein: Gauge = Field(description="En grammes.")


class MemberGoals(Sortie):
    """Les objectifs de l'autre membre du foyer et ses jauges du jour, en lecture seule."""

    current: DatedGoal | None = Field(description="Celui qui lui vaut aujourd'hui ; nul s'il n'en a pas.")
    pending: DatedGoal | None = Field(description="Son changement enregistré, encore à venir ; nul sinon.")
    today: MemberDay
