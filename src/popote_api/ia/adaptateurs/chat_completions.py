"""Le format « chat completions » d'OpenAI, que Groq et Workers AI parlent tous deux : les messages, les
outils, le schéma strict, et la lecture des appels d'outil et de l'usage rendus."""

import base64
import json
from typing import Any, assert_never

from popote_api.ia.adaptateurs.base import (
    Call,
    Image,
    InvalidOutputError,
    Role,
    Text,
    Tool,
    ToolCall,
    ToolResult,
    TransientError,
    Usage,
)

_SUBSCHEMA_MAPS = frozenset({"properties", "$defs"})
_SUBSCHEMAS = frozenset({"items", "additionalProperties", "not"})
_SUBSCHEMA_LISTS = frozenset({"anyOf", "allOf", "oneOf", "prefixItems"})


def tool(tool: Tool) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {"name": tool.name, "description": tool.description, "parameters": dict(tool.parameters)},
    }


def messages(call: Call, *, vision: bool) -> list[dict[str, Any]]:
    """Les messages au format chat ; un résultat d'outil y nomme son appel, que nos blocs ne nomment pas.

    Chaque appel du modèle reçoit un identifiant à l'envoi ; un résultat prend celui du premier appel encore
    sans réponse qui porte le même nom d'outil. Une photo ne part que si le modèle voit (`vision`).
    """
    sent: list[dict[str, Any]] = [{"role": "system", "content": call.system}]
    unanswered: list[tuple[str, str]] = []
    for turn, message in enumerate(call.messages):
        parts: list[dict[str, Any]] = []
        tool_calls: list[dict[str, Any]] = []
        for block in message.blocks:
            match block:
                case Text(text):
                    parts.append({"type": "text", "text": text})
                case Image() if not vision:
                    raise ValueError(
                        f"{call.link} ne voit pas les images : une photo ne part jamais vers lui"
                    )
                case Image(data, mime_type) if message.role is Role.USER:
                    url = f"data:{mime_type};base64,{base64.b64encode(data).decode()}"
                    parts.append({"type": "image_url", "image_url": {"url": url}})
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
                    sent.append({"role": "tool", "tool_call_id": identifier, "content": content})
                case ToolCall() | ToolResult() | Image():
                    raise ValueError(
                        f"un bloc {type(block).__name__} n'a rien à faire dans un message {message.role}"
                    )
                case _:
                    assert_never(block)
        if message.role is Role.MODEL:
            assistant: dict[str, Any] = {
                "role": "assistant",
                "content": "".join(p["text"] for p in parts) or None,
            }
            if tool_calls:
                assistant["tool_calls"] = tool_calls
            sent.append(assistant)
        elif parts:
            sent.append({"role": "user", "content": _user_content(parts)})
    return sent


def _answered(unanswered: list[tuple[str, str]], name: str) -> str:
    for rank, (identifier, called) in enumerate(unanswered):
        if called == name:
            del unanswered[rank]
            return identifier
    raise ValueError(f"le résultat de {name} ne répond à aucun appel du modèle")


def _user_content(parts: list[dict[str, Any]]) -> str | list[dict[str, Any]]:
    match parts:
        case [{"type": "text", "text": text}]:
            return str(text)
        case _:
            return parts


def strict_schema(node: Any) -> Any:
    """Le schéma tel que le mode strict l'exige : chaque objet fermé, chaque propriété requise (une valeur
    absente s'écrit `null`, et Pydantic la revalide). Seuls les mots-clés qui portent des sous-schémas sont
    parcourus : une valeur par défaut ou un exemple ne sont pas des schémas."""
    if not isinstance(node, dict):
        return node
    strict: dict[str, Any] = {}
    for key, value in node.items():
        if key in _SUBSCHEMA_MAPS and isinstance(value, dict):
            strict[key] = {name: strict_schema(schema) for name, schema in value.items()}
        elif key in _SUBSCHEMA_LISTS and isinstance(value, list):
            strict[key] = [strict_schema(schema) for schema in value]
        elif key in _SUBSCHEMAS:
            strict[key] = strict_schema(value)
        else:
            strict[key] = value
    if isinstance(node.get("properties"), dict):
        strict["additionalProperties"] = False
        strict["required"] = list(node["properties"])
    return strict


def tool_call(name: str, arguments: str) -> ToolCall:
    if not name:
        raise InvalidOutputError("l'appel d'outil n'avait pas de nom")
    try:
        parsed = json.loads(arguments or "{}")
    except json.JSONDecodeError as error:
        raise InvalidOutputError("les arguments de l'outil n'étaient pas du JSON") from error
    if not isinstance(parsed, dict):
        raise InvalidOutputError("les arguments de l'outil n'étaient pas un objet")
    return ToolCall(name, parsed)


def usage(*, prompt_tokens: int, completion_tokens: int, cached_tokens: int, reasoning_tokens: int) -> Usage:
    """Le format compte le cache dans l'entrée et la réflexion dans la sortie ; `Usage` les sépare. Une part
    plus grande que son tout est une réponse illisible : les jetons négatifs sous-estimeraient le coût."""
    if cached_tokens > prompt_tokens or reasoning_tokens > completion_tokens:
        raise TransientError()
    return Usage(
        input_tokens=prompt_tokens - cached_tokens,
        cached_input_tokens=cached_tokens,
        output_tokens=completion_tokens - reasoning_tokens,
        thinking_tokens=reasoning_tokens,
    )
