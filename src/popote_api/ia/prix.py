"""Le coût d'un appel en micro-dollars, son pire cas pour la réservation, ses neurones chez Cloudflare, et le
plafond d'entrée.

Les prix sont ceux de `llm-config.yaml`, par million de jetons ou par minute d'audio. Tout s'arrondit au
micro-dollar supérieur : un coût n'est jamais compté sous le réel, une réserve jamais sous le pire cas.
"""

import json
import math
from fractions import Fraction
from typing import Any, assert_never

from popote_api.ia.adaptateurs.base import Call, Image, InputTooLongError, Text, ToolCall, ToolResult, Usage
from popote_api.ia.llm_config import ChainEntry, LimitUnit, Link, LlmConfig, Prices

MILLION = 1_000_000
# Le français compte environ 4 octets par jeton : 3 compte large, sans appel au fournisseur pour compter.
BYTES_PER_TOKEN = 3
# Le plafond d'une image chez Gemini, à sa résolution par défaut, quel que soit le poids de la photo.
IMAGE_TOKENS = 1120


def _token_prices(prices: Prices, *, batch: bool) -> tuple[int, int, int]:
    """Entrée, entrée lue du cache, sortie (réflexion comprise)."""
    if not batch:
        return prices.input, prices.cached_input, prices.output
    if prices.batch_input is None or prices.batch_output is None:
        raise ValueError("ce maillon n'a pas de prix en lot")
    return prices.batch_input, prices.cached_input, prices.batch_output


def _audio(prices: Prices, seconds: float) -> Fraction:
    return Fraction(seconds) * (prices.audio_minute or 0) / 60


def call_cost_microusd(link: Link, usage: Usage, *, batch: bool = False) -> int:
    input_price, cached_price, output_price = _token_prices(link.prices, batch=batch)
    tokens = (
        usage.input_tokens * input_price
        + usage.cached_input_tokens * cached_price
        + (usage.output_tokens + usage.thinking_tokens) * output_price
    )
    return math.ceil(Fraction(tokens, MILLION) + _audio(link.prices, usage.audio_seconds))


def neurons_used(link: Link, usage: Usage) -> int:
    """Les neurones de Cloudflare qu'un appel a pris au pool du jour, que la réponse ne dit pas.
    L'entrée lue du cache compte plein : son taux n'est pas publié."""
    rates = link.neurons
    if rates is None:
        raise ValueError("ce maillon ne compte pas de neurones")
    tokens = (usage.input_tokens + usage.cached_input_tokens) * Fraction(rates.input or 0) + (
        usage.output_tokens + usage.thinking_tokens
    ) * Fraction(rates.output or 0)
    audio = Fraction(usage.audio_seconds) * Fraction(rates.audio_minute or 0) / 60
    return math.ceil(tokens / MILLION + audio)


def worst_case_microusd(config: LlmConfig, task_name: str, entry: ChainEntry) -> int:
    """La réserve d'un appel : l'entrée et la sortie maximales de la tâche, ou de sa variante, jamais une
    estimation ; l'entrée au plus cher de ses deux prix, lue ou non du cache."""
    task = config.tasks[task_name]
    shape = task.variants[entry.variant] if entry.variant is not None else task
    prices = config.links[entry.link].prices
    input_price, cached_price, output_price = _token_prices(prices, batch=entry.batch)
    tokens = shape.max_input_tokens * max(input_price, cached_price) + shape.max_output_tokens * output_price
    return math.ceil(Fraction(tokens, MILLION) + _audio(prices, task.max_audio_seconds or 0))


def call_units(link: Link, usage: Usage) -> dict[LimitUnit, int]:
    """Ce qu'un appel prend aux limites de son maillon."""
    return {
        LimitUnit.REQUESTS: 1,
        LimitUnit.TOKENS: usage.input_tokens
        + usage.cached_input_tokens
        + usage.output_tokens
        + usage.thinking_tokens,
        LimitUnit.AUDIO_SECONDS: math.ceil(usage.audio_seconds),
        LimitUnit.NEURONS: neurons_used(link, usage) if link.neurons is not None else 0,
    }


def worst_case_units(config: LlmConfig, task_name: str, entry: ChainEntry) -> dict[LimitUnit, int]:
    """La réserve d'un appel aux limites de son maillon, de la même forme que `worst_case_microusd`."""
    task = config.tasks[task_name]
    shape = task.variants[entry.variant] if entry.variant is not None else task
    worst = Usage(
        input_tokens=shape.max_input_tokens,
        output_tokens=shape.max_output_tokens,
        audio_seconds=task.max_audio_seconds or 0,
    )
    return call_units(config.links[entry.link], worst)


def estimate_input_tokens(call: Call) -> int:
    """Compte tout ce qui part : consignes, messages, appels et résultats d'outils, outils déclarés."""
    parts: list[Any] = [call.system]
    image_tokens = 0
    for message in call.messages:
        for block in message.blocks:
            match block:
                case Text(text):
                    parts.append(text)
                case ToolCall(name, arguments):
                    parts.append([name, arguments])
                case ToolResult(name, content):
                    parts.append([name, content])
                case Image():
                    image_tokens += IMAGE_TOKENS
                case _:
                    assert_never(block)
    parts += [[tool.name, tool.description, tool.parameters] for tool in call.tools]
    return math.ceil(len(json.dumps(parts, ensure_ascii=False).encode()) / BYTES_PER_TOKEN) + image_tokens


def ensure_input_within(call: Call, max_input_tokens: int) -> None:
    """Un appel au-delà de son plafond ne part pas : sa réserve ne le couvrirait plus."""
    if estimate_input_tokens(call) > max_input_tokens:
        raise InputTooLongError()
