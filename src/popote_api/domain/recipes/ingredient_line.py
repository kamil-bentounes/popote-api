"""Une ligne d'ingrédient lue telle qu'écrite (plan R8a) : pur, port de `worker/src/ingredient.ts`.

Mesuré sur 475 lignes réelles : 24 % en masse, 9 % en volume, 23 % en mesures de cuisine, 27 % en
compte, 16 % sans aucune quantité. La lecture rend cette structure ; la pesée vient ensuite
(`quantity.weigh`), et une quantité absente reste absente.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Final

from popote_api.domain.recipes.titles import RETAILER_BRAND


class LineShape(StrEnum):
    MASS = "mass"
    VOLUME = "volume"
    MEASURE = "measure"  # cuillère, pincée, verre, gousse, contenant… : pesée par une table
    COUNT = "count"
    NONE = "none"
    SECTION = "section"  # « Pour la pâte : » est un intertitre, pas un ingrédient


class WrittenForm(StrEnum):
    """L'état de l'aliment que la ligne écrit : il dit lequel peser (`food_recognition`)."""

    COOKED = "cooked"
    RAW = "raw"
    DRIED = "dried"
    CONCENTRATED = "concentrated"
    CANNED = "canned"
    DRAINED = "drained"
    PLANT_BASED = "plant_based"


@dataclass(frozen=True, slots=True)
class ParsedLine:
    raw: str
    quantity: Decimal | None  # positive ; `None` quand la ligne n'en écrit pas
    unit: str | None  # normalisée vers les libellés de `unit_conversion` ; `None` sans quantité
    name: str
    shape: LineShape
    preparation: str | None  # « finement hachées », retiré du nom
    forms: frozenset[WrittenForm]  # lues sur toute la ligne, parenthèses et préparation comprises


_VULGAR_FRACTIONS: Final = {
    "½": Decimal("0.5"),
    "⅓": Decimal(1) / 3,
    "⅔": Decimal(2) / 3,
    "¼": Decimal("0.25"),
    "¾": Decimal("0.75"),
    "⅛": Decimal("0.125"),
}
_VULGAR: Final = f"[{''.join(_VULGAR_FRACTIONS)}]"
# `\d` de Python lit aussi les chiffres des autres écritures : une quantité ne s'écrit qu'en chiffres 0-9.
_INTEGER: Final = "[0-9]+"
_DECIMAL: Final = f"{_INTEGER}(?:[.,][0-9]+)?"

# L'ordre compte : « 1 1/2 » et « 1/2 » avant « 1 », sinon « 1/2 oignon » vaut 1. Le nombre entier d'un
# mixte est suivi d'une espace : « 11/2 » est onze demis, pas un et demi.
_LEADING_AMOUNT: Final = re.compile(
    rf"({_INTEGER}\s+{_INTEGER}/{_INTEGER}|{_INTEGER}\s*{_VULGAR}|{_INTEGER}/{_INTEGER}|{_VULGAR}"
    rf"|{_DECIMAL}\s*(?:à|-|ou)\s*{_DECIMAL}|{_DECIMAL})\s*"
)
# « Salade verte, 100 g » : écrite à la main, la quantité suit aussi le nom.
_BEFORE_A_TRAILING_AMOUNT: Final = re.compile(rf"(?<=\S)[\s,;]+(?=[0-9]|{_VULGAR})")
_MIXED: Final = re.compile(rf"({_INTEGER})(?:\s+({_INTEGER})/({_INTEGER})|\s*({_VULGAR}))")
_FRACTION: Final = re.compile(rf"({_INTEGER})/({_INTEGER})")
# « 60 à 70 g », « 150 ou 200 g » : une quantité au choix entre deux.
_RANGE: Final = re.compile(rf"({_DECIMAL})\s*(?:à|-|ou)\s*({_DECIMAL})")
# « 1 boîte 1/2 », « 2 sachets ½ » : la demie s'écrit aussi après l'unité.
_FRACTION_AFTER_UNIT: Final = re.compile(rf"({_INTEGER}/{_INTEGER}|{_VULGAR})(?:\s+|$)")
# Collée d'une liste, la ligne garde sa puce : « - 2 oeufs », « -3 flûtes de rosé », « • 200 g de farine ».
_BULLET: Final = re.compile(r"^[-\u2013\u2014\u2022\u00b7*]\s*")

# « cuillère », « cuiller », « cuil. » : les points se retirent avec ceux de « c. à s. ».
_SPOON: Final = r"cuill?(?:[eè]?re?s?)?"
_MASS: Final = re.compile(r"g|gr|gramm?es?|kg|kilos?|kilogramm?es?|mg", re.IGNORECASE)
_VOLUME: Final = re.compile(r"ml|cl|dl|l|litres?|centilitres?|millilitres?", re.IGNORECASE)
_MEASURE: Final = re.compile(
    # « c.à.s », « c. à s. », « c à soupe », « c-a-soupe » (marmiton) : les points peuvent être partout.
    rf"c[.-]?\s*[àa][.-]?\s*(?:s|c|soupe|caf[ée])\.?|{_SPOON}\.?(?:\s*[àa]\s*(?:soupe|caf[ée]))?"
    r"|c[àa]?[sc]|pinc[ée]es?|poign[ée]es?|verres?|fl[ûu]tes?|bols?|tasses?|sachets?|gousses?|brins?|branches?"
    r"|bouquets?|bottes?|feuilles?|filets?|traits?|noix|noisettes?|tranches?|rondelles?|louches?|doses?"
    r"|briquettes?"
    # jow abrège : « 2 tran. Jambon cru », « 1/4 gou. Ail », « 1/10 bou. Menthe », « 1 pinc. Paprika ».
    r"|(?:tran|gou|bou|pinc)\."
    # Les contenants de `quantity.container_of` : le foyer en dit le poids pour un aliment.
    r"|pots?|bo[îi]tes?|conserves?|paquets?|bouteilles?|bocal|bocaux",
    re.IGNORECASE,
)
_MAX_UNIT_WORDS: Final = 4
# « 1 petit pot de crème », « 1 grosse poignée d'épinards », « 1 bonne pincée de sel » : la taille précise
# l'unité sans la cacher.
_SIZE: Final = re.compile(r"petite?s?|gros|grosses?|grande?s?|bonnes?|belles?|beaux?", re.IGNORECASE)
# « Bouquet garni » nomme l'aliment : ce n'est pas un bouquet de « garni ».
_NAMED_WITH_A_UNIT: Final = re.compile(r"bouquets?\s+garnis?\b", re.IGNORECASE)
# « 3 pièces de poireau », « 1 unité Oignon » se comptent comme « 3 poireaux » : le mot ne pèse rien,
# l'aliment dit son poids.
_PIECES: Final = re.compile(r"^(?:pi[èe]ces?|unit[ée]s?)\s+", re.IGNORECASE)
# « 1 pièce(s) Demi-baguette » est une moitié de baguette, « 1 demi cuillère à café » une demi-cuillère.
_HALF: Final = re.compile(r"^demi[-\s]+(?=\w)", re.IGNORECASE)
# cuisineaz écrit « 2 gousse(s) Ail », « 1 pièce(s) Oignon(s) » : la marque du pluriel n'est pas une
# parenthèse à ôter avec ce qu'elle contient, le mot qui la porte reste.
_PLURAL_MARK: Final = re.compile(r"(?<=\w)\((?:e?s|x)\)", re.IGNORECASE)
_MARKED_WORD: Final = re.compile(r"\S+\((?:e?s|x)\)\s", re.IGNORECASE)
# « une pincée de sel » compte une pincée ; « un peu de sel » ne compte rien : l'article ne se lit qu'avant
# une unité.
_ARTICLE: Final = re.compile(r"une?\s+", re.IGNORECASE)
# « quelques brins de coriandre » ne dit pas combien de brins, mais le brin n'est pas l'aliment.
_SOME: Final = re.compile(r"quelques\s+", re.IGNORECASE)

_TABLESPOON: Final = re.compile(rf"(?:c|{_SPOON})\s*[àa]\s*(?:s|soupe)|c[àa]?s")
_TEASPOON: Final = re.compile(rf"(?:c|{_SPOON})\s*[àa]\s*(?:c|caf[ée])|c[àa]?c")
_UNIT_SPELLINGS: Final = (
    (re.compile(r"gr|gramm?es?"), "g"),
    (re.compile(r"kilos?|kilogramm?es?"), "kg"),
    (re.compile(r"litres?"), "l"),
    (re.compile(r"centilitres?"), "cl"),
    (re.compile(r"millilitres?"), "ml"),
    (re.compile(r"pinc(?:[ée]e?s?)?"), "pincée"),
    (re.compile(r"tran"), "tranche"),
    (re.compile(r"gou"), "gousse"),
    (re.compile(r"bou"), "bouquet"),
    (re.compile(r"poign[ée]e?s?"), "poignée"),
    (re.compile(r"bo[îi]tes?"), "boîte"),
    (re.compile(r"bocal|bocaux"), "bocal"),
    (re.compile(r"fl[ûu]tes?"), "flûte"),
)

# « Pour le glaçage » s'écrit aussi sans deux-points.
_SECTION_OPENING: Final = re.compile(r"pour\s+(?:la|le|les|l['\u2019])\s*\S", re.IGNORECASE)
_SECTION_TITLE: Final = re.compile(r"[^:]{3,40}\s*:\s*")
_DIGIT: Final = re.compile("[0-9]")

# La mesure de ricardo s'écrit entre l'unité et « de » : « 225 g (1 tasse) de beurre ».
_PREPOSITION: Final = re.compile(r"^\s*(?:\([^)]*\)\s*)?(?:de\s+|du\s+|des\s+|d['\u2019]\s*)", re.IGNORECASE)
# L'adjectif de l'unité, pas de l'aliment : « 5 tranches fines de jambon », « 1 c. à café rase de sel ».
_UNIT_ADJECTIVE: Final = re.compile(
    r"^(?:fines?|[ée]paisses?|rases?|bomb[ée]es?)\s+(?=(?:de|du|des)\s|d['\u2019])", re.IGNORECASE
)
# L'adverbe se met avant ou après : « finement hachées », « haché finement » (Ricardo).
_MANNER: Final = r"(?:finement|grossi[èe]rement|l[ée]g[èe]rement|fra[îi]chement)"
_PREPARATION: Final = re.compile(
    rf"\b((?:{_MANNER}\s+)?(?:non\s+)?(?:hach[ée]?e?s?|[ée]minc[ée]e?s?|r[âa]p[ée]e?s?"
    r"|coup[ée]e?s?(?:\s+en\s+(?:(?:fine?s?|petite?s?|gros(?:ses)?)\s+)?\w+)?"
    r"|[ée]pluch[ée]e?s?|pel[ée]e?s?|d[ée]taill[ée]e?s?|[ée]queut[ée]e?s?"
    r"|d[ée]noyaut[ée]e?s?|[ée]goutt[ée]e?s?|lav[ée]e?s?|tamis[ée]e?s?|battue?s?|fondue?s?|ramollie?s?|moulue?s?|ti[èe]de"
    r"|[ée]miett[ée]e?s?|cisel[ée]e?s?|concass[ée]e?s?|effil[ée]e?s?|mond[ée]e?s?|[ée]cal[ée]e?s?|d[ée]soss[ée]e?s?"
    r"|d[ée]graiss[ée]e?s?|filtr[ée]e?s?|[ée]cras[ée]e?s?"
    # D'où vient l'aliment, pas lequel : « pâte feuilletée toute faite », « du commerce », « fait maison ».
    r"|toute?s?\s+(?:faite?s?|pr[êe]te?s?)|du\s+commerce|faite?s?\s+maison"
    # Combien, laissé à la personne : « Sel au goût », « selon le goût Poivre et sel » (Jow).
    r"|(?:selon\s+(?:le|votre)\s+|au\s+)go[uû]t|[àa]\s+volont[ée]"
    r"|frais|fra[îi]che?s?|surgel[ée]e?s?|en\s+(?:d[ée]s|rondelles|lamelles|morceaux|tranches|quartiers)"
    r"|sans\s+(?:la\s+|les\s+)?(?:peau|ar[êe]tes?)"
    # Le calibre et l'élevage : « 4 oeufs moyens extra frais », « 5 belles échalotes », « 6 œufs de plein
    # air ». Devant l'aliment seulement : la « belle de Fontenay » est une pomme de terre, la « poire belle
    # Hélène » un dessert.
    r"|moyen(?:ne)?s?|^(?:belles?|beaux?)(?!\s+de\b)|extra[\s-]+(?:frais|fra[îi]che?s?)|(?:de\s+)?plein\s+air)"
    rf"(?:\s+{_MANNER})?)\b",
    re.IGNORECASE,
)
# CIQUAL nomme « Crème fraîche », « Fromage frais », « steak haché », des tomates concassées et des amandes
# mondées : là, le mot fait partie de l'aliment.
_PART_OF_THE_NAME: Final = (
    (
        re.compile(r"frais|fra[îi]che?s?", re.IGNORECASE),
        re.compile(r"\b(?:cr[èe]mes?|fromages?|ch[èe]vres?|levures?)\s+$", re.IGNORECASE),
    ),
    (
        re.compile(r"hach[ée]e?s?", re.IGNORECASE),
        re.compile(r"\b(?:steaks?|viandes?|b(?:oe|œ)ufs?)\s+$", re.IGNORECASE),
    ),
    (re.compile(r"concass[ée]e?s?", re.IGNORECASE), re.compile(r"\btomates?\s+$", re.IGNORECASE)),
    (re.compile(r"mond[ée]e?s?", re.IGNORECASE), re.compile(r"\bamandes?\s+$", re.IGNORECASE)),
)
_ALTERNATIVE: Final = re.compile(r"\([^)]*\)")  # « (ou 2 rouleaux de pâte) »
# Ce qui suit « ou » est une autre façon de faire : « 1 boîte de pois chiches (ou 200 g secs) » est en boîte,
# « huile d'olive ou beurre » de l'huile d'olive.
_OTHER_WAY: Final = re.compile(r"\bou\b", re.IGNORECASE)
# « 1 boîte de pois chiches (400 g) » : le poids du contenant écrit à côté de lui pèse la ligne.
_CONTAINER_CONTENT: Final = re.compile(rf"\(\s*(?:environ\s+)?({_DECIMAL})\s*([^\s()]+)\s*\)", re.IGNORECASE)
# Ricardo l'écrit après « de » : « 1 paquet de 12 g de morilles », « 1 pot de 680 g ou 540 ml de griottes ».
_CONTAINER_CONTENT_BEFORE_THE_FOOD: Final = re.compile(
    rf"^\s*de\s+({_DECIMAL})\s*(\S+)(?:\s+ou\s+{_DECIMAL}\s*\S+)?\s+(?=(?:de|du|des)\s|d['\u2019])",
    re.IGNORECASE,
)
_CONTAINERS: Final = frozenset({"pot", "boîte", "conserve", "sachet", "paquet", "bouteille", "bocal"})
# « 1 gigot d'agneau de 2,5 kg » : le poids d'une pièce s'écrit aussi après son nom.
_PIECE_WEIGHT_AFTER_THE_NAME: Final = re.compile(
    rf"\s+de\s+(?:environ\s+)?({_DECIMAL})\s*([^\s,;()]+)(?:\s+environ\b)?", re.IGNORECASE
)
_NOT: Final = r"(?<!\bnon )"
_FORMS: Final = tuple(
    (form, re.compile(rf"{_NOT}\b(?:{pattern})\b", re.IGNORECASE))
    for form, pattern in (
        (WrittenForm.COOKED, r"(?:pr[ée])?cuite?s?|bouillie?s?"),
        (WrittenForm.RAW, r"crue?s?"),
        (WrittenForm.DRIED, r"secs?|s[èe]ches?|s[ée]ch[ée]e?s?|d[ée]shydrat[ée]e?s?|lyophilis[ée]e?s?"),
        (WrittenForm.CONCENTRATED, r"concentr[ée]e?s?"),
        (WrittenForm.CANNED, r"conserves?|bo[îi]tes?|appertis[ée]e?s?"),
        (WrittenForm.DRAINED, r"[ée]goutt[ée]e?s?"),
        (WrittenForm.PLANT_BASED, r"v[ée]g[ée]ta(?:le?s?|ux)"),
    )
)
_TRAILING_SEPARATOR: Final = re.compile(r"[,;]\s*$")
# Après une virgule, la ligne dit comment préparer l'aliment (« beurre non salé, froid et coupé en dés ») ; un
# article y nomme la partie qu'on en garde (« 2 citrons, le zeste râpé »), qui reste.
_CLAUSE: Final = re.compile(r",(?!\s*(?:le|la|les)\s|\s*l['\u2019])", re.IGNORECASE)
# La partie de la recette qui reçoit l'aliment : « crème liquide entière pour la mousse », « persil pour
# décorer ».
_DESTINATION: Final = re.compile(
    r"\s+pour\s+(?:(?:la|le|les)\s|l['\u2019]|d[ée]corer\b|servir\b).*$", re.IGNORECASE
)
# Ce qu'on ajoute à part : « 100 g de beurre + une noix pour le moule » est du beurre.
_ADDITION: Final = re.compile(r"\s*\+.*$")
_SPACES: Final = re.compile(r"\s+")
_KILOGRAMS_PER_UNIT: Final = {"kg": Decimal(1), "g": Decimal("0.001"), "mg": Decimal("0.000001")}


def heaviest_kilograms(raws: Iterable[str]) -> Decimal | None:
    """Le poids, en kilos, de la ligne pesée la plus lourde : la pièce qu'une étape cuit « 50 minutes par
    kilo » (« 1 unité chapon (3 kg) ») ; `None` quand aucune ligne n'écrit de masse."""
    return max(
        (
            line.quantity * _KILOGRAMS_PER_UNIT[line.unit]
            for line in map(read_line, raws)
            if line.quantity is not None and line.unit in _KILOGRAMS_PER_UNIT
        ),
        default=None,
    )


def read_line(raw: str) -> ParsedLine:
    text = _BULLET.sub("", _SPACES.sub(" ", raw).strip())
    marked_first_word = _MARKED_WORD.match(text) is not None
    text = _PLURAL_MARK.sub("", text)

    if (_SECTION_OPENING.match(text) or _SECTION_TITLE.fullmatch(text)) and not _DIGIT.search(text):
        return ParsedLine(
            raw, None, None, text.removesuffix(":").strip(), LineShape.SECTION, None, frozenset()
        )

    quantity: Decimal | None = None
    unit: str | None = None
    rest = text
    if leading := _LEADING_AMOUNT.match(text):
        quantity = _amount(leading.group(1))
        rest, unit = _leading_unit(text[leading.end() :])
        if quantity is None:
            unit = None
        elif unit is None:
            rest = _PIECES.sub("", rest)
            if half := _HALF.match(rest):
                quantity = quantity / 2
                rest, unit = _leading_unit(rest[half.end() :])
        else:
            quantity, rest = _with_fraction_after_unit(quantity, rest)
            rest = _without_repeated_unit(rest, unit)
    elif (article := _ARTICLE.match(text)) and (counted := _leading_unit(text[article.end() :]))[1]:
        quantity = Decimal(1)
        rest, unit = counted
    elif marked_first_word:
        # « pincée(s) Sel » : une unité sans nombre ne dit pas combien, mais elle n'est pas l'aliment.
        rest = _leading_unit(text)[0]
    elif (some := _SOME.match(text)) and (uncounted := _leading_unit(text[some.end() :]))[1]:
        rest = uncounted[0]
    elif trailing := _trailing_quantity(text):
        quantity, unit, rest = trailing
    # Pour un contenant ou une pièce, seuls : « 2 boîtes (400 g) » dit-il le poids d'une boîte ou des deux ?
    if quantity == 1 and unit in _CONTAINERS and (content := _container_content(rest)):
        quantity, unit, rest = content
    elif quantity == 1 and unit is None and (weight := _piece_weight(rest)):
        quantity, unit, rest = weight
    if unit is not None:
        rest = _UNIT_ADJECTIVE.sub("", rest, count=1)
    rest = _PREPOSITION.sub("", rest, count=1)

    preparations: list[str] = []

    def set_aside(match: re.Match[str]) -> str:
        for word, food in _PART_OF_THE_NAME:
            if word.fullmatch(match.group()) and food.search(match.string, 0, match.start()):
                return match.group()
        preparations.append(match.group().strip())
        return ""

    name = _PREPARATION.sub(set_aside, rest)
    name = _OTHER_WAY.split(_ALTERNATIVE.sub("", name), maxsplit=1)[0]
    name = _DESTINATION.sub("", RETAILER_BRAND.sub("", _CLAUSE.split(_ADDITION.sub("", name), maxsplit=1)[0]))
    name = _SPACES.sub(" ", _TRAILING_SEPARATOR.sub("", name)).strip()

    return ParsedLine(
        raw=raw,
        quantity=quantity,
        unit=unit,
        name=name or text,
        shape=_shape(quantity, unit),
        preparation=", ".join(preparations) or None,
        forms=_forms(text),
    )


def _trailing_quantity(text: str) -> tuple[Decimal, str, str] | None:
    """La quantité qui finit la ligne, avec son unité, et le nom qui la précède. Sans unité, un nombre après
    le nom en fait partie : « Chocolat noir 70 », « Sauce 5 épices »."""
    for separator in _BEFORE_A_TRAILING_AMOUNT.finditer(text):
        amount = _LEADING_AMOUNT.match(text, separator.end())
        if amount is None or (quantity := _amount(amount.group(1))) is None:
            continue
        rest, unit = _leading_unit(text[amount.end() :])
        if unit is not None and not rest:
            return quantity, unit, text[: separator.start()]
    return None


def _with_fraction_after_unit(quantity: Decimal, rest: str) -> tuple[Decimal, str]:
    """« 1 boîte 1/2 de petits pois » : une boîte et demie. Seule une fraction sous un complète un nombre
    entier ; autrement, la ligne reste telle qu'elle est écrite."""
    fraction = _FRACTION_AFTER_UNIT.match(rest)
    if fraction is None or quantity != quantity.to_integral_value():
        return quantity, rest
    part = _amount(fraction.group(1))
    if part is None or part >= 1:
        return quantity, rest
    return quantity + part, rest[fraction.end() :]


def _without_repeated_unit(rest: str, unit: str) -> str:
    """« 1 gousse(s) Gousse(s) d'ail » : l'unité redite devant l'aliment n'en fait pas partie."""
    again, repeated = _leading_unit(rest)
    return again if repeated == unit and _PREPOSITION.match(again) else rest


def _container_content(rest: str) -> tuple[Decimal, str, str] | None:
    """Le poids ou le volume d'un contenant, et le reste sans lui quand il précède l'aliment ; entre
    parenthèses, jamais une autre façon (« ou… »)."""
    if (before := _CONTAINER_CONTENT_BEFORE_THE_FOOD.match(rest)) and (
        measured := _measured(*before.groups())
    ):
        return *measured, rest[before.end() :]
    for content in _CONTAINER_CONTENT.finditer(rest):
        if measured := _measured(*content.groups()):
            return *measured, rest
    return None


def _piece_weight(rest: str) -> tuple[Decimal, str, str] | None:
    """Le poids écrit d'une seule pièce (« 1 chapon (3 kg) »), et le reste sans lui quand il suit le nom ;
    un volume ne pèse pas une pièce."""
    for content in _CONTAINER_CONTENT.finditer(rest):
        if (measured := _measured(*content.groups())) and _MASS.fullmatch(measured[1]):
            return *measured, rest
    for after in _PIECE_WEIGHT_AFTER_THE_NAME.finditer(rest):
        if (measured := _measured(*after.groups())) and _MASS.fullmatch(measured[1]):
            return *measured, rest[: after.start()] + rest[after.end() :]
    return None


def _measured(amount: str, written: str) -> tuple[Decimal, str] | None:
    quantity = _amount(amount)
    if quantity is None or not (_MASS.fullmatch(written) or _VOLUME.fullmatch(written)):
        return None
    return quantity, _normalized_unit(written)


def _forms(text: str) -> frozenset[WrittenForm]:
    written = _OTHER_WAY.split(text, maxsplit=1)[0]
    return frozenset(form for form, pattern in _FORMS if pattern.search(written))


def _amount(token: str) -> Decimal | None:
    """`None` pour une quantité nulle ou une division par zéro : la pesée refuse une quantité non positive."""
    text = token.replace(",", ".")
    value: Decimal | None
    if text in _VULGAR_FRACTIONS:
        value = _VULGAR_FRACTIONS[text]
    elif mixed := _MIXED.fullmatch(text):
        whole, numerator, denominator, vulgar = mixed.groups()
        part = _VULGAR_FRACTIONS[vulgar] if vulgar else _ratio(numerator, denominator)
        value = None if part is None else Decimal(whole) + part
    elif fraction := _FRACTION.fullmatch(text):
        value = _ratio(*fraction.groups())
    elif interval := _RANGE.fullmatch(text):
        # « 60 à 70 g » : le milieu de l'intervalle.
        value = (Decimal(interval.group(1)) + Decimal(interval.group(2))) / 2
    else:
        value = Decimal(text)
    return value if value is not None and value > 0 else None


def _ratio(numerator: str, denominator: str) -> Decimal | None:
    return None if int(denominator) == 0 else Decimal(numerator) / Decimal(denominator)


def _leading_unit(rest: str) -> tuple[str, str | None]:
    """L'unité connue en tête du reste, la plus longue d'abord : « c. à soupe » avant « c »."""
    words = rest.split()
    sized = 1 if len(words) > 1 and _SIZE.fullmatch(words[0]) else 0
    if _NAMED_WITH_A_UNIT.match(" ".join(words[sized:])):
        return rest, None
    for count in range(min(_MAX_UNIT_WORDS, len(words) - sized), 0, -1):
        candidate = " ".join(words[sized : sized + count]).rstrip(",;")
        if _MASS.fullmatch(candidate) or _VOLUME.fullmatch(candidate) or _MEASURE.fullmatch(candidate):
            return " ".join(words[sized + count :]), _normalized_unit(candidate)
    return rest, None


def _normalized_unit(written: str) -> str:
    # Les points retirés, « c. à s. » devient « c à s » et « c. à soupe » « c à soupe » ; « c-a-soupe » aussi.
    unit = written.lower().replace(".", "").replace("-", " ").strip()
    if _TABLESPOON.fullmatch(unit):
        return "c. à soupe"
    if _TEASPOON.fullmatch(unit):
        return "c. à café"
    for spelling, label in _UNIT_SPELLINGS:
        if spelling.fullmatch(unit):
            return label
    return unit.removesuffix("s")


def _shape(quantity: Decimal | None, unit: str | None) -> LineShape:
    if quantity is None:
        return LineShape.NONE
    if unit is None:
        return LineShape.COUNT
    if _MASS.fullmatch(unit):
        return LineShape.MASS
    if _VOLUME.fullmatch(unit):
        return LineShape.VOLUME
    return LineShape.MEASURE
