"""Aucun poids n'atteint l'API (arbitrage B2) : « Aide-moi à choisir » se calcule dans le navigateur.

La preuve est par construction : aucune route du monde « Foyer et réglages » ne reçoit ni ne rend un champ
dont le nom parle de poids, et la route de proposition retirée ne revient pas. Les pesées de « Cuisiner »
(`weight_g`, le poids d'un ingrédient) ne sont pas dans ce périmètre.
"""

import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

OPENAPI_JSON = Path(__file__).resolve().parents[2] / "openapi.json"

SETTINGS_WORLD_PATHS = re.compile(
    r"/api/v1/(household|me/(goal|settings|preferences|device-preferences|notification-settings|bug-report))"
)
WEIGHT_NAME = re.compile(r"weight|poids|kg", re.IGNORECASE)
WITHDRAWN_ROUTE = re.compile(r"goal-proposals|suggestions")


def _names(node: Any, schemas: dict[str, Any], followed: set[str]) -> Iterator[str]:
    """Les noms de propriétés et de paramètres, références suivies ; jamais les valeurs (une énumération peut
    légitimement dire `weight`, comme « jamais envoyé : le poids » de R7)."""
    if isinstance(node, list):
        for item in node:
            yield from _names(item, schemas, followed)
        return
    if not isinstance(node, dict):
        return
    reference = node.get("$ref")
    if isinstance(reference, str):
        name = reference.removeprefix("#/components/schemas/")
        if name not in followed:
            followed.add(name)
            yield from _names(schemas[name], schemas, followed)
    if isinstance(node.get("properties"), dict):
        yield from node["properties"]
    if isinstance(node.get("in"), str) and isinstance(node.get("name"), str):
        yield node["name"]
    for value in node.values():
        yield from _names(value, schemas, followed)


def settings_world_operations(contract: dict[str, Any]) -> dict[str, Any]:
    return {path: item for path, item in contract["paths"].items() if SETTINGS_WORLD_PATHS.match(path)}


def weight_fields(contract: dict[str, Any]) -> set[str]:
    schemas = contract.get("components", {}).get("schemas", {})
    return {
        f"{path} {name}"
        for path, item in settings_world_operations(contract).items()
        for name in _names(item, schemas, set())
        if WEIGHT_NAME.search(name)
    }


def test_no_route_of_the_settings_world_carries_a_weight() -> None:
    contract = json.loads(OPENAPI_JSON.read_text(encoding="utf-8"))
    assert settings_world_operations(contract), "le périmètre est vide : la preuve ne prouverait rien"
    assert weight_fields(contract) == set()


def test_the_withdrawn_goal_proposal_route_does_not_come_back() -> None:
    contract = json.loads(OPENAPI_JSON.read_text(encoding="utf-8"))
    # Le monde « Foyer et réglages » seul : les suggestions de charge perso du Budget (C15b) restent permises.
    assert [path for path in settings_world_operations(contract) if WITHDRAWN_ROUTE.search(path)] == []


def test_a_weight_hidden_behind_a_reference_or_in_a_query_is_found() -> None:
    contract = {
        "paths": {
            "/api/v1/me/goal-changes": {
                "post": {
                    "requestBody": {
                        "content": {
                            "application/json": {"schema": {"$ref": "#/components/schemas/GoalChange"}}
                        }
                    }
                }
            },
            "/api/v1/me/goals/preview": {
                "get": {
                    "parameters": [{"in": "query", "name": "poids"}],
                    "responses": {
                        "200": {
                            "content": {
                                "application/json": {"schema": {"$ref": "#/components/schemas/Knows"}}
                            }
                        }
                    },
                }
            },
            "/api/v1/recipes/{id}": {"get": {"parameters": [{"in": "query", "name": "weight_g"}]}},
        },
        "components": {
            "schemas": {
                "GoalChange": {"properties": {"body": {"$ref": "#/components/schemas/Body"}}},
                "Body": {"properties": {"weight_kg": {"type": "integer"}}},
                "Knows": {"properties": {"never": {"enum": ["weight"]}}},
            }
        },
    }
    assert weight_fields(contract) == {
        "/api/v1/me/goal-changes weight_kg",
        "/api/v1/me/goals/preview poids",
    }
