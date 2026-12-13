"""Le fil de l'assistant : un tour s'ouvre par compare-and-swap, tient le fil par un bail à jeton, se ferme
par ce seul jeton (migration 0317).

L'appartenance se prouve dans la transaction de l'ouverture : `private.ia_fil_du_membre` ne rend le fil qu'à
la personne et au foyer de la session, et tant qu'il n'est pas échu. Un fil d'un autre est introuvable (404),
jamais interdit. `base.connexion()` : ces fonctions sont réservées à `popote_api`.

Le bail dure 90 s ; `holding_the_lease` le renouvelle pendant le tour et coupe le tour dès qu'il est perdu.
Un processus suspendu qui revient après qu'un autre a repris le fil ne ferme rien : son jeton n'est plus
celui du fil.

La conclusion d'une validation (I13b2) tient le fil de la même façon, sans tour : `take_conclusion` prend le
fil que la validation a laissé `conclusion_due`, et la ferme comme un tour.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Final, LiteralString
from uuid import UUID

from psycopg.types.json import Jsonb

from popote_api.errors import Probleme
from popote_api.ia.memoire import Generation, Memory
from popote_api.infra.db import Base

CREATE = "select private.ia_cree_le_fil(%s, %s) as thread"
DELETE = "select private.ia_efface_le_fil(%s, %s, %s) as deleted"
OPEN = (
    "select issue, jeton, generation, dernier_point_complet, dernier_point_generation, texte_repris, reponse"
    " from private.ia_ouvre_tour(%s, %s, %s, %s, %s, %s)"
)
RENEW = "select private.ia_renouvelle_le_bail(%s, %s, %s, %s) as renewed"
TAKE_CONCLUSION = "select jeton, generation from private.ia_prend_la_conclusion(%s, %s, %s)"
# Lu sous la personne, une fois le fil pris : aucun tour ne peut plus déplacer son dernier point complet.
LAST_COMPLETE = "select dernier_point_complet, dernier_point_generation from public.ia_fil where id = %s"
CLOSE = "select private.ia_ferme_le_tour(%s, %s, %s, %s, %s, %s, %s, %s, %s) as closed"

# Le bail dure 90 s : trois renouvellements manqués avant qu'un autre tour puisse prendre le fil.
LEASE_RENEWAL_PERIOD_S: Final = 30.0

_REFUSALS: Final = {
    "fil_introuvable": (404, "Ce fil n'existe pas ou n'est plus disponible."),
    "fil_occupe": (409, "Un tour est déjà en cours sur ce fil."),
    "cle_idempotence_reutilisee": (422, "Ce tour a déjà été envoyé avec un autre message."),
}

logger = logging.getLogger(__name__)


class LeaseLostError(Exception):
    """Le jeton n'est plus celui du fil : un autre tour l'a repris, rien de ce tour ne s'écrit plus."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Lease:
    """Le fil tenu par son jeton, à la génération où ce qui le tient écrit."""

    household: UUID
    person: UUID
    token: UUID
    generation: Generation


@dataclass(frozen=True, slots=True, kw_only=True)
class Turn(Lease):
    """Un tour ouvert. `resumed_text` : le message d'un tour coupé, rendu une seule fois au tour qui suit."""

    turn: UUID
    resumed_text: str | None


@dataclass(frozen=True, slots=True)
class Replay:
    """Le même `turn_id` déjà fini : sa réponse gardée, sans rouvrir le fil ni rappeler le modèle."""

    response: Any


async def _call(base: Base, query: LiteralString, parameters: tuple[object, ...]) -> dict[str, Any]:
    async with base.connexion() as cursor:
        await cursor.execute(query, parameters)
        row = await cursor.fetchone()
    if row is None:
        raise RuntimeError(f"{query} n'a rien rendu")
    return row


async def create_thread(base: Base, *, household: UUID, person: UUID) -> UUID:
    """`409 trop_de_fils` quand la personne a déjà 50 fils non échus (migration 0319)."""
    row = await _call(base, CREATE, (household, person))
    thread: UUID | None = row["thread"]
    if thread is None:
        raise Probleme(409, "trop_de_fils", "50 fils sont ouverts : effacer un fil pour en commencer un.")
    return thread


async def delete_thread(base: Base, *, household: UUID, person: UUID, thread: UUID) -> None:
    """Efface le fil, ses tours, ses blocs et ses points de contrôle ; `404` s'il n'est pas à la personne."""
    row = await _call(base, DELETE, (household, person, thread))
    if not row["deleted"]:
        raise thread_not_found()


def thread_not_found() -> Probleme:
    """Le refus d'un fil absent, d'un autre, d'un autre foyer ou échu : tous se ressemblent."""
    status, detail = _REFUSALS["fil_introuvable"]
    return Probleme(status, "fil_introuvable", detail)


async def open_turn(
    base: Base,
    memory: Memory,
    *,
    household: UUID,
    person: UUID,
    thread: UUID,
    turn: UUID,
    fingerprint: str,
    text: str,
) -> Turn | Replay:
    """Ouvre le tour, puis prépare sa génération sous son bail ; `Probleme` si le fil est refusé."""
    row = await _call(base, OPEN, (household, person, thread, turn, fingerprint, text))
    issue = row["issue"]
    if issue == "rejeu":
        return Replay(row["reponse"])
    if issue in _REFUSALS:
        status, detail = _REFUSALS[issue]
        raise Probleme(status, issue, detail)
    opened = Turn(
        household=household,
        person=person,
        token=row["jeton"],
        generation=Generation(thread, row["generation"]),
        turn=turn,
        resumed_text=row["texte_repris"],
    )
    try:
        await _prepare_the_generation(
            memory, opened.generation, row["dernier_point_complet"], row["dernier_point_generation"]
        )
    except BaseException:
        # Le fil ne reste pas bloqué 90 s : le tour suivant repartira du même point complet.
        await interrupt_turn(base, opened, issue="panne")
        raise
    return opened


async def _prepare_the_generation(
    memory: Memory, generation: Generation, last_complete: UUID | None, last_complete_generation: int | None
) -> None:
    """Une génération neuve repart du dernier point complet ; la génération d'un tour complet s'élague.

    Un tour coupé passe toujours à la génération suivante : quand le dernier tour complet est de cette
    génération, personne n'y a écrit depuis, et son point complet est le dernier.
    """
    if last_complete is None or last_complete_generation is None:
        return
    if generation.number > last_complete_generation:
        await memory.seed(generation, Generation(generation.thread, last_complete_generation), last_complete)
    else:
        await memory.prune(generation)


async def renew_lease(base: Base, lease: Lease) -> bool:
    """Faux si le jeton n'est plus celui du fil."""
    row = await _call(base, RENEW, (lease.household, lease.person, lease.generation.thread, lease.token))
    renewed: bool = row["renewed"]
    return renewed


@asynccontextmanager
async def holding_the_lease(
    base: Base, turn: Turn, *, period: float = LEASE_RENEWAL_PERIOD_S
) -> AsyncIterator[None]:
    """Renouvelle le bail tant que le bloc tourne ; un bail perdu annule le bloc (`LeaseLostError`).

    Une panne d'un renouvellement attend le suivant : le bail tient encore 60 s, et s'il expire, le jeton
    refuse tout ce que le tour écrirait ensuite.
    """
    owner = asyncio.current_task()
    if owner is None:
        raise RuntimeError("le bail se tient depuis une tâche asyncio")
    lost = asyncio.Event()

    async def renew() -> None:
        while True:
            await asyncio.sleep(period)
            try:
                renewed = await renew_lease(base, turn)
            except Exception:
                logger.warning(
                    "le bail du fil %s ne s'est pas renouvelé", turn.generation.thread, exc_info=True
                )
                continue
            if not renewed:
                lost.set()
                owner.cancel()
                return

    renewer = asyncio.create_task(renew())
    try:
        yield
    except asyncio.CancelledError:
        if lost.is_set() and owner.uncancel() == 0:
            raise LeaseLostError from None
        raise
    finally:
        renewer.cancel()
        await asyncio.wait([renewer])


async def finish_turn(base: Base, memory: Memory, turn: Turn, *, issue: str, response: Any) -> None:
    """Ferme le tour avec sa réponse et le point de sa fin ; `LeaseLostError` si le jeton a changé."""
    try:
        point = await memory.last_point(turn.generation)
    except LookupError:
        # Un fil effacé pendant le tour emporte ses points de contrôle : c'est le bail qui est perdu. Un tour
        # qui tient encore le fil sans aucun point est une faute du graphe, qui remonte telle quelle.
        if not await renew_lease(base, turn):
            raise LeaseLostError from None
        raise
    if not await _close(base, turn, turn.turn, "fini", issue, Jsonb(response), point):
        raise LeaseLostError


async def interrupt_turn(base: Base, turn: Turn, *, issue: str) -> None:
    """Coupe le tour : la génération suivante repartira du dernier point complet. Un tour déjà repris par un
    autre ne coupe rien, celui qui l'a repris l'a déjà coupé."""
    await _close(base, turn, turn.turn, "interrompu", issue, None, None)


async def take_conclusion(
    base: Base, memory: Memory, *, household: UUID, person: UUID, thread: UUID
) -> Lease | None:
    """Prend le fil qu'une validation laisse à conclure et prépare sa génération, comme un tour qui s'ouvre.

    `None` si un tour l'a repris entre-temps, ou si aucun tour complet n'y a laissé de point : il n'y a alors
    rien à reprendre, et le fil se libère aussitôt.
    """
    async with base.connexion() as cursor:
        await cursor.execute(TAKE_CONCLUSION, (household, person, thread))
        row = await cursor.fetchone()
    if row is None:
        return None
    lease = Lease(
        household=household,
        person=person,
        token=row["jeton"],
        generation=Generation(thread, row["generation"]),
    )
    try:
        async with base.personne(person) as cursor:
            await cursor.execute(LAST_COMPLETE, (thread,))
            points = await cursor.fetchone()
        if points is None or points["dernier_point_complet"] is None:
            await interrupt_conclusion(base, lease, issue="rien_a_conclure")
            return None
        await _prepare_the_generation(
            memory, lease.generation, points["dernier_point_complet"], points["dernier_point_generation"]
        )
    except BaseException:
        await interrupt_conclusion(base, lease, issue="panne")
        raise
    return lease


async def finish_conclusion(base: Base, memory: Memory, lease: Lease) -> None:
    """Ferme la conclusion sur le dernier point de sa génération ; `LeaseLostError` si le jeton a changé."""
    point = await memory.last_point(lease.generation)
    if not await _close(base, lease, None, "fini", "repondu", None, point):
        raise LeaseLostError


async def interrupt_conclusion(base: Base, lease: Lease, *, issue: str) -> None:
    """Rend le fil sans conclusion : le tour suivant repartira du dernier point complet."""
    await _close(base, lease, None, "interrompu", issue, None, None)


async def _close(
    base: Base,
    lease: Lease,
    turn: UUID | None,
    state: str,
    issue: str,
    response: Jsonb | None,
    point: UUID | None,
) -> bool:
    """`turn` : le tour que le jeton tient, nul pour une conclusion."""
    parameters = (lease.household, lease.person, lease.generation.thread, lease.token, turn, state, issue)
    row = await _call(base, CLOSE, (*parameters, response, point))
    closed: bool = row["closed"]
    return closed
