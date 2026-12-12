"""Le curseur de la liste des recettes : une clé composée, validée comme celle de `pagination.py`."""

import base64
import json
from decimal import Decimal
from uuid import UUID

import pytest

from popote_api.domain.recipes.list_cursor import ListPosition, SearchPosition, decode, encode
from popote_api.pagination import CurseurInvalide

RECIPE = UUID("0b0e5f3c-1f0a-4c3e-9d6b-2a7c8e9f1a2b")
LISTED = ListPosition(bucket=1, untimed=False, time=Decimal("12.50"), title="<b>Gratin</b> doré", id=RECIPE)
FOUND = SearchPosition(relevance=2, title="Crème brûlée", id=RECIPE)


def _forge(payload: object, *, ascii_only: bool = False) -> str:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=ascii_only).encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _listed(key: object, *, ascii_only: bool = False, **changes: object) -> str:
    return _forge({"v": 1, "t": "recipes", "k": key, "i": str(RECIPE)} | changes, ascii_only=ascii_only)


def test_a_list_position_comes_back_whole() -> None:
    assert decode(encode(LISTED), search=False) == LISTED


def test_a_search_position_comes_back_whole() -> None:
    assert decode(encode(FOUND), search=True) == FOUND


def test_a_time_keeps_every_decimal_a_float_would_lose() -> None:
    time = Decimal("7.000000000000000000001")
    precise = ListPosition(bucket=2, untimed=False, time=time, title="", id=RECIPE)
    assert decode(encode(precise), search=False).time == time


def test_a_cursor_serves_only_the_mode_that_wrote_it() -> None:
    with pytest.raises(CurseurInvalide):
        decode(encode(LISTED), search=True)
    with pytest.raises(CurseurInvalide):
        decode(encode(FOUND), search=False)


@pytest.mark.parametrize(
    "cursor",
    [
        pytest.param(encode(LISTED) + "=", id="padding"),
        pytest.param("!" + encode(LISTED), id="alphabet"),
        pytest.param("A" * 1401, id="too-long"),
        pytest.param(_forge("[" * 1000 + "]" * 1000), id="string-not-object"),
        pytest.param(base64.urlsafe_b64encode(b"[" * 1000).decode().rstrip("="), id="deep-nesting"),
        pytest.param("bm90IGpzb24", id="not-json"),
        pytest.param(_listed([1, False, "12.50", "x"], v=2), id="version"),
        pytest.param(_listed("2026-11-12", t="budget-operations"), id="sort"),
        pytest.param(_listed([1, False, "12.50", "x"], extra=1), id="extra-key"),
        pytest.param(_listed([1, False, "12.50"]), id="short-key"),
        pytest.param(_listed([3, False, "12.50", "x"]), id="bucket-out-of-range"),
        pytest.param(_listed([True, False, "12.50", "x"]), id="bucket-boolean"),
        pytest.param(_listed([1, 0, "12.50", "x"]), id="untimed-integer"),
        pytest.param(_listed([1, False, 12.5, "x"]), id="time-number"),
        pytest.param(_listed([1, False, "1e3", "x"]), id="time-exponent"),
        pytest.param(_listed([1, False, "012", "x"]), id="time-leading-zero"),
        pytest.param(_listed([1, False, "12.50", "x" * 201]), id="title-too-long"),
        pytest.param(_listed([1, False, "12.50", "a\x00b"]), id="title-nul"),
        pytest.param(_listed([1, False, "12.50", "\ud800"], ascii_only=True), id="title-lone-surrogate"),
        pytest.param(_listed([1, False, "12.50", "x"], i="pas-un-uuid"), id="id"),
        pytest.param(_listed([1, False, "12.50", "x"], i=str(RECIPE).upper()), id="id-not-canonical"),
        pytest.param(
            base64.urlsafe_b64encode(
                b'{"i":"' + str(RECIPE).encode() + b'","k":[1,false,"12.50","x"],"t":"recipes","v":1}'
            ).decode()
            + " ",
            id="trailing-space",
        ),
        pytest.param(
            base64.urlsafe_b64encode(
                b'{"v":1,"t":"recipes","k":[1,false,"12.50","x"],"i":"' + str(RECIPE).encode() + b'"}'
            )
            .decode()
            .rstrip("="),
            id="keys-not-sorted",
        ),
    ],
)
def test_a_list_cursor_we_would_not_write_is_refused(cursor: str) -> None:
    with pytest.raises(CurseurInvalide):
        decode(cursor, search=False)


@pytest.mark.parametrize(
    "key",
    [
        pytest.param([-1, "x"], id="negative"),
        pytest.param([101, "x"], id="more-words-than-a-query-holds"),
        pytest.param([False, "x"], id="boolean"),
        pytest.param([1.0, "x"], id="float"),
        pytest.param([1, None], id="title-null"),
    ],
)
def test_a_search_cursor_with_an_impossible_key_is_refused(key: object) -> None:
    with pytest.raises(CurseurInvalide):
        decode(_forge({"v": 1, "t": "recipes-search", "k": key, "i": str(RECIPE)}), search=True)
