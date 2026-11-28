"""
tests/test_phase7.py — Filtering (sampling, ignore_errors, scrubbing, before_send)
                        and TraceKitHandler logging integration.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

import pytest

import tracekit
from tracekit.client import _set_client, get_client
from tracekit.filters import (
    _FILTERED,
    _apply_before_send,
    _apply_ignore_errors,
    _apply_sample_rate,
    _apply_scrubbing,
    apply_filters,
)
from tracekit.integrations.logging import TraceKitHandler
from tracekit.scope import clear_scope, get_scope_data

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class _RecordingSink:
    def __init__(self) -> None:
        self._raw: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    @property
    def events(self) -> list[dict[str, Any]]:
        tracekit.flush(timeout=2.0)
        with self._lock:
            return list(self._raw)

    def emit(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._raw.append(event)


@pytest.fixture(autouse=True)
def reset_state():
    clear_scope()
    old = get_client()
    yield
    clear_scope()
    current = get_client()
    if current is not None and current is not old:
        current.shutdown()
    _set_client(old)


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _RecordingSink:
    tracekit.init(output="console", environment="test")
    sink = _RecordingSink()
    client = get_client()
    assert client is not None
    monkeypatch.setattr(client._transport, "_sink", sink)
    return sink


# ---------------------------------------------------------------------------
# _apply_sample_rate (unit)
# ---------------------------------------------------------------------------


def test_sample_rate_1_keeps_spans() -> None:
    event = {"type": "span"}
    assert _apply_sample_rate(event, 1.0) is event


def test_sample_rate_0_drops_spans() -> None:
    event = {"type": "span"}
    assert _apply_sample_rate(event, 0.0) is None


def test_sample_rate_0_keeps_errors() -> None:
    """Errors must never be dropped by sampling."""
    event = {"type": "error"}
    assert _apply_sample_rate(event, 0.0) is event


def test_sample_rate_0_keeps_messages() -> None:
    """Messages must never be dropped by sampling."""
    event = {"type": "message"}
    assert _apply_sample_rate(event, 0.0) is event


def test_sample_rate_probabilistic(monkeypatch: pytest.MonkeyPatch) -> None:
    """With sample_rate=0.5 and random=0.3 → keep."""
    import random

    monkeypatch.setattr(random, "random", lambda: 0.3)
    assert _apply_sample_rate({"type": "span"}, 0.5) is not None


def test_sample_rate_probabilistic_drop(monkeypatch: pytest.MonkeyPatch) -> None:
    """With sample_rate=0.5 and random=0.7 → drop."""
    import random

    monkeypatch.setattr(random, "random", lambda: 0.7)
    assert _apply_sample_rate({"type": "span"}, 0.5) is None


# ---------------------------------------------------------------------------
# _apply_ignore_errors (unit)
# ---------------------------------------------------------------------------


def test_ignore_errors_by_string_match() -> None:
    event = {"type": "error", "exception": {"type": "ValueError"}}
    assert _apply_ignore_errors(event, ["ValueError"]) is None


def test_ignore_errors_by_class_match() -> None:
    event = {"type": "error", "exception": {"type": "ValueError"}}
    assert _apply_ignore_errors(event, [ValueError]) is None


def test_ignore_errors_no_match_keeps_event() -> None:
    event = {"type": "error", "exception": {"type": "RuntimeError"}}
    assert _apply_ignore_errors(event, ["ValueError"]) is event


def test_ignore_errors_empty_list_keeps_all() -> None:
    event = {"type": "error", "exception": {"type": "ValueError"}}
    assert _apply_ignore_errors(event, []) is event


def test_ignore_errors_non_error_events_pass_through() -> None:
    """ignore_errors must not affect message or span events."""
    msg = {"type": "message"}
    span = {"type": "span"}
    assert _apply_ignore_errors(msg, ["ValueError"]) is msg
    assert _apply_ignore_errors(span, ["ValueError"]) is span


def test_ignore_errors_suffix_match() -> None:
    """'ValueError' should match 'builtins.ValueError'."""
    event = {"type": "error", "exception": {"type": "builtins.ValueError"}}
    assert _apply_ignore_errors(event, ["ValueError"]) is None


# ---------------------------------------------------------------------------
# _apply_scrubbing (unit)
# ---------------------------------------------------------------------------


def test_scrubbing_replaces_password() -> None:
    event = {"type": "message", "data": {"password": "secret123"}}
    result = _apply_scrubbing(event)
    assert result["data"]["password"] == _FILTERED


def test_scrubbing_replaces_token() -> None:
    event = {"type": "message", "token": "abc"}
    assert _apply_scrubbing(event)["token"] == _FILTERED


def test_scrubbing_replaces_nested_keys() -> None:
    event = {"headers": {"authorization": "Bearer xyz", "content-type": "json"}}
    result = _apply_scrubbing(event)
    assert result["headers"]["authorization"] == _FILTERED
    assert result["headers"]["content-type"] == "json"


def test_scrubbing_handles_lists() -> None:
    event = {"items": [{"password": "x"}, {"name": "alice"}]}
    result = _apply_scrubbing(event)
    assert result["items"][0]["password"] == _FILTERED
    assert result["items"][1]["name"] == "alice"


def test_scrubbing_does_not_mutate_original() -> None:
    original = {"password": "secret"}
    _apply_scrubbing(original)
    assert original["password"] == "secret"  # unchanged


def test_scrubbing_case_insensitive_key() -> None:
    """Key matching is case-insensitive (password vs PASSWORD)."""
    event = {"PASSWORD": "oops"}
    result = _apply_scrubbing(event)
    assert result["PASSWORD"] == _FILTERED


def test_scrubbing_safe_keys_untouched() -> None:
    event = {"username": "alice", "email": "a@b.com"}
    result = _apply_scrubbing(event)
    assert result["username"] == "alice"
    assert result["email"] == "a@b.com"


# ---------------------------------------------------------------------------
# _apply_before_send (unit)
# ---------------------------------------------------------------------------


def test_before_send_none_passthrough() -> None:
    event = {"type": "message"}
    assert _apply_before_send(event, None) is event


def test_before_send_can_mutate() -> None:
    def tag(e: dict[str, Any]) -> dict[str, Any]:
        e["tagged"] = True
        return e

    event = {"type": "message"}
    result = _apply_before_send(event, tag)
    assert result is not None and result["tagged"] is True


def test_before_send_can_drop() -> None:
    assert _apply_before_send({"type": "message"}, lambda e: None) is None


def test_before_send_exception_keeps_original() -> None:
    """If before_send raises, the original event is used — not dropped."""

    def explode(e: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("bad callback")

    event = {"type": "message"}
    result = _apply_before_send(event, explode)
    assert result is event


# ---------------------------------------------------------------------------
# apply_filters (integration, end-to-end filter chain)
# ---------------------------------------------------------------------------


def test_apply_filters_all_pass() -> None:
    event = {"type": "message", "message": "hi"}
    result = apply_filters(
        event, sample_rate=1.0, ignore_errors=[], before_send=None
    )
    assert result is not None
    assert result["message"] == "hi"


def test_apply_filters_scrubs_even_when_all_pass() -> None:
    event = {"type": "message", "password": "s3cr3t"}
    result = apply_filters(
        event, sample_rate=1.0, ignore_errors=[], before_send=None
    )
    assert result is not None
    assert result["password"] == _FILTERED


def test_apply_filters_drop_via_ignore() -> None:
    event = {"type": "error", "exception": {"type": "KeyboardInterrupt"}}
    result = apply_filters(
        event,
        sample_rate=1.0,
        ignore_errors=["KeyboardInterrupt"],
        before_send=None,
    )
    assert result is None


# ---------------------------------------------------------------------------
# Full pipeline: init() with filter settings
# ---------------------------------------------------------------------------


def test_init_ignore_errors_drops_events(recorder: _RecordingSink) -> None:
    client = get_client()
    assert client is not None
    client._config.ignore_errors = [ValueError]
    try:
        raise ValueError("should be ignored")
    except ValueError:
        tracekit.capture_exception()
    events = recorder.events
    assert not any(
        e.get("exception", {}).get("type") == "ValueError" for e in events
    )


def test_init_before_send_can_enrich(recorder: _RecordingSink) -> None:
    client = get_client()
    assert client is not None

    def enrich(e: dict[str, Any]) -> dict[str, Any]:
        e["enriched"] = True
        return e

    client._config.before_send = enrich
    tracekit.capture_message("hello")
    events = recorder.events
    assert events[0].get("enriched") is True


def test_init_before_send_drop(recorder: _RecordingSink) -> None:
    client = get_client()
    assert client is not None
    client._config.before_send = lambda e: None
    tracekit.capture_message("dropped")
    events = recorder.events
    assert len(events) == 0


def test_scrubbing_in_pipeline(recorder: _RecordingSink) -> None:
    """Sensitive fields in tags are scrubbed before delivery."""
    tracekit.set_tag("token", "abc123")
    tracekit.capture_message("hi")
    events = recorder.events
    assert events[0]["tags"]["token"] == _FILTERED


# ---------------------------------------------------------------------------
# TraceKitHandler — logging integration
# ---------------------------------------------------------------------------


@pytest.fixture
def log_recorder(monkeypatch: pytest.MonkeyPatch) -> _RecordingSink:
    """init SDK, patch transport sink, attach TraceKitHandler to root logger."""
    tracekit.init(output="console", environment="test")
    sink = _RecordingSink()
    client = get_client()
    assert client is not None
    monkeypatch.setattr(client._transport, "_sink", sink)
    handler = TraceKitHandler()
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.DEBUG)
    yield sink
    root.removeHandler(handler)


def test_logging_error_emits_message_event(log_recorder: _RecordingSink) -> None:
    logging.getLogger("myapp").error("something broke")
    events = log_recorder.events
    assert any(e["type"] == "message" and e["level"] == "error" for e in events)


def test_logging_error_with_exc_info_emits_error_event(
    log_recorder: _RecordingSink,
) -> None:
    try:
        raise RuntimeError("log crash")
    except RuntimeError:
        logging.getLogger("myapp").error("caught it", exc_info=True)
    events = log_recorder.events
    assert any(
        e["type"] == "error"
        and e.get("exception", {}).get("type") == "RuntimeError"
        for e in events
    )


def test_logging_warning_adds_breadcrumb(log_recorder: _RecordingSink) -> None:
    logging.getLogger("myapp").warning("slow query detected")
    crumbs = get_scope_data()["breadcrumbs"]
    assert any("slow query" in c["message"] for c in crumbs)


def test_logging_info_adds_breadcrumb(log_recorder: _RecordingSink) -> None:
    logging.getLogger("myapp").info("user signed in")
    crumbs = get_scope_data()["breadcrumbs"]
    assert any("user signed in" in c["message"] for c in crumbs)


def test_logging_handler_no_client_is_silent() -> None:
    """Handler must not raise when no client is active."""
    _set_client(None)
    handler = TraceKitHandler()
    record = logging.LogRecord(
        "test", logging.ERROR, "", 0, "boom", (), None
    )
    handler.emit(record)  # must not raise


def test_logging_handler_breadcrumb_has_category(
    log_recorder: _RecordingSink,
) -> None:
    logging.getLogger("db.queries").info("SELECT 1")
    crumbs = get_scope_data()["breadcrumbs"]
    assert any(c.get("category") == "db.queries" for c in crumbs)
