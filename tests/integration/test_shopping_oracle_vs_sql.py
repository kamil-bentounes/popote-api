"""Le calcul de la liste en base (`private.cuisiner_repartit`) contre son oracle (spec Cuisiner § 9.1 à 9.5).

Les vecteurs d'or lus par l'oracle sont rejoués ici contre la base, puis 500 tirages qui mêlent sessions,
placard, poids d'une pièce, choix (« Je les ai », « Garde-les », « On fait sans »), lignes détachées et
lignes prises.
"""

import json
import random
from collections.abc import Iterator
from decimal import Decimal
from fractions import Fraction
from functools import partial
from typing import Any

import psycopg
import pytest
from _connexions import DSN_ADMIN, connecte
from _shopping_oracle import Line, ready_sessions
from psycopg.types.json import Jsonb, set_json_loads
from test_shopping_oracle import VECTORS, _run

pytestmark = pytest.mark.integration

FOODS = ("rice", "onion", "milk", "zucchini")
UNITS = ("g", "cl", "piece", "pot")


@pytest.fixture(scope="module")
def connection() -> Iterator[psycopg.Connection[Any]]:
    with connecte(DSN_ADMIN) as connection:
        connection.autocommit = True
        set_json_loads(partial(json.loads, parse_float=Decimal), connection)
        yield connection


def _sql_lines(connection: psycopg.Connection[Any], case: dict[str, Any]) -> dict[str, Line]:
    def rows(name: str, *fields: str) -> Jsonb:
        return Jsonb([dict(zip(fields, row, strict=True)) for row in case.get(name, [])])

    found = connection.execute(
        "select line_key, to_buy, at_home, at_home_unknown, sessions, covered, state"
        "  from private.cuisiner_repartit(%s, %s, %s, %s, %s, %s)",
        [
            rows("needs", "session", "rank", "key", "amount", "unit"),
            rows("pantry", "key", "amount", "unit"),
            Jsonb(case.get("piece_grams", {})),
            rows("overrides", "session", "key", "mode"),
            rows("extras", "key", "amount", "unit"),
            Jsonb(case.get("taken", [])),
        ],
    ).fetchall()

    def amounts(quantities: dict[str, Decimal]) -> dict[str, Fraction]:
        return {unit: Fraction(amount) for unit, amount in quantities.items()}

    return {
        key: Line(amounts(to_buy), amounts(at_home), unknown, frozenset(covered), frozenset(sessions), state)
        for key, to_buy, at_home, unknown, sessions, covered, state in found
    }


def _as_vector(line: Line) -> dict[str, Any]:
    return {
        "to_buy": line.to_buy,
        "at_home": line.at_home,
        "at_home_unknown": line.at_home_unknown,
        "covered": sorted(line.covered),
        "state": line.state,
    }


def _expected(line: dict[str, Any]) -> dict[str, Any]:
    def amounts(quantities: dict[str, float]) -> dict[str, Fraction]:
        return {unit: Fraction(str(amount)) for unit, amount in quantities.items()}

    return {**line, "to_buy": amounts(line["to_buy"]), "at_home": amounts(line["at_home"])}


@pytest.mark.parametrize("case", VECTORS["lists"], ids=[case["name"] for case in VECTORS["lists"]])
def test_la_base_rend_le_vecteur_d_or(connection: psycopg.Connection[Any], case: dict[str, Any]) -> None:
    lines = _sql_lines(connection, case)
    expected = case["expected"]
    assert {key: _as_vector(line) for key, line in lines.items()} == {
        key: _expected(line) for key, line in expected["lines"].items()
    }
    sessions = {row[0] for row in case.get("needs", [])} | {row[0] for row in case.get("overrides", [])}
    assert sorted(ready_sessions(lines, sessions)) == expected["ready"]


def _draw(rng: random.Random) -> dict[str, Any]:
    ranks = rng.sample(range(5), rng.randint(1, 4))
    return {
        "needs": [
            [
                f"S{rank}",
                rank,
                rng.choice(FOODS),
                rng.randint(1, 1200) / rng.choice((1, 2, 4)),
                rng.choice(UNITS),
            ]
            for rank in ranks
            for _ in range(rng.randint(1, 4))
        ],
        "pantry": [
            [
                rng.choice(FOODS),
                None if rng.random() < 0.1 else rng.randint(1, 900),
                rng.choice((*UNITS, "boîte", None)),
            ]
            for _ in range(rng.randint(0, 6))
        ],
        "piece_grams": {food: rng.randint(50, 300) for food in FOODS if rng.random() < 0.5},
        "overrides": [
            [f"S{rank}", food, rng.choice(("have", "kept", "without"))]
            for rank in ranks
            for food in FOODS
            if rng.random() < 0.15
        ],
        "extras": [
            [food, *rng.choice(((None, None), (rng.randint(1, 900) / 2, rng.choice(UNITS))))]
            for food in FOODS
            if rng.random() < 0.2
        ],
        "taken": [food for food in FOODS if rng.random() < 0.2],
    }


@pytest.mark.parametrize("seed", range(500))
def test_la_base_rend_ce_que_rend_l_oracle(connection: psycopg.Connection[Any], seed: int) -> None:
    case = _draw(random.Random(seed))
    assert _sql_lines(connection, case) == _run(case)
