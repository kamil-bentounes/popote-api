"""Error tracking (decision D4): Sentry, EU region, off without `POPOTE_SENTRY_DSN`.

Only the unexpected errors that the 500 handler hands to `signale` are reported, and an event leaves with
nothing but the exception types and their stack (file, line, function), the route template, the request
identifier, the version and the environment. Never a message, a local variable, the request, a header, a
cookie, a user, nor any trace, profile, log, session or breadcrumb: every automatic integration is off and
`_keep_only_the_allowed_fields` rebuilds each event from an allowlist.
"""

import re
import threading
import time
from collections.abc import Callable, Hashable
from typing import Any

import sentry_sdk
from sentry_sdk.transport import Transport
from sentry_sdk.types import Event, Hint

from popote_api.config import Settings

# The free plan takes 5,000 errors a month for both projects: 80 a day here leaves room for the web app.
REPORTS_PER_DAY = 80
DAY_SECONDS = 24 * 3600.0
DEDUPLICATION_SECONDS = 3600.0
FLUSH_SECONDS = 2.0

ROUTE_TAG = "route"
REQUEST_ID_TAG = "request_id"
# Tags are checked again before sending, so that no other caller can smuggle free text through them.
ROUTE_TEMPLATE = re.compile(r"/[A-Za-z0-9_./{}:-]{0,200}")
REQUEST_ID = re.compile(r"[0-9a-f]{32}")
EXCEPTION_FIELDS = ("type", "module")
MECHANISM_FIELDS = ("type", "handled", "exception_id", "parent_id", "source", "is_exception_group")
FRAME_FIELDS = ("filename", "module", "function", "lineno", "in_app")


class ReportLimiter:
    """At most `REPORTS_PER_DAY` reports a day per process, and the same error once per hour."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._day_started_at = clock()
        self._sent_today = 0
        self._last_sent_at: dict[Hashable, float] = {}

    def admits(self, fingerprint: Hashable) -> bool:
        with self._lock:
            now = self._clock()
            if now - self._day_started_at >= DAY_SECONDS:
                self._day_started_at, self._sent_today = now, 0
            self._last_sent_at = {
                known: sent_at
                for known, sent_at in self._last_sent_at.items()
                if now - sent_at < DEDUPLICATION_SECONDS
            }
            if fingerprint in self._last_sent_at or self._sent_today >= REPORTS_PER_DAY:
                return False
            self._last_sent_at[fingerprint] = now
            self._sent_today += 1
            return True


# The SDK client is process-wide, and so is its budget: `None` while tracking is off.
_limiter: ReportLimiter | None = None


def configure(
    settings: Settings, *, transport: Transport | None = None, clock: Callable[[], float] = time.monotonic
) -> None:
    """Turns tracking on with the settings' DSN, or off (closing any previous client) without one."""
    global _limiter
    if settings.sentry_dsn is None:
        _limiter = None
        sentry_sdk.get_client().close(timeout=0)
        sentry_sdk.get_global_scope().set_client(None)
        return
    sentry_sdk.init(
        dsn=settings.sentry_dsn.get_secret_value(),
        release=settings.version,
        environment=settings.env.value,
        transport=transport,
        default_integrations=False,
        auto_enabling_integrations=False,
        include_local_variables=False,
        include_source_context=False,
        send_default_pii=False,
        max_request_body_size="never",
        max_breadcrumbs=0,
        auto_session_tracking=False,
        enable_metrics=False,
        send_client_reports=False,
        # Explicit, so that `SENTRY_DEBUG` or `SENTRY_SPOTLIGHT` in the environment cannot change them.
        debug=False,
        spotlight=False,
        before_send=_keep_only_the_allowed_fields,
    )
    _limiter = ReportLimiter(clock)


def signale(exc: BaseException, request_id: str, route: str | None) -> None:
    """Reports an unexpected error, when tracking is on and the limiter admits it."""
    if _limiter is None or not _limiter.admits(_fingerprint(exc, route)):
        return
    with sentry_sdk.new_scope() as scope:
        scope.set_tag(REQUEST_ID_TAG, request_id)
        if route is not None:
            scope.set_tag(ROUTE_TAG, route)
        sentry_sdk.capture_exception(exc)


def flush() -> None:
    """Sends what is still queued, within `FLUSH_SECONDS`: called once, when the app stops."""
    sentry_sdk.flush(timeout=FLUSH_SECONDS)


def _fingerprint(exc: BaseException, route: str | None) -> Hashable:
    """The error type, the route and the line that raised: the same bug, whatever its message."""
    trace = exc.__traceback__
    while trace is not None and trace.tb_next is not None:
        trace = trace.tb_next
    origin = None if trace is None else (trace.tb_frame.f_code.co_filename, trace.tb_lineno)
    return type(exc).__module__, type(exc).__qualname__, route, origin


def _keep_only_the_allowed_fields(event: Event, _hint: Hint) -> Event | None:
    exception = event.get("exception")
    if not exception:
        return None
    tags = event.get("tags") or {}
    kept_tags = {}
    if ROUTE_TEMPLATE.fullmatch(str(tags.get(ROUTE_TAG, ""))):
        kept_tags[ROUTE_TAG] = tags[ROUTE_TAG]
    if REQUEST_ID.fullmatch(str(tags.get(REQUEST_ID_TAG, ""))):
        kept_tags[REQUEST_ID_TAG] = tags[REQUEST_ID_TAG]
    kept: Event = {
        "event_id": event["event_id"],
        "timestamp": event["timestamp"],
        "platform": "python",
        "level": "error",
        "release": event.get("release"),
        "environment": event.get("environment"),
        "tags": kept_tags,
        "exception": {"values": [_exception(value) for value in exception.get("values", [])]},
    }
    if ROUTE_TAG in kept_tags:
        kept["transaction"] = kept_tags[ROUTE_TAG]
    return kept


def _exception(value: dict[str, Any]) -> dict[str, Any]:
    kept = _only(value, EXCEPTION_FIELDS)
    if "mechanism" in value:
        kept["mechanism"] = _only(value["mechanism"], MECHANISM_FIELDS)
    if "stacktrace" in value:
        kept["stacktrace"] = {
            "frames": [_only(frame, FRAME_FIELDS) for frame in value["stacktrace"]["frames"]]
        }
    return kept


def _only(source: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {field: source[field] for field in fields if field in source}
