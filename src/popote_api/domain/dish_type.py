"""Le type de plat d'une recette, pour qu'une phrase comme « pas de soupe » écarte des recettes.

Le titre décide d'abord : la forme du plat (soupe, salade, gratin, tarte) l'emporte sur sa cuisine
(curry, mijoté), qui l'emporte sur sa base (pâtes, riz), puis sur le four. Sans règle sur le titre, le début
du nom d'un ingrédient décide : « Vinaigre de riz » n'est pas du riz.
"""

import re
import unicodedata
from collections.abc import Iterable
from enum import StrEnum


class DishType(StrEnum):
    SOUP = "soup"
    SALAD = "salad"
    GRATIN = "gratin"
    PIE = "pie"
    CURRY = "curry"
    STEW = "stew"
    PASTA = "pasta"
    RICE = "rice"
    OVEN_DISH = "oven_dish"
    OTHER = "other"


def _rule(phrases: str) -> re.Pattern[str]:
    """Une des expressions séparées par `|`, en mots entiers, au singulier ou au pluriel (`s` ou `x`)."""
    return re.compile(rf"(?<!\S)(?:{phrases})[sx]?(?!\S)")


_PASTA = _rule(
    "pates|spaghetti|tagliatelle|penne|fusilli|lasagne|macaroni|coquillette|ravioli|gnocchi|linguine|farfalle|nouille"
)
_RICE = _rule("riz|risotto|paella|biryani")

_TITLE_RULES = (
    (DishType.SOUP, _rule("soupe|veloute|potage|bouillon|minestrone|gaspacho|gazpacho|bisque")),
    (DishType.SALAD, _rule("salade|taboule|coleslaw")),
    (DishType.GRATIN, _rule("gratin|gratine|parmentier|moussaka|tartiflette|dauphinois")),
    (DishType.PIE, _rule("tarte|tartelette|quiche|tourte|pissaladiere")),
    (DishType.CURRY, _rule("curry|dal|dahl|masala|korma|tikka|colombo")),
    (
        DishType.STEW,
        _rule(
            "ragout|mijote|blanquette|bourguignon|daube|tajine|tagine|pot au feu|navarin|cassoulet|chili"
            "|goulash|carbonade|fricassee|civet|potee"
        ),
    ),
    (DishType.PASTA, _PASTA),
    (DishType.RICE, _RICE),
    (DishType.OVEN_DISH, _rule("au four|roti|rotie|papillote|en croute")),
)

_INGREDIENT_RULES = (  # sur le début du nom
    (DishType.PIE, _rule("pate brisee|pate feuilletee|pate sablee")),
    (DishType.PASTA, _PASTA),
    (DishType.RICE, _RICE),
)


def _words(text: str) -> str:
    """Le texte en minuscules sans accents, ses mots séparés d'une espace."""
    letters = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", letters.casefold()))


def dish_type(title: str, food_names: Iterable[str]) -> DishType:
    title_words = _words(title)
    for kind, rule in _TITLE_RULES:
        if rule.search(title_words):
            return kind
    names = [_words(name) for name in food_names]
    for kind, rule in _INGREDIENT_RULES:
        if any(rule.match(name) for name in names):
            return kind
    return DishType.OTHER
