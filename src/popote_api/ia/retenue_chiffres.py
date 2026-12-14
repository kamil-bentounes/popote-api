"""La retenue des chiffres (plan 0.5 IA, I18 ; annexe des évaluations § 4) : un nombre que le modèle écrit
n'est montré que s'il appartient à l'ensemble des nombres que le tour lui a donnés (le contexte du foyer, le
message de la personne, la date, les résultats des outils, ceux de `calculer` compris). Un autre est remplacé,
avec son unité, par `WITHHELD`.

Le contrôle se fait dans le flux : `NumberGuard.feed` rend tout de suite le texte décidé et ne retient que ce
qui pourrait encore devenir un nombre (« 1 » attend de savoir s'il devient « 1 980 » ou « 1,5 », « deux »
s'il devient « deux cents »). Les nombres se comparent en valeur exacte, quelle que soit leur écriture :
chiffres groupés par espaces, virgule ou point, ordinal (« 1er »), toutes lettres de « zéro » à
« neuf cent quatre-vingt-dix-neuf mille… », « dizaine », « douzaine », « vingtaine », « centaine »,
« demi », « moitié », « tiers », « quart ». « Un » et « une » seuls restent des articles. Un marqueur de
prénom (`⟦n1⟧`, `⟦autre⟧`) est opaque : ni lu comme un nombre, ni coupé.

Ce que cela garantit : un nombre affiché a été lu. Qu'il se rapporte au bon objet se mesure par le jeu
`repondre`.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from typing import Final

WITHHELD: Final = "(je te l'affiche)"

# Ce qui groupe les milliers : « 1 980 », « 1\u00a0980 », « 1\u202f980 ».
_SPACES: Final = frozenset(" \u00a0\u202f")
_TOKEN = re.compile(
    r"(?P<marker>⟦(?:n\d{1,3}|autre)⟧)|(?P<word>[^\W\d_]+)|(?P<digits>\d+)|(?P<space>\s+)|(?P<other>.)",
    re.DOTALL,
)
# Le début d'un marqueur coupé par le flux : il attend sa fin, son numéro n'est pas un nombre.
_OPEN_MARKER = re.compile(r"⟦(?:n\d{0,3}|a(?:u(?:t(?:re?)?)?)?)?\Z")
_MARKER = re.compile(r"⟦(?:n\d{1,3}|autre)⟧")
# Ce qu'une source écrit en JSON (« 12.48 », « 2026-11-20 ») : chaque suite de chiffres compte aussi seule.
_PLAIN_NUMBER = re.compile(r"\d+(?:\.\d+)?")

_SMALL: Final = (
    "zéro",
    "un",
    "deux",
    "trois",
    "quatre",
    "cinq",
    "six",
    "sept",
    "huit",
    "neuf",
    "dix",
    "onze",
    "douze",
    "treize",
    "quatorze",
    "quinze",
    "seize",
)
_TENS: Final = {2: "vingt", 3: "trente", 4: "quarante", 5: "cinquante", 6: "soixante"}
_CARDINALS: Final = {
    **{word: value for value, word in enumerate(_SMALL)},
    **{word: tens * 10 for tens, word in _TENS.items()},
    "zero": 0,
    "une": 1,
    "vingts": 20,
    "cent": 100,
    "cents": 100,
    "mille": 1000,
}
# Le singulier de chaque mot, pour comparer une écriture à l'orthographe de sa valeur.
_SINGULAR: Final = {"zero": "zéro", "une": "un", "vingts": "vingt", "cents": "cent"}
_NOUNS: Final = {
    **dict.fromkeys(("demi", "demie", "demis", "demies", "moitié", "moitiés"), Fraction(1, 2)),
    "tiers": Fraction(1, 3),
    **dict.fromkeys(("quart", "quarts"), Fraction(1, 4)),
    **dict.fromkeys(("dizaine", "dizaines"), Fraction(10)),
    **dict.fromkeys(("douzaine", "douzaines"), Fraction(12)),
    **dict.fromkeys(("vingtaine", "vingtaines"), Fraction(20)),
    **dict.fromkeys(("centaine", "centaines"), Fraction(100)),
}
# Ce qui ne commence pas un nombre écrit en lettres : « un » et « une » seuls sont des articles.
_JOINERS: Final = frozenset({"et", "un", "une"})
_RUN_WORDS: Final = frozenset({*_CARDINALS, "et"})
_ORDINALS: Final = frozenset({"er", "re", "e", "è", "ème", "eme", "ᵉ"})
_UNITS: Final = frozenset(
    {
        "%",
        "€",
        "kcal",
        "cal",
        "calorie",
        "calories",
        "g",
        "gramme",
        "grammes",
        "kg",
        "kilo",
        "kilos",
        "mg",
        "µg",
        "l",
        "litre",
        "litres",
        "ml",
        "cl",
        "dl",
        "h",
        "heure",
        "heures",
        "min",
        "minute",
        "minutes",
        "euro",
        "euros",
    }
)
_PREFIXES: Final = frozenset(word[:end] for word in (*_CARDINALS, *_NOUNS) for end in range(1, len(word) + 1))
_MAX_WRITTEN: Final = 999_999


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str
    text: str
    start: int
    end: int


@dataclass(frozen=True, slots=True)
class _Number:
    start: int
    end: int
    value: Fraction


class _Undecided(Exception):
    """Le texte lu ne suffit pas : la suite du flux peut encore changer ce nombre."""


def _below_hundred(value: int) -> list[str]:
    if value <= 16:
        return [_SMALL[value]]
    tens, unit = divmod(value, 10)
    if tens == 1:
        return ["dix", _SMALL[unit]]
    if tens in (7, 9):
        head = ["soixante"] if tens == 7 else ["quatre", "vingt"]
        return [*head, "et", "onze"] if value == 71 else [*head, *_below_hundred(10 + unit)]
    head = ["quatre", "vingt"] if tens == 8 else [_TENS[tens]]
    if unit == 0:
        return head
    return [*head, "et", "un"] if unit == 1 and tens != 8 else [*head, _SMALL[unit]]


def _below_thousand(value: int) -> list[str]:
    hundreds, rest = divmod(value, 100)
    words = [] if hundreds == 0 else ["cent"] if hundreds == 1 else [_SMALL[hundreds], "cent"]
    return [*words, *_below_hundred(rest)] if rest else words


def _spelled(value: int) -> list[str]:
    """L'orthographe d'un nombre, au singulier, sans trait d'union : « quatre vingt dix sept »."""
    if value == 0:
        return ["zéro"]
    thousands, rest = divmod(value, 1000)
    words = [] if thousands == 0 else ["mille"] if thousands == 1 else [*_below_thousand(thousands), "mille"]
    return [*words, *_below_thousand(rest)] if rest else words


def _written_value(words: list[str]) -> int | None:
    """La valeur de mots qui forment un seul nombre, ou rien : « deux trois » en sont deux."""
    total = current = 0
    for word in words:
        if word == "et":
            continue
        value = _CARDINALS[word]
        if value == 1000:
            total, current = total + (current or 1) * 1000, 0
        elif value == 100:
            current = (current or 1) * 100
        elif value == 20 and current % 100 == 4:
            current += 76
        else:
            current += value
    value = total + current
    if value > _MAX_WRITTEN or _spelled(value) != [_SINGULAR.get(word, word) for word in words]:
        return None
    return value


class _Reader:
    """Lit les nombres d'une suite de jetons. `final` : le texte est complet ; sinon, un nombre qui touche
    la fin du texte lève `_Undecided`, car la suite peut encore le prolonger."""

    def __init__(self, tokens: list[_Token], final: bool) -> None:
        self.tokens = tokens
        self.final = final

    def at(self, index: int) -> _Token | None:
        if index >= len(self.tokens):
            if not self.final:
                raise _Undecided
            return None
        token = self.tokens[index]
        # Le dernier jeton d'un texte incomplet peut encore s'allonger : « 1 » en « 19 », « de » en « deux ».
        if index == len(self.tokens) - 1 and not self.final and token.kind in ("word", "digits", "space"):
            raise _Undecided
        return token

    def is_word(self, index: int, words: Iterable[str]) -> bool:
        token = self.at(index)
        return token is not None and token.kind == "word" and token.text.lower() in words

    def is_text(self, index: int, kind: str, texts: Iterable[str]) -> bool:
        token = self.at(index)
        return token is not None and token.kind == kind and token.text in texts

    def number_at(self, index: int) -> tuple[_Number, int] | None:
        """Le nombre qui commence au jeton `index`, et l'indice du jeton qui le suit."""
        token = self.tokens[index]
        if token.kind == "digits":
            return self._digits(index)
        if token.kind == "word":
            word = token.text.lower()
            if word in _NOUNS:
                return self._with_unit(token.start, index + 1, _NOUNS[word])
            if word in _CARDINALS and word not in _JOINERS:
                return self._written(index)
        return None

    def _digits(self, index: int) -> tuple[_Number, int]:
        start = self.tokens[index].start
        digits = self.tokens[index].text
        after = index + 1
        if len(digits) <= 3:
            while self._is_group(after):
                digits += self.tokens[after + 1].text
                after += 2
        value = Fraction(int(digits))
        if self.is_text(after, "other", (",", ".")) and self._is_kind(after + 1, "digits"):
            decimals = self.tokens[after + 1].text
            value += Fraction(int(decimals), 10 ** len(decimals))
            after += 2
        if self.is_word(after, _ORDINALS):
            after += 1
        return self._with_unit(start, after, value)

    def _is_group(self, index: int) -> bool:
        separator = self.at(index)
        if separator is None or separator.kind != "space" or separator.text not in _SPACES:
            return False
        group = self.at(index + 1)
        if group is None or group.kind != "digits":
            return False
        return len(group.text) == 3

    def _is_kind(self, index: int, kind: str) -> bool:
        token = self.at(index)
        return token is not None and token.kind == kind

    def _written(self, index: int) -> tuple[_Number, int]:
        """Les mots d'un nombre en lettres, liés par une espace ou un trait d'union ; le plus long préfixe qui
        forme un seul nombre en est un."""
        words = [index]
        after = index + 1
        while self.is_text(after, "space", (" ",)) or self.is_text(after, "other", ("-",)):
            if not self.is_word(after + 1, _RUN_WORDS):
                break
            words.append(after + 1)
            after += 2
        texts = [self.tokens[word].text.lower() for word in words]
        start = self.tokens[index].start
        for count in range(len(words), 1, -1):
            value = _written_value(texts[:count])
            if value is not None:
                return self._with_unit(start, words[count - 1] + 1, Fraction(value))
        return self._with_unit(start, index + 1, Fraction(_CARDINALS[texts[0]]))

    def _with_unit(self, start: int, after: int, value: Fraction) -> tuple[_Number, int]:
        """Le nombre, et son unité quand elle le suit : elle part avec lui s'il est retiré."""
        unit = after + 1 if self.is_text(after, "space", _SPACES) else after
        token = self.at(unit)
        if token is not None and token.kind in ("word", "other") and token.text.lower() in _UNITS:
            return _Number(start, token.end, value), unit + 1
        return _Number(start, self.tokens[after - 1].end, value), after


def _tokens(text: str) -> list[_Token]:
    tokens = []
    for match in _TOKEN.finditer(text):
        kind = match.lastgroup
        assert kind is not None  # noqa: S101  # chaque alternative est nommée
        tokens.append(_Token(kind, match.group(), match.start(), match.end()))
    return tokens


def _numbers(text: str, final: bool) -> tuple[list[_Number], int]:
    """Les nombres du texte, et la longueur décidée : ce qui suit peut encore changer."""
    if not final and (marker := _OPEN_MARKER.search(text)):
        text = text[: marker.start()]
    tokens = _tokens(text)
    reader = _Reader(tokens, final)
    numbers: list[_Number] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        try:
            found = reader.number_at(index)
        except _Undecided:
            return numbers, token.start
        if found is not None:
            number, index = found
            numbers.append(number)
            continue
        if (
            not final
            and index == len(tokens) - 1
            and token.kind == "word"
            and token.text.lower() in _PREFIXES
        ):
            return numbers, token.start
        index += 1
    return numbers, len(text)


def spoken_numbers(text: str) -> list[tuple[int, int, Fraction]]:
    """Les nombres d'un texte achevé, quelle que soit leur écriture : (début, fin, valeur) ; la fin couvre
    l'unité qui suit le nombre."""
    numbers, _ = _numbers(text, final=True)
    return [(number.start, number.end, number.value) for number in numbers]


def allowed_numbers(sources: Iterable[str]) -> frozenset[Fraction]:
    """Les nombres que le tour a donnés au modèle, sous toutes leurs lectures : « 1 980 » compte pour 1 980,
    1 et 980, « 2026-11-20 » pour 2026, 11 et 20."""
    allowed: set[Fraction] = set()
    for source in sources:
        text = _MARKER.sub(" ", source)
        numbers, _ = _numbers(text, final=True)
        allowed.update(number.value for number in numbers)
        allowed.update(Fraction(match.group()) for match in _PLAIN_NUMBER.finditer(text))
    return frozenset(allowed)


class NumberGuard:
    """Le filtre d'une réponse : `feed` rend ce qui peut déjà s'afficher, `close` le reste. `withdrawn` :
    les nombres retirés."""

    def __init__(self, allowed: frozenset[Fraction]) -> None:
        self.allowed = allowed
        self.withdrawn = 0
        self._pending = ""
        # La suite d'un mot déjà rendu ne commence pas un nombre en lettres : « décent » rendu « dé », puis
        # « cent ».
        self._inside_word = False

    def feed(self, chunk: str) -> str:
        return self._release(chunk, final=False)

    def close(self) -> str:
        return self._release("", final=True)

    def _release(self, chunk: str, final: bool) -> str:
        text = self._pending + chunk
        glued = ""
        if self._inside_word:
            glued = text[: next((at for at, letter in enumerate(text) if not letter.isalpha()), len(text))]
            text = text[len(glued) :]
        numbers, decided = _numbers(text, final)
        pieces = [glued]
        end = 0
        for number in numbers:
            pieces.append(text[end : number.start])
            if number.value in self.allowed:
                pieces.append(text[number.start : number.end])
            else:
                pieces.append(WITHHELD)
                self.withdrawn += 1
            end = number.end
        pieces.append(text[end:decided])
        self._pending = text[decided:]
        released = "".join(pieces)
        if released:
            self._inside_word = released[-1].isalpha() and not self._pending
        return released
