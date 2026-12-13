"""Les bornes « à vérifier » d'une recette (spec Cuisiner § 8.6) : une valeur hors bornes ne bloque rien, elle
demande un regard. Valeurs de départ, à relire.
"""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Final


class CheckCode(StrEnum):
    OVEN_TEMPERATURE = "oven_temperature"
    STEP_TOO_LONG = "step_too_long"
    UNDERCOOKED = "undercooked"
    ENERGY_PER_SERVING = "energy_per_serving"
    MASS_PER_SERVING = "mass_per_serving"
    SALT_PER_SERVING = "salt_per_serving"


class CookedFood(StrEnum):
    POULTRY = "poultry"
    PORK = "pork"
    GROUND_MEAT = "ground_meat"
    FISH = "fish"
    EGG = "egg"


@dataclass(frozen=True)
class _Range:
    low: Decimal
    high: Decimal

    def excludes(self, value: Decimal) -> bool:
        return not self.low <= value <= self.high


OVEN: Final = "four"
OVEN_CELSIUS: Final = _Range(Decimal(50), Decimal(300))
STEP_MAXIMUM_MINUTES: Final = Decimal(720)
MINIMUM_COOKING_MINUTES: Final = {
    CookedFood.POULTRY: Decimal(10),
    CookedFood.PORK: Decimal(10),
    CookedFood.GROUND_MEAT: Decimal(5),
    CookedFood.FISH: Decimal(3),
    CookedFood.EGG: Decimal(2),
}
KCAL_PER_SERVING: Final = _Range(Decimal(100), Decimal(1800))
GRAMS_PER_SERVING: Final = _Range(Decimal(80), Decimal(1200))
SALT_MAXIMUM_GRAMS_PER_SERVING: Final = Decimal(5)


def check_step(
    *, minutes: Decimal | None, appliance: str | None, temperature_c: int | None, cooks: CookedFood | None
) -> list[CheckCode]:
    """`cooks` : ce que l'étape cuit, quand cela demande une cuisson minimale ; sinon `None`."""
    codes = []
    if appliance == OVEN and temperature_c is not None and OVEN_CELSIUS.excludes(Decimal(temperature_c)):
        codes.append(CheckCode.OVEN_TEMPERATURE)
    if minutes is not None and minutes > STEP_MAXIMUM_MINUTES:
        codes.append(CheckCode.STEP_TOO_LONG)
    if minutes is not None and cooks is not None and minutes < MINIMUM_COOKING_MINUTES[cooks]:
        codes.append(CheckCode.UNDERCOOKED)
    return codes


def check_serving(*, kcal: Decimal, grams: Decimal, salt_g: Decimal) -> list[CheckCode]:
    codes = []
    if KCAL_PER_SERVING.excludes(kcal):
        codes.append(CheckCode.ENERGY_PER_SERVING)
    if GRAMS_PER_SERVING.excludes(grams):
        codes.append(CheckCode.MASS_PER_SERVING)
    if salt_g > SALT_MAXIMUM_GRAMS_PER_SERVING:
        codes.append(CheckCode.SALT_PER_SERVING)
    return codes
