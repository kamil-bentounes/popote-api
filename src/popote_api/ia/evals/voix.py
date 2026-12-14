"""Le choix de la voix de Popote (plan 0.6, J3 ; annexe des évaluations, § 3.3) : le filtre automatique des
voix candidates, puis le dépouillement de l'écoute à l'aveugle.

Le filtre fait ré-écouter chaque phrase dite par deux modèles de dictée. Une phrase garde la meilleure des
deux écoutes : une erreur d'un seul auditeur est la sienne, pas celle de la voix. Une voix passe si, sur les
phrases du jeu `voix`, le taux d'erreur de mots reste sous 3 %, chaque nombre est entendu avec son unité et
aucune phrase n'est coupée ni restée sans écoute.

L'écoute départage ce que le filtre laisse passer : chaque personne du foyer choisit, phrase par phrase, la
voix qu'elle préfère ; sa voix est celle qu'elle a choisie le plus souvent (à égalité, aucune). La voix
retenue est celle des deux personnes ; sinon, ou si c'est celle de l'appareil, la voix de l'appareil reste.
"""

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from fractions import Fraction
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from popote_api.ia.evals.audio import CANONICAL_UNITS, normalize, word_errors
from popote_api.ia.evals.jeux import DatasetError, Identifier, load_dataset
from popote_api.ia.evals.sujets import Tally
from popote_api.ia.llm_config import PrebuiltVoice

MAX_WORD_ERROR_RATE: Final = Fraction(3, 100)
BALLOT_MARK: Final = "POPOTE-ECOUTE v1 "
_NUMBER: Final = re.compile(r"\d+(?:\.\d+)?(?:/\d+)?")

# Un code tiré au hasard : il nomme un tirage ou un candidat sans rien dire de la voix.
type Code = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{6,16}$")]


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _PhraseInput(_Closed):
    texte: str = Field(min_length=1)


class _PhraseExpected(_Closed):
    # Chaque nombre de la phrase, avec son unité s'il en a une : ce que la voix doit dire juste.
    nombres: tuple[str, ...]


@dataclass(frozen=True)
class Phrase:
    id: str
    text: str


def quantities(text: str) -> list[tuple[str, ...]]:
    """Les nombres de `text`, chacun avec l'unité qui le suit : « 250 g » ne vaut ni « 25 g » ni « 250 l »."""
    words = normalize(text)
    found: list[tuple[str, ...]] = []
    for index, word in enumerate(words):
        if _NUMBER.fullmatch(word):
            following = words[index + 1] if index + 1 < len(words) else None
            found.append((word, following) if following in CANONICAL_UNITS else (word,))
    return found


def load_phrases(path: Path) -> tuple[Phrase, ...]:
    """Les phrases du jeu ; chacune doit porter exactement les nombres que son cas écrit."""
    phrases = []
    for case in load_dataset(path).cases:
        try:
            text = _PhraseInput.model_validate(case.entree).texte
            written = _PhraseExpected.model_validate(case.attendu).nombres
        except ValidationError as error:
            raise DatasetError(f"{case.id} : {error.error_count()} champ(s) invalide(s)") from error
        if Counter(quantities(text)) != Counter(
            quantity for item in written for quantity in quantities(item)
        ):
            raise DatasetError(f"{case.id} : les nombres écrits ne sont pas ceux de la phrase")
        phrases.append(Phrase(case.id, text))
    return tuple(phrases)


@dataclass(frozen=True)
class PhraseVerdict:
    phrase: str
    words: Tally
    quantities: bool
    # La synthèse a échoué ou n'a rendu aucun son.
    cut: bool = False
    # Aucun des deux auditeurs n'a rendu de texte : la phrase n'est pas jugée, elle ne passe pas.
    unheard: bool = False

    @property
    def passes(self) -> bool:
        return self.quantities and not self.cut and not self.unheard


def hear_phrase(phrase: Phrase, heard: Sequence[str] | None) -> PhraseVerdict:
    """Juge une phrase sur ce que chaque auditeur en a entendu ; `None` : la voix n'a rien dit."""
    if heard is None or not heard:
        total = len(normalize(phrase.text))
        return PhraseVerdict(
            phrase.id, Tally(total, total), False, cut=heard is None, unheard=heard is not None
        )
    said = Counter(quantities(phrase.text))
    listenings = [
        PhraseVerdict(phrase.id, word_errors(phrase.text, text), not said - Counter(quantities(text)))
        for text in heard
    ]
    return min(listenings, key=lambda verdict: (not verdict.quantities, verdict.words.errors))


@dataclass(frozen=True)
class VoiceVerdict:
    link: str
    voice: PrebuiltVoice
    phrases: tuple[PhraseVerdict, ...]

    @property
    def word_error_rate(self) -> Fraction:
        total = sum(verdict.words.total for verdict in self.phrases)
        return (
            Fraction(sum(verdict.words.errors for verdict in self.phrases), total) if total else Fraction(1)
        )

    @property
    def passes(self) -> bool:
        return (
            bool(self.phrases)
            and all(verdict.passes for verdict in self.phrases)
            and self.word_error_rate <= MAX_WORD_ERROR_RATE
        )


def ranked(verdicts: Sequence[VoiceVerdict]) -> list[VoiceVerdict]:
    """Les voix qui passent, de la plus juste à la moins juste ; à égalité, par nom."""
    return sorted(
        (verdict for verdict in verdicts if verdict.passes),
        key=lambda verdict: (verdict.word_error_rate, verdict.voice),
    )


class Listener(StrEnum):
    OWNER = "proprietaire"
    SECOND = "seconde_personne"


class Platform(StrEnum):
    IOS = "ios"
    ANDROID = "android"
    OTHER = "autre"


class Ballot(_Closed):
    """Ce qu'une personne copie depuis la page, une fois toutes les phrases écoutées."""

    version: Literal[1]
    tirage: Code
    auditeur: Listener
    plateforme: Platform
    # Pour chaque phrase, le code du candidat préféré.
    choix: dict[Identifier, Code]


class Spoken(_Closed):
    link: str
    voice: PrebuiltVoice


class Key(_Closed):
    """Ce que chaque code désigne ; elle ne se publie jamais avec la page. `None` : la voix de l'appareil."""

    tirage: Code
    phrases: tuple[Identifier, ...]
    candidats: dict[Code, Spoken | None]


class BallotError(ValueError):
    pass


def read_ballots(text: str) -> list[Ballot]:
    """Les blocs copiés depuis la page, où qu'ils soient dans le texte collé (un message, un courriel)."""
    ballots = []
    for line in text.splitlines():
        _, mark, content = line.partition(BALLOT_MARK)
        if mark:
            try:
                ballots.append(Ballot.model_validate_json(content))
            except ValidationError as error:
                raise BallotError(f"un bloc illisible : {error.error_count()} erreur(s)") from error
    return ballots


@dataclass(frozen=True)
class Outcome:
    # Le code que chaque personne a préféré, `None` à égalité ; une personne absente n'a pas écouté.
    favorites: Mapping[Listener, Code | None]
    ballots: Mapping[Listener, Ballot]
    # `None` : la voix de l'appareil reste.
    retained: Spoken | None


def tally(key: Key, ballots: Sequence[Ballot]) -> Outcome:
    by_listener: dict[Listener, Ballot] = {}
    for ballot in ballots:
        if ballot.tirage != key.tirage:
            raise BallotError("un bloc d'un autre tirage de la page")
        if ballot.auditeur in by_listener:
            raise BallotError(f"deux blocs pour {ballot.auditeur.value} : n'en garder qu'un")
        if set(ballot.choix) != set(key.phrases):
            raise BallotError(f"le bloc de {ballot.auditeur.value} ne répond pas à chaque phrase")
        if unknown := set(ballot.choix.values()) - set(key.candidats):
            raise BallotError(f"un candidat inconnu de la clé : {sorted(unknown)}")
        by_listener[ballot.auditeur] = ballot
    favorites = {listener: _favorite(ballot) for listener, ballot in by_listener.items()}
    agreed = set(favorites.values())
    retained = None
    if favorites.keys() == set(Listener) and len(agreed) == 1 and (code := agreed.pop()) is not None:
        retained = key.candidats[code]
    return Outcome(favorites, by_listener, retained)


def _favorite(ballot: Ballot) -> Code | None:
    (first, first_count), *rest = Counter(ballot.choix.values()).most_common(2)
    return None if rest and rest[0][1] == first_count else first
