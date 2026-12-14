"""La dictée évaluée (plan des évaluations, § 3 et § 7, I14 étendue) : le taux d'erreur de mots après
normalisation, et l'exactitude des aliments et des quantités.

Deux écritures d'une même phrase dite ne font pas d'erreur : la normalisation ramène la casse, les accents, la
ponctuation, les nombres (« deux cent cinquante », « 250 », « 1 200 », « 1,5 », « une demie ») et leurs unités
(« grammes », « g ») à une seule forme. Les hésitations (« euh ») ne sont pas des mots de la phrase : la
personne ne veut pas les dicter, le modèle a le droit de les taire.
"""

import re
import unicodedata
from decimal import Decimal
from fractions import Fraction
from typing import Final

from pydantic import BaseModel, ConfigDict, Field

from popote_api.ia.adaptateurs.base import Call, Message, ModelClient, Reply, TranscriptionCall, reply
from popote_api.ia.evals.jeux import Case, Media
from popote_api.ia.evals.sujets import Judged, Tally
from popote_api.ia.retenue_chiffres import spoken_numbers
from popote_api.ia.transcription import WAV_MIME_TYPE, read_dictation

TASK: Final = "transcrire"
_HESITATIONS: Final = frozenset({"euh", "heu", "hum", "hmm"})
_ARTICLES: Final = frozenset({"un", "une"})
_UNITS: Final = {
    **dict.fromkeys(("g", "gr", "gramme", "grammes"), "g"),
    **dict.fromkeys(("kg", "kilo", "kilos", "kilogramme", "kilogrammes"), "kg"),
    **dict.fromkeys(("mg", "milligramme", "milligrammes"), "mg"),
    **dict.fromkeys(("microgramme", "microgrammes"), "ug"),
    **dict.fromkeys(("l", "litre", "litres"), "l"),
    **dict.fromkeys(("cl", "centilitre", "centilitres"), "cl"),
    **dict.fromkeys(("ml", "millilitre", "millilitres"), "ml"),
    **dict.fromkeys(("dl", "decilitre", "decilitres"), "dl"),
    # « calories » se dit pour les kilocalories d'une étiquette.
    **dict.fromkeys(("kcal", "cal", "calorie", "calories", "kilocalorie", "kilocalories"), "kcal"),
    **dict.fromkeys(("euro", "euros"), "eur"),
    **dict.fromkeys(("min", "minute", "minutes"), "min"),
    **dict.fromkeys(("h", "heure", "heures"), "h"),
}
# Le symbole s'écrit, le mot se dit : les deux deviennent le mot avant la lecture des nombres.
_SYMBOLS: Final = {"%": " pour cent ", "€": " euros ", "µg": " microgrammes "}
_CANONICAL_UNITS: Final = frozenset(_UNITS.values())
_LIGATURES: Final = str.maketrans({"œ": "oe", "Œ": "oe", "æ": "ae", "Æ": "ae"})
_WORD: Final = re.compile(r"[a-z0-9]+")


def normalize(text: str) -> list[str]:
    """Les mots de `text` sous leur forme comparable ; un nombre est un seul mot, sa valeur."""
    for symbol, word in _SYMBOLS.items():
        text = text.replace(symbol, word)
    words: list[str] = []
    numbers: set[int] = set()
    position = 0
    for start, end, value in spoken_numbers(text):
        words.extend(_words(text[position:start]))
        numbers.add(len(words))
        words.append(_value(value))
        # Le lecteur joint au nombre l'unité qui le suit : elle reste un mot.
        if (spoken := _words(text[start:end]))[-1] in _CANONICAL_UNITS and len(spoken) > 1:
            words.append(spoken[-1])
        position = end
    words.extend(_words(text[position:]))
    return _without_articles(words, numbers)


def word_errors(said: str, heard: str) -> Tally:
    """Les mots à substituer, insérer ou retirer pour passer de la phrase dite à celle entendue."""
    reference, hypothesis = normalize(said), normalize(heard)
    previous = list(range(len(hypothesis) + 1))
    for row, expected in enumerate(reference, start=1):
        current = [row]
        for column, found in enumerate(hypothesis, start=1):
            current.append(
                min(previous[column] + 1, current[column - 1] + 1, previous[column - 1] + (expected != found))
            )
        previous = current
    return Tally(errors=previous[-1], total=len(reference))


def _words(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", text.translate(_LIGATURES).casefold())
    plain = "".join(character for character in folded if not unicodedata.combining(character))
    return [_UNITS.get(word, word) for word in _WORD.findall(plain) if word not in _HESITATIONS]


def _value(value: Fraction) -> str:
    """Au plus court et sans arrondi : « 0.5 », « 1200 », « 1/3 » pour une fraction sans écriture décimale."""
    if value.denominator == 1:
        return str(value.numerator)
    remainder = value.denominator
    for prime in (2, 5):
        while remainder % prime == 0:
            remainder //= prime
    if remainder != 1:
        return f"{value.numerator}/{value.denominator}"
    return format((Decimal(value.numerator) / Decimal(value.denominator)).normalize(), "f")


def _without_articles(words: list[str], numbers: set[int]) -> list[str]:
    """« un kilo » se dit, « 1 kg » s'écrit : l'article devant une unité est le nombre 1 ; devant un nombre
    (« une demie »), il ne s'écrit pas en chiffres et disparaît."""
    kept = []
    for index, word in enumerate(words):
        if word in _ARTICLES and index + 1 in numbers:
            continue
        following = words[index + 1] if index + 1 < len(words) else None
        kept.append("1" if word in _ARTICLES and following in _CANONICAL_UNITS else word)
    return kept


def _contains(words: list[str], part: list[str]) -> bool:
    return any(words[start : start + len(part)] == part for start in range(len(words) - len(part) + 1))


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class _DictationInput(_Closed):
    # Les mots du foyer que le modèle doit savoir entendre, comme la route de dictée les envoie.
    vocabulaire: tuple[str, ...] = ()


class _Element(_Closed):
    aliment: str = Field(min_length=1)
    quantite: str | None = None


class _DictationExpected(_Closed):
    texte: str = Field(min_length=1)
    elements: tuple[_Element, ...] = ()


class Dictation:
    """Ce que la route de dictée envoie : le son, tel quel, et le vocabulaire du foyer ; le texte rendu est
    jugé contre la phrase écrite avant la synthèse."""

    task = TASK
    # La transcription n'envoie aucun prompt : il n'y a pas de version à comparer.
    prompt = 0
    max_calls = 1

    def __init__(self, media: Media, max_seconds: float, prompt: int | None = None) -> None:
        if prompt is not None:
            raise LookupError("la dictée n'envoie aucun prompt : rien à comparer")
        self._media = media
        self._max_seconds = max_seconds

    def check(self, case: Case) -> None:
        _DictationInput.model_validate(case.entree)
        expected = _DictationExpected.model_validate(case.attendu)
        said = normalize(expected.texte)
        if not said:
            raise ValueError("une phrase dite sans un mot")
        if not all(_found(element, said) for element in expected.elements):
            raise ValueError("un élément attendu que la phrase dite ne contient pas")
        read_dictation(self._media.read(case), self._max_seconds)

    def system(self, case: Case) -> str:
        return ""

    def messages(self, case: Case) -> tuple[Message, ...]:
        return ()

    def calls_model(self, case: Case) -> bool:
        return True

    async def judge(self, client: ModelClient, call: Call, case: Case) -> Judged:
        given = _DictationInput.model_validate(case.entree)
        expected = _DictationExpected.model_validate(case.attendu)
        result = await client.transcribe(
            TranscriptionCall(
                call.link, self._media.read(case), WAV_MIME_TYPE, call.timeout_seconds, given.vocabulaire
            )
        )
        heard = normalize(result.text)
        return Judged(
            {"elements": all(_found(element, heard) for element in expected.elements)},
            result.usage,
            {"mots": word_errors(expected.texte, result.text)},
        )

    def ideal(self, case: Case) -> tuple[Reply, ...]:
        return (reply(_DictationExpected.model_validate(case.attendu).texte),)


def _found(element: _Element, words: list[str]) -> bool:
    """L'aliment et sa quantité, chacun en mots qui se suivent : « 250 g » ne vaut pas « 25 g »."""
    if not _contains(words, normalize(element.aliment)):
        return False
    return element.quantite is None or _contains(words, normalize(element.quantite))
