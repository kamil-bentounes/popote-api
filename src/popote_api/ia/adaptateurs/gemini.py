"""L'adaptateur Gemini : deux paliers, deux clés, le même client.

Une seule tentative (`attempts=1`) : les reprises sont au routeur. La boucle d'outils est la nôtre : le SDK
n'exécute rien. Les signatures de réflexion du modèle reviennent telles que reçues dans le tour d'outils, par
`Result.as_message()`.
"""

import asyncio
import math
import warnings
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Sequence
from contextlib import aclosing, contextmanager
from contextvars import ContextVar
from enum import StrEnum
from typing import Any

import httpx
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, SecretStr

from popote_api.ia.adaptateurs.base import (
    OUTPUT_CUT,
    AccessDeniedError,
    AudioChunk,
    Block,
    Call,
    DailyQuotaError,
    Image,
    InvalidOutputError,
    Message,
    ModelError,
    ModelRemovedError,
    NoBalanceError,
    RefusalError,
    RequestError,
    Result,
    Role,
    SpeechCutError,
    Structured,
    Text,
    TextDelta,
    ToolCall,
    ToolResult,
    TranscriptionCall,
    TransientError,
    Usage,
    map_subschemas,
    parse_output,
)
from popote_api.ia.config import AiSettings, ProviderTier
from popote_api.ia.llm_config import ThinkingLevel, model_id_of, tier_of

_REFUSALS = frozenset(
    {
        types.FinishReason.SAFETY,
        types.FinishReason.RECITATION,
        types.FinishReason.BLOCKLIST,
        types.FinishReason.PROHIBITED_CONTENT,
        types.FinishReason.SPII,
        types.FinishReason.IMAGE_SAFETY,
        types.FinishReason.IMAGE_PROHIBITED_CONTENT,
        types.FinishReason.IMAGE_RECITATION,
    }
)
_MALFORMED = frozenset(
    {
        types.FinishReason.MALFORMED_FUNCTION_CALL,
        types.FinishReason.UNEXPECTED_TOOL_CALL,
        types.FinishReason.TOO_MANY_TOOL_CALLS,
    }
)
# Le seul `429` qui dit « demain » : la violation d'un quota du jour, nommée par Google. Tout autre `429` est
# transitoire.
_DAILY_QUOTA_MARKER = "PerDay"
_INVALID_KEY = "API_KEY_INVALID"
# Google answers 400 to any announced deadline below this one.
_MINIMUM_SERVER_TIMEOUT_SECONDS = 10
# 32 jetons par seconde d'audio, d'après la documentation de Gemini sur l'audio.
_AUDIO_TOKENS_PER_SECOND = 32
# Le plafond d'une requête groupée d'empreintes.
_EMBEDDING_BATCH = 100


def _thinking_levels() -> dict[ThinkingLevel, types.ThinkingLevel]:
    # Le SDK installé ne connaît pas encore `XHIGH`, que l'API accepte : il en fait une valeur à part, avec un
    # avertissement qu'on ne répète pas à chaque appel.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        return {level: types.ThinkingLevel(level.upper()) for level in ThinkingLevel}


_THINKING_LEVELS = _thinking_levels()
_TRANSCRIPTION_INSTRUCTION = "Transcris fidèlement cet enregistrement, sans rien ajouter ni commenter."
_DICTATION_LANGUAGE = "fr-FR"


# Les réponses HTTP ouvertes par le flux en cours : le SDK ne ferme celle d'un flux abandonné qu'au passage du
# ramasse-miettes, et la génération (facturée) continue d'ici là.
_OPENED: ContextVar[list[httpx.Response] | None] = ContextVar("gemini_opened", default=None)


async def _remember(response: httpx.Response) -> None:
    opened = _OPENED.get()
    if opened is not None:
        opened.append(response)


class EmbeddingUse(StrEnum):
    """Ce que l'empreinte servira à retrouver : Gemini n'encode pas pareil un document et une demande."""

    DOCUMENT = "RETRIEVAL_DOCUMENT"
    QUERY = "RETRIEVAL_QUERY"


class GeminiClient:
    def __init__(
        self, tier: ProviderTier, api_key: SecretStr, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._tier = tier
        self._http = httpx.AsyncClient(transport=transport, event_hooks={"response": [_remember]})
        self._client = genai.Client(
            # Explicite : une variable `GOOGLE_GENAI_USE_VERTEXAI` de l'hôte n'envoie pas la charge ailleurs.
            vertexai=False,
            api_key=api_key.get_secret_value(),
            http_options=types.HttpOptions(
                retry_options=types.HttpRetryOptions(attempts=1),
                httpx_async_client=self._http,
            ),
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    def _model(self, link: str) -> str:
        if tier_of(link) != self._tier:
            raise ValueError(f"{link} n'est pas du palier {self._tier}")
        return model_id_of(link)

    async def stream(self, call: Call) -> AsyncIterator[TextDelta | Result]:
        answer = _Answer()
        async with aclosing(self._chunks(call, request_config(call))) as chunks:
            async for chunk in chunks:
                for text in answer.add(chunk):
                    yield TextDelta(text)
                if _cut(chunk):
                    raise InvalidOutputError(OUTPUT_CUT)
        yield answer.result(call.link)

    async def speak(self, call: Call) -> AsyncGenerator[AudioChunk | Result]:
        if call.voice is None:
            raise ValueError(f"{call.link} parle sans voix écrite")
        config = _single_request(call.timeout_seconds)
        config.max_output_tokens = call.max_output_tokens
        config.response_modalities = [types.Modality.AUDIO]
        config.speech_config = types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=call.voice)
            )
        )
        answer = _Answer()
        async with aclosing(self._chunks(call, config)) as chunks:
            async for chunk in chunks:
                answer.add(chunk)
                for part in _parts(chunk):
                    if part.inline_data is not None and part.inline_data.data:
                        _check_pcm(part.inline_data.mime_type)
                        yield AudioChunk(part.inline_data.data)
                if _cut(chunk):
                    raise SpeechCutError()
        yield answer.result(call.link)

    async def _chunks(
        self, call: Call, config: types.GenerateContentConfig
    ) -> AsyncGenerator[types.GenerateContentResponse]:
        """Les morceaux de la réponse ; à ouvrir avec `aclosing`, pour que la réponse HTTP se ferme dès que
        l'appelant s'arrête, même sur une erreur : la génération est facturée tant qu'elle court."""
        model = self._model(call.link)
        deadline = asyncio.get_running_loop().time() + call.timeout_seconds
        with _translated_errors():
            # Le délai borne chaque attente du fournisseur, jamais le temps que l'appelant met à consommer.
            async with asyncio.timeout_at(deadline):
                chunks = await self._client.aio.models.generate_content_stream(
                    model=model, contents=_contents(call.messages), config=config
                )
            opened: list[httpx.Response] = []
            try:
                while True:
                    remembering = _OPENED.set(opened)
                    try:
                        async with asyncio.timeout_at(deadline):
                            chunk = await anext(chunks)
                    except StopAsyncIteration:
                        break
                    finally:
                        _OPENED.reset(remembering)
                    yield chunk
            finally:
                for response in opened:
                    await response.aclose()

    async def structure[T: BaseModel](self, call: Call, schema: type[T]) -> Structured[T]:
        config = request_config(call).model_copy(
            update={
                "response_mime_type": "application/json",
                "response_json_schema": _served_schema(schema.model_json_schema()),
            }
        )
        response = await self._generate(call, _contents(call.messages), config)
        answer = _Answer()
        answer.add(response)
        result = answer.result(call.link)
        return Structured(parse_output(schema, result.text), result)

    async def transcribe(self, call: TranscriptionCall) -> Result:
        audio = types.Part.from_bytes(data=call.audio, mime_type=call.mime_type)
        contents = [
            types.Content(role=Role.USER.value, parts=[types.Part(text=_TRANSCRIPTION_INSTRUCTION), audio])
        ]
        config = _single_request(call.timeout_seconds)
        config.audio_transcription_config = types.AudioTranscriptionConfig(
            language_codes=[_DICTATION_LANGUAGE], custom_vocabulary=list(call.vocabulary) or None
        )
        response = await self._generate(call, contents, config)
        answer = _Answer()
        answer.add(response)
        return answer.result(call.link)

    async def embed(
        self, link: str, texts: Sequence[str], *, use: EmbeddingUse, dimensions: int, timeout_seconds: float
    ) -> list[tuple[float, ...]]:
        """Une empreinte par texte, dans l'ordre ; le délai borne chaque lot."""
        model = self._model(link)
        config = types.EmbedContentConfig(task_type=use.value, output_dimensionality=dimensions)
        vectors: list[tuple[float, ...]] = []
        for start in range(0, len(texts), _EMBEDDING_BATCH):
            batch = texts[start : start + _EMBEDDING_BATCH]
            with _translated_errors():
                async with asyncio.timeout(timeout_seconds):
                    response = await self._client.aio.models.embed_content(
                        model=model,
                        contents=[types.Content(parts=[types.Part(text=text)]) for text in batch],
                        config=config,
                    )
            found = [tuple(embedding.values or ()) for embedding in response.embeddings or ()]
            if len(found) != len(batch) or not all(found):
                raise InvalidOutputError(f"{len(found)} empreintes pour {len(batch)} textes")
            vectors += found
        return vectors

    async def _generate(
        self,
        call: Call | TranscriptionCall,
        contents: list[types.Content],
        config: types.GenerateContentConfig,
    ) -> types.GenerateContentResponse:
        model = self._model(call.link)
        with _translated_errors():
            async with asyncio.timeout(call.timeout_seconds):
                return await self._client.aio.models.generate_content(
                    model=model, contents=contents, config=config
                )


def gemini_clients(settings: AiSettings) -> dict[ProviderTier, GeminiClient]:
    """Un client par palier Gemini dont la clé existe."""
    keys = {
        ProviderTier.GEMINI_FREE: settings.gemini_api_key,
        ProviderTier.GEMINI_PAID: settings.gemini_api_key_payant,
    }
    return {tier: GeminiClient(tier, key) for tier, key in keys.items() if key is not None}


def _served_schema(node: Any) -> Any:
    """Le schéma sans borne de tableau : Google compile chacune en états et refuse un schéma de lecture à
    200 lignes (« too many states for serving »). Pydantic tient la borne au retour."""
    if not isinstance(node, dict):
        return node
    return {key: value for key, value in map_subschemas(node, _served_schema).items() if key != "maxItems"}


def request_config(call: Call) -> types.GenerateContentConfig:
    # Jamais de `temperature` : le défaut est celui que Google recommande pour ses modèles à réflexion.
    config = _single_request(call.timeout_seconds)
    config.system_instruction = call.system
    config.max_output_tokens = call.max_output_tokens
    if call.thinking is not None:
        config.thinking_config = types.ThinkingConfig(thinking_level=_THINKING_LEVELS[call.thinking])
    if call.tools:
        declarations = [
            types.FunctionDeclaration(
                name=tool.name, description=tool.description, parameters_json_schema=dict(tool.parameters)
            )
            for tool in call.tools
        ]
        config.tools = [types.Tool(function_declarations=declarations)]
    return config


def _single_request(timeout_seconds: float) -> types.GenerateContentConfig:
    """Une requête et une seule : le SDK ne relance pas une réponse à suivre (`CONTINUATION`), facturée à
    chaque fois, et n'exécute aucun outil."""
    return types.GenerateContentConfig(
        # The task's own, shorter deadline is enforced by the callers' asyncio timeouts.
        http_options=types.HttpOptions(
            timeout=math.ceil(max(timeout_seconds, _MINIMUM_SERVER_TIMEOUT_SECONDS) * 1000)
        ),
        automatic_continuation=False,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
    )


def _contents(messages: tuple[Message, ...]) -> list[types.Content]:
    return [
        types.Content(
            role=message.role.value,
            parts=[
                _part(block, signature)
                for block, signature in zip(
                    message.blocks, message.signatures or (None,) * len(message.blocks), strict=True
                )
            ],
        )
        for message in messages
    ]


def _part(block: Block, signature: bytes | None) -> types.Part:
    match block:
        case Text(text=text):
            return types.Part(text=text, thought_signature=signature)
        case ToolCall(name=name, arguments=arguments):
            return types.Part(
                function_call=types.FunctionCall(name=name, args=dict(arguments)), thought_signature=signature
            )
        case ToolResult(name=name, content=content):
            return types.Part(
                function_response=types.FunctionResponse(name=name, response={"result": content})
            )
        case Image(data=data, mime_type=mime_type):
            return types.Part(inline_data=types.Blob(data=data, mime_type=mime_type))


def _parts(chunk: types.GenerateContentResponse) -> list[types.Part]:
    content = chunk.candidates[0].content if chunk.candidates else None
    return (content.parts if content is not None else None) or []


def _check_pcm(mime_type: str | None) -> None:
    """Le client joue du PCM 16 bits à 24 kHz (`audio/L16;codec=pcm;rate=24000`) : un autre format serait un
    bruit, il ne part pas."""
    main, *parameters = (mime_type or "").lower().replace(" ", "").split(";")
    if main != "audio/l16" or "rate=24000" not in parameters:
        raise InvalidOutputError("le son n'est pas du PCM 16 bits à 24 kHz")


class _Answer:
    """La réponse du modèle, morceau par morceau : textes consécutifs fondus, chaque appel d'outil à part."""

    def __init__(self) -> None:
        self._blocks: list[Block] = []
        self._signatures: list[bytes | None] = []
        self._usage: types.GenerateContentResponseUsageMetadata | None = None

    def add(self, chunk: types.GenerateContentResponse) -> list[str]:
        """Les textes nouveaux du morceau, après avoir vérifié qu'il n'est pas un refus."""
        if chunk.prompt_feedback is not None and chunk.prompt_feedback.block_reason is not None:
            raise RefusalError()
        self._usage = chunk.usage_metadata or self._usage
        if not chunk.candidates:
            return []
        candidate = chunk.candidates[0]
        if candidate.finish_reason in _REFUSALS:
            raise RefusalError()
        if candidate.finish_reason in _MALFORMED:
            raise InvalidOutputError("l'appel d'outil était mal formé")
        parts = candidate.content.parts if candidate.content is not None else None
        return [text for part in parts or () if (text := self._add_part(part))]

    def _add_part(self, part: types.Part) -> str:
        if part.thought:
            return ""
        if part.function_call is not None:
            if not part.function_call.name:
                raise InvalidOutputError("l'appel d'outil n'avait pas de nom")
            self._blocks.append(ToolCall(part.function_call.name, part.function_call.args or {}))
            self._signatures.append(part.thought_signature)
            return ""
        text = part.text or ""
        if self._blocks and isinstance(previous := self._blocks[-1], Text):
            self._blocks[-1] = Text(previous.text + text)
            self._signatures[-1] = part.thought_signature or self._signatures[-1]
        elif text or part.thought_signature:
            self._blocks.append(Text(text))
            self._signatures.append(part.thought_signature)
        return text

    def result(self, link: str) -> Result:
        signatures = tuple(self._signatures) if any(self._signatures) else ()
        return Result(link, tuple(self._blocks), _usage(self._usage), signatures)


def _cut(chunk: types.GenerateContentResponse) -> bool:
    if not chunk.candidates:
        return False
    return chunk.candidates[0].finish_reason == types.FinishReason.MAX_TOKENS


def _usage(metadata: types.GenerateContentResponseUsageMetadata | None) -> Usage:
    if metadata is None:
        return Usage()
    audio_tokens = sum(
        detail.token_count or 0
        for detail in metadata.prompt_tokens_details or ()
        if detail.modality == types.MediaModality.AUDIO
    )
    cached = metadata.cached_content_token_count or 0
    prompt = (metadata.prompt_token_count or 0) + (metadata.tool_use_prompt_token_count or 0)
    return Usage(
        # Le son se paie à la minute, le cache à son prix : ni l'un ni l'autre n'est compté en entrée.
        input_tokens=prompt - cached - audio_tokens,
        cached_input_tokens=cached,
        output_tokens=metadata.candidates_token_count or 0,
        thinking_tokens=metadata.thoughts_token_count or 0,
        audio_seconds=audio_tokens / _AUDIO_TOKENS_PER_SECOND,
    )


@contextmanager
def _translated_errors() -> Iterator[None]:
    """Une erreur du fournisseur devient une `ModelError`, la cause gardée et son texte jamais recopié."""
    try:
        yield
    except errors.APIError as error:
        raise _translate(error) from error
    except (TimeoutError, httpx.TransportError) as error:
        raise TransientError() from error


def _translate(error: errors.APIError) -> ModelError:
    details = _details(error)
    match error.code:
        case 429 if any(_DAILY_QUOTA_MARKER in quota for quota in _quota_ids(details)):
            return DailyQuotaError()
        case 429:
            return TransientError(_retry_after(details))
        case 402:
            return NoBalanceError()
        case 401 | 403:
            return AccessDeniedError()
        # Une clé fausse, révoquée ou expirée n'a pas son `401` chez Google.
        case 400 if error.status == "FAILED_PRECONDITION" or _INVALID_KEY in _reasons(details):
            return AccessDeniedError()
        case 404:
            return ModelRemovedError()
        case 408:
            return TransientError()
        case code if code >= 500:
            return TransientError()
        case _:
            return RequestError()


def _details(error: errors.APIError) -> list[dict[str, Any]]:
    body = error.details if isinstance(error.details, dict) else {}
    inner = body.get("error", body)
    found = inner.get("details") if isinstance(inner, dict) else None
    return [detail for detail in found or () if isinstance(detail, dict)]


def _quota_ids(details: list[dict[str, Any]]) -> Iterator[str]:
    for detail in details:
        if str(detail.get("@type")).endswith("google.rpc.QuotaFailure"):
            for violation in detail.get("violations") or ():
                if isinstance(violation, dict):
                    yield str(violation.get("quotaId", ""))


def _reasons(details: list[dict[str, Any]]) -> set[str]:
    return {
        str(detail.get("reason"))
        for detail in details
        if str(detail.get("@type")).endswith("google.rpc.ErrorInfo")
    }


def _retry_after(details: list[dict[str, Any]]) -> float | None:
    for detail in details:
        if str(detail.get("@type")).endswith("google.rpc.RetryInfo"):
            try:
                seconds = float(str(detail.get("retryDelay")).removesuffix("s"))
            except ValueError:
                return None
            return seconds if math.isfinite(seconds) and seconds >= 0 else None
    return None
