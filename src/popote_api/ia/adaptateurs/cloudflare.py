"""L'adaptateur Cloudflare Workers AI : le repli gratuit, photos comprises, et le dernier de la dictée.

Les 10 000 neurones du jour sont un pool partagé dont la réponse ne dit rien : le routeur les compte lui-même
(`prix.neurons_used`), d'où une réponse sans usage lisible refusée. Une seule tentative (`max_retries=0`).

L'appel passe par le client du SDK, mais pas par `ai.run` : en 5.9.0, celui-ci encode les `/` du modèle, et
Cloudflare ne trouve plus la route (cloudflare-python#2718). Pas de flux non plus : le SDK lit toute réponse
en JSON ; le texte arrive d'un bloc.
"""

import asyncio
import base64
import os
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Mapping
from contextlib import contextmanager
from typing import Annotated, Any

import cloudflare
import httpx
from pydantic import BaseModel, Field, NonNegativeInt, SecretStr, ValidationError

from popote_api.ia.adaptateurs import chat_completions
from popote_api.ia.adaptateurs.base import (
    AccessDeniedError,
    AudioChunk,
    Call,
    DailyQuotaError,
    ModelError,
    ModelRemovedError,
    RefusalError,
    RequestError,
    Result,
    Structured,
    Text,
    TextDelta,
    TranscriptionCall,
    TransientError,
    Usage,
    parse_output,
    retry_after_seconds,
)
from popote_api.ia.config import AiSettings, ProviderTier
from popote_api.ia.llm_config import Capability, LlmConfig, Model, model_id_of, tier_of

_BASE_URL = "https://api.cloudflare.com/client/v4"
# Le SDK lit ces variables sur l'hôte et les envoie avant notre jeton, ou à côté : la charge partirait sur un
# autre compte.
_HOST_CREDENTIALS = (
    "CLOUDFLARE_API_KEY",
    "CLOUDFLARE_EMAIL",
    "CLOUDFLARE_API_USER_SERVICE_KEY",
    "CLOUDFLARE_CUSTOM_HEADERS",
)
_REFUSALS = frozenset({"content_filter"})
# Le plafond de jetons, réflexion comprise : la réponse est coupée.
_TRUNCATED = "length"
# 3036 est documenté ; 4006, qui dit la même chose, ne l'est pas, et arrive aussi en `400`.
_DAILY_LIMIT_CODES = frozenset({3036, 4006})
_DAILY_LIMIT_MESSAGES = ("daily free allocation", "further operations will fail")
# Le modèle inconnu (5007, 3042) ou déprécié (5028).
_MODEL_REMOVED_CODES = frozenset({3042, 5007, 5028})


class _Function(BaseModel):
    name: str = ""
    arguments: str = ""


class _ToolCall(BaseModel):
    function: _Function


class _Message(BaseModel):
    content: str | None = None
    tool_calls: list[_ToolCall] | None = None


class _Choice(BaseModel):
    message: _Message
    # Sans raison d'arrêt, la réponse est inachevée.
    finish_reason: str


class _PromptDetails(BaseModel):
    cached_tokens: NonNegativeInt = 0


class _CompletionDetails(BaseModel):
    reasoning_tokens: NonNegativeInt = 0


class _Usage(BaseModel):
    prompt_tokens: NonNegativeInt
    completion_tokens: NonNegativeInt
    prompt_tokens_details: _PromptDetails | None = None
    completion_tokens_details: _CompletionDetails | None = None


class _Completion(BaseModel):
    choices: Annotated[list[_Choice], Field(min_length=1)]
    usage: _Usage


class _CompletionEnvelope(BaseModel):
    result: _Completion


class _TranscriptionInfo(BaseModel):
    duration: Annotated[float, Field(ge=0, allow_inf_nan=False)]


class _Transcription(BaseModel):
    text: str
    transcription_info: _TranscriptionInfo


class _TranscriptionEnvelope(BaseModel):
    result: _Transcription


class CloudflareClient:
    def __init__(
        self,
        account_id: str,
        token: SecretStr,
        config: LlmConfig,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if found := [name for name in _HOST_CREDENTIALS if name in os.environ]:
            raise RuntimeError(f"{', '.join(found)} : à retirer de l'hôte avant d'appeler Cloudflare")
        self._account_id = account_id
        self._config = config
        self._http = httpx.AsyncClient(transport=transport)
        self._client = cloudflare.AsyncCloudflare(
            api_token=token.get_secret_value(),
            # Explicite : une variable `CLOUDFLARE_BASE_URL` de l'hôte n'envoie pas la charge ailleurs.
            base_url=_BASE_URL,
            max_retries=0,
            http_client=self._http,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def stream(self, call: Call) -> AsyncIterator[TextDelta | Result]:
        result = await self._chat(call, {})
        if result.text:
            yield TextDelta(result.text)
        yield result

    async def structure[T: BaseModel](self, call: Call, schema: type[T]) -> Structured[T]:
        strict = chat_completions.strict_schema(schema.model_json_schema())
        response_format = {
            "type": "json_schema",
            "json_schema": {"name": "reponse", "schema": strict, "strict": True},
        }
        result = await self._chat(call, {"response_format": response_format})
        return Structured(parse_output(schema, result.text), result)

    def speak(self, call: Call) -> AsyncGenerator[AudioChunk | Result]:
        # La configuration ne donne la capacité `voice` à aucun de ses modèles : un appel ici est un défaut.
        raise ValueError(f"{call.link} ne parle pas : Cloudflare n'a aucune voix")

    async def transcribe(self, call: TranscriptionCall) -> Result:
        model_id, _ = self._model(call.link)
        body = {"audio": base64.b64encode(call.audio).decode(), "language": "fr"}
        response = await self._run(model_id, body, call.timeout_seconds)
        try:
            transcription = _TranscriptionEnvelope.model_validate_json(response.content).result
        except ValidationError as error:
            raise TransientError() from error
        usage = Usage(audio_seconds=transcription.transcription_info.duration)
        return Result(call.link, (Text(transcription.text),), usage)

    async def _chat(self, call: Call, options: dict[str, Any]) -> Result:
        model_id, model = self._model(call.link)
        # Sans niveau écrit, Qwen réfléchit en `xhigh` : le catalogue en exige un, le dernier pas revérifie.
        if call.thinking is None or call.thinking not in model.thinking_levels:
            raise ValueError(f"{call.link} n'a pas la réflexion {call.thinking}")
        body: dict[str, Any] = {
            # Le routeur filtre déjà sur la vision ; le catalogue le redit ici, au dernier pas avant l'envoi.
            "messages": chat_completions.messages(call, vision=Capability.VISION in model.capabilities),
            "max_tokens": call.max_output_tokens,
            "reasoning_effort": call.thinking.value,
            **options,
        }
        if call.tools:
            body["tools"] = [chat_completions.tool(tool) for tool in call.tools]
        response = await self._run(model_id, body, call.timeout_seconds)
        try:
            completion = _CompletionEnvelope.model_validate_json(response.content).result
        except ValidationError as error:
            raise TransientError() from error
        choice = completion.choices[0]
        if choice.finish_reason in _REFUSALS:
            raise RefusalError()
        if choice.finish_reason == _TRUNCATED:
            raise TransientError()
        text = choice.message.content or ""
        blocks = (
            *((Text(text),) if text else ()),
            *(
                chat_completions.tool_call(tool_call.function.name, tool_call.function.arguments)
                for tool_call in choice.message.tool_calls or ()
            ),
        )
        return Result(call.link, blocks, _usage(completion.usage))

    def _model(self, link: str) -> tuple[str, Model]:
        if tier_of(link) != ProviderTier.CLOUDFLARE or link not in self._config.links:
            raise ValueError(f"{link} n'est pas un maillon {ProviderTier.CLOUDFLARE} du catalogue")
        model_id = model_id_of(link)
        return model_id, self._config.models[model_id]

    async def _run(self, model_id: str, body: dict[str, Any], timeout_seconds: float) -> httpx.Response:
        path = f"/accounts/{self._account_id}/ai/run/{model_id}"
        with _translated_errors():
            async with asyncio.timeout(timeout_seconds):
                return await self._client.post(
                    path, cast_to=httpx.Response, body=body, options={"timeout": timeout_seconds}
                )


def cloudflare_client(settings: AiSettings, config: LlmConfig) -> CloudflareClient | None:
    if settings.cloudflare_account_id is None or settings.cloudflare_ai_token is None:
        return None
    return CloudflareClient(settings.cloudflare_account_id, settings.cloudflare_ai_token, config)


def _usage(usage: _Usage) -> Usage:
    prompt, completion = usage.prompt_tokens_details, usage.completion_tokens_details
    return chat_completions.usage(
        prompt_tokens=usage.prompt_tokens,
        completion_tokens=usage.completion_tokens,
        cached_tokens=prompt.cached_tokens if prompt else 0,
        reasoning_tokens=completion.reasoning_tokens if completion else 0,
    )


@contextmanager
def _translated_errors() -> Iterator[None]:
    """Une erreur du fournisseur devient une `ModelError`, la cause gardée et son texte jamais recopié."""
    try:
        yield
    except cloudflare.APIStatusError as error:
        raise _translate(error) from error
    except cloudflare.APIConnectionError as error:
        raise TransientError() from error
    except (TimeoutError, httpx.TransportError) as error:
        raise TransientError() from error


def _translate(error: cloudflare.APIStatusError) -> ModelError:
    entries = _errors(error.body)
    if _daily_limit_reached(entries):
        return DailyQuotaError()
    if any(entry.get("code") in _MODEL_REMOVED_CODES for entry in entries):
        return ModelRemovedError()
    match error.status_code:
        # 3040 : la capacité du modèle est pleine.
        case 429:
            return TransientError(retry_after_seconds(error.response.headers.get("retry-after")))
        case 401 | 403:
            return AccessDeniedError()
        case 408:
            return TransientError()
        case code if code >= 500:
            return TransientError()
        case _:
            return RequestError()


def _errors(body: object) -> list[Mapping[str, Any]]:
    errors = body.get("errors") if isinstance(body, Mapping) else None
    return [error for error in errors if isinstance(error, Mapping)] if isinstance(errors, list) else []


def _daily_limit_reached(errors: list[Mapping[str, Any]]) -> bool:
    return any(
        error.get("code") in _DAILY_LIMIT_CODES
        or any(message in str(error.get("message", "")).lower() for message in _DAILY_LIMIT_MESSAGES)
        for error in errors
    )
