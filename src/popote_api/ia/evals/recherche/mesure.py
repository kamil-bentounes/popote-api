"""La mesure : chaque demande du jeu passe par chaque méthode, et la règle du plan (I23) choisit.

Un cas du jeu ne nomme pas une recette (le jeu est versionné, le catalogue ne l'est pas) : il donne des
termes de titre. Une recette du catalogue est une bonne réponse quand son titre porte l'un d'eux, en mot
entier, et que ni son titre ni ses ingrédients ne portent un des termes exclus (« sans viande »). Un cas sans
bonne réponse dans le catalogue ne mesure rien : il rend la décision impossible jusqu'à une nouvelle version
du jeu.
"""

import re
import statistics
import time
import unicodedata
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from popote_api.ia.evals.jeux import Case
from popote_api.ia.evals.recherche.corpus import Recipe

TOP: Final = 3
REQUIRED_TOP_RATE: Final = 0.95


class Method(StrEnum):
    """Dans l'ordre de leur coût : le texte intégral est déjà en base ; les vecteurs demandent une
    extension, une colonne, un index et un appel payant par demande ; la fusion, tout cela et le texte."""

    FULL_TEXT = "texte_integral"
    VECTORS = "vecteurs"
    FUSION = "fusion"


type Search = Callable[[str], Awaitable[Sequence[str]]]


@dataclass(frozen=True)
class SearchCase:
    id: str
    tranche: str
    request: str
    terms: tuple[str, ...]
    excluded: tuple[str, ...] = ()


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    demande: str = Field(min_length=1)


class _Expected(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    titres: tuple[str, ...] = Field(min_length=1)
    exclus: tuple[str, ...] = ()


def search_case(case: Case) -> SearchCase:
    try:
        entry = _Input.model_validate(case.entree)
        expected = _Expected.model_validate(case.attendu)
    except ValidationError as error:
        raise ValueError(
            f"{case.id} : une demande, au moins un terme de titre attendu, et rien d'autre"
        ) from error
    return SearchCase(
        id=case.id,
        tranche=case.tranche,
        request=entry.demande,
        terms=expected.titres,
        excluded=expected.exclus,
    )


# Les ligatures que la décomposition Unicode laisse entières.
_LIGATURES: Final = str.maketrans({"œ": "oe", "æ": "ae"})


def _comparable(text: str) -> str:
    unaccented = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", unaccented.casefold().translate(_LIGATURES)))


def _patterns(terms: Iterable[str]) -> list[re.Pattern[str]]:
    return [re.compile(rf"\b{re.escape(_comparable(term))}\b") for term in terms]


def targets(case: SearchCase, corpus: Iterable[Recipe]) -> frozenset[str]:
    wanted, excluded = _patterns(case.terms), _patterns(case.excluded)
    return frozenset(
        recipe.id
        for recipe in corpus
        if any(pattern.search(_comparable(recipe.title)) for pattern in wanted)
        and not any(
            pattern.search(_comparable(" ".join((recipe.title, *recipe.ingredients)))) for pattern in excluded
        )
    )


@dataclass(frozen=True)
class Answer:
    ranking: tuple[str, ...]
    seconds: float


@dataclass(frozen=True)
class MethodScore:
    top_three: float
    missed: tuple[str, ...]
    wrongly_empty: tuple[str, ...]
    median_ms: float
    slowest_ms: float

    @property
    def passes(self) -> bool:
        return self.top_three >= REQUIRED_TOP_RATE and not self.wrongly_empty


def score(wanted: Mapping[str, frozenset[str]], answers: Mapping[str, Answer]) -> MethodScore:
    missed = tuple(case for case, good in wanted.items() if good.isdisjoint(answers[case].ranking[:TOP]))
    milliseconds = [answers[case].seconds * 1000 for case in wanted]
    return MethodScore(
        top_three=(len(wanted) - len(missed)) / len(wanted),
        missed=missed,
        wrongly_empty=tuple(case for case in wanted if not answers[case].ranking),
        median_ms=statistics.median(milliseconds),
        slowest_ms=max(milliseconds),
    )


def decide(scores: Mapping[Method, MethodScore], untargeted: Sequence[str]) -> Method | None:
    """La moins coûteuse qui met la bonne recette dans les 3 premières 95 fois sur 100 et ne dit jamais « rien
    trouvé » à tort ; aucune si un cas du jeu n'a pas de bonne réponse dans le catalogue."""
    if untargeted:
        return None
    return next((method for method in Method if method in scores and scores[method].passes), None)


@dataclass(frozen=True)
class Measurement:
    untargeted: tuple[str, ...]
    scores: Mapping[Method, MethodScore]
    adopted: Method | None


async def measure(
    cases: Sequence[SearchCase], corpus: Sequence[Recipe], searches: Mapping[Method, Search]
) -> Measurement:
    wanted = {case.id: targets(case, corpus) for case in cases}
    untargeted = tuple(case for case, good in wanted.items() if not good)
    measured = [case for case in cases if wanted[case.id]]
    if not measured:
        return Measurement(untargeted=untargeted, scores={}, adopted=None)
    answers: dict[Method, dict[str, Answer]] = {method: {} for method in searches}
    for case in measured:
        for method, search in searches.items():
            started = time.perf_counter()
            ranking = tuple(await search(case.request))
            answers[method][case.id] = Answer(ranking=ranking, seconds=time.perf_counter() - started)
    scores = {
        method: score({case.id: wanted[case.id] for case in measured}, answers[method]) for method in searches
    }
    return Measurement(untargeted=untargeted, scores=scores, adopted=decide(scores, untargeted))
