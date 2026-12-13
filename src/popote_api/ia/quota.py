"""Le quota de dépense de l'assistant : réserver le pire cas avant un appel, régler le coût réel après.

Les plafonds, leur ordre et leurs verrous sont dans la migration 0310 ; ce module ne fait que les appeler
(`base.connexion()` : les fonctions sont réservées à `popote_api`). Un appel gratuit réserve 0 µ$ : il ne
passe que le kill switch et le garde-fou par personne.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any, LiteralString
from uuid import UUID

from popote_api.infra.db import Base

RESERVE = "select ok, reservation, cause, retour_a from private.ia_reserve(%s, %s, %s)"
SETTLE = "select private.ia_regle(%s, %s) as settled"
ZERO_BALANCE = "select private.ia_solde_nul()"


class RefusalCause(StrEnum):
    """La limite atteinte, de la plus durable à la plus courte : l'ordre où la base les vérifie."""

    OFF = "off"
    BALANCE = "balance"
    GLOBAL = "global"
    MONTH = "month"
    DAY = "day"
    PERSON = "person"


@dataclass(frozen=True, slots=True)
class Granted:
    """`reservation_id` est à régler après l'appel ; `None` pour un appel gratuit, qui ne réserve rien."""

    reservation_id: UUID | None


@dataclass(frozen=True, slots=True)
class Refused:
    """`back_at` : quand la limite se lève ; `None` quand personne ne le sait (kill switch, solde prépayé)."""

    cause: RefusalCause
    back_at: datetime | None


def _not_negative(microusd: int) -> None:
    if microusd < 0:
        raise ValueError("un montant en micro-dollars n'est jamais négatif")


async def _call(base: Base, query: LiteralString, parameters: tuple[object, ...] = ()) -> dict[str, Any]:
    async with base.connexion() as cursor:
        await cursor.execute(query, parameters)
        row = await cursor.fetchone()
    if row is None:
        raise RuntimeError(f"{query} n'a rien rendu")
    return row


async def reserve(base: Base, household_id: UUID, person_id: UUID, microusd: int) -> Granted | Refused:
    _not_negative(microusd)
    row = await _call(base, RESERVE, (household_id, person_id, microusd))
    if row["ok"]:
        return Granted(row["reservation"])
    return Refused(RefusalCause(row["cause"]), row["retour_a"])


async def settle(base: Base, reservation_id: UUID, cost_microusd: int) -> bool:
    """Faux si la réservation est déjà réglée ou expirée : un coût n'est jamais compté deux fois."""
    _not_negative(cost_microusd)
    return bool((await _call(base, SETTLE, (reservation_id, cost_microusd)))["settled"])


async def zero_balance(base: Base) -> None:
    """Un `402` : le solde prépayé déclaré n'existe plus ; le payant reste fermé jusqu'à la recharge."""
    async with base.connexion() as cursor:
        await cursor.execute(ZERO_BALANCE)
