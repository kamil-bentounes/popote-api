"""Les objectifs du jour (spec Foyer et réglages § 5) : bornes et pas, la part d'un repas, le jour d'effet.

Un objectif changé vaut le lendemain, en jour de Paris (jamais celui du téléphone) ; le tout premier vaut dès
aujourd'hui. La base garde les mêmes bornes et le même jour d'effet (`private.bornes_des_objectifs`,
`private.jour_d_effet`) : un test d'intégration les aligne.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Final, Literal

from popote_api.formats import PARIS, jour_a_paris

Goal = Literal["energy_kcal", "protein_g"]

# Un repas porte 35 % du jour, la part qu'utilise aussi « Cuisiner » pour doser une recette.
MEAL_SHARE: Final = Decimal("0.35")


@dataclass(frozen=True, slots=True)
class Bound:
    minimum: int
    maximum: int
    step: int

    def contains(self, value: int) -> bool:
        return self.minimum <= value <= self.maximum and (value - self.minimum) % self.step == 0


BOUNDS: Final[dict[Goal, Bound]] = {
    "energy_kcal": Bound(minimum=1200, maximum=4000, step=50),
    "protein_g": Bound(minimum=40, maximum=250, step=5),
}


def _round_half_up(value: Decimal, step: int) -> int:
    return int((value / step).quantize(Decimal(1), rounding=ROUND_HALF_UP)) * step


def per_meal(energy_kcal: int, protein_g: int) -> tuple[int, int]:
    """L'énergie d'un repas s'arrondit à 10 kcal, ses protéines au gramme ; une moitié monte."""
    return (
        _round_half_up(Decimal(energy_kcal) * MEAL_SHARE, 10),
        _round_half_up(Decimal(protein_g) * MEAL_SHARE, 1),
    )


def effective_day(now: datetime, *, first_time: bool) -> date:
    today = jour_a_paris(now)
    return today if first_time else today + timedelta(days=1)


def start_of_paris_day(day: date) -> datetime:
    """Minuit à Paris, en UTC : 23, 24 ou 25 heures séparent deux jours selon le changement d'heure."""
    return datetime.combine(day, time(0), tzinfo=PARIS).astimezone(UTC)
