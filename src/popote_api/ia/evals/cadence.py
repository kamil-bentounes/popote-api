"""La cadence d'une passe sur un maillon gratuit, que ses limites bornent et non un prix (Groq, Cloudflare ;
plan des évaluations, § 1).

Une évaluation ne prend que `SHARE_OF_DAY` de chaque limite du jour : la clé de Groq sert aussi à l'appli et à
l'ancienne appli, le pool de neurones de Cloudflare à toutes les tâches. La minute et l'heure se tiennent
entières : elles se vident d'elles-mêmes. Chaque appel réserve son pire cas (son entrée comptée, sa sortie
maximale) dans chaque fenêtre de son maillon et de son palier, attend qu'il y tienne, puis compte l'usage
rendu à la place. Les fenêtres glissent : la part tient sur toute période de 24 h, quelle que soit l'heure où
le fournisseur remet ses compteurs à zéro.

Groq ne dit pas le reste du jour de ses jetons : la part se prend sur la limite entière, et un quota du jour
épuisé par ailleurs arrête la passe (`DailyQuotaError`). Une minute dépassée par l'appli (`TransientError`)
se réessaie après le délai que le fournisseur demande.
"""

import asyncio
import math
import time
from collections import deque
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from fractions import Fraction
from typing import Final

from pydantic import BaseModel

from popote_api.ia.adaptateurs.base import (
    AudioChunk,
    Call,
    InputTooLongError,
    ModelClient,
    Result,
    Structured,
    TextDelta,
    TranscriptionCall,
    TransientError,
    Usage,
)
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import LimitUnit, LimitWindow, LlmConfig, tier_of
from popote_api.ia.prix import call_units, estimate_input_tokens

SHARE_OF_DAY: Final = Fraction(2, 5)
# Une minute dépassée par l'appli se réessaie ; au-delà, la limite n'est plus celle que dit la configuration.
TRANSIENT_RETRIES: Final = 3
# Le délai d'un refus qui n'en dit pas : la fenêtre la plus courte.
_RETRY_SECONDS: Final = 60
_WINDOW_SECONDS: Final = {LimitWindow.MINUTE: 60, LimitWindow.HOUR: 3_600, LimitWindow.DAY: 86_400}
_UNIT_NAMES: Final = {
    LimitUnit.REQUESTS: "requêtes",
    LimitUnit.TOKENS: "jetons",
    LimitUnit.AUDIO_SECONDS: "secondes d'audio",
    LimitUnit.NEURONS: "neurones",
}
_WINDOW_NAMES: Final = {LimitWindow.MINUTE: "minute", LimitWindow.HOUR: "heure", LimitWindow.DAY: "jour"}


@dataclass
class _Use:
    at: float
    amount: int


@dataclass
class _Window:
    unit: LimitUnit
    window: LimitWindow
    allowance: int
    uses: deque[_Use] = field(default_factory=deque)

    def wait(self, now: float, amount: int) -> float:
        """Le temps qu'il faut à `amount` pour tenir dans la fenêtre ; 0 s'il y tient déjà."""
        seconds = _WINDOW_SECONDS[self.window]
        while self.uses and self.uses[0].at + seconds <= now:
            self.uses.popleft()
        excess = sum(use.amount for use in self.uses) + amount - self.allowance
        if excess <= 0:
            return 0.0
        for use in self.uses:
            excess -= use.amount
            if excess <= 0:
                return use.at + seconds - now
        raise AssertionError("un appel plus grand que la fenêtre est refusé avant d'attendre")

    def describe(self) -> str:
        return f"{self.allowance} par {_WINDOW_NAMES[self.window]}"


@dataclass(frozen=True)
class Reservation:
    uses: tuple[tuple[_Window, _Use], ...]


class Cadence:
    """Les fenêtres de chaque maillon et de chaque palier, partagées par toutes les passes d'une exécution."""

    def __init__(
        self,
        config: LlmConfig,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._config = config
        self._clock = clock
        self._sleep = sleep
        self._windows: dict[str, tuple[_Window, ...]] = {}
        self.waited_seconds = 0.0

    def _of(self, link: str) -> tuple[_Window, ...]:
        tier = ProviderTier(tier_of(link))
        owners = ((link, self._config.links[link].limits), (tier, self._config.providers[tier].limits))
        for owner, limits in owners:
            if owner not in self._windows:
                self._windows[owner] = tuple(
                    _Window(
                        limit.unit,
                        limit.window,
                        math.floor(limit.maximum * SHARE_OF_DAY)
                        if limit.window == LimitWindow.DAY
                        else limit.maximum,
                    )
                    for limit in limits
                )
        return self._windows[link] + self._windows[tier]

    def units(self, link: str, usage: Usage) -> dict[LimitUnit, int]:
        return call_units(self._config.links[link], usage)

    def worst(self, call: Call | TranscriptionCall, max_audio_seconds: int) -> dict[LimitUnit, int]:
        """La réserve d'un appel : son entrée comptée et sa sortie maximale ; pour une transcription, dont la
        durée ne se lit pas avant l'envoi, la durée maximale de sa tâche."""
        if isinstance(call, TranscriptionCall):
            return self.units(call.link, Usage(audio_seconds=max_audio_seconds))
        usage = Usage(input_tokens=estimate_input_tokens(call), output_tokens=call.max_output_tokens)
        return self.units(call.link, usage)

    def paces(self, link: str) -> bool:
        return bool(self._of(link))

    def exceeded(self, link: str, units: Mapping[LimitUnit, int]) -> str | None:
        """La limite où un appel ne tiendrait jamais, dite ; `None` s'il tient dans toutes."""
        for window in self._of(link):
            if (amount := units.get(window.unit, 0)) > window.allowance:
                return f"{amount} {_UNIT_NAMES[window.unit]} pour {window.describe()}"
        return None

    def days(self, link: str, units: Mapping[LimitUnit, int]) -> Fraction:
        """Les jours que ces unités prennent à la part du jour de la limite qui les borne le plus."""
        return max(
            (
                Fraction(units.get(window.unit, 0), window.allowance)
                for window in self._of(link)
                if window.window == LimitWindow.DAY
            ),
            default=Fraction(0),
        )

    async def reserve(self, link: str, units: Mapping[LimitUnit, int]) -> Reservation:
        """Attend que l'appel tienne dans chaque fenêtre, puis l'y compte pour son pire cas."""
        if self.exceeded(link, units) is not None:
            raise InputTooLongError()
        windows = self._of(link)
        while True:
            now = self._clock()
            wait = max((window.wait(now, units.get(window.unit, 0)) for window in windows), default=0.0)
            if wait <= 0:
                break
            await self.rest(wait)
        now = self._clock()
        uses = tuple((window, _Use(now, units.get(window.unit, 0))) for window in windows)
        for window, use in uses:
            window.uses.append(use)
        return Reservation(uses)

    def settle(self, reservation: Reservation, units: Mapping[LimitUnit, int]) -> None:
        for window, use in reservation.uses:
            use.amount = units.get(window.unit, 0)

    async def rest(self, seconds: float) -> None:
        self.waited_seconds += seconds
        await self._sleep(seconds)

    def pacing(self, client: ModelClient, *, max_audio_seconds: int) -> "PacedClient":
        return PacedClient(client, self, max_audio_seconds)


@dataclass
class PacedClient:
    """Un client dont chaque appel passe par la cadence."""

    client: ModelClient
    cadence: Cadence
    max_audio_seconds: int

    async def _reserve(self, call: Call | TranscriptionCall) -> Reservation:
        return await self.cadence.reserve(call.link, self.cadence.worst(call, self.max_audio_seconds))

    async def _sent[R](
        self, call: Call | TranscriptionCall, send: Callable[[], Awaitable[R]], usage: Callable[[R], Usage]
    ) -> R:
        for attempt in range(TRANSIENT_RETRIES + 1):
            reservation = await self._reserve(call)
            try:
                answer = await send()
            except TransientError as error:
                if attempt == TRANSIENT_RETRIES:
                    raise
                await self.cadence.rest(error.retry_after or _RETRY_SECONDS)
                continue
            self.cadence.settle(reservation, self.cadence.units(call.link, usage(answer)))
            return answer
        raise AssertionError("la dernière tentative rend ou lève")

    async def _streamed[E](
        self, call: Call, open_stream: Callable[[Call], AsyncIterator[E | Result]]
    ) -> AsyncGenerator[E | Result]:
        """Un flux ne se réessaie qu'avant son premier morceau : un morceau rendu ne se reprend pas."""
        for attempt in range(TRANSIENT_RETRIES + 1):
            reservation = await self._reserve(call)
            started = False
            try:
                async for event in open_stream(call):
                    started = True
                    if isinstance(event, Result):
                        self.cadence.settle(reservation, self.cadence.units(call.link, event.usage))
                    yield event
            except TransientError as error:
                if started or attempt == TRANSIENT_RETRIES:
                    raise
                await self.cadence.rest(error.retry_after or _RETRY_SECONDS)
                continue
            return

    def stream(self, call: Call) -> AsyncGenerator[TextDelta | Result]:
        return self._streamed(call, self.client.stream)

    async def structure[T: BaseModel](self, call: Call, schema: type[T]) -> Structured[T]:
        return await self._sent(
            call, lambda: self.client.structure(call, schema), lambda answer: answer.result.usage
        )

    async def transcribe(self, call: TranscriptionCall) -> Result:
        return await self._sent(call, lambda: self.client.transcribe(call), lambda answer: answer.usage)

    def speak(self, call: Call) -> AsyncGenerator[AudioChunk | Result]:
        return self._streamed(call, self.client.speak)
