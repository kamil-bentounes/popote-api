"""Les chiffres et la phrase du bilan (spec Semaine § 7, I4, D19) : pur, des jours en entrée, des codes.

Un jour complet a son midi et son soir chacun noté ; il compte tel quel, même petit. Un jour est dans les
objectifs quand son énergie ne dépasse pas l'objectif de CE jour et que ses protéines l'atteignent : le seuil
d'« Aujourd'hui ». Un jour complet sans objectif reste dans les moyennes mais sort du « sur N ».
"""

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

ReviewPhrase = Literal["no_complete_day", "few_complete_days", "energy_above", "protein_below", "great_week"]

_WEEK_THRESHOLD = 3


@dataclass(frozen=True, slots=True)
class Goal:
    energy_kcal: int
    protein_g: int


@dataclass(frozen=True, slots=True)
class ReviewDay:
    complete: bool
    energy_kcal: int
    protein_g: int
    # L'objectif valable ce jour-là ; `None` : aucun n'était réglé.
    goal: Goal | None


@dataclass(frozen=True, slots=True)
class Review:
    complete_days: int
    # Les jours complets qui ont un objectif : le N de « X jours dans tes objectifs sur N ».
    judged_days: int
    days_in_goals: int
    # Moyennes des jours complets, arrondies à 10 kcal et au gramme, la moitié vers le haut.
    average_energy_kcal: int | None
    average_protein_g: int | None
    variable_goal: bool
    phrase: ReviewPhrase


def review(days: list[ReviewDay], *, period_days: int) -> Review:
    complete = [d for d in days if d.complete]
    judged = [(d, d.goal) for d in complete if d.goal is not None]
    in_goals = [
        d for d, goal in judged if d.energy_kcal <= goal.energy_kcal and d.protein_g >= goal.protein_g
    ]
    return Review(
        complete_days=len(complete),
        judged_days=len(judged),
        days_in_goals=len(in_goals),
        average_energy_kcal=_rounded_mean([d.energy_kcal for d in complete], step=10),
        average_protein_g=_rounded_mean([d.protein_g for d in complete], step=1),
        variable_goal=len({goal for _, goal in judged}) > 1,
        phrase=_phrase(len(complete), judged, period_days),
    )


def _phrase(complete_days: int, judged: list[tuple[ReviewDay, Goal]], period_days: int) -> ReviewPhrase:
    threshold = _WEEK_THRESHOLD if period_days <= 7 else period_days // 2
    if complete_days == 0:
        return "no_complete_day"
    if complete_days < threshold:
        return "few_complete_days"
    # « Au-dessus » et « sous » se jugent jour par jour contre l'objectif de ce jour : la somme des écarts a
    # le signe de leur moyenne.
    if sum(d.energy_kcal - goal.energy_kcal for d, goal in judged) > 0:
        return "energy_above"
    if sum(d.protein_g - goal.protein_g for d, goal in judged) < 0:
        return "protein_below"
    return "great_week"


def _rounded_mean(values: list[int], *, step: int) -> int | None:
    if not values:
        return None
    mean = Decimal(sum(values)) / len(values)
    return int((mean / step).quantize(Decimal(1), rounding=ROUND_HALF_UP)) * step
