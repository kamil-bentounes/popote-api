"""L'adaptateur Groq : petits textes et dictée, au palier gratuit.

Une seule tentative (`max_retries=0`) : les reprises sont au routeur. Chaque réponse rend, dans
`Result.remaining`, ce que ses en-têtes disent du reste du jour (requêtes) et de la minute (jetons) : le
routeur y recale ses compteurs. Aucun modèle Groq du catalogue ne voit : une photo ne part jamais. La sortie
structurée part en JSON strict, sans flux ni outil (Groq ne les accepte pas ensemble).
"""

import asyncio
import json
import math
import os
import re
from collections.abc import AsyncIterator, Iterator, Mapping
from contextlib import contextmanager
from typing import Any, assert_never

import groq
import httpx
from groq.types import CompletionUsage
from groq.types.audio import Transcription
from groq.types.chat import ChatCompletion, ChatCompletionChunk
from pydantic import BaseModel, SecretStr

from popote_api.ia.adaptateurs.base import (
    AccessDeniedError,
    Call,
    DailyQuotaError,
    Image,
    InputTooLongError,
    InvalidOutputError,
    ModelError,
    RefusalError,
    Remaining,
    RequestError,
    Result,
    Role,
    Structured,
    Text,
    TextDelta,
    Tool,
    ToolCall,
    ToolResult,
    TranscriptionCall,
    TransientError,
    Usage,
    parse_output,
)
from popote_api.ia.config import AiSettings, ProviderTier
from popote_api.ia.llm_config import LimitUnit, LimitWindow, ThinkingLevel, model_id_of, tier_of

_BASE_URL = "https://api.groq.com"
_REASONING_EFFORTS = frozenset({ThinkingLevel.LOW, ThinkingLevel.MEDIUM, ThinkingLevel.HIGH})
_REFUSALS = frozenset({"content_filter"})
_INVALID_OUTPUTS = {
    "json_validate_failed": "le JSON rendu ne suivait pas le schéma",
    "tool_use_failed": "l'appel d'outil était mal formé",
}
_DAILY_LIMIT = re.compile(r"\bper day\b")
# Les en-têtes de Groq : `requests` parle toujours du jour, `tokens` toujours de la minute.
_HEADER_LIMITS = (
    ("requests", LimitUnit.REQUESTS, LimitWindow.DAY),
    ("tokens", LimitUnit.TOKENS, LimitWindow.MINUTE),
)
_DURATION_PART = re.compile(r"(\d+(?:\.\d+)?)(h|ms|m|s)")
_SECONDS_PER_UNIT = {"h": 3600, "m": 60, "s": 1, "ms": 0.001}
_SUBSCHEMA_MAPS = frozenset({"properties", "$defs"})
_SUBSCHEMAS = frozenset({"items", "additionalProperties", "not"})
_SUBSCHEMA_LISTS = frozenset({"anyOf", "allOf", "oneOf", "prefixItems"})
# Une dictée est facturée dix secondes au moins ; le palier gratuit n'en prend pas plus de 25 Mo.
_MINIMUM_AUDIO_SECONDS = 10.0
_MAX_AUDIO_BYTES = 25 * 1024 * 1024
_AUDIO_EXTENSIONS = {
    "audio/flac": "flac",
    "audio/mp4": "m4a",
    "audio/mpeg": "mp3",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/webm": "webm",
}


class GroqClient:
    def __init__(self, api_key: SecretStr, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        if "GROQ_CUSTOM_HEADERS" in os.environ:
            # Le SDK pose ces en-têtes après la clé : un `Authorization` mènerait la charge chez un autre.
            raise RuntimeError("GROQ_CUSTOM_HEADERS est posée sur l'hôte : la retirer avant d'appeler Groq")
        self._http = httpx.AsyncClient(transport=transport)
        self._client = groq.AsyncGroq(
            api_key=api_key.get_secret_value(),
            # Explicite : une variable `GROQ_BASE_URL` de l'hôte n'envoie pas la charge ailleurs.
            base_url=_BASE_URL,
            max_retries=0,
            http_client=self._http,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def stream(self, call: Call) -> AsyncIterator[TextDelta | Result]:
        request = _chat_request(call)
        deadline = asyncio.get_running_loop().time() + call.timeout_seconds
        answer = _Answer()
        with _translated_errors():
            # Le délai borne chaque attente du fournisseur, jamais le temps que l'appelant met à consommer.
            async with asyncio.timeout_at(deadline):
                raw = await self._client.chat.completions.with_raw_response.create(**request, stream=True)
                chunks = await raw.parse()
            try:
                while True:
                    try:
                        async with asyncio.timeout_at(deadline):
                            chunk = await anext(chunks)
                    except StopAsyncIteration:
                        break
                    if text := answer.add_chunk(chunk):
                        yield TextDelta(text)
            finally:
                await chunks.close()
        yield answer.result(call.link, _remaining(raw.headers))

    async def structure[T: BaseModel](self, call: Call, schema: type[T]) -> Structured[T]:
        if call.tools:
            raise ValueError("une sortie stricte et un outil ne partent jamais dans la même requête")
        request = _chat_request(call)
        request["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "reponse", "schema": _strict(schema.model_json_schema()), "strict": True},
        }
        with _translated_errors():
            async with asyncio.timeout(call.timeout_seconds):
                raw = await self._client.chat.completions.with_raw_response.create(**request)
                completion = await raw.parse()
        if not isinstance(completion, ChatCompletion):
            raise TransientError()
        answer = _Answer()
        answer.add_completion(completion)
        result = answer.result(call.link, _remaining(raw.headers))
        return Structured(parse_output(schema, result.text), result)

    async def transcribe(self, call: TranscriptionCall) -> Result:
        model = _model(call.link)
        if len(call.audio) > _MAX_AUDIO_BYTES:
            raise InputTooLongError()
        mime_type = call.mime_type.split(";", 1)[0].strip()
        extension = _AUDIO_EXTENSIONS.get(mime_type)
        file_name = f"dictee.{extension}" if extension else "dictee"
        with _translated_errors():
            async with asyncio.timeout(call.timeout_seconds):
                raw = await self._client.audio.transcriptions.with_raw_response.create(
                    model=model,
                    file=(file_name, call.audio, call.mime_type),
                    language="fr",
                    # `verbose_json` pour la durée : c'est elle que la limite d'audio compte.
                    response_format="verbose_json",
                    timeout=call.timeout_seconds,
                )
                transcription = await raw.parse()
        if not isinstance(transcription, Transcription):
            raise TransientError()
        duration = (transcription.model_extra or {}).get("duration")
        seconds = duration if isinstance(duration, int | float) and math.isfinite(duration) else 0
        return Result(
            call.link,
            (Text(transcription.text),),
            Usage(audio_seconds=max(seconds, _MINIMUM_AUDIO_SECONDS)),
            remaining=_remaining(raw.headers),
        )


def groq_client(settings: AiSettings) -> GroqClient | None:
    return GroqClient(settings.groq_api_key) if settings.groq_api_key is not None else None


def _model(link: str) -> str:
    if tier_of(link) != ProviderTier.GROQ:
        raise ValueError(f"{link} n'est pas un maillon {ProviderTier.GROQ}")
    return model_id_of(link)


def _chat_request(call: Call) -> dict[str, Any]:
    # Jamais de `temperature` : le défaut est celui que le fournisseur recommande à ses modèles à réflexion.
    request: dict[str, Any] = {
        "model": _model(call.link),
        "messages": _messages(call),
        "max_completion_tokens": call.max_output_tokens,
        # Le raisonnement n'irait nulle part ; au format brut, il se mêlerait au texte.
        "include_reasoning": False,
        "timeout": call.timeout_seconds,
    }
    if call.thinking is not None:
        if call.thinking not in _REASONING_EFFORTS:
            raise ValueError(f"Groq n'a pas la réflexion {call.thinking}")
        request["reasoning_effort"] = call.thinking.value
    if call.tools:
        request["tools"] = [_tool(tool) for tool in call.tools]
    return request


def _tool(tool: Tool) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {"name": tool.name, "description": tool.description, "parameters": dict(tool.parameters)},
    }


def _messages(call: Call) -> list[dict[str, Any]]:
    """Les messages au format de Groq ; un résultat d'outil y nomme son appel, que nos blocs ne nomment pas.

    Chaque appel du modèle reçoit un identifiant à l'envoi ; un résultat prend celui du premier appel encore
    sans réponse qui porte le même nom d'outil.
    """
    messages: list[dict[str, Any]] = [{"role": "system", "content": call.system}]
    unanswered: list[tuple[str, str]] = []
    for turn, message in enumerate(call.messages):
        texts: list[str] = []
        tool_calls: list[dict[str, Any]] = []
        for block in message.blocks:
            match block:
                case Text(text):
                    texts.append(text)
                case ToolCall(name, arguments) if message.role is Role.MODEL:
                    identifier = f"appel_{turn}_{len(tool_calls)}"
                    tool_calls.append(
                        {
                            "id": identifier,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(dict(arguments))},
                        }
                    )
                    unanswered.append((identifier, name))
                case ToolResult(name, content) if message.role is Role.USER:
                    identifier = _answered(unanswered, name)
                    messages.append({"role": "tool", "tool_call_id": identifier, "content": content})
                case Image():
                    raise ValueError(
                        f"{call.link} ne voit pas les images : une photo ne part jamais vers Groq"
                    )
                case ToolCall() | ToolResult():
                    raise ValueError(
                        f"un bloc {type(block).__name__} n'a rien à faire dans un message {message.role}"
                    )
                case _:
                    assert_never(block)
        if message.role is Role.MODEL:
            assistant: dict[str, Any] = {"role": "assistant", "content": "".join(texts) or None}
            if tool_calls:
                assistant["tool_calls"] = tool_calls
            messages.append(assistant)
        elif texts:
            messages.append({"role": "user", "content": _user_content(texts)})
    return messages


def _answered(unanswered: list[tuple[str, str]], name: str) -> str:
    for rank, (identifier, called) in enumerate(unanswered):
        if called == name:
            del unanswered[rank]
            return identifier
    raise ValueError(f"le résultat de {name} ne répond à aucun appel du modèle")


def _user_content(texts: list[str]) -> str | list[dict[str, str]]:
    if len(texts) == 1:
        return texts[0]
    return [{"type": "text", "text": text} for text in texts]


def _strict(node: Any) -> Any:
    """Le schéma tel que le mode strict l'exige : chaque objet fermé, chaque propriété requise (une valeur
    absente s'écrit `null`, et Pydantic la revalide). Seuls les mots-clés qui portent des sous-schémas sont
    parcourus : une valeur par défaut ou un exemple ne sont pas des schémas."""
    if not isinstance(node, dict):
        return node
    strict: dict[str, Any] = {}
    for key, value in node.items():
        if key in _SUBSCHEMA_MAPS and isinstance(value, dict):
            strict[key] = {name: _strict(schema) for name, schema in value.items()}
        elif key in _SUBSCHEMA_LISTS and isinstance(value, list):
            strict[key] = [_strict(schema) for schema in value]
        elif key in _SUBSCHEMAS:
            strict[key] = _strict(value)
        else:
            strict[key] = value
    if isinstance(node.get("properties"), dict):
        strict["additionalProperties"] = False
        strict["required"] = list(node["properties"])
    return strict


class _Answer:
    """La réponse du modèle : le texte et les appels d'outil, qui arrivent en morceaux dans un flux."""

    def __init__(self) -> None:
        self._texts: list[str] = []
        # Par rang : le nom et les arguments, recollés morceau par morceau.
        self._tool_calls: dict[int, tuple[str, str]] = {}
        self._usage: CompletionUsage | None = None
        # Une réponse sans raison d'arrêt a été coupée, ou n'était pas celle d'un modèle.
        self._finished = False

    def add_chunk(self, chunk: ChatCompletionChunk) -> str:
        if chunk.x_groq is not None:
            if chunk.x_groq.error:
                raise TransientError()
            self._usage = chunk.x_groq.usage or self._usage
        if not chunk.choices:
            return ""
        choice = chunk.choices[0]
        if choice.finish_reason in _REFUSALS:
            raise RefusalError()
        self._finished = self._finished or choice.finish_reason is not None
        for piece in choice.delta.tool_calls or ():
            name, arguments = self._tool_calls.get(piece.index, ("", ""))
            if piece.function is not None:
                name += piece.function.name or ""
                arguments += piece.function.arguments or ""
            self._tool_calls[piece.index] = (name, arguments)
        text = choice.delta.content or ""
        self._texts.append(text)
        return text

    def add_completion(self, completion: ChatCompletion) -> None:
        self._usage = completion.usage
        if not completion.choices:
            return
        choice = completion.choices[0]
        if choice.finish_reason in _REFUSALS:
            raise RefusalError()
        self._finished = choice.finish_reason is not None
        self._texts.append(choice.message.content or "")
        for rank, tool_call in enumerate(choice.message.tool_calls or ()):
            self._tool_calls[rank] = (tool_call.function.name, tool_call.function.arguments)

    def result(self, link: str, remaining: tuple[Remaining, ...]) -> Result:
        if not self._finished:
            raise TransientError()
        text = "".join(self._texts)
        blocks = (
            *((Text(text),) if text else ()),
            *(_tool_call(*self._tool_calls[rank]) for rank in sorted(self._tool_calls)),
        )
        return Result(link, blocks, _usage(self._usage), remaining=remaining)


def _tool_call(name: str, arguments: str) -> ToolCall:
    if not name:
        raise InvalidOutputError("l'appel d'outil n'avait pas de nom")
    try:
        parsed = json.loads(arguments or "{}")
    except json.JSONDecodeError as error:
        raise InvalidOutputError("les arguments de l'outil n'étaient pas du JSON") from error
    if not isinstance(parsed, dict):
        raise InvalidOutputError("les arguments de l'outil n'étaient pas un objet")
    return ToolCall(name, parsed)


def _usage(usage: CompletionUsage | None) -> Usage:
    if usage is None:
        return Usage()
    cached = usage.prompt_tokens_details.cached_tokens if usage.prompt_tokens_details else 0
    reasoning = usage.completion_tokens_details.reasoning_tokens if usage.completion_tokens_details else 0
    return Usage(
        input_tokens=usage.prompt_tokens - cached,
        cached_input_tokens=cached,
        output_tokens=usage.completion_tokens - reasoning,
        thinking_tokens=reasoning,
    )


def _remaining(headers: httpx.Headers) -> tuple[Remaining, ...]:
    """Les restes que disent les en-têtes ; un en-tête absent ou illisible ne dit rien, sans faire échouer
    une réponse reçue."""
    found: list[Remaining] = []
    for name, unit, window in _HEADER_LIMITS:
        value = headers.get(f"x-ratelimit-remaining-{name}", "")
        if value.isdecimal():
            found.append(
                Remaining(unit, window, int(value), _seconds(headers.get(f"x-ratelimit-reset-{name}")))
            )
    return tuple(found)


def _seconds(duration: str | None) -> float | None:
    """`2m59.56s`, `7.66s`, `250ms` : le format de durée des en-têtes de Groq."""
    if not duration:
        return None
    parts = _DURATION_PART.findall(duration)
    if "".join(number + unit for number, unit in parts) != duration:
        return None
    return round(sum(float(number) * _SECONDS_PER_UNIT[unit] for number, unit in parts), 3)


@contextmanager
def _translated_errors() -> Iterator[None]:
    """Une erreur du fournisseur devient une `ModelError`, la cause gardée et son texte jamais recopié."""
    try:
        yield
    except groq.APIStatusError as error:
        raise _translate(error) from error
    except groq.APIConnectionError as error:
        raise TransientError() from error
    except groq.APIError as error:
        # Une erreur arrivée au milieu du flux, sans statut.
        raise _translate_body(_error_object(error.body)) from error
    except (TimeoutError, httpx.TransportError, json.JSONDecodeError) as error:
        raise TransientError() from error


def _translate(error: groq.APIStatusError) -> ModelError:
    details = _error_object(error.body)
    match error.status_code:
        case 429 if _daily_limit_reached(error.response.headers, details):
            return DailyQuotaError()
        case 429:
            return TransientError(_retry_after(error.response.headers))
        case 401 | 403:
            return AccessDeniedError()
        # Une requête plus grosse que la minute entière : ce maillon ne la prendra jamais, un autre si.
        case 413 if details.get("code") == "rate_limit_exceeded":
            return TransientError()
        case 400 | 422 if str(details.get("code")) in _INVALID_OUTPUTS:
            return _translate_body(details)
        # 498 : la capacité du palier est pleine.
        case 408 | 498:
            return TransientError()
        case code if code >= 500:
            return TransientError()
        case _:
            return RequestError()


def _translate_body(details: Mapping[str, Any]) -> ModelError:
    feedback = _INVALID_OUTPUTS.get(str(details.get("code")))
    return InvalidOutputError(feedback) if feedback else TransientError()


def _error_object(body: object) -> Mapping[str, Any]:
    inner = body.get("error", body) if isinstance(body, Mapping) else None
    return inner if isinstance(inner, Mapping) else {}


def _daily_limit_reached(headers: httpx.Headers, details: Mapping[str, Any]) -> bool:
    # Les requêtes du jour ont leur en-tête ; les jetons et les secondes d'audio du jour n'en ont pas.
    return headers.get("x-ratelimit-remaining-requests") == "0" or bool(
        _DAILY_LIMIT.search(str(details.get("message", "")))
    )


def _retry_after(headers: httpx.Headers) -> float | None:
    try:
        seconds = float(headers.get("retry-after", ""))
    except ValueError:
        return None
    return seconds if math.isfinite(seconds) and seconds >= 0 else None
