"""Les chiffres et la phrase du bilan (spec Semaine § 7, I4, D19) : pur, des jours en entrée, des codes.

Un jour complet a son midi et son soir chacun noté ; il compte tel quel, même petit. Un jour est dans les
objectifs quand son énergie ne dépasse pas l'objectif de CE jour et que ses protéines l'atteignent : le seuil
d'« Aujourd'hui ». Un jour complet sans objectif reste dans les moyennes mais sort du « sur N » ; à côté
d'un jour qui en a un, il rend l'objectif variable : les moyennes ne se comparent alors à aucun chiffre.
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
    # L'objectif des jours complets, à côté de leurs moyennes ; `None` s'il a changé (un objectif réglé en
    # cours de période compris) ou sans jour jugé.
    goal: Goal | None
    variable_goal: bool
    phrase: ReviewPhrase


def in_goals(day: ReviewDay) -> bool | None:
    """Le jour dans ses objectifs ; `None` s'il n'est pas jugé : incomplet, ou sans objectif ce jour-là."""
    if not day.complete or day.goal is None:
        return None
    return day.energy_kcal <= day.goal.energy_kcal and day.protein_g >= day.goal.protein_g


def review(days: list[ReviewDay], *, period_days: int) -> Review:
    complete = [d for d in days if d.complete]
    judged = [(d, d.goal) for d in complete if d.goal is not None]
    goals = {d.goal for d in complete}
    return Review(
        complete_days=len(complete),
        judged_days=len(judged),
        days_in_goals=sum(in_goals(d) is True for d in complete),
        average_energy_kcal=_rounded_mean([d.energy_kcal for d in complete], step=10),
        average_protein_g=_rounded_mean([d.protein_g for d in complete], step=1),
        goal=next(iter(goals)) if len(goals) == 1 else None,
        variable_goal=len(goals) > 1,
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
