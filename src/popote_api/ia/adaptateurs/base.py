"""Ce que le routeur sait d'un modèle : l'appel, le résultat, les erreurs typées et le modèle simulé de la CI.

Aucun SDK ici. Chaque adaptateur traduit son fournisseur vers ces types, une seule fois : l'état du graphe ne
porte que du texte et des blocs neutres, si bien qu'un nœud se rejoue chez un autre fournisseur. Les erreurs
gardent leur cause (`raise … from`), jamais son texte : celui du fournisseur peut recopier la charge.
"""

import asyncio
import logging
import math
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, ClassVar, Final, Protocol

from pydantic import BaseModel, ValidationError

from popote_api.ia.llm_config import LimitUnit, LimitWindow, ThinkingLevel

journal = logging.getLogger("popote_api.ia")


class Role(StrEnum):
    USER = "user"
    MODEL = "model"


@dataclass(frozen=True)
class Text:
    text: str


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True)
class ToolResult:
    name: str
    content: str


@dataclass(frozen=True)
class Image:
    """Une photo, pour un modèle qui voit seulement : un adaptateur sans vision refuse de la traduire."""

    data: bytes = field(repr=False)
    mime_type: str


type Block = Text | ToolCall | ToolResult | Image


def _check_signatures(blocks: tuple[Block, ...], signatures: tuple[bytes | None, ...]) -> None:
    if signatures and len(signatures) != len(blocks):
        raise ValueError(
            f"{len(signatures)} signatures pour {len(blocks)} blocs : une signature va avec un bloc"
        )


@dataclass(frozen=True)
class Message:
    role: Role
    blocks: tuple[Block, ...]
    # Les signatures de réflexion d'un message du modèle, une par bloc ou aucune : opaques, rendues telles
    # quelles au fournisseur dans le tour d'outils, jamais gardées dans l'état du graphe.
    signatures: tuple[bytes | None, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        _check_signatures(self.blocks, self.signatures)


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: Mapping[str, Any]


@dataclass(frozen=True)
class Call:
    link: str
    system: str
    messages: tuple[Message, ...]
    # Réflexion comprise : c'est sur elle que se réserve le pire cas.
    max_output_tokens: int
    timeout_seconds: float
    thinking: ThinkingLevel | None = None
    tools: tuple[Tool, ...] = ()
    # La voix d'un maillon qui parle, écrite dans sa chaîne ; jamais celle que le fournisseur choisirait.
    voice: str | None = None


@dataclass(frozen=True)
class TranscriptionCall:
    link: str
    audio: bytes = field(repr=False)
    mime_type: str
    timeout_seconds: float
    # Les mots du foyer que le modèle doit savoir entendre ; seul Gemini en prend.
    vocabulary: tuple[str, ...] = ()


@dataclass(frozen=True)
class Usage:
    # Hors cache : les jetons lus du cache se paient à leur prix.
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    audio_seconds: float = 0

    def __add__(self, other: "Usage") -> "Usage":
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            cached_input_tokens=self.cached_input_tokens + other.cached_input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            thinking_tokens=self.thinking_tokens + other.thinking_tokens,
            audio_seconds=self.audio_seconds + other.audio_seconds,
        )


@dataclass(frozen=True)
class Remaining:
    """Le reste d'une limite du maillon, tel que le fournisseur le dit : le routeur y recale son compteur."""

    unit: LimitUnit
    window: LimitWindow
    remaining: int
    resets_in_seconds: float | None


@dataclass(frozen=True)
class Result:
    link: str
    blocks: tuple[Block, ...]
    usage: Usage
    signatures: tuple[bytes | None, ...] = field(default=(), repr=False)
    remaining: tuple[Remaining, ...] = ()

    def __post_init__(self) -> None:
        _check_signatures(self.blocks, self.signatures)

    @property
    def text(self) -> str:
        return "".join(block.text for block in self.blocks if isinstance(block, Text))

    def as_message(self) -> Message:
        """Le tour du modèle, à renvoyer avec les résultats de ses outils."""
        return Message(Role.MODEL, self.blocks, self.signatures)


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class AudioChunk:
    """Un morceau du son d'une phrase : PCM 16 bits signé, petit-boutiste, 24 kHz, mono."""

    pcm: bytes = field(repr=False)


@dataclass(frozen=True)
class Structured[T: BaseModel]:
    value: T
    result: Result


class ModelError(Exception):
    """Une erreur de modèle traduite pour le routeur ; `code` la nomme dans le journal et la trace."""

    code: ClassVar[str]
    message: ClassVar[str]

    def __str__(self) -> str:
        return self.message


class TransientError(ModelError):
    """Minute dépassée, `429` non classé, `5xx`, délai, coupure : le maillon se repose, l'appel continue."""

    code = "transitoire"
    message = "Le modèle n'a pas répondu à temps."

    def __init__(self, retry_after: float | None = None) -> None:
        super().__init__()
        self.retry_after = retry_after


class DailyQuotaError(ModelError):
    code = "quota_jour"
    message = "Le quota du jour du modèle est épuisé."


class NoBalanceError(ModelError):
    code = "solde_nul"
    message = "Le solde prépayé est nul."


class AccessDeniedError(ModelError):
    code = "acces_refuse"
    message = "La clé du modèle est refusée."


class ModelRemovedError(ModelError):
    """Le modèle épinglé n'existe plus chez le fournisseur : son maillon est retiré, l'appel va ailleurs."""

    code = "modele_retire"
    message = "Le modèle n'existe plus chez le fournisseur."


class RefusalError(ModelError):
    """Le modèle refuse : aucun autre ne rejoue ce qu'il a refusé."""

    code = "refus"
    message = "Le modèle a refusé de répondre."


class RequestError(ModelError):
    """Une requête invalide : la rejouer ailleurs ne la rendrait pas valide."""

    code = "requete"
    message = "La requête au modèle est invalide."


class InvalidOutputError(ModelError):
    code = "sortie_invalide"
    message = "La sortie du modèle ne suit pas son schéma."

    def __init__(self, feedback: str) -> None:
        super().__init__()
        # Ce qui n'allait pas, sans les valeurs : c'est ce qu'on renvoie au modèle pour la reprise.
        self.feedback = feedback


# Une réponse arrêtée par le plafond de sortie n'est pas finie, même si son début se lit bien : « Je regarde
# le budget. » a perdu l'appel d'outil qui suivait.
OUTPUT_CUT: Final = "elle a été coupée par le plafond de sortie, fais plus court"


class SpeechCutError(ModelError):
    """Le son s'est arrêté au milieu d'une phrase : repris ailleurs, son début s'entendrait deux fois."""

    code = "voix_coupee"
    message = "La voix s'est arrêtée au milieu d'une phrase."


class InputTooLongError(ModelError):
    code = "entree_trop_longue"
    message = "L'entrée dépasse le plafond de la tâche."


_SUBSCHEMA_MAPS = frozenset({"properties", "$defs"})
_SUBSCHEMAS = frozenset({"items", "additionalProperties", "not"})
_SUBSCHEMA_LISTS = frozenset({"anyOf", "allOf", "oneOf", "prefixItems"})


def map_subschemas(node: Mapping[str, Any], rewrite: Callable[[Any], Any]) -> dict[str, Any]:
    """Le nœud d'un schéma JSON, chaque sous-schéma passé par `rewrite`, le reste copié. Seuls les mots-clés
    qui portent des sous-schémas sont parcourus : une valeur par défaut, un exemple ou le nom d'une propriété
    ne sont pas des schémas."""
    mapped: dict[str, Any] = {}
    for key, value in node.items():
        if key in _SUBSCHEMA_MAPS and isinstance(value, dict):
            mapped[key] = {name: rewrite(schema) for name, schema in value.items()}
        elif key in _SUBSCHEMA_LISTS and isinstance(value, list):
            mapped[key] = [rewrite(schema) for schema in value]
        elif key in _SUBSCHEMAS:
            mapped[key] = rewrite(value)
        else:
            mapped[key] = value
    return mapped


def parse_output[T: BaseModel](schema: type[T], raw: str) -> T:
    try:
        return schema.model_validate_json(raw)
    except ValidationError as error:
        problems = error.errors(include_input=False, include_url=False, include_context=False)
        feedback = "; ".join(
            f"{'.'.join(map(str, problem['loc'])) or 'racine'} : {problem['msg']}" for problem in problems
        )
        raise InvalidOutputError(feedback) from error


def retry_after_seconds(header: str | None) -> float | None:
    """L'en-tête `retry-after` en secondes ; absent, illisible ou négatif, il ne dit rien."""
    try:
        seconds = float(header or "")
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None


class ModelClient(Protocol):
    def stream(self, call: Call) -> AsyncIterator[TextDelta | Result]:
        """Le texte au fil de l'eau, puis un seul `Result`, en dernier."""
        ...

    async def structure[T: BaseModel](self, call: Call, schema: type[T]) -> Structured[T]: ...

    async def transcribe(self, call: TranscriptionCall) -> Result: ...

    def speak(self, call: Call) -> AsyncGenerator[AudioChunk | Result]:
        """Le son du texte de `call`, morceau par morceau, puis un seul `Result`, en dernier."""
        ...


NO_USAGE = Usage()


@dataclass(frozen=True)
class Reply:
    blocks: tuple[Block, ...]
    usage: Usage = NO_USAGE
    # Ce que les en-têtes du fournisseur diraient du reste de ses limites.
    remaining: tuple[Remaining, ...] = ()


@dataclass(frozen=True)
class Slow:
    seconds: float
    then: "Step"


type Step = Reply | Slow | ModelError


def reply(text: str, usage: Usage = NO_USAGE) -> Reply:
    return Reply((Text(text),), usage)


_CHUNK = 8


@dataclass
class SimulatedModel:
    """Rejoue, maillon par maillon, des réponses écrites d'avance, et garde chaque appel tel qu'il est parti.

    La CI n'a ni clé ni réseau : elle exerce les chaînes, les reprises et les erreurs par ce modèle.
    """

    scripts: dict[str, list[Step]]
    sent: list[Call | TranscriptionCall] = field(default_factory=list)

    async def _play(self, call: Call | TranscriptionCall) -> Result:
        self.sent.append(call)
        steps = self.scripts.get(call.link)
        if not steps:
            raise LookupError(f"{call.link} n'a plus de réponse écrite")
        step = steps.pop(0)
        try:
            async with asyncio.timeout(call.timeout_seconds):
                while isinstance(step, Slow):
                    await asyncio.sleep(step.seconds)
                    step = step.then
        except TimeoutError as error:
            raise TransientError() from error
        if isinstance(step, ModelError):
            raise step
        return Result(call.link, step.blocks, step.usage, remaining=step.remaining)

    async def stream(self, call: Call) -> AsyncIterator[TextDelta | Result]:
        result = await self._play(call)
        for start in range(0, len(result.text), _CHUNK):
            yield TextDelta(result.text[start : start + _CHUNK])
        yield result

    async def structure[T: BaseModel](self, call: Call, schema: type[T]) -> Structured[T]:
        result = await self._play(call)
        return Structured(parse_output(schema, result.text), result)

    async def transcribe(self, call: TranscriptionCall) -> Result:
        return await self._play(call)

    async def speak(self, call: Call) -> AsyncGenerator[AudioChunk | Result]:
        """Le texte de la réponse écrite tient lieu de son."""
        result = await self._play(call)
        pcm = result.text.encode()
        for start in range(0, len(pcm), _CHUNK):
            yield AudioChunk(pcm[start : start + _CHUNK])
        yield Result(call.link, (), result.usage, remaining=result.remaining)


def log_call(
    *,
    task: str,
    requested_link: str,
    duration_ms: float,
    result: Result | None = None,
    cost_microusd: int = 0,
    error: ModelError | None = None,
) -> None:
    """Une ligne par appel, sans contenu : ni la charge, ni la réponse, ni le texte du fournisseur."""
    fields: dict[str, Any] = {
        "ia_task": task,
        "ia_requested_link": requested_link,
        "ia_outcome": error.code if error else "ok",
        "ia_cost_microusd": cost_microusd,
        "ia_duration_ms": duration_ms,
    }
    if result is not None:
        fields |= {
            "ia_served_link": result.link,
            "ia_input_tokens": result.usage.input_tokens,
            "ia_cached_input_tokens": result.usage.cached_input_tokens,
            "ia_output_tokens": result.usage.output_tokens,
            "ia_thinking_tokens": result.usage.thinking_tokens,
        }
    if error is None:
        journal.info("Appel au modèle", extra=fields)
    else:
        journal.warning("Appel au modèle en échec", extra=fields, exc_info=error)
