"""Les mesures d'une passe : taux par tranche et par mesure, latences, écart apparié entre deux prompts et
règle de régression (plan 0.5 IA, § Évaluations ; annexe, § 1)."""

import math
import random
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, NamedTuple

from popote_api.ia.evals.execution import CaseResult
from popote_api.ia.evals.jeux import OVERALL
from popote_api.ia.evals.sujets import Tally

# Plus de 2 points perdus sur une mesure : la règle de régression du plan.
TOLERANCE_POINTS: Final = 2.0
# Un cas pèse plus d'un point sous 100 cas : un seuil ne vaut que pour une tranche de 10 cas au moins (annexe,
# § 1) ; une tranche bloquante, elle, ne tolère aucun échec quelle que soit sa taille.
MINIMUM_CASES: Final = 10
RESAMPLES: Final = 10_000
# Le quantile de la loi normale pour un intervalle à 95 %.
_NORMAL_QUANTILE: Final = 1.96

type Key = tuple[str, str]
"""(tranche, mesure)"""


@dataclass(frozen=True)
class Rate:
    passed: int
    total: int
    failed: tuple[str, ...]

    @property
    def points(self) -> float:
        return round(100 * self.passed / self.total, 1)


@dataclass(frozen=True)
class Regression:
    tranche: str
    measure: str
    before: float
    after: float


class Difference(NamedTuple):
    """L'écart de B sur A en points, et son intervalle à 95 %."""

    points: float
    low: float
    high: float


def rates(results: Iterable[CaseResult]) -> dict[Key, Rate]:
    outcomes: defaultdict[Key, list[tuple[str, bool]]] = defaultdict(list)
    for result in results:
        for measure, passed in result.measures.items():
            outcomes[result.case.tranche, measure].append((result.case.id, passed))
            outcomes[OVERALL, measure].append((result.case.id, passed))
    return {
        key: Rate(
            passed=sum(passed for _, passed in cases),
            total=len(cases),
            failed=tuple(case_id for case_id, passed in cases if not passed),
        )
        for key, cases in outcomes.items()
    }


def error_rates(results: Iterable[CaseResult]) -> dict[Key, Tally]:
    """Les erreurs sommées sur la tranche avant d'en faire un taux : celui des mots faux d'une voix."""
    sums: defaultdict[Key, tuple[int, int]] = defaultdict(lambda: (0, 0))
    for result in results:
        for measure, tally in result.tallies.items():
            for key in ((result.case.tranche, measure), (OVERALL, measure)):
                errors, total = sums[key]
                sums[key] = errors + tally.errors, total + tally.total
    return {key: Tally(errors, total) for key, (errors, total) in sums.items()}


def wilson(passed: int, total: int) -> tuple[float, float]:
    """L'intervalle à 95 % d'un taux, en points : juste aussi près de 100 %, où l'approximation normale
    déborde. 26 réussis sur 30 donnent 70,3 à 94,7."""
    rate, spread = passed / total, _NORMAL_QUANTILE**2 / total
    center = (rate + spread / 2) / (1 + spread)
    margin = _NORMAL_QUANTILE * math.sqrt(rate * (1 - rate) / total + spread / (4 * total)) / (1 + spread)
    return round(100 * max(center - margin, 0), 1), round(100 * min(center + margin, 1), 1)


def regressions(current: Mapping[Key, Rate], reference: Mapping[Key, float]) -> list[Regression]:
    return [
        Regression(tranche, measure, reference[tranche, measure], rate.points)
        for (tranche, measure), rate in sorted(current.items())
        if (tranche, measure) in reference
        and rate.total >= MINIMUM_CASES
        and reference[tranche, measure] - rate.points > TOLERANCE_POINTS
    ]


def percentile(values: Sequence[int], fraction: float) -> int:
    """Au rang le plus proche : une latence vraiment observée, jamais une interpolation."""
    ordered = sorted(values)
    return ordered[max(math.ceil(fraction * len(ordered)) - 1, 0)]


def paired_difference(a: Sequence[bool], b: Sequence[bool], *, seed: int = 0) -> Difference:
    """Les mêmes cas, tirés ensemble : la variance qui vient des cas s'annule entre A et B."""
    if len(a) != len(b) or not a:
        raise ValueError("une comparaison appariée demande les mêmes cas, au moins un")
    deltas = [int(after) - int(before) for before, after in zip(a, b, strict=True)]
    draw = random.Random(seed)  # noqa: S311 : un rééchantillonnage, rien de secret
    means = sorted(sum(draw.choices(deltas, k=len(deltas))) / len(deltas) for _ in range(RESAMPLES))
    return Difference(
        points=round(100 * sum(deltas) / len(deltas), 1),
        low=round(100 * means[int(0.025 * RESAMPLES)], 1),
        high=round(100 * means[int(0.975 * RESAMPLES) - 1], 1),
    )
