"""L'oracle des jours d'une part (plan Semaine et Frigo, W4b) : la spec § 4.3, lue à la lettre, en Python.

Écrit depuis la spec, pas depuis le SQL : la date « avant… » se compte en `date + timedelta` sur le
calendrier, le mot d'urgence suit le tableau de la spec ligne à ligne. `test_jours_de_garde.py` compare la
base à cet oracle.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

PARIS = ZoneInfo("Europe/Paris")

Where = Literal["fridge", "freezer", "taken_out", "eaten", "discarded"]
# Ce que la base écrit pour chaque situation : (`portion.location`, `portion.state`).
COLUMNS: dict[Where, tuple[str, str]] = {
    "fridge": ("frigo", "au_frais"),
    "freezer": ("congelateur", "au_frais"),
    "taken_out": ("frigo", "decongelee"),
    "eaten": ("frigo", "mangee"),
    "discarded": ("frigo", "jetee"),
}

# « Avant… » : le jour qui fait courir la date, plus ces jours du calendrier. Une part mangée ou jetée garde
# sa date du frigo.
KEEPING_DAYS: dict[Where, int] = {"fridge": 4, "freezer": 90, "taken_out": 2, "eaten": 4, "discarded": 4}


@dataclass(frozen=True)
class Portion:
    where: Where
    # La cuisson au frigo, la congélation au congélateur, la sortie une fois sortie.
    start: date

    @property
    def due_on(self) -> date:
        return self.start + timedelta(days=KEEPING_DAYS[self.where])


def paris_day(instant: datetime) -> date:
    return instant.astimezone(PARIS).date()


def state(portion: Portion, today: date) -> str:
    if portion.where == "eaten":
        return "eaten"
    if portion.where == "discarded":
        return "discarded"
    if today >= portion.due_on:
        return "to_discard"
    return {"fridge": "fridge", "freezer": "freezer", "taken_out": "taken_out"}[portion.where]


def urgency(portion: Portion, today: date) -> dict[str, Any] | None:
    if portion.where in ("eaten", "discarded"):
        return None
    days_left = (portion.due_on - today).days
    if days_left <= 0:
        return {"code": "to_discard", "since": portion.due_on.isoformat()}
    if portion.where == "taken_out":
        # Sortie aujourd'hui (N = 2) ou hier (N = 1) : une part n'est jugée qu'à partir du jour qui fait
        # courir sa date.
        return {"code": {2: "taken_out_today", 1: "taken_out_yesterday"}[days_left]}
    if portion.where == "freezer":
        if days_left > 7:
            return {"code": "freezer_until", "until": portion.due_on.isoformat()}
        return {"code": "finish_within", "days": days_left}
    if days_left >= 3:
        return {"code": "days_left", "days": days_left}
    return {"code": "last_day_tomorrow" if days_left == 2 else "eat_today"}
