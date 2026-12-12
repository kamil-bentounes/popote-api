"""Les heures de la semaine (plan « Semaine et Frigo », D17) : quand un repas est passé, quand l'écran change.

Le midi passe à la bascule du repas du moment d'« Aujourd'hui » (15 h), jamais à midi pile ; le soir passe
à minuit, quand le jour change ; « Sors… » paraît à 17 h la veille du repas. Chaque heure est construite en
heure de Paris puis comparée en instant : juste les jours de 23 et de 25 heures. La base tiendra la même règle
(`private.fin_du_repas`), liée à celle-ci par un test.
"""

from datetime import UTC, date, datetime, time, timedelta
from typing import Final

from popote_api.domain.moment import HEURE_FIN_DEJEUNER, Repas
from popote_api.formats import PARIS

# Pour chaque repas : le nombre de jours après le jour du repas et l'heure de Paris où il est passé.
MEAL_END: Final[dict[Repas, tuple[int, time]]] = {
    "lunch": (0, time(HEURE_FIN_DEJEUNER)),
    "dinner": (1, time(0)),
}
TAKE_OUT_HOUR: Final = time(17)


def meal_end(day: date, meal: Repas) -> datetime:
    days_after, hour = MEAL_END[meal]
    return datetime.combine(day + timedelta(days=days_after), hour, PARIS).astimezone(UTC)


def meal_has_passed(day: date, meal: Repas, instant: datetime) -> bool:
    return _in_utc(instant) >= meal_end(day, meal)


def next_change(instant: datetime) -> datetime:
    """Le premier instant, strictement après celui-ci, où un repas passe ou « Sors… » paraît."""
    now = _in_utc(instant)
    today = now.astimezone(PARIS).date()
    changes = (
        meal_end(today, "lunch"),
        datetime.combine(today, TAKE_OUT_HOUR, PARIS).astimezone(UTC),
        meal_end(today, "dinner"),
    )
    return min(change for change in changes if change > now)


def _in_utc(instant: datetime) -> datetime:
    if instant.utcoffset() is None:
        raise ValueError("Un instant sans fuseau ne dit pas quelle heure il est à Paris.")
    # Deux instants du même fuseau se comparent à l'heure murale : en UTC, la comparaison suit le temps réel.
    return instant.astimezone(UTC)
