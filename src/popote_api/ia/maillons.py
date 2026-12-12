"""Les compteurs de maillon de l'assistant : le miroir des chaînes, réserver le pire cas avant un appel,
régler le réel après, recaler sur le fournisseur, marquer l'état d'un maillon.

Les fenêtres, les plafonds, leurs verrous et l'expiration sont dans la migration 0312 ; ce module ne fait que
les appeler (`base.connexion()` : les fonctions sont réservées à `popote_api`), chacune dans sa transaction
courte. La réservation de maillon et celle de dépense (`quota.py`) ne sont jamais tenues ensemble : si la
dépense refuse, l'appelant rend la réservation de maillon en la réglant à zéro.
"""

import asyncio
import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, LiteralString
from uuid import UUID

from psycopg.types.json import Jsonb

from popote_api.ia.llm_config import LimitUnit, LimitWindow, LlmConfig
from popote_api.ia.prix import worst_case_microusd
from popote_api.infra.db import Base

PUBLISH = "select private.ia_publie_les_chaines(%s, %s, %s, %s) as outcome"
RESERVE = "select ok, reservation, cause, retour_a from private.ia_maillon_reserve(%s, %s)"
SETTLE = "select private.ia_maillon_regle(%s, %s, %s) as settled"
RECALIBRATE = "select private.ia_maillon_recale(%s, %s, %s, %s, %s, %s) as recalibrated"
MARK = "select private.ia_maillon_marque(%s, %s, %s, %s) as applied"
ROUTE_STATE = """
select maillon, etat, jusqu_a, depuis, motif, marge, fin_du_jour, maintenant, coupes, lignes_posees
  from private.ia_route_etat(%s, %s)
"""
RESTORE = "select private.ia_maillon_retablit(%s) as restored"

# Le démarrage n'attend pas la publication : elle a ce délai pour aboutir, en tâche de fond.
PUBLISH_SECONDS = 30.0

logger = logging.getLogger(__name__)


class PublishOutcome(StrEnum):
    PUBLISHED = "publie"
    UNCHANGED = "deja"


class LinkState(StrEnum):
    OK = "ok"
    REST = "repos"
    EXHAUSTED = "epuise"
    RETIRED = "retire"


class RefusalCause(StrEnum):
    RETIRED = "retire"
    REST = "repos"
    EXHAUSTED = "epuise"
    FULL = "plein"


class RecalibrationSource(StrEnum):
    HEADER = "en_tete"
    TOO_MANY_REQUESTS = "429"


@dataclass(frozen=True, slots=True)
class Granted:
    """`reservation_id` est à régler après l'appel ; `None` quand rien ne borne le maillon."""

    reservation_id: UUID | None


@dataclass(frozen=True, slots=True)
class Refused:
    """`back_at` : quand le maillon revient ; `None` pour un maillon retiré."""

    cause: RefusalCause
    back_at: datetime | None


@dataclass(frozen=True, slots=True)
class LinkStatus:
    """`until` borne un repos ou un épuisement, `since` dit depuis quand l'état tient ; `margin` est le reste
    de la limite la plus proche rapporté à son plafond, `None` quand rien ne borne le maillon ; `day_ends_at`
    est la fin de son jour chez le fournisseur."""

    state: LinkState
    until: datetime | None
    since: datetime | None
    reason: str | None
    margin: Decimal | None
    day_ends_at: datetime


@dataclass(frozen=True, slots=True)
class RouteState:
    """Ce que le routeur lit d'un coup avant un appel : `now` est l'heure de la base, `cut` les paliers ou
    maillons coupés par `ia_paliers_coupes`, `posed` les lignes datées posées."""

    now: datetime
    links: Mapping[str, LinkStatus]
    cut: frozenset[str]
    posed: frozenset[str]


def _chain_rows(config: LlmConfig) -> list[dict[str, Any]]:
    return [
        {
            "tache": task,
            "rang": rank,
            "maillon": entry.link,
            "niveau": None if entry.admission is None else str(entry.admission.level),
            "variante": entry.variant,
            "pire_cas_microusd": worst_case_microusd(config, task, entry),
        }
        for task, chain in sorted(config.chains.items())
        for rank, entry in enumerate(chain, start=1)
    ]


def _limit_rows(config: LlmConfig) -> list[dict[str, Any]]:
    """Les limites d'un maillon, et celles de son palier (un pool commun, compté sous le nom du palier)."""
    limits = [
        *((link, limit) for link, settings in config.links.items() for limit in settings.limits),
        *((tier, limit) for tier, provider in config.providers.items() for limit in provider.limits),
    ]
    return sorted(
        (
            {
                "maillon": str(name),
                "unite": str(limit.unit),
                "fenetre": str(limit.window),
                "plafond": limit.maximum,
            }
            for name, limit in limits
        ),
        key=lambda row: (row["maillon"], row["unite"], row["fenetre"]),
    )


def fingerprint(config: LlmConfig) -> str:
    """L'empreinte de ce que le miroir publie, version comprise : X1 compare celle du miroir à la sienne."""
    published = {
        "version": config.config_version,
        "chains": _chain_rows(config),
        "limits": _limit_rows(config),
    }
    canonical = json.dumps(published, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()


def _quantities(units: Mapping[LimitUnit, int]) -> Jsonb:
    return Jsonb({str(unit): quantity for unit, quantity in units.items()})


async def _call(base: Base, query: LiteralString, parameters: tuple[object, ...]) -> dict[str, Any]:
    async with base.connexion() as cursor:
        await cursor.execute(query, parameters)
        row = await cursor.fetchone()
    if row is None:
        raise RuntimeError(f"{query} n'a rien rendu")
    return row


async def publish(base: Base, config: LlmConfig) -> PublishOutcome:
    """Au démarrage : le miroir des chaînes et des limites, remplacé d'un coup. Le dernier processus qui
    démarre publie, même une version plus ancienne : un retour arrière remet sa configuration."""
    row = await _call(
        base,
        PUBLISH,
        (config.config_version, fingerprint(config), Jsonb(_chain_rows(config)), Jsonb(_limit_rows(config))),
    )
    return PublishOutcome(row["outcome"])


async def publish_at_startup(base: Base, config: LlmConfig) -> None:
    """Le démarrage ne dépend pas de la base : un échec se dit au journal, et le miroir publié par le
    processus précédent reste en place jusqu'au démarrage suivant."""
    try:
        async with asyncio.timeout(PUBLISH_SECONDS):
            await publish(base, config)
    except Exception:
        logger.warning("Le miroir des chaînes de l'assistant n'est pas publié.", exc_info=True)


async def reserve(base: Base, link: str, units: Mapping[LimitUnit, int]) -> Granted | Refused:
    """`units` : le pire cas de l'appel, une quantité pour chaque unité qui peut borner le maillon."""
    row = await _call(base, RESERVE, (link, _quantities(units)))
    if row["ok"]:
        return Granted(row["reservation"])
    return Refused(RefusalCause(row["cause"]), row["retour_a"])


async def settle(base: Base, link: str, reservation_id: UUID, actual: Mapping[LimitUnit, int]) -> bool:
    """`actual` : le réel de chaque unité réservée (les autres sont ignorées, comme à la réservation), zéro
    partout pour rendre la réservation. Faux si elle est déjà réglée ou échue : un réel n'est jamais compté
    deux fois."""
    return bool((await _call(base, SETTLE, (link, reservation_id, _quantities(actual))))["settled"])


async def recalibrate(
    base: Base,
    link: str,
    unit: LimitUnit,
    window: LimitWindow,
    remaining: int,
    resets_at: datetime | None,
    source: RecalibrationSource,
) -> bool:
    """Ce que le fournisseur dit qu'il reste ; un `429` est un reste de zéro. Faux si l'unité ne borne pas le
    maillon : il n'y a rien à recaler."""
    row = await _call(base, RECALIBRATE, (link, str(unit), str(window), remaining, resets_at, str(source)))
    return bool(row["recalibrated"])


async def mark(base: Base, link: str, state: LinkState, until: datetime | None, reason: str | None) -> bool:
    """`until` pour un repos ou un épuisement seulement ; `reason` est un identifiant, jamais le texte d'une
    erreur. Faux si une indisponibilité plus longue, ou un retrait, tient déjà le maillon."""
    return bool((await _call(base, MARK, (link, str(state), until, reason)))["applied"])


async def route_state(base: Base, links: Sequence[str], dated_lines: Sequence[str]) -> RouteState:
    """Lève si `ia_paliers_coupes` est illisible : aucun appel ne part tant qu'elle l'est (échec fermé)."""
    async with base.connexion() as cursor:
        await cursor.execute(ROUTE_STATE, (list(links), list(dated_lines)))
        rows = await cursor.fetchall()
    first = rows[0]
    return RouteState(
        now=first["maintenant"],
        links={
            row["maillon"]: LinkStatus(
                state=LinkState(row["etat"]),
                until=row["jusqu_a"],
                since=row["depuis"],
                reason=row["motif"],
                margin=row["marge"],
                day_ends_at=row["fin_du_jour"],
            )
            for row in rows
        },
        cut=frozenset(first["coupes"]),
        posed=frozenset(first["lignes_posees"]),
    )


async def restore(base: Base, link: str) -> bool:
    """Remet `ok` un maillon dont le repos ou l'épuisement est échu ; faux sinon (un retrait reste)."""
    return bool((await _call(base, RESTORE, (link,)))["restored"])
