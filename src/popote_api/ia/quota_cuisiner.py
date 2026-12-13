"""Les quotas du mois de Cuisiner : lire une recette, en inventer une, lire un ticket (spec § 4.7, § 8.6).

Chaque foyer a, par mois de Paris, un nombre de chaque usage (`Settings.cuisiner_*_par_mois`). Un usage se
prend avant l'appel au modèle et se rend si l'appel n'aboutit pas à un résultat valide : un échec du modèle ne
consomme pas le quota. Les fonctions de la migration 0267 sont réservées à `popote_api` (`base.connexion()`) ;
chaque écriture est une courte transaction validée, jamais autour de l'appel.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time
from enum import StrEnum
from typing import Final, LiteralString
from uuid import UUID

from popote_api.config import Settings
from popote_api.errors import Probleme
from popote_api.formats import PARIS
from popote_api.infra.db import Base

TAKE: Final[LiteralString] = "select ok from private.cuisiner_prend_un_quota(%s, %s, %s, %s)"
GIVE_BACK: Final[LiteralString] = "select private.cuisiner_rend_un_quota(%s, %s, %s)"


class CookKind(StrEnum):
    READ = "read"
    INVENT = "invent"
    TICKET = "ticket"


def monthly_limit(settings: Settings, kind: CookKind) -> int:
    match kind:
        case CookKind.READ:
            return settings.cuisiner_lectures_par_mois
        case CookKind.INVENT:
            return settings.cuisiner_inventions_par_mois
        case CookKind.TICKET:
            return settings.cuisiner_tickets_par_mois


def month_of(instant: datetime) -> date:
    return instant.astimezone(PARIS).date().replace(day=1)


def _next_month(month: date) -> date:
    if month.month == 12:
        return month.replace(year=month.year + 1, month=1)
    return month.replace(month=month.month + 1)


def exhausted(kind: CookKind, now: datetime) -> Probleme:
    resets_on = _next_month(month_of(now))
    wait = datetime.combine(resets_on, time(), PARIS) - now
    return Probleme(
        429,
        "quota_cuisiner_epuise",
        "Le foyer a utilisé tout ce que ce mois permet ; ça revient le 1er.",
        headers={"Retry-After": str(max(1, int(wait.total_seconds())))},
        extensions={"kind": kind.value, "resets_on": resets_on.isoformat()},
    )


async def _give_back(base: Base, household_id: UUID, kind: CookKind, month: date) -> None:
    async with base.connexion() as cursor:
        await cursor.execute(GIVE_BACK, (household_id, kind.value, month))


async def spend[T](
    base: Base,
    household_id: UUID,
    kind: CookKind,
    limit: int,
    now: datetime,
    attempt: Callable[[], Awaitable[T]],
) -> T:
    """Prend un usage de `kind`, puis rend ce que rend `attempt`. Tout ce qui sort d'`attempt` autrement (une
    erreur, un refus du modèle levé en `Probleme`, une annulation) rend l'usage avant de remonter.

    `household_id` est le foyer de la session, jamais une valeur de la requête.
    """
    month = month_of(now)
    async with base.connexion() as cursor:
        await cursor.execute(TAKE, (household_id, kind.value, limit, month))
        taken = await cursor.fetchone()
    if taken is None or not taken["ok"]:
        raise exhausted(kind, now)
    try:
        return await attempt()
    except BaseException:
        # Même annulé : sans ce rendu, une lecture coupée par le délai de la requête coûterait un usage.
        await asyncio.shield(_give_back(base, household_id, kind, month))
        raise
