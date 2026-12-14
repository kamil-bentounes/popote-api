"""Error tracking on Sentry (D4): what leaves the API, how much of it, and only with an EU DSN."""

import json
import logging
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import sentry_sdk
from _commun import reglages
from pydantic import ValidationError
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

from popote_api import suivi
from popote_api.main import create_app

FAKE_DSN = "https://" + "0123456789abcdef" * 2 + "@o1.ingest.de.sentry.io/2"
VERSION = "abc1234"
ROUTE = "/api/_test/foyers/{household_id}/personnes/{person_id}"

HOUSEHOLD_ID = "6d1f0a9e-3b1c-4c55-9d1e-7f0c2a4b8e11"
PERSON_ID = "0b7e4c2a-9f13-4e8d-a6c5-1d2e3f4a5b6c"
AMOUNT = "1234.56"
BANK_LABEL = "PRLV SEPA EDF CLIENT 987654"
RECIPE_TEXT = "Faire revenir les oignons douze minutes"
SPOKEN_PHRASE = "rappelle-moi d'acheter du lait demain"
EXCEPTION_MESSAGE = "raw-exception-message"
CAUSE_MESSAGE = "raw-cause-message"
NOTE = "raw-exception-note"
LOCAL_VALUE = "raw-local-variable"
LOGGED_TEXT = "raw-logged-text"
AUTHORIZATION = "Bearer raw-session-token"
COOKIE_VALUE = "raw-cookie-value"
HEADER_VALUE = "raw-header-value"
QUERY_VALUE = "raw-query-value"
BODY_VALUE = "raw-body-value"
NEVER_SENT = [
    HOUSEHOLD_ID,
    PERSON_ID,
    AMOUNT,
    BANK_LABEL,
    RECIPE_TEXT,
    SPOKEN_PHRASE,
    EXCEPTION_MESSAGE,
    CAUSE_MESSAGE,
    NOTE,
    LOCAL_VALUE,
    LOGGED_TEXT,
    AUTHORIZATION,
    COOKIE_VALUE,
    HEADER_VALUE,
    QUERY_VALUE,
    BODY_VALUE,
    "/api/_test/foyers/6d1f",  # the real path, as opposed to the route template
]


class BankImportFailed(Exception):
    pass


class RecordingTransport(Transport):
    """Keeps every envelope the SDK would send, and sends nothing."""

    def __init__(self) -> None:
        super().__init__()
        self.envelopes: list[Envelope] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        self.envelopes.append(envelope)

    def item_types(self) -> list[str]:
        return [item.type or "" for envelope in self.envelopes for item in envelope.items]

    def events(self) -> list[dict[str, Any]]:
        return [item.payload.json or {} for envelope in self.envelopes for item in envelope.items]

    def everything_sent(self) -> str:
        """Headers and payloads, raw and decoded: a value escaped in the JSON must not slip through."""
        raw = b"".join(envelope.serialize() for envelope in self.envelopes).decode()
        decoded = [json.dumps(envelope.headers, ensure_ascii=False) for envelope in self.envelopes]
        decoded += [json.dumps(event, ensure_ascii=False) for event in self.events()]
        return raw + "\n".join(decoded)


def turn_on(recording: RecordingTransport, dsn: str | None = FAKE_DSN) -> None:
    suivi.configure(reglages("local", sentry_dsn=dsn, version=VERSION), transport=recording)


@pytest.fixture
def transport() -> Iterator[RecordingTransport]:
    recording = RecordingTransport()
    turn_on(recording)
    yield recording
    suivi.configure(reglages("local"))


async def raise_in_a_route(
    recording: RecordingTransport, *, dsn: str | None = FAKE_DSN, log_first: bool = False
) -> httpx.Response:
    app = create_app(reglages("local"))
    turn_on(recording, dsn)  # the app, built without a DSN, has just turned tracking off

    @app.get(ROUTE)
    async def import_bank_lines(household_id: str, person_id: str) -> None:
        private_note = f"{LOCAL_VALUE} {AMOUNT} {BANK_LABEL} {RECIPE_TEXT} {SPOKEN_PHRASE}"
        if log_first:
            logging.getLogger("popote_api.test").warning("%s %s", LOGGED_TEXT, private_note)
        try:
            raise ValueError(f"{CAUSE_MESSAGE} {household_id}")
        except ValueError as cause:
            error = BankImportFailed(f"{EXCEPTION_MESSAGE} {person_id} {private_note}")
            error.add_note(NOTE)
            raise error from cause

    client_transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=client_transport, base_url="http://test") as client:
        return await client.request(
            "GET",
            f"/api/_test/foyers/{HOUSEHOLD_ID}/personnes/{PERSON_ID}?q={QUERY_VALUE}",
            headers={
                "Authorization": AUTHORIZATION,
                "Cookie": f"sb-session={COOKIE_VALUE}",
                "X-Popote-Note": HEADER_VALUE,
                "Content-Type": "application/json",
            },
            content=json.dumps({"label": BODY_VALUE}),
        )


async def test_a_500_sends_one_error_event_with_only_the_allowed_fields(
    transport: RecordingTransport,
) -> None:
    response = await raise_in_a_route(transport, log_first=True)

    assert response.status_code == 500
    assert transport.item_types() == ["event"]
    [event] = transport.events()
    assert set(event) <= {
        "event_id",
        "timestamp",
        "platform",
        "level",
        "release",
        "environment",
        "transaction",
        "tags",
        "exception",
    }
    assert event["release"] == VERSION
    assert event["environment"] == "local"
    assert event["transaction"] == ROUTE
    assert event["tags"] == {"route": ROUTE, "request_id": response.json()["instance"]}
    exceptions = event["exception"]["values"]
    assert [value["type"] for value in exceptions] == ["ValueError", "BankImportFailed"]
    assert all("value" not in value for value in exceptions)
    frames = exceptions[-1]["stacktrace"]["frames"]
    assert {"function": "import_bank_lines", "module": "test_suivi_sentry"}.items() <= frames[-1].items()
    assert all(set(frame) <= {"filename", "module", "function", "lineno", "in_app"} for frame in frames)
    # Sentry groups issues by the app's own frames (under the working directory, as in the image).
    in_app = {
        package: {frame["in_app"] for frame in frames if frame["module"].split(".")[0] == package}
        for package in ("popote_api", "starlette", "fastapi")
    }
    assert in_app == {"popote_api": {True}, "starlette": {False}, "fastapi": {False}}


async def test_no_personal_data_header_cookie_query_body_or_message_leaves_the_api(
    transport: RecordingTransport,
) -> None:
    await raise_in_a_route(transport, log_first=True)

    sent = transport.everything_sent()
    assert transport.envelopes, "the error must have been reported"
    leaked = [value for value in NEVER_SENT if value in sent]
    assert leaked == []


async def test_without_a_dsn_nothing_is_sent() -> None:
    recording = RecordingTransport()

    response = await raise_in_a_route(recording, dsn=None)

    assert response.status_code == 500
    assert recording.envelopes == []
    assert not sentry_sdk.get_client().is_active()


def test_turning_tracking_off_closes_the_previous_client(transport: RecordingTransport) -> None:
    assert sentry_sdk.get_client().is_active()
    suivi.configure(reglages("local"))
    assert not sentry_sdk.get_client().is_active()


def test_the_app_turns_tracking_on_only_with_its_own_dsn(monkeypatch: pytest.MonkeyPatch) -> None:
    # The SDK's own variables must not turn it on, nor divert events to a Spotlight address.
    monkeypatch.setenv("SENTRY_DSN", FAKE_DSN)
    monkeypatch.setenv("SENTRY_SPOTLIGHT", "http://127.0.0.1:9/stream")
    create_app(reglages("local"))
    assert not sentry_sdk.get_client().is_active()

    try:
        create_app(reglages("local", sentry_dsn=FAKE_DSN))
        client = sentry_sdk.get_client()
        assert client.is_active()
        assert client.spotlight is None
        assert client.options["send_default_pii"] is False
        # No integration patches the logs, the outgoing HTTP clients (trace headers), threads or excepthook.
        assert client.integrations == {}
    finally:
        suivi.configure(reglages("local"))


def test_a_logged_error_is_not_sent(transport: RecordingTransport) -> None:
    try:
        raise BankImportFailed(EXCEPTION_MESSAGE)
    except BankImportFailed:
        logging.getLogger("popote_api.test").exception(LOGGED_TEXT)
    assert transport.envelopes == []


def test_a_message_captured_by_any_other_path_is_dropped(transport: RecordingTransport) -> None:
    sentry_sdk.capture_message(SPOKEN_PHRASE)
    assert transport.envelopes == []


def test_a_forged_tag_is_not_sent(transport: RecordingTransport) -> None:
    with sentry_sdk.new_scope() as scope:
        scope.set_tag("household_id", HOUSEHOLD_ID)
        scope.set_user({"id": PERSON_ID})
        scope.set_extra("amount", AMOUNT)
        suivi.signale(BankImportFailed(EXCEPTION_MESSAGE), BANK_LABEL, f"/{RECIPE_TEXT}")

    [event] = transport.events()
    assert event.get("tags", {}) == {}
    assert [value for value in NEVER_SENT if value in transport.everything_sent()] == []


def report(error: BaseException, route: str = ROUTE) -> None:
    suivi.signale(error, "0" * 32, route)


def raise_and_report(route: str = ROUTE) -> None:
    try:
        raise BankImportFailed(EXCEPTION_MESSAGE)
    except BankImportFailed as error:
        report(error, route)


def test_the_same_error_is_reported_once(transport: RecordingTransport) -> None:
    for _ in range(3):
        raise_and_report()
    assert len(transport.envelopes) == 1


def test_the_same_error_on_another_route_is_reported_too(transport: RecordingTransport) -> None:
    raise_and_report()
    raise_and_report("/api/v1/autre")
    assert len(transport.envelopes) == 2


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_a_repeated_error_is_reported_again_after_the_deduplication_window() -> None:
    clock = Clock()
    limiter = suivi.ReportLimiter(clock)
    assert limiter.admits("same")
    clock.now += suivi.DEDUPLICATION_SECONDS - 1
    assert not limiter.admits("same")
    clock.now += 1
    assert limiter.admits("same")


def test_the_daily_budget_stops_reports_until_the_next_day() -> None:
    clock = Clock()
    limiter = suivi.ReportLimiter(clock)
    assert all(limiter.admits(f"error {n}") for n in range(suivi.REPORTS_PER_DAY))
    assert not limiter.admits("one more")
    clock.now += suivi.DAY_SECONDS
    assert limiter.admits("one more")


async def test_the_shutdown_flushes_pending_events_within_a_bounded_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timeouts: list[float | None] = []
    monkeypatch.setattr(sentry_sdk, "flush", lambda timeout=None, callback=None: timeouts.append(timeout))
    app = create_app(reglages("local"))

    async with app.router.lifespan_context(app):
        assert timeouts == []
    assert timeouts == [suivi.FLUSH_SECONDS]


@pytest.mark.parametrize(
    "dsn",
    [
        "https://0123456789abcdef0123456789abcdef@o1.ingest.us.sentry.io/1",
        "https://0123456789abcdef0123456789abcdef@o1.ingest.sentry.io/1",
        "http://0123456789abcdef0123456789abcdef@o1.ingest.de.sentry.io/1",
        "https://0123456789abcdef0123456789abcdef@o1.ingest.de.sentry.io.example.com/1",
        "https://0123456789abcdef0123456789abcdef:secret@o1.ingest.de.sentry.io/1",
        "https://0123456789abcdef0123456789abcdef@o1.ingest.de.sentry.io/1?x=1",
        "https://o1.ingest.de.sentry.io/1",
    ],
)
def test_a_dsn_outside_the_eu_ingestion_refuses_to_start_without_showing_it(dsn: str) -> None:
    with pytest.raises(ValidationError, match="sentry_dsn") as error:
        reglages("essai", sentry_dsn=dsn)
    assert "0123456789abcdef" not in str(error.value)


def test_an_empty_dsn_is_absent_and_the_dsn_never_shows() -> None:
    assert reglages("essai", sentry_dsn="").sentry_dsn is None
    configuration = reglages("essai", sentry_dsn=FAKE_DSN)
    assert FAKE_DSN not in repr(configuration) + str(configuration.model_dump())
