"""La fusion par rangs réciproques (Cormack, Clarke et Büttcher, 2009) : une recette gagne 1 / (k + rang)
dans chaque classement où elle paraît. Elle ne lit que les rangs : les scores du texte intégral et du cosinus,
qui ne se comparent pas, n'y entrent pas."""

from collections.abc import Sequence
from typing import Final

# La valeur de l'article : elle amortit l'avance des tout premiers rangs d'un seul classement.
RANK_DAMPING: Final = 60


def fuse(rankings: Sequence[Sequence[str]]) -> list[str]:
    scores: dict[str, float] = {}
    for ranking in rankings:
        for rank, recipe in enumerate(ranking, start=1):
            scores[recipe] = scores.get(recipe, 0.0) + 1 / (RANK_DAMPING + rank)
    return sorted(scores, key=lambda recipe: (-scores[recipe], recipe))
