"""La semaine des mesures de l'assistant : du lundi 6 h au lundi 6 h, heure de Paris, comme les plafonds.

Le rapport de la semaine et la mesure de la banque la lisent pareil : leurs nombres se comparent.
"""

import argparse
from datetime import UTC, date, datetime, time, timedelta
from typing import Final
from zoneinfo import ZoneInfo

PARIS: Final = ZoneInfo("Europe/Paris")
DAY_STARTS_AT: Final = time(6)
WEEK_DAYS: Final = 7


def week_bounds(monday: date) -> tuple[datetime, datetime]:
    if monday.weekday() != 0:
        msg = f"le {monday:%d/%m/%Y} n'est pas un lundi"
        raise ValueError(msg)
    start = datetime.combine(monday, DAY_STARTS_AT, tzinfo=PARIS)
    end = datetime.combine(monday + timedelta(days=WEEK_DAYS), DAY_STARTS_AT, tzinfo=PARIS)
    return start.astimezone(UTC), end.astimezone(UTC)


def last_full_week(now: datetime) -> date:
    local = now.astimezone(PARIS)
    monday = local.date() - timedelta(days=local.weekday())
    if local < datetime.combine(monday, DAY_STARTS_AT, tzinfo=PARIS):
        monday -= timedelta(days=WEEK_DAYS)
    return monday - timedelta(days=WEEK_DAYS)


def monday_argument(text: str) -> date:
    """Le type de `--semaine` : une erreur d'utilisation, pas une trace, si ce n'est pas un lundi."""
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"« {text} » n'est pas une date AAAA-MM-JJ") from None
    if day.weekday() != 0:
        raise argparse.ArgumentTypeError(f"le {day:%d/%m/%Y} n'est pas un lundi")
    return day
