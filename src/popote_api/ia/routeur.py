"""Le routeur de l'assistant : choisit le maillon d'un appel, le réserve, l'appelle, règle le réel, et passe
au suivant quand il le faut (§ 5 à § 7 du routeur, plan socle 0.5 IA).

C'est la seule couche de reprise : les SDK ne reprennent pas. Un appel essaie au plus trois maillons dans son
échéance ; un maillon sauté sans appel (état, palier coupé, reste sous le pire cas) ne compte pas. Aucune
transaction n'est tenue pendant l'appel au modèle : chaque lecture, réservation ou règlement est la sienne.
Une lecture déterministe passe d'abord par le cache de résultats du foyer (§ 9b) : servie de là, elle
n'appelle aucun modèle et ne lit ni ne réserve rien d'autre.
"""

import asyncio
import hashlib
import itertools
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Protocol, assert_never
from uuid import UUID

from pydantic import BaseModel, ValidationError

from popote_api.ia import alertes, cache, maillons, quota, reglage, trace
from popote_api.ia.adaptateurs.base import (
    NO_USAGE,
    AccessDeniedError,
    AudioChunk,
    Call,
    DailyQuotaError,
    Image,
    InputTooLongError,
    InvalidOutputError,
    Message,
    ModelClient,
    ModelError,
    ModelRemovedError,
    NoBalanceError,
    RefusalError,
    Result,
    Role,
    SpeechCutError,
    Structured,
    Text,
    TextDelta,
    Tool,
    ToolCall,
    TranscriptionCall,
    TransientError,
    Usage,
    journal,
    log_call,
)
from popote_api.ia.alertes import Alert, AlertType
from popote_api.ia.cache import CachedReading, CacheInput, CacheToken, result_fingerprint, result_key
from popote_api.ia.charge import GuardedClient, PayloadRefusedError
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import (
    Capability,
    ChainEntry,
    DataClass,
    DatedSetting,
    LimitUnit,
    LimitWindow,
    LlmConfig,
    Task,
    ThinkingLevel,
    model_id_of,
    tier_of,
)
from popote_api.ia.maillons import LinkState, LinkStatus, RecalibrationSource, RouteState
from popote_api.ia.prix import (
    call_cost_microusd,
    call_units,
    estimate_input_tokens,
    worst_case_microusd,
    worst_case_units,
)
from popote_api.ia.trace import CallTrace, Mode
from popote_api.infra.db import Base

# Sous les 25 s de la requête qui attend : la lecture, les réservations et la trace tiennent dans le reste.
DEADLINE_SECONDS = 23.0
MAX_ATTEMPTS = 3
FIRST_REST = timedelta(seconds=60)
MAX_REST = timedelta(minutes=10)
SHORTEST_REST = timedelta(seconds=1)
RETIRED_BECAUSE = AccessDeniedError.code
# Une panne d'un fournisseur touche tous ses paliers : la troisième tentative va ailleurs.
PROVIDERS: Mapping[ProviderTier, str] = {
    ProviderTier.GEMINI_FREE: "gemini",
    ProviderTier.GEMINI_PAID: "gemini",
    ProviderTier.GROQ: "groq",
    ProviderTier.CLOUDFLARE: "cloudflare",
    ProviderTier.ANTHROPIC: "anthropic",
}


@dataclass(frozen=True, slots=True, kw_only=True)
class Request:
    """Un appel d'un nœud : `task` le nomme quand le nœud n'est pas dans `nodes:` de la configuration.

    `member_names` : les prénoms du foyer, que la charge ne porte jamais. `carries_health_data` : la charge
    porte une contrainte de santé, l'appel passe en D5. `keep_link` : un tour d'outils garde son maillon.
    `reason` : pourquoi le nœud relance un appel (`escalade`, `chiffre_retire`) ; il est le motif de la
    trace, avant celui d'un repli."""

    graph: str
    node: str
    task: str | None = None
    household_id: UUID
    person_id: UUID
    turn_id: UUID
    system: str
    messages: tuple[Message, ...]
    tools: tuple[Tool, ...] = ()
    member_names: tuple[str, ...]
    carries_health_data: bool = False
    keep_link: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class Served[R]:
    """`cache_token` : ce qui désigne la lecture gardée, que le nœud rend à la validation ; `cached` : servie
    du cache, sans appel (`attempts` vaut 0)."""

    value: R
    link: str
    mode: Mode
    attempts: int
    cached: bool = False
    cache_token: CacheToken | None = None


class UnavailableReason(StrEnum):
    """`limite` : un plafond ou un quota, l'heure de retour est connue ; `panne` : sans heure ; `coupe` : le
    kill switch ou `ia_paliers_coupes` ; `impossible` : aucun maillon n'a la capacité ou le droit."""

    LIMIT = "limite"
    OUTAGE = "panne"
    CUT = "coupe"
    IMPOSSIBLE = "impossible"


@dataclass(frozen=True, slots=True)
class Unavailable:
    task: str
    reason: UnavailableReason
    back_at: datetime | None


@dataclass(frozen=True, slots=True)
class Declined:
    """Le modèle a refusé : aucun autre ne rejoue ce qu'il a refusé."""

    task: str


@dataclass(frozen=True, slots=True)
class Restart:
    """Le maillon gardé par le tour d'outils n'a pas répondu : le nœud repart de son début."""

    task: str


type Outcome[R] = Served[R] | Unavailable | Declined | Restart


class Structurer(Protocol):
    """Ce qu'un graphe demande au routeur : une sortie structurée, ou ce qui l'empêche."""

    async def structure[T: BaseModel](self, request: Request, schema: type[T]) -> Outcome[Structured[T]]: ...


class RouterStore(Protocol):
    async def route_state(self, links: Sequence[str], dated_lines: Sequence[str]) -> RouteState: ...

    async def reserve_link(
        self, link: str, units: Mapping[LimitUnit, int]
    ) -> maillons.Granted | maillons.Refused: ...

    async def settle_link(self, link: str, reservation_id: UUID, actual: Mapping[LimitUnit, int]) -> None: ...

    async def recalibrate(
        self,
        link: str,
        unit: LimitUnit,
        window: LimitWindow,
        remaining: int,
        resets_at: datetime | None,
        source: RecalibrationSource,
    ) -> None: ...

    async def mark(self, link: str, state: LinkState, until: datetime | None, reason: str | None) -> None: ...

    async def restore(self, link: str) -> None: ...

    async def reserve_spend(
        self, household_id: UUID, person_id: UUID, microusd: int
    ) -> quota.Granted | quota.Refused: ...

    async def settle_spend(self, reservation_id: UUID, cost_microusd: int) -> None: ...

    async def zero_balance(self) -> None: ...

    async def record(self, call: CallTrace) -> None: ...

    async def alert(self, alert: Alert) -> None: ...

    async def watch(self, task: str) -> None: ...

    async def read_cached(self, household_id: UUID, person_id: UUID, key: str) -> CachedReading | None: ...

    async def keep_cached(
        self,
        household_id: UUID,
        person_id: UUID,
        key: str,
        task: str,
        reading: CachedReading,
        replacing: str | None,
    ) -> None: ...

    async def validate_cached(self, household_id: UUID, person_id: UUID, token: CacheToken) -> bool: ...

    async def household_setting(self, household_id: UUID, person_id: UUID) -> reglage.HouseholdSetting: ...


@dataclass(frozen=True)
class DatabaseStore:
    base: Base

    async def route_state(self, links: Sequence[str], dated_lines: Sequence[str]) -> RouteState:
        return await maillons.route_state(self.base, links, dated_lines)

    async def reserve_link(
        self, link: str, units: Mapping[LimitUnit, int]
    ) -> maillons.Granted | maillons.Refused:
        return await maillons.reserve(self.base, link, units)

    async def settle_link(self, link: str, reservation_id: UUID, actual: Mapping[LimitUnit, int]) -> None:
        await maillons.settle(self.base, link, reservation_id, actual)

    async def recalibrate(
        self,
        link: str,
        unit: LimitUnit,
        window: LimitWindow,
        remaining: int,
        resets_at: datetime | None,
        source: RecalibrationSource,
    ) -> None:
        await maillons.recalibrate(self.base, link, unit, window, remaining, resets_at, source)

    async def mark(self, link: str, state: LinkState, until: datetime | None, reason: str | None) -> None:
        await maillons.mark(self.base, link, state, until, reason)

    async def restore(self, link: str) -> None:
        await maillons.restore(self.base, link)

    async def reserve_spend(
        self, household_id: UUID, person_id: UUID, microusd: int
    ) -> quota.Granted | quota.Refused:
        return await quota.reserve(self.base, household_id, person_id, microusd)

    async def settle_spend(self, reservation_id: UUID, cost_microusd: int) -> None:
        await quota.settle(self.base, reservation_id, cost_microusd)

    async def zero_balance(self) -> None:
        await quota.zero_balance(self.base)

    async def record(self, call: CallTrace) -> None:
        await trace.record(self.base, call)

    async def alert(self, alert: Alert) -> None:
        await alertes.raise_alert(self.base, alert)

    async def watch(self, task: str) -> None:
        await alertes.watch(self.base, task)

    async def read_cached(self, household_id: UUID, person_id: UUID, key: str) -> CachedReading | None:
        return await cache.read(self.base, household_id, person_id, key)

    async def keep_cached(
        self,
        household_id: UUID,
        person_id: UUID,
        key: str,
        task: str,
        reading: CachedReading,
        replacing: str | None,
    ) -> None:
        await cache.keep(self.base, household_id, person_id, key, task, reading, replacing)

    async def validate_cached(self, household_id: UUID, person_id: UUID, token: CacheToken) -> bool:
        return await cache.validate(self.base, household_id, person_id, token)

    async def household_setting(self, household_id: UUID, person_id: UUID) -> reglage.HouseholdSetting:
        return await reglage.read_for_router(self.base, household_id, person_id)


@dataclass(frozen=True)
class Router:
    config: LlmConfig
    # Un palier sans client n'a pas de clé : ses maillons sont absents.
    clients: Mapping[ProviderTier, ModelClient]
    store: RouterStore
    deadline_seconds: float = DEADLINE_SECONDS

    async def structure[T: BaseModel](
        self, request: Request, schema: type[T], cache_input: CacheInput | None = None
    ) -> Outcome[Structured[T]]:
        """Avec `cache_input`, la lecture déjà faite pour le foyer est rendue sans appel, et une lecture
        servie est gardée ; seule une tâche à `result_cache` en a une."""

        async def invoke(client: ModelClient, call: Call) -> tuple[Structured[T], Result]:
            structured = await client.structure(call, schema)
            return structured, structured.result

        if cache_input is None:
            return await _Routing(self, request, invoke).run()
        task_name = request.task or self.config.nodes[request.node]
        if not self.config.tasks[task_name].result_cache:
            raise ValueError(f"la tâche {task_name} ne garde pas ses lectures")
        started = time.monotonic()
        key = result_key(task_name, schema, cache_input)
        kept = await self.store.read_cached(request.household_id, request.person_id, key)
        stale = None
        if kept is not None:
            try:
                value = schema.model_validate(kept.result)
            except ValidationError:
                # Gardée sous une autre forme du même schéma : la lecture se refait et remplace celle-ci, même
                # validée, puisqu'elle ne servirait plus jamais.
                stale = kept.fingerprint
            else:
                await self._record_cached(request, task_name, kept, started)
                return Served(
                    Structured(value, Result(kept.link, (), NO_USAGE)),
                    kept.link,
                    kept.mode,
                    attempts=0,
                    cached=True,
                    cache_token=CacheToken(key, kept.fingerprint),
                )
        outcome = await _Routing(self, request, invoke).run()
        if not isinstance(outcome, Served):
            return outcome
        result = outcome.value.value.model_dump(mode="json")
        reading = CachedReading(result, result_fingerprint(result), outcome.link, outcome.mode)
        await self.store.keep_cached(request.household_id, request.person_id, key, task_name, reading, stale)
        return replace(outcome, cache_token=CacheToken(key, reading.fingerprint))

    async def validate_cached(self, household_id: UUID, person_id: UUID, token: CacheToken) -> bool:
        """La personne a validé la lecture rendue avec `token` : le foyer la garde 30 jours. Faux si elle a
        expiré, ou si une autre l'a remplacée entre-temps."""
        return await self.store.validate_cached(household_id, person_id, token)

    async def complete(self, request: Request) -> Outcome[Result]:
        """Le texte entier, ou les appels d'outils du modèle ; une réponse vide se reprend comme un JSON
        invalide."""

        async def invoke(client: ModelClient, call: Call) -> tuple[Result, Result]:
            result = await _last_result(client.stream(call))
            if not result.text.strip() and not any(isinstance(block, ToolCall) for block in result.blocks):
                raise InvalidOutputError("réponse vide")
            return result, result

        return await _Routing(self, request, invoke).run()

    async def transcribe(
        self, request: Request, audio: bytes, mime_type: str, vocabulary: tuple[str, ...] = ()
    ) -> Outcome[Result]:
        """Le texte dit dans `audio` ; `vocabulary` aide le modèle qui en prend à entendre les mots du
        foyer."""

        async def invoke(client: ModelClient, call: Call) -> tuple[Result, Result]:
            result = await client.transcribe(
                TranscriptionCall(call.link, audio, mime_type, call.timeout_seconds, vocabulary)
            )
            return result, result

        return await _Routing(self, request, invoke).run()

    async def speak(
        self, request: Request, text: str, on_audio: Callable[[AudioChunk], None]
    ) -> Outcome[Result]:
        """`text` dit par la voix du maillon, chaque morceau de son passé à `on_audio` dès qu'il arrive. Un
        son commencé ne se reprend sur aucun autre maillon : une panne après le premier morceau lève
        `SpeechCutError`, et la personne n'entend jamais deux fois le début d'une phrase."""
        heard = False

        async def invoke(client: ModelClient, call: Call) -> tuple[Result, Result]:
            nonlocal heard
            result = None
            try:
                async with aclosing(client.speak(call)) as events:
                    async for event in events:
                        if isinstance(event, AudioChunk):
                            heard = True
                            on_audio(event)
                        else:
                            result = event
            except ModelError as error:
                if heard:
                    raise SpeechCutError() from error
                raise
            if result is None or not heard:
                # Un flux coupé avant son résultat, ou une réponse sans son : une coupure.
                raise SpeechCutError() if heard else TransientError()
            return result, result

        def timed_out() -> ModelError:
            return SpeechCutError() if heard else TransientError()

        spoken = replace(request, messages=(Message(Role.USER, (Text(text),)),))
        return await _Routing(self, spoken, invoke, timed_out).run()

    async def _record_cached(
        self, request: Request, task_name: str, kept: CachedReading, started: float
    ) -> None:
        await self.store.record(
            CallTrace(
                person_id=request.person_id,
                turn_id=request.turn_id,
                graph=request.graph,
                node=request.node,
                task=task_name,
                requested_link=kept.link,
                served_link=kept.link,
                provider=PROVIDERS[ProviderTier(tier_of(kept.link))],
                mode=kept.mode,
                cached=True,
                attempts=0,
                fallback_reason=None,
                usage=NO_USAGE,
                reserved_microusd=0,
                cost_microusd=0,
                target_cost_microusd=self.config.tasks[task_name].target_cost_microusd,
                duration_ms=int((time.monotonic() - started) * 1000),
                outcome="ok",
            )
        )


async def _last_result(events: AsyncIterator[TextDelta | Result]) -> Result:
    result = None
    async for event in events:
        if isinstance(event, Result):
            result = event
    if result is None:
        # Un flux coupé avant son résultat : une coupure, comme une connexion perdue.
        raise TransientError()
    return result


@dataclass(frozen=True, slots=True)
class _Candidate:
    entry: ChainEntry
    tier: ProviderTier
    max_input_tokens: int
    max_output_tokens: int
    tools: tuple[Tool, ...]
    thinking: ThinkingLevel | None
    # Sous le niveau de la tâche : admis `reduit`, ou une variante privée d'une capacité de la tâche.
    reduced: bool
    worst_case_microusd: int

    @property
    def link(self) -> str:
        return self.entry.link

    @property
    def paid(self) -> bool:
        return self.worst_case_microusd > 0

    @property
    def mode(self) -> Mode:
        return Mode.REDUCED if self.reduced else Mode.NORMAL


class _Stop(Exception):
    """Un refus qui vaut pour tous les maillons (kill switch, garde-fou par personne) : l'appel s'arrête."""

    def __init__(self, outcome: Unavailable) -> None:
        super().__init__()
        self.outcome = outcome


@dataclass(frozen=True, slots=True)
class _Skip:
    reason: UnavailableReason
    back_at: datetime | None


class _Routing[R]:
    """Un appel routé : son état ne vit que le temps de l'appel."""

    def __init__(
        self,
        router: Router,
        request: Request,
        invoke: Callable[[ModelClient, Call], Awaitable[tuple[R, Result]]],
        timed_out: Callable[[], ModelError] = TransientError,
    ) -> None:
        self.router = router
        self.config = router.config
        self.request = request
        self.invoke = invoke
        # L'erreur d'un appel qui dépasse son délai : une coupure, sauf si ce qu'il a déjà rendu l'interdit.
        self.timed_out = timed_out
        self.task_name = request.task or self.config.nodes[request.node]
        self.task: Task = self.config.tasks[self.task_name]
        self.started = time.monotonic()
        self.attempts = 0
        self.skips: list[_Skip] = []
        self.fallback_reason = request.reason
        self.outages: list[str] = []
        self.closed_tiers: set[ProviderTier] = set()
        self.paid_closed = False
        self.free_spend_cleared = False
        self.reserved_microusd = 0
        self.cost_microusd = 0
        self.usage = NO_USAGE
        self.state: RouteState
        self.requested: _Candidate
        self.last_tried: _Candidate | None = None

    @property
    def store(self) -> RouterStore:
        return self.router.store

    def _elapsed(self) -> float:
        return time.monotonic() - self.started

    def _now(self) -> datetime:
        """L'heure de la base, lue avec l'état, avancée du temps écoulé depuis."""
        return self.state.now + timedelta(seconds=self._elapsed())

    def _call(self, candidate: _Candidate, messages: tuple[Message, ...]) -> Call:
        return Call(
            link=candidate.link,
            system=self.request.system,
            messages=messages,
            max_output_tokens=candidate.max_output_tokens,
            timeout_seconds=self.task.timeout_seconds,
            thinking=candidate.thinking,
            tools=candidate.tools,
            voice=candidate.entry.voice,
        )

    def _input_tokens(self, tools: tuple[Tool, ...]) -> int:
        """Ce que la charge pèse, quel que soit le maillon : consignes, messages et outils envoyés."""
        payload = Call(
            "", self.request.system, self.request.messages, 0, self.task.timeout_seconds, tools=tools
        )
        return estimate_input_tokens(payload)

    def _data_classes(self) -> set[DataClass]:
        classes = {self.task.data_class}
        if self._has_image():
            classes.add(DataClass.D2)
        if self.request.carries_health_data:
            classes.add(DataClass.D5)
        return classes

    def _has_image(self) -> bool:
        return any(isinstance(block, Image) for message in self.request.messages for block in message.blocks)

    def _candidates(self) -> list[_Candidate]:
        """Ce qui peut servir sans rien lire en base : un maillon que la tâche peut choisir (admis, capable,
        le droit possible sur sa donnée), avec une clé, la capacité et le droit que l'appel demande, une
        entrée qui tient dans la forme d'appel."""
        request, task = self.request, self.task
        classes = self._data_classes()
        candidates = []
        for entry in self.config.selectable_chain(self.task_name):
            tier = ProviderTier(tier_of(entry.link))
            provider = self.config.providers[tier]
            variant = task.variants[entry.variant] if entry.variant is not None else None
            shape = variant or task
            # Une variante n'envoie d'outils que si elle les demande : `sans_outil` répond en une passe.
            tools = (
                request.tools if variant is None or Capability.TOOLS in variant.required_capabilities else ()
            )
            required = set(shape.required_capabilities)
            if self._has_image():
                required.add(Capability.VISION)
            if tools:
                required.add(Capability.TOOLS)
            model = self.config.models[model_id_of(entry.link)]
            if (
                tier not in self.router.clients
                or (request.keep_link is not None and entry.link != request.keep_link)
                or not required <= model.capabilities
                or not classes <= provider.data_classes | provider.dated_classes.keys()
                or self._input_tokens(tools) > shape.max_input_tokens
            ):
                continue
            candidates.append(
                _Candidate(
                    entry=entry,
                    tier=tier,
                    max_input_tokens=shape.max_input_tokens,
                    max_output_tokens=shape.max_output_tokens,
                    tools=tools,
                    thinking=(entry.thinking or task.thinking) if model.thinking_levels else None,
                    reduced=self.config.is_reduced(self.task_name, entry),
                    worst_case_microusd=worst_case_microusd(self.config, self.task_name, entry),
                )
            )
        return candidates

    def _order(self, candidates: list[_Candidate], setting: reglage.HouseholdSetting) -> list[_Candidate]:
        """Gratuit d'abord parmi les équivalents, le réduit en dernier, ou le payant en dernier si le
        préréglage le veut ; dans un groupe d'équivalence, la limite la plus proche la plus large d'abord, la
        rotation par le tour départageant les égalités. Le premier choisi par le foyer passe en tête, le
        reste ne bouge pas."""
        if setting.paid_last(self.config):
            ranked = sorted(candidates, key=lambda candidate: (candidate.paid, candidate.reduced))
        else:
            ranked = sorted(candidates, key=lambda candidate: (candidate.reduced, candidate.paid))
        digest = hashlib.sha256(self.request.turn_id.bytes).digest()
        ordered: list[_Candidate] = []
        for _, run in itertools.groupby(
            ranked, key=lambda candidate: candidate.entry.group or candidate.link
        ):
            members = list(run)
            turn = int.from_bytes(digest[:8]) % len(members)
            members = members[turn:] + members[:turn]
            members.sort(key=lambda candidate: -self._margin(candidate))
            ordered += members
        choice = setting.choice(self.config, self.task_name)
        chosen = next(
            (index for index, candidate in enumerate(ordered) if choice and candidate.link == choice.first),
            None,
        )
        if choice is None or chosen is None:
            return ordered
        head = ordered.pop(chosen)
        if choice.thinking is not None and head.thinking is not None:
            head = replace(head, thinking=choice.thinking)
        return [head, *ordered]

    def _margin(self, candidate: _Candidate) -> Decimal:
        margin = self.state.links[candidate.link].margin
        return Decimal(1) if margin is None else margin

    def _skip(self, reason: UnavailableReason, code: str, back_at: datetime | None = None) -> None:
        self.skips.append(_Skip(reason, back_at))
        if self.fallback_reason is None:
            self.fallback_reason = code

    async def run(self) -> Outcome[R]:
        if self._input_tokens(self.request.tools) > self.task.max_input_tokens:
            raise InputTooLongError()
        candidates = self._candidates()
        if not candidates:
            return self._unreachable()
        links = list(dict.fromkeys(candidate.link for candidate in candidates))
        self.state, setting = await asyncio.gather(
            self.store.route_state(links, [str(line) for line in DatedSetting]),
            self.store.household_setting(self.request.household_id, self.request.person_id),
        )
        candidates = [candidate for candidate in candidates if self._opened(candidate)]
        if not candidates:
            return self._unreachable()
        queue = self._order(candidates, setting)
        self.requested = queue[0]
        try:
            while queue and self.attempts < MAX_ATTEMPTS:
                candidate = self._next(queue)
                if not self._open(candidate):
                    continue
                if not self._fits():
                    self._skip(UnavailableReason.OUTAGE, "echeance")
                    break
                served = await self._try(candidate)
                if served is not None:
                    return served
        except _Stop as stop:
            await self._record(None, "indisponible", Mode.REST)
            return stop.outcome
        except RefusalError:
            await self._record(None, RefusalError.code, self._tried_mode())
            return Declined(self.task_name)
        except ModelError as error:
            # Une requête invalide ou une charge refusée ne se rejouent nulle part.
            await self._record(None, error.code, self._tried_mode())
            raise
        if self.request.keep_link is not None:
            await self._record(None, "relance", Mode.REST)
            return Restart(self.task_name)
        await self._record(None, "indisponible", Mode.REST)
        return self._unavailable()

    def _fits(self) -> bool:
        """Un essai ne démarre que si son délai tient dans ce qui reste de l'échéance."""
        return self.task.timeout_seconds <= self.router.deadline_seconds - self._elapsed()

    def _opened(self, candidate: _Candidate) -> bool:
        """Le palier et la classe de la donnée ouverts par leur ligne datée : une décision écrite, pas un état
        du maillon ; le maillon qui ne l'a pas n'est pas demandé."""
        provider = self.config.providers[candidate.tier]
        posed = self.state.posed
        dated = {data_class for data_class, line in provider.dated_classes.items() if line in posed}
        return (provider.active or provider.activated_by in posed) and self._data_classes() <= (
            provider.data_classes | dated
        )

    def _unreachable(self) -> Restart | Unavailable:
        """Aucun maillon n'a la capacité, le droit ou la clé : aucune trace, l'appel n'a rien demandé."""
        if self.request.keep_link is not None:
            return Restart(self.task_name)
        return Unavailable(self.task_name, UnavailableReason.IMPOSSIBLE, None)

    def _unavailable(self) -> Unavailable:
        """La raison la plus utile à la personne d'abord : une limite a une heure de retour."""
        for reason in UnavailableReason:
            skips = [skip for skip in self.skips if skip.reason == reason]
            if skips:
                times = [skip.back_at for skip in skips if skip.back_at is not None]
                back_at = min(times) if reason == UnavailableReason.LIMIT and times else None
                return Unavailable(self.task_name, reason, back_at)
        return Unavailable(self.task_name, UnavailableReason.IMPOSSIBLE, None)

    def _tried_mode(self) -> Mode:
        return Mode.REST if self.last_tried is None else self.last_tried.mode

    def _next(self, queue: list[_Candidate]) -> _Candidate:
        """Deux pannes du même fournisseur : la dernière tentative va chez un autre, s'il y en a un."""
        if len(self.outages) == MAX_ATTEMPTS - 1 and len(set(self.outages)) == 1:
            failing = self.outages[0]
            for index, candidate in enumerate(queue):
                if PROVIDERS[candidate.tier] != failing:
                    return queue.pop(index)
        return queue.pop(0)

    def _open(self, candidate: _Candidate) -> bool:
        """Le palier et le maillon ni coupés ni fermés pour l'appel, le maillon disponible : sinon sauté sans
        appel."""
        if candidate.tier in self.state.cut or candidate.link in self.state.cut:
            self._skip(UnavailableReason.CUT, "coupe")
            return False
        if candidate.tier in self.closed_tiers:
            self._skip(UnavailableReason.OUTAGE, RETIRED_BECAUSE)
            return False
        if candidate.paid and self.paid_closed:
            self._skip(UnavailableReason.LIMIT, "plafond")
            return False
        status = self.state.links[candidate.link]
        match status.state:
            case LinkState.OK:
                return True
            case LinkState.RETIRED:
                self._skip(UnavailableReason.OUTAGE, status.state)
                return False
            case LinkState.REST | LinkState.EXHAUSTED:
                if status.until is not None and status.until <= self._now():
                    return True
                reason = (
                    UnavailableReason.LIMIT
                    if status.state == LinkState.EXHAUSTED
                    else UnavailableReason.OUTAGE
                )
                self._skip(reason, status.state, status.until)
                return False
            case _:
                assert_never(status.state)

    async def _reserve(self, candidate: _Candidate) -> tuple[UUID | None, UUID | None] | None:
        """Le maillon, puis la dépense ; la réservation de maillon est rendue si la dépense refuse. `None` :
        sauté sans appel."""
        granted = await self.store.reserve_link(
            candidate.link, worst_case_units(self.config, self.task_name, candidate.entry)
        )
        if isinstance(granted, maillons.Refused):
            outage = granted.cause in (maillons.RefusalCause.RETIRED, maillons.RefusalCause.REST)
            self._skip(
                UnavailableReason.OUTAGE if outage else UnavailableReason.LIMIT,
                granted.cause,
                granted.back_at,
            )
            return None
        if candidate.paid or not self.free_spend_cleared:
            try:
                spend = await self.store.reserve_spend(
                    self.request.household_id, self.request.person_id, candidate.worst_case_microusd
                )
            except BaseException:
                await self._release_link(candidate, granted.reservation_id)
                raise
            if isinstance(spend, quota.Refused):
                await self._release_link(candidate, granted.reservation_id)
                self._refused_spend(spend)
                return None
            self.free_spend_cleared = self.free_spend_cleared or not candidate.paid
            return granted.reservation_id, spend.reservation_id
        return granted.reservation_id, None

    async def _release_link(self, candidate: _Candidate, reservation_id: UUID | None) -> None:
        """Aucune requête n'est partie : le maillon ne compte rien. Même annulé, sinon l'échéance de la
        réservation compterait le pire cas."""
        if reservation_id is not None:
            await asyncio.shield(self.store.settle_link(candidate.link, reservation_id, _nothing()))

    def _refused_spend(self, refused: quota.Refused) -> None:
        match refused.cause:
            case quota.RefusalCause.OFF:
                raise _Stop(Unavailable(self.task_name, UnavailableReason.CUT, None))
            case quota.RefusalCause.PERSON:
                raise _Stop(Unavailable(self.task_name, UnavailableReason.LIMIT, refused.back_at))
            case (
                quota.RefusalCause.BALANCE
                | quota.RefusalCause.GLOBAL
                | quota.RefusalCause.MONTH
                | quota.RefusalCause.DAY
            ):
                # Le plafond payant vaut pour tout maillon payant : la chaîne continue sur le gratuit.
                self.paid_closed = True
                self._skip(UnavailableReason.LIMIT, f"plafond_{refused.cause}", refused.back_at)
            case _:
                assert_never(refused.cause)

    async def _try(self, candidate: _Candidate) -> Served[R] | None:
        """Une tentative, et sa reprise sur le même maillon si la sortie ne suit pas son schéma."""
        messages = self.request.messages
        retried = False
        while True:
            reservations = await self._reserve(candidate)
            if reservations is None:
                return None
            self.attempts += 1
            self.last_tried = candidate
            self.reserved_microusd += candidate.worst_case_microusd
            call = self._call(candidate, messages)
            started = time.monotonic()
            try:
                value, result = await self._invoke(candidate, call)
            except ModelError as error:
                await self._settle_failure(candidate, call, reservations, error)
                log_call(
                    task=self.task_name,
                    requested_link=self.requested.link,
                    duration_ms=(time.monotonic() - started) * 1000,
                    error=error,
                )
                if (
                    isinstance(error, InvalidOutputError)
                    and not retried
                    and self.attempts < MAX_ATTEMPTS
                    and self._fits()
                    # Une voix lirait la correction à voix haute.
                    and Capability.VOICE not in self.task.required_capabilities
                ):
                    # Ce qui n'allait pas, sans les valeurs : une reprise, sur le même maillon.
                    correction = Text(f"Ta réponse n'était pas valide : {error.feedback}.")
                    messages = (*messages, Message(Role.USER, (correction,)))
                    retried = True
                    continue
                await self._after_failure(candidate, error)
                return None
            except BaseException:
                # Annulé ou en panne pendant l'appel : la requête a pu partir et être facturée, elle compte au
                # pire cas tout de suite plutôt qu'à l'échéance de ses réservations.
                await asyncio.shield(self._settle_failure(candidate, call, reservations, TransientError()))
                raise
            await self._settle_success(candidate, reservations, result)
            log_call(
                task=self.task_name,
                requested_link=self.requested.link,
                duration_ms=(time.monotonic() - started) * 1000,
                result=result,
                cost_microusd=call_cost_microusd(self.config.links[candidate.link], result.usage),
            )
            await self._record(candidate, "ok", candidate.mode)
            return Served(value, candidate.link, candidate.mode, self.attempts)

    async def _invoke(self, candidate: _Candidate, call: Call) -> tuple[R, Result]:
        client = GuardedClient(self.router.clients[candidate.tier], self.request.member_names)
        try:
            async with asyncio.timeout(call.timeout_seconds):
                return await self.invoke(client, call)
        except TimeoutError as error:
            raise self.timed_out() from error

    async def _settle_success(
        self, candidate: _Candidate, reservations: tuple[UUID | None, UUID | None], result: Result
    ) -> None:
        link_reservation, spend_reservation = reservations
        cost = call_cost_microusd(self.config.links[candidate.link], result.usage)
        if link_reservation is not None:
            await self.store.settle_link(
                candidate.link, link_reservation, call_units(self.config.links[candidate.link], result.usage)
            )
        if spend_reservation is not None:
            await self.store.settle_spend(spend_reservation, cost)
        now = self._now()
        for remaining in result.remaining:
            resets_at = (
                None
                if remaining.resets_in_seconds is None
                else now + timedelta(seconds=remaining.resets_in_seconds)
            )
            await self.store.recalibrate(
                candidate.link,
                remaining.unit,
                remaining.window,
                remaining.remaining,
                resets_at,
                RecalibrationSource.HEADER,
            )
        status = self.state.links[candidate.link]
        if status.state in (LinkState.REST, LinkState.EXHAUSTED):
            # Le repos était échu : le disjoncteur se referme, le prochain repartira de 60 s.
            await self.store.restore(candidate.link)
        self.cost_microusd += cost
        self.usage = _sum(self.usage, result.usage)

    async def _settle_failure(
        self,
        candidate: _Candidate,
        call: Call,
        reservations: tuple[UUID | None, UUID | None],
        error: ModelError,
    ) -> None:
        """Un appel parti compte une requête et son entrée ; une charge refusée n'est jamais partie. Le coût
        inconnu d'un appel qui a pu être facturé est compté au pire cas."""
        link_reservation, spend_reservation = reservations
        left = not isinstance(error, PayloadRefusedError)
        if link_reservation is not None:
            actual = (
                {**_nothing(), LimitUnit.REQUESTS: 1, LimitUnit.TOKENS: estimate_input_tokens(call)}
                if left
                else _nothing()
            )
            await self.store.settle_link(candidate.link, link_reservation, actual)
        billed = isinstance(error, TransientError | InvalidOutputError | RefusalError | SpeechCutError)
        cost = candidate.worst_case_microusd if billed else 0
        if spend_reservation is not None:
            await self.store.settle_spend(spend_reservation, cost)
        self.cost_microusd += cost

    async def _after_failure(self, candidate: _Candidate, error: ModelError) -> None:
        """Ce que l'erreur dit du maillon (§ 6) ; lève ce qui arrête l'appel."""
        status = self.state.links[candidate.link]
        match error:
            case TransientError():
                await self._rest(candidate, status, error)
                self.outages.append(PROVIDERS[candidate.tier])
                self._skip(UnavailableReason.OUTAGE, error.code)
            case DailyQuotaError():
                await self.store.recalibrate(
                    candidate.link,
                    LimitUnit.REQUESTS,
                    LimitWindow.DAY,
                    0,
                    status.day_ends_at,
                    RecalibrationSource.TOO_MANY_REQUESTS,
                )
                if status.day_ends_at > self._now():
                    await self.store.mark(candidate.link, LinkState.EXHAUSTED, status.day_ends_at, error.code)
                self._skip(UnavailableReason.LIMIT, error.code, status.day_ends_at)
            case NoBalanceError():
                # Son alerte, `solde_nul`, est celle du solde à zéro : la surveillance de l'appel l'ouvre.
                await self.store.zero_balance()
                self.paid_closed = True
                self._skip(UnavailableReason.LIMIT, error.code)
            case AccessDeniedError():
                for link in self.config.links:
                    if tier_of(link) == candidate.tier:
                        await self.store.mark(link, LinkState.RETIRED, None, error.code)
                paid = candidate.tier == ProviderTier.GEMINI_PAID
                await self.store.alert(
                    Alert(
                        AlertType.PAID_ACCESS_DENIED if paid else AlertType.FREE_ACCESS_DENIED, candidate.tier
                    )
                )
                self.closed_tiers.add(candidate.tier)
                self._skip(UnavailableReason.OUTAGE, error.code)
            case ModelRemovedError():
                await self.store.mark(candidate.link, LinkState.RETIRED, None, error.code)
                await self.store.alert(Alert(AlertType.LINK_RETIRED, candidate.link))
                self._skip(UnavailableReason.OUTAGE, error.code)
            case InvalidOutputError():
                self._skip(UnavailableReason.OUTAGE, error.code)
            case PayloadRefusedError():
                _payload_refused(candidate.tier)
                raise error
            case _:
                raise error

    async def _rest(self, candidate: _Candidate, status: LinkStatus, error: TransientError) -> None:
        """Le disjoncteur : `retry-after` s'il est dit, sinon 60 s, puis au moins le double du repos
        précédent, jusqu'à 10 minutes. Un repos échu depuis plus de 10 minutes ne compte plus : la série
        repart."""
        now = self._now()
        streak = (
            status.state == LinkState.REST
            and status.reason == TransientError.code
            and status.until is not None
            and status.since is not None
        )
        if streak and status.until is not None and now - status.until >= MAX_REST:
            await self.store.restore(candidate.link)
            streak = False
        if error.retry_after is not None:
            rest = min(MAX_REST, max(SHORTEST_REST, timedelta(seconds=error.retry_after)))
        elif streak and status.until is not None and status.since is not None:
            rest = min(MAX_REST, max(FIRST_REST, 2 * (status.until - status.since)))
        else:
            rest = FIRST_REST
        await self.store.mark(candidate.link, LinkState.REST, now + rest, error.code)

    async def _record(self, served: _Candidate | None, outcome: str, mode: Mode) -> None:
        """La trace, puis, si un modèle a été appelé, la surveillance du solde et du coût de la tâche."""
        await self.store.record(
            CallTrace(
                person_id=self.request.person_id,
                turn_id=self.request.turn_id,
                graph=self.request.graph,
                node=self.request.node,
                task=self.task_name,
                requested_link=self.requested.link,
                served_link=None if served is None else served.link,
                provider=None if served is None else PROVIDERS[served.tier],
                mode=mode,
                cached=False,
                attempts=self.attempts,
                fallback_reason=self.fallback_reason,
                usage=self.usage,
                reserved_microusd=self.reserved_microusd,
                cost_microusd=self.cost_microusd,
                target_cost_microusd=self.task.target_cost_microusd,
                duration_ms=int(self._elapsed() * 1000),
                outcome=outcome,
            )
        )
        if self.attempts:
            await self.store.watch(self.task_name)


def _nothing() -> dict[LimitUnit, int]:
    return dict.fromkeys(LimitUnit, 0)


def _sum(first: Usage, second: Usage) -> Usage:
    return Usage(
        input_tokens=first.input_tokens + second.input_tokens,
        cached_input_tokens=first.cached_input_tokens + second.cached_input_tokens,
        output_tokens=first.output_tokens + second.output_tokens,
        thinking_tokens=first.thinking_tokens + second.thinking_tokens,
        audio_seconds=first.audio_seconds + second.audio_seconds,
    )


def _payload_refused(tier: ProviderTier) -> None:
    """Une charge refusée est un défaut du code qui l'a formée : journalisée à chaque fois, sans contenu."""
    journal.error("Alerte de l'assistant", extra={"ia_alert": PayloadRefusedError.code, "ia_tier": str(tier)})
