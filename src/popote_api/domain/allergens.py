"""Une recette contient-elle un allergène que le foyer a dit ? La base dit ce que contient chaque aliment.

Ne pas savoir vaut refus : une ligne sans aliment reconnu, un aliment qu'aucune règle n'a lu, ou un aliment
dont on ne peut pas exclure l'allergène (un plat composé) ne se vérifie pas.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID


class Allergen(StrEnum):
    """Les quatorze allergènes à déclarer (règlement UE 1169/2011, annexe II)."""

    PEANUT = "peanut"
    TREE_NUT = "tree_nut"
    MILK = "milk"
    EGG = "egg"
    GLUTEN = "gluten"
    FISH = "fish"
    SHELLFISH = "shellfish"
    SOY = "soy"
    SESAME = "sesame"
    MUSTARD = "mustard"
    CELERY = "celery"
    LUPIN = "lupin"
    MOLLUSC = "mollusc"
    SULPHITE = "sulphite"


@dataclass(frozen=True)
class AllergenContent:
    """Une ligne de `food_allergen` : ce que l'aliment contient, et ce qu'on ne peut pas exclure."""

    contains: frozenset[Allergen]
    unverifiable: frozenset[Allergen]


def as_named(content: AllergenContent | None) -> AllergenContent | None:
    """Ce que pèse un aliment qu'un titre ou une étape nomme sans ligne. Un aliment simple, ou inconnu, pèse
    comme une ligne. Un aliment composé (un plat, une sauce : tout ce qu'il ne contient pas sûrement y est
    invérifiable) y nomme d'ordinaire le plat qu'on fait, dont les lignes disent la composition : seul ce
    qu'il contient sûrement compte, sinon « Démoulez le gâteau » refuserait toute recette à un allergique."""
    if content is None or content.contains | content.unverifiable != frozenset(Allergen):
        return content
    return AllergenContent(content.contains, frozenset())


@dataclass(frozen=True)
class Ingredient:
    """`allergens` vaut `None` quand rien n'est connu : ligne sans aliment, ou aliment sans ligne."""

    food_id: UUID | None
    allergens: AllergenContent | None


@dataclass(frozen=True)
class Safe:
    pass


@dataclass(frozen=True)
class Blocked:
    allergen: Allergen
    ingredient: Ingredient


@dataclass(frozen=True)
class Unverifiable:
    ingredient: Ingredient


type Verdict = Safe | Blocked | Unverifiable


def verify(ingredients: Iterable[Ingredient], allergies: frozenset[Allergen]) -> Verdict:
    """Le premier aliment qui contient un allergène dit, sinon le premier invérifiable, sinon sûr."""
    if not allergies:
        return Safe()
    unverifiable: Ingredient | None = None
    for ingredient in ingredients:
        content = ingredient.allergens
        if content is not None:
            for allergen in Allergen:
                if allergen in allergies and allergen in content.contains:
                    return Blocked(allergen, ingredient)
        if unverifiable is None and (content is None or content.unverifiable & allergies):
            unverifiable = ingredient
    return Safe() if unverifiable is None else Unverifiable(unverifiable)
