import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from popote_api.domain.gestures import (
    GestureOutOfBounds,
    InvalidSyncToken,
    bound_gesture_time,
    read_sync_token,
    sign_sync_token,
)

KEY = bytes(range(32))
PREVIOUS_KEY = bytes(range(32, 64))
SESSION = UUID(int=0xABCDEF)
PERSON = UUID(int=2)
ISSUED = datetime(2026, 11, 20, 18, 30, 15, 123000, tzinfo=UTC)
NOW = ISSUED + timedelta(minutes=10)
HOUR_MS = 3_600_000


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _forge(payload: object, key: bytes = KEY) -> str:
    """Un jeton signé comme le serveur, sur un contenu choisi : éprouve la lecture après la signature."""
    segment = _encode(json.dumps(payload, separators=(",", ":")).encode())
    return segment + "." + _encode(hmac.digest(key, segment.encode("ascii"), "sha256"))


def _token(key: bytes = KEY, session: UUID = SESSION, person: UUID = PERSON) -> str:
    return sign_sync_token(key, session_id=session, person_id=person, issued_at=ISSUED)


def _read(token: str, keys: tuple[bytes, ...] = (KEY,)) -> datetime:
    return read_sync_token(token, keys, session_id=SESSION, person_id=PERSON)


class TestSyncToken:
    def test_round_trip_gives_the_server_instant_to_the_millisecond(self) -> None:
        assert _read(_token()) == ISSUED

    def test_sub_millisecond_part_is_dropped(self) -> None:
        issued = ISSUED + timedelta(microseconds=999)
        token = sign_sync_token(KEY, session_id=SESSION, person_id=PERSON, issued_at=issued)
        assert _read(token) == ISSUED

    def test_payload_is_the_session_the_person_and_the_instant_in_milliseconds(self) -> None:
        segment, signature = _token().split(".")
        payload = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
        assert payload == {"s": str(SESSION), "p": str(PERSON), "t": 1_795_199_415_123}
        expected = hmac.digest(KEY, segment.encode("ascii"), "sha256")
        assert signature == _encode(expected)
        assert "=" not in _token()

    def test_token_from_the_previous_key_is_accepted_during_rotation(self) -> None:
        assert _read(_token(PREVIOUS_KEY), (KEY, PREVIOUS_KEY)) == ISSUED

    def test_token_from_an_unknown_key_is_refused(self) -> None:
        with pytest.raises(InvalidSyncToken):
            _read(_token(PREVIOUS_KEY))

    def test_no_key_refuses_every_token(self) -> None:
        with pytest.raises(InvalidSyncToken):
            _read(_token(), ())

    def test_token_of_another_session_is_refused(self) -> None:
        with pytest.raises(InvalidSyncToken):
            _read(_token(session=uuid4()))

    def test_token_of_another_person_is_refused(self) -> None:
        with pytest.raises(InvalidSyncToken):
            _read(_token(person=uuid4()))

    def test_session_and_person_are_not_interchangeable(self) -> None:
        with pytest.raises(InvalidSyncToken):
            _read(_token(session=PERSON, person=SESSION))

    def test_payload_changed_without_the_key_is_refused(self) -> None:
        _, signature = _token().split(".")
        later = _encode(json.dumps({"s": str(SESSION), "p": str(PERSON), "t": 1_895_199_415_123}).encode())
        with pytest.raises(InvalidSyncToken):
            _read(later + "." + signature)

    def test_unsigned_token_is_refused(self) -> None:
        segment, _ = _token().split(".")
        for token in (
            segment,
            segment + ".",
            segment + "." + _encode(hashlib.sha256(segment.encode()).digest()),
        ):
            with pytest.raises(InvalidSyncToken):
                _read(token)

    @pytest.mark.parametrize("position", [0, 20, 42])
    def test_any_changed_character_of_the_signature_is_refused(self, position: int) -> None:
        segment, signature = _token().split(".")
        changed = (
            signature[:position] + ("A" if signature[position] != "A" else "B") + signature[position + 1 :]
        )
        with pytest.raises(InvalidSyncToken):
            _read(segment + "." + changed)

    def test_signature_in_another_spelling_is_refused(self) -> None:
        segment, signature = _token().split(".")
        last = signature[-1]
        sibling = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        twin = sibling[
            sibling.index(last) ^ 1
        ]  # même octets décodés, derniers bits de remplissage différents
        for token in (segment + "." + signature + "=", segment + "." + signature[:-1] + twin):
            with pytest.raises(InvalidSyncToken):
                _read(token)

    @pytest.mark.parametrize(
        "token",
        [
            "",
            ".",
            "a.b.c",
            "é." + "A" * 43,
            "A" * 201 + "." + "A" * 43,
            "+/." + "A" * 43,
            " " + "A" * 10 + "." + "A" * 43,
        ],
    )
    def test_malformed_token_is_refused(self, token: str) -> None:
        with pytest.raises(InvalidSyncToken):
            _read(token)

    @pytest.mark.parametrize(
        "payload",
        [
            [str(SESSION), str(PERSON), 0],
            {"s": str(SESSION), "p": str(PERSON)},
            {"s": str(SESSION), "p": str(PERSON), "t": 0, "x": 1},
            {"s": str(SESSION), "p": str(PERSON), "t": "0"},
            {"s": str(SESSION), "p": str(PERSON), "t": 1.5},
            {"s": str(SESSION), "p": str(PERSON), "t": True},
            {"s": str(SESSION), "p": str(PERSON), "t": -1},
            {"s": str(SESSION).upper(), "p": str(PERSON), "t": 0},
            {"s": SESSION.hex, "p": str(PERSON), "t": 0},
        ],
    )
    def test_signed_payload_of_an_unexpected_shape_is_refused(self, payload: object) -> None:
        with pytest.raises(InvalidSyncToken):
            _read(_forge(payload))

    def test_signed_payload_longer_than_any_we_write_is_refused(self) -> None:
        text = json.dumps({"s": str(SESSION), "p": str(PERSON), "t": 0}).encode() + b" " * 60
        segment = _encode(text)
        assert len(segment) > 200
        with pytest.raises(InvalidSyncToken):
            _read(segment + "." + _encode(hmac.digest(KEY, segment.encode("ascii"), "sha256")))

    def test_signed_payload_that_is_not_json_is_refused(self) -> None:
        segment = _encode(b"\xff{")
        token = segment + "." + _encode(hmac.digest(KEY, segment.encode("ascii"), "sha256"))
        with pytest.raises(InvalidSyncToken):
            _read(token)

    def test_signature_is_compared_in_constant_time(self, monkeypatch: pytest.MonkeyPatch) -> None:
        calls: list[tuple[object, object]] = []
        real = hmac.compare_digest

        def spy(left: bytes, right: bytes) -> bool:
            calls.append((left, right))
            return real(left, right)

        monkeypatch.setattr(hmac, "compare_digest", spy)
        assert _read(_token()) == ISSUED
        assert calls

    @given(st.uuids(), st.uuids(), st.integers(min_value=0, max_value=10**13))
    def test_every_token_reads_back(self, session: UUID, person: UUID, milliseconds: int) -> None:
        issued = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=milliseconds)
        token = sign_sync_token(KEY, session_id=session, person_id=person, issued_at=issued)
        assert read_sync_token(token, (KEY,), session_id=session, person_id=person) == issued


class TestBoundGestureTime:
    def _bound(
        self, elapsed_ms: int, *, now: datetime = NOW, previous_step_end: datetime | None = None
    ) -> datetime:
        return bound_gesture_time(ISSUED, elapsed_ms, now=now, previous_step_end=previous_step_end)

    def test_gesture_time_is_the_server_instant_plus_the_elapsed_time(self) -> None:
        assert self._bound(90_000) == ISSUED + timedelta(seconds=90)

    def test_device_clock_plays_no_part(self) -> None:
        assert self._bound(90_000, now=NOW + timedelta(seconds=1)) == self._bound(90_000)

    def test_gesture_up_to_two_seconds_ahead_of_the_server_is_accepted(self) -> None:
        assert self._bound(10 * 60_000 + 2_000) == NOW + timedelta(seconds=2)

    def test_gesture_in_the_future_is_refused(self) -> None:
        with pytest.raises(GestureOutOfBounds):
            self._bound(10 * 60_000 + 2_001)

    def test_negative_elapsed_time_is_refused(self) -> None:
        assert self._bound(0) == ISSUED
        with pytest.raises(GestureOutOfBounds):
            self._bound(-1)

    def test_elapsed_time_up_to_twelve_hours_is_accepted(self) -> None:
        now = ISSUED + timedelta(hours=13)
        assert self._bound(12 * HOUR_MS, now=now) == ISSUED + timedelta(hours=12)

    def test_elapsed_time_beyond_twelve_hours_is_refused(self) -> None:
        with pytest.raises(GestureOutOfBounds):
            self._bound(12 * HOUR_MS + 1, now=ISSUED + timedelta(hours=13))

    def test_gesture_older_than_twelve_hours_is_refused(self) -> None:
        now = ISSUED + timedelta(hours=12, milliseconds=1)
        with pytest.raises(GestureOutOfBounds):
            self._bound(0, now=now)
        assert self._bound(1, now=now) == ISSUED + timedelta(milliseconds=1)

    def test_gesture_before_the_end_of_the_previous_step_is_refused(self) -> None:
        end = ISSUED + timedelta(minutes=5)
        assert self._bound(5 * 60_000, previous_step_end=end) == end
        with pytest.raises(GestureOutOfBounds):
            self._bound(5 * 60_000 - 1, previous_step_end=end)
