"""La voix de Popote (plan socle 0.6, J2) : une réponse déjà écrite, dite phrase par phrase, en flux SSE.

La réponse est relue d'un tour fini, coupée en phrases parlables (`parlable.py` : la phrase qui porte un
montant devient « Je te l'affiche. ») et envoyée une phrase à la fois à la synthèse ; chaque morceau de son
part au client dès qu'il arrive, sans attendre la fin de la phrase.

Le texte est déjà à l'écran : quand la voix de Popote ne peut pas, l'appareil lit la suite avec sa voix à lui,
et rien n'est une erreur. Les raisons sont le plafond du foyer (`plafond`), une phrase qui porte un prénom, un
identifiant ou une adresse, qui ne part jamais (`donnee_personnelle`), aucune voix admise (`indisponible`),
une panne (`panne`) ou le temps de la route écoulé (`delai`). Une phrase coupée en plein son se relit en
entier : aucun mot ne manque.

Événements : `phrases` (`sentences`, toutes les phrases, d'abord), `son` (`sentence`, son rang ; `pcm`, en
base 64, du PCM 16 bits signé petit-boutiste, 24 kHz, mono), puis `fin` (`device_from`, le rang de la première
phrase que l'appareil lit, `null` si Popote a tout dit ; `reason`, `null` ou la raison).
"""

import asyncio
import base64
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from dataclasses import dataclass, replace
from typing import Final, Literal, Protocol
from uuid import UUID

import anyio
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from popote_api.ia.adaptateurs.base import AudioChunk, ModelError, Result
from popote_api.ia.charge import forbidden_kinds
from popote_api.ia.parlable import SpeakableSentences
from popote_api.ia.routeur import Outcome, Request, Router, Served
from popote_api.ia.segments import Segment
from popote_api.ia.sse import event
from popote_api.infra.db import Base

SPEAKING_TASK: Final = "parler"
# Sous le délai de 25 s de la route (`limites.Delai`) : la voix s'arrête elle-même avant d'être coupée. Lu à
# chaque réponse : les tests le raccourcissent.
VOICE_SECONDS = 23.0

type Reason = Literal["plafond", "donnee_personnelle", "indisponible", "panne", "delai"]

logger = logging.getLogger(__name__)


class SentenceVoice(Protocol):
    """Dit `sentence` en `seconds` au plus ; chaque morceau de son passe à `on_audio` dès qu'il arrive."""

    async def __call__(
        self, sentence: str, seconds: float, on_audio: Callable[[AudioChunk], None]
    ) -> Outcome[Result]: ...


@dataclass(frozen=True, slots=True)
class Speech:
    """Une réponse à dire. `voice` vaut `None` sans assistant ; `sentence_seconds` est le délai d'un appel
    de la synthèse ; `count_spoken_answer` compte la réponse au plafond du foyer, et rend faux s'il est
    atteint."""

    sentences: tuple[str, ...]
    member_names: tuple[str, ...]
    voice: SentenceVoice | None
    sentence_seconds: float
    count_spoken_answer: Callable[[], Awaitable[bool]]


def speakable_sentences(segments: Iterable[Segment]) -> tuple[str, ...]:
    sentences = SpeakableSentences()
    spoken = sentences.feed("".join(segment["v"] for segment in segments))
    return (*spoken, *sentences.close())


def popote_voice(router: Router, request: Request) -> SentenceVoice:
    """La voix du routeur : une phrase est un appel de la tâche `parler`, qui ne démarre un essai que s'il
    tient dans le temps donné."""

    async def say(sentence: str, seconds: float, on_audio: Callable[[AudioChunk], None]) -> Outcome[Result]:
        return await replace(router, deadline_seconds=seconds).speak(request, sentence, on_audio)

    return say


async def count_spoken_answer(base: Base, household: UUID) -> bool:
    async with base.connexion() as cursor:
        await cursor.execute("select private.ia_dit_une_reponse(%s) as counted", (household,))
        row = await cursor.fetchone()
    assert row is not None  # noqa: S101  # un select sans from rend toujours sa ligne
    return bool(row["counted"])


class VoiceStream(StreamingResponse):
    """La réponse du flux : la voix commence quand la réponse part, et s'arrête avec elle, même si le client
    s'en va au milieu d'une phrase (la synthèse se paie tant qu'elle court)."""

    media_type = "text/event-stream"

    def __init__(self, speech: Speech) -> None:
        self._speech = speech
        self._queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        super().__init__(
            _relay(self._queue),
            headers={"Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no"},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        speaker = asyncio.create_task(_speak(self._speech, self._queue))
        try:
            await super().__call__(scope, receive, send)
        finally:
            with anyio.CancelScope(shield=True):
                speaker.cancel()
                await asyncio.wait([speaker])


async def _relay(queue: asyncio.Queue[bytes | None]) -> AsyncIterator[bytes]:
    while (chunk := await queue.get()) is not None:
        yield chunk


async def _speak(speech: Speech, queue: asyncio.Queue[bytes | None]) -> None:
    queue.put_nowait(event("phrases", {"sentences": list(speech.sentences)}))
    device_from, reason = await _say_all(speech, queue)
    queue.put_nowait(event("fin", {"device_from": device_from, "reason": reason}))
    queue.put_nowait(None)


async def _say_all(speech: Speech, queue: asyncio.Queue[bytes | None]) -> tuple[int | None, Reason | None]:
    """Le rang de la première phrase que la voix de Popote n'a pas dite en entier, et pourquoi."""
    if not speech.sentences:
        return None, None
    if speech.voice is None:
        return 0, "indisponible"
    started = time.monotonic()
    rank = 0
    deadline = asyncio.timeout(VOICE_SECONDS)
    try:
        async with deadline:
            for rank, sentence in enumerate(speech.sentences):
                # Un prénom dans une réponse n'est pas une fuite : la phrase reste à l'appareil, sans alerte.
                if forbidden_kinds([sentence], speech.member_names):
                    return rank, "donnee_personnelle"
                if rank == 0 and not await speech.count_spoken_answer():
                    return rank, "plafond"
                remaining = VOICE_SECONDS - (time.monotonic() - started)
                if remaining < speech.sentence_seconds:
                    return rank, "delai"
                outcome = await speech.voice(sentence, remaining, _audio_of(queue, rank))
                if not isinstance(outcome, Served):
                    return rank, "indisponible"
    except ModelError:
        return rank, "panne"
    except Exception as error:
        if isinstance(error, TimeoutError) and deadline.expired():
            return rank, "delai"
        # Le message d'une exception peut porter le texte d'un fournisseur : seul son type sort.
        logger.error("Panne de la voix de Popote : %s", type(error).__name__)
        return rank, "panne"
    return None, None


def _audio_of(queue: asyncio.Queue[bytes | None], rank: int) -> Callable[[AudioChunk], None]:
    def send(chunk: AudioChunk) -> None:
        queue.put_nowait(event("son", {"sentence": rank, "pcm": base64.b64encode(chunk.pcm).decode()}))

    return send
