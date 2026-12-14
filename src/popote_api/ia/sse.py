"""Le flux d'un tour de l'assistant (plan socle 0.5 IA, I9b), en Server-Sent Events.

`fil`, puis `etat`, puis `texte` quand la réponse est écrite, `limite` si l'assistant se repose, et enfin
`fin`, ou `erreur` qui clôt le tour sans réponse. Un battement passe toutes les 15 s, pour qu'aucun
intermédiaire ne coupe un flux silencieux.

Le tour joue dans une tâche à lui, lancée avant la réponse : un client qui ne lit jamais le flux ne laisse
pas le fil bloqué, le tour finit et sa réponse se rejoue par le même `turn_id`. Un client qui coupe le flux
coupe le tour (`coupure`), dont le tour suivant reprendra le message. Rien d'un fournisseur ni d'une
exception ne sort : les événements du graphe passent par une liste blanche, reconstruits champ par champ.
"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import anyio
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from popote_api.ia import fil, trace
from popote_api.ia.chemin import TurnPath
from popote_api.ia.graphes.etat import Answer, TurnContext
from popote_api.ia.memoire import Memory
from popote_api.ia.trace import Step
from popote_api.infra.db import Base

HEARTBEAT: Final = b": battement\n\n"
# Lues à chaque tour : les tests les raccourcissent.
HEARTBEAT_SECONDS = 15.0
# Sous le délai de 75 s de la route (`limites.Delai`) : le tour se ferme lui-même avant d'être coupé.
TURN_SECONDS = 70.0
# Un pas tracé attend la base au plus ce temps : le tour ne s'arrête pas sur sa trace.
TRACE_SECONDS = 2.0

# Les issues qu'un nœud du graphe peut dire au client ; toute autre devient `panne`.
GRAPH_ERRORS: Final = frozenset({"panne"})

logger = logging.getLogger(__name__)
# Une tâche n'est tenue que faiblement par la boucle : le tour d'une réponse jamais envoyée irait au ramasse-
# miettes en route.
_playing: set[asyncio.Task[None]] = set()


def event(name: str, data: Mapping[str, Any]) -> bytes:
    """`json.dumps` échappe tout saut de ligne : un texte ne peut pas ouvrir un autre événement."""
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {name}\ndata: {encoded}\n\n".encode()


@dataclass(frozen=True, slots=True)
class TurnRun:
    """Un tour ouvert par `fil.open_turn`, et le graphe qui le joue."""

    base: Base
    memory: Memory
    turn: fil.Turn
    graph: Any
    graph_input: Mapping[str, Any]
    context: TurnContext


class TurnStream(StreamingResponse):
    """La réponse du flux : le tour joue dès sa construction, et s'arrête quand la réponse s'arrête."""

    media_type = "text/event-stream"

    def __init__(self, run: TurnRun) -> None:
        queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._player = asyncio.create_task(_play(run, _Outbox(queue)))
        _playing.add(self._player)
        self._player.add_done_callback(_playing.discard)
        super().__init__(
            _relay(run.turn.turn, queue),
            headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Starlette n'arrête pas le générateur d'un client parti ; ce bloc arrête le tour, sans que
        # l'annulation de la réponse n'interrompe la fermeture du tour.
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                self._player.cancel()
                await asyncio.wait([self._player])


async def _relay(turn: UUID, queue: asyncio.Queue[bytes | None]) -> AsyncIterator[bytes]:
    yield event("fil", {"turn_id": str(turn)})
    yield event("etat", {"etat": "pense"})
    while True:
        try:
            async with asyncio.timeout(HEARTBEAT_SECONDS):
                chunk = await queue.get()
        except TimeoutError:
            yield HEARTBEAT
            continue
        if chunk is None:
            return
        yield chunk


class _Outbox:
    """Les événements du tour, dans l'ordre ; une seule `erreur`."""

    def __init__(self, queue: asyncio.Queue[bytes | None]) -> None:
        self._queue = queue
        self._failed = False

    def send(self, name: str, data: Mapping[str, Any]) -> None:
        self._queue.put_nowait(event(name, data))

    def fail(self, issue: str) -> None:
        if not self._failed:
            self._failed = True
            self.send("erreur", {"issue": issue})

    def close(self) -> None:
        self._queue.put_nowait(None)


async def _play(run: TurnRun, outbox: _Outbox) -> None:
    deadline = asyncio.timeout(TURN_SECONDS)
    try:
        async with deadline, fil.holding_the_lease(run.base, run.turn):
            answer, issue = await _follow(run, outbox)
        if issue == "repondu" and answer is not None:
            await _finish(run, outbox, answer)
        else:
            await _interrupt(run, outbox, issue or "panne")
    except fil.LeaseLostError:
        # Un autre tour a repris le fil : il n'y a plus rien à fermer.
        outbox.fail("fil_perdu")
    except asyncio.CancelledError:
        await _close_quietly(run, "coupure")
        raise
    except Exception as error:
        expired = isinstance(error, TimeoutError) and deadline.expired()
        if not expired:
            # Le message d'une exception peut porter le texte d'un fournisseur : seul son type sort.
            logger.error("Panne d'un tour de l'assistant : %s", type(error).__name__)
        await _interrupt(run, outbox, "delai" if expired else "panne")
    finally:
        outbox.close()


async def _follow(run: TurnRun, outbox: _Outbox) -> tuple[Answer | None, str | None]:
    answer: Answer | None = None
    issue: str | None = None
    path: TurnPath | None = TurnPath()
    stream = run.memory.stream(run.graph, run.graph_input, run.turn.generation, context=run.context)
    async for namespace, mode, data in stream:
        if path is not None and (step := path.read(namespace, mode, data)) is not None:
            path = path if await _trace(run, step) else None
        if mode == "custom":
            _relay_custom(data, outbox)
        elif mode == "updates" and not namespace:
            for update in data.values():
                if not isinstance(update, Mapping):
                    continue
                if update.get("answer") is not None:
                    answer = update["answer"]
                    outbox.send("texte", {"segments": answer["segments"]})
                if "issue" in update:
                    issue = update["issue"]
    return answer, issue


async def _trace(run: TurnRun, step: Step) -> bool:
    """Le pas est-il tracé ? Une trace en panne ne coupe pas le tour : le reste de son chemin ne s'écrit
    pas."""
    try:
        async with asyncio.timeout(TRACE_SECONDS):
            await trace.record_step(run.base, run.turn.turn, step)
    except Exception as error:
        logger.warning("Le chemin du tour n'est plus tracé : %s", type(error).__name__)
        return False
    return True


def _relay_custom(data: Any, outbox: _Outbox) -> None:
    if not isinstance(data, Mapping):
        return
    if data.get("event") == "etat" and data.get("etat") == "outil":
        names = [name for name in data.get("outils", ()) if isinstance(name, str)]
        outbox.send("etat", {"etat": "outil", "outils": names})
    elif data.get("event") == "erreur":
        outbox.fail(data["issue"] if data.get("issue") in GRAPH_ERRORS else "panne")


async def _finish(run: TurnRun, outbox: _Outbox, answer: Answer) -> None:
    reply = {
        "turn_id": str(run.turn.turn),
        "segments": answer["segments"],
        "action": answer["action"],
        "mode": answer["mode"],
        "back_at": answer["back_at"],
        "served_by": answer["served_by"],
        "reduced_reason": answer["reduced_reason"],
        "remaining_today": answer["remaining_today"],
    }
    await fil.finish_turn(run.base, run.memory, run.turn, issue="repondu", response=reply)
    if answer["mode"] == "rest":
        outbox.send("limite", {"back_at": answer["back_at"]})
    outbox.send("fin", reply)


async def _interrupt(run: TurnRun, outbox: _Outbox, issue: str) -> None:
    outbox.fail(issue)
    await _close_quietly(run, issue)


async def _close_quietly(run: TurnRun, issue: str) -> None:
    try:
        await fil.interrupt_turn(run.base, run.turn, issue=issue)
    except Exception:
        # Le bail expire seul en 90 s : le fil se libère sans cette fermeture.
        logger.warning("Le tour coupé (%s) ne s'est pas fermé.", issue, exc_info=True)
