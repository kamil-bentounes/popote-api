"""Une phrase (« Pas de soupe, plutôt un plat au four ») lue en filtres du menu (spec Cuisiner § 6.2, S6).

Un modèle lit la phrase ; rien de ce qu'il rend n'est cru. Un type de plat hors de l'énumération, un appareil
hors du catalogue ou un temps hors des bornes est ignoré. Un nom d'aliment n'écarte que les aliments des
recettes proposables qu'il nomme en mots entiers, au singulier ou au pluriel : « lait » écarte « Lait entier »
et « Chocolat au lait », pas « Laitue ». Mieux vaut écarter un plat de trop que servir ce qui a été refusé.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Protocol
from uuid import UUID

from popote_api.domain.dish_type import DishType, words
from popote_api.domain.menu import MenuFilters

MAX_MINUTES: Final = 24 * 60
MAX_EXCLUDED_FOODS: Final = 50  # ceux qu'une demande porte


@dataclass(frozen=True, slots=True)
class FilterReading:
    """Ce que le modèle a lu dans la phrase, tel quel : rien n'y est encore vérifié."""

    dish_types: tuple[str, ...]
    foods: tuple[str, ...]  # comme la personne les nomme
    appliance: str | None
    max_minutes: int | None


class MenuFilterReader(Protocol):
    async def read(self, phrase: str, appliances: frozenset[str]) -> FilterReading:
        """`appliances` : les codes du catalogue, les seuls que le modèle peut rendre."""
        ...


def understand(
    reading: FilterReading, foods: Mapping[UUID, str], appliances: frozenset[str]
) -> MenuFilters | None:
    """Les filtres que la phrase dit vraiment, lus parmi les aliments `foods` et le catalogue `appliances` ;
    rien si elle n'en dit aucun."""
    keys = {food_id: _key(name) for food_id, name in foods.items()}
    named = (_key(name) for name in reading.foods)
    understood = MenuFilters(
        excluded_dish_types=frozenset(DishType(value) for value in reading.dish_types if value in DishType),
        excluded_foods=frozenset(
            food_id for name in named if name for food_id, key in keys.items() if _within(name, key)
        ),
        wanted_appliance=reading.appliance if reading.appliance in appliances else None,
        max_minutes=reading.max_minutes
        if reading.max_minutes is not None and 1 <= reading.max_minutes <= MAX_MINUTES
        else None,
    )
    return None if understood == MenuFilters() else understood


def combine(current: MenuFilters, said: MenuFilters) -> MenuFilters:
    """Ce que la phrase ajoute aux filtres en vigueur : les exclusions s'additionnent ; l'appareil et le temps
    qu'elle dit remplacent les précédents."""
    return MenuFilters(
        excluded_dish_types=current.excluded_dish_types | said.excluded_dish_types,
        excluded_foods=current.excluded_foods | said.excluded_foods,
        wanted_appliance=current.wanted_appliance if said.wanted_appliance is None else said.wanted_appliance,
        max_minutes=current.max_minutes if said.max_minutes is None else said.max_minutes,
    )


def _key(name: str) -> tuple[str, ...]:
    """Les mots du nom sans accents ni pluriel : « Pommes de terre » et « pomme de terre » se valent."""
    return tuple(re.sub(r"(?<=.)[sx]$", "", word) for word in words(name).split())


def _within(name: tuple[str, ...], food: tuple[str, ...]) -> bool:
    return any(food[start : start + len(name)] == name for start in range(len(food) - len(name) + 1))
