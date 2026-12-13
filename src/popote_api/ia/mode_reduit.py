"""Ce que la personne lit quand Popote ne répond pas à son plein niveau (plan socle 0.5 IA, I17e, § 7 du
routeur) : le mode réduit, avec le modèle qui répond, ce qu'il lui reste et jusqu'à quand, puis le repos.

Les textes sont fabriqués ici, jamais par un modèle. Le nom vient de la configuration ; le reste et sa fin
viennent des compteurs du maillon servi (`public.ia_reste_du_maillon`, 0328) ; la cause et le retour à la
normale, de `public.ia_limite()` (0323). Une heure se dit à Paris.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, LiteralString
from uuid import UUID

from popote_api.formats import PARIS
from popote_api.ia import limite
from popote_api.ia.graphes.etat import LimitCause
from popote_api.ia.llm_config import LlmConfig
from popote_api.infra.db import Base

REMAINING: Final[LiteralString] = "select reste, jusqu_a from public.ia_reste_du_maillon(%s, %s)"

_WEEKDAYS: Final = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
_MONTHS: Final = (
    "janvier",
    "février",
    "mars",
    "avril",
    "mai",
    "juin",
    "juillet",
    "août",
    "septembre",
    "octobre",
    "novembre",
    "décembre",
)
# Au-delà, le nom du jour seul serait ambigu : la date le remplace.
_NAMED_DAYS: Final = 6


@dataclass(frozen=True, slots=True, kw_only=True)
class Reduced:
    """`remaining_today` : les réponses que les fenêtres d'un jour du maillon tiennent encore, jusqu'à
    `remaining_until` ; nuls quand aucune ne le borne. `back_at` : le retour à la normale, s'il a une
    heure."""

    served_by: str
    reason: LimitCause | None
    remaining_today: int | None
    remaining_until: datetime | None
    back_at: datetime | None


# Ce que lit `read`, la base et la configuration posées : la personne, la tâche et le maillon servis.
type ReducedReader = Callable[[UUID, str, str], Awaitable[Reduced]]


async def read(base: Base, config: LlmConfig, person: UUID, task: str, link: str) -> Reduced:
    async with base.personne(person) as cursor:
        reading = await limite.read(cursor)
        await cursor.execute(REMAINING, (task, link))
        row = await cursor.fetchone()
    return Reduced(
        served_by=config.label_of(link),
        reason=reading.limit.cause,
        remaining_today=None if row is None else row["reste"],
        remaining_until=None if row is None else row["jusqu_a"],
        back_at=reading.limit.back_at,
    )


def announcement(reduced: Reduced, now: datetime) -> str:
    text = f"Je suis en mode réduit. Je réponds avec un autre modèle ({reduced.served_by})"
    if reduced.remaining_today is not None and reduced.remaining_until is not None:
        text += f" ; {_remaining(reduced.remaining_today)} {_by(reduced.remaining_until, now)}"
    text += "."
    if reduced.back_at is not None:
        text += f" Retour à la normale {_at(reduced.back_at, now)}."
    return text


def rest_notice(back_at: datetime | None, now: datetime) -> str:
    if back_at is None:
        return "Je me repose pour le moment."
    return f"Je me repose. De retour {_at(back_at, now)}."


def _remaining(answers: int) -> str:
    if answers == 0:
        return "il ne me reste plus de réponse"
    return f"il me reste {answers} réponse{'s' if answers > 1 else ''}"


def _at(instant: datetime, now: datetime) -> str:
    """« à 14 h », « demain à 6 h », « lundi à 6 h », « le 1er décembre à 6 h »."""
    day = _day(instant, now)
    return f"à {_hour(instant)}" if day is None else f"{day} à {_hour(instant)}"


def _by(instant: datetime, now: datetime) -> str:
    """« d'ici 14 h », « d'ici demain à 9 h »."""
    day = _day(instant, now)
    return f"d'ici {_hour(instant)}" if day is None else f"d'ici {day} à {_hour(instant)}"


def _day(instant: datetime, now: datetime) -> str | None:
    """Nul le jour même, à Paris. Minuit finit son jour : « à minuit » ce soir, « lundi à minuit »."""
    local = instant.astimezone(PARIS)
    if _is_midnight(local):
        local -= timedelta(minutes=1)
    days = (local.date() - now.astimezone(PARIS).date()).days
    if days <= 0:
        return None
    if days == 1:
        return "demain"
    if days <= _NAMED_DAYS:
        return _WEEKDAYS[local.weekday()]
    return f"le {'1er' if local.day == 1 else local.day} {_MONTHS[local.month - 1]}"


def _hour(instant: datetime) -> str:
    local = instant.astimezone(PARIS)
    if _is_midnight(local):
        return "minuit"
    return f"{local.hour} h" + (f" {local.minute:02d}" if local.minute else "")


def _is_midnight(local: datetime) -> bool:
    return (local.hour, local.minute) == (0, 0)
