"""Le réseau des tests d'adaptateurs : chaque requête est gardée, chaque réponse est écrite d'avance."""

import json
from typing import Any

import httpx


class Transport:
    def __init__(self, *responses: httpx.Response | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    @property
    def body(self) -> dict[str, Any]:
        return json.loads(self.requests[-1].content)


class ClosingTransport(httpx.MockTransport):
    """Dit si le client qui le porte l'a fermé."""

    closed = False

    async def aclose(self) -> None:
        self.closed = True
