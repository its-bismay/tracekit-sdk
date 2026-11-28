"""
tests/test_phase3.py — Phase 3: @trace decorator and span() context manager.

Uses a RecordingSink fixture for deterministic event inspection instead of
parsing stderr text — this lets us assert exact event structure.
"""

from __future__ import annotations

import asyncio

# ---------------------------------------------------------------------------
# Recording sink fixture
# ---------------------------------------------------------------------------
import threading as _threading
from typing import Any

import pytest

import tracekit
from tracekit.tracing import span, trace


class _RecordingSink:
    """
    Collects emitted events for assertion in tests.

    .events flushes the SDK transport first so tests don't need an explicit
    tracekit.flush() call — the background worker may not have run yet.
    """

    def __init__(self) -> None:
        self._raw: list[dict[str, Any]] = []
        self._lock = _threading.Lock()

    @property
    def events(self) -> list[dict[str, Any]]:
        """Flush the transport then return the captured events."""
        tracekit.flush(timeout=2.0)
        with self._lock:
            return list(self._raw)

    def emit(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._raw.append(event)


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _RecordingSink:
    """
    Init the SDK, swap the transport's sink for a RecordingSink, and return it.

    Patches client._transport._sink so events go to the recorder instead of
    stderr. Because Transport is now async, .events auto-flushes before reading.
    """
    tracekit.init(output="console", environment="test")
    from tracekit.client import get_client

    sink = _RecordingSink()
    client = get_client()
    assert client is not None
    monkeypatch.setattr(client._transport, "_sink", sink)
    return sink


# ---------------------------------------------------------------------------
# build_span_event (unit)
# ---------------------------------------------------------------------------


def test_build_span_event_schema() -> None:
    from tracekit.event import build_span_event

    event = build_span_event(
        "my_func", 1.234, "ok", environment="test", release=None
    )
    assert event["type"] == "span"
    assert event["level"] == "info"
    assert event["span"]["name"] == "my_func"
    assert event["span"]["duration_ms"] == 1.234
    assert event["span"]["status"] == "ok"


def test_build_span_event_error_level() -> None:
    from tracekit.event import build_span_event

    event = build_span_event(
        "bad_func", 0.5, "error", environment="test", release=None
    )
    assert event["level"] == "error"
    assert event["span"]["status"] == "error"


# ---------------------------------------------------------------------------
# @trace — sync, bare decorator
# ---------------------------------------------------------------------------


def test_trace_sync_emits_span(recorder: _RecordingSink) -> None:
    @trace
    def add(a: int, b: int) -> int:
        return a + b

    result = add(2, 3)
    assert result == 5

    spans = [e for e in recorder.events if e["type"] == "span"]
    assert len(spans) == 1
    assert spans[0]["span"]["name"] == "add"
    assert spans[0]["span"]["status"] == "ok"
    assert spans[0]["span"]["duration_ms"] >= 0


def test_trace_sync_preserves_return_value(recorder: _RecordingSink) -> None:
    @trace
    def identity(x: int) -> int:
        return x

    assert identity(42) == 42


def test_trace_sync_preserves_function_name(recorder: _RecordingSink) -> None:
    @trace
    def my_named_func() -> None:
        pass

    assert my_named_func.__name__ == "my_named_func"


def test_trace_sync_preserves_docstring(recorder: _RecordingSink) -> None:
    @trace
    def documented() -> None:
        """I have a docstring."""

    assert documented.__doc__ == "I have a docstring."


# ---------------------------------------------------------------------------
# @trace — parameterised (custom name)
# ---------------------------------------------------------------------------


def test_trace_custom_name(recorder: _RecordingSink) -> None:
    @trace(name="cart.total")
    def calculate() -> float:
        return 9.99

    calculate()
    spans = [e for e in recorder.events if e["type"] == "span"]
    assert spans[0]["span"]["name"] == "cart.total"


def test_trace_custom_name_none_uses_func_name(recorder: _RecordingSink) -> None:
    @trace(name=None)
    def my_func() -> None:
        pass

    my_func()
    spans = [e for e in recorder.events if e["type"] == "span"]
    assert spans[0]["span"]["name"] == "my_func"


# ---------------------------------------------------------------------------
# @trace — exception handling
# ---------------------------------------------------------------------------


def test_trace_reraises_original_exception(recorder: _RecordingSink) -> None:
    """The exact exception object must propagate; @trace must not wrap it."""
    original = ValueError("original message")

    @trace
    def boom() -> None:
        raise original

    with pytest.raises(ValueError) as exc_info:
        boom()

    assert exc_info.value is original


def test_trace_emits_error_event_on_exception(recorder: _RecordingSink) -> None:
    @trace
    def explode() -> None:
        raise RuntimeError("kaboom")

    with pytest.raises(RuntimeError):
        explode()

    errors = [e for e in recorder.events if e["type"] == "error"]
    spans = [e for e in recorder.events if e["type"] == "span"]
    assert len(errors) == 1
    assert errors[0]["exception"]["type"] == "RuntimeError"
    assert len(spans) == 1
    assert spans[0]["span"]["status"] == "error"


def test_trace_span_always_emitted_even_on_exception(
    recorder: _RecordingSink,
) -> None:
    """Span must be recorded in the finally block even when the except raises."""

    @trace
    def will_fail() -> None:
        raise TypeError("oops")

    with pytest.raises(TypeError):
        will_fail()

    assert any(e["type"] == "span" for e in recorder.events)


def test_trace_does_not_capture_keyboard_interrupt(
    recorder: _RecordingSink,
) -> None:
    """KeyboardInterrupt is a signal, not a bug — must not emit an error event."""

    @trace
    def interrupted() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        interrupted()

    errors = [e for e in recorder.events if e["type"] == "error"]
    assert len(errors) == 0
    # Span is still recorded with status error.
    spans = [e for e in recorder.events if e["type"] == "span"]
    assert spans[0]["span"]["status"] == "error"


# ---------------------------------------------------------------------------
# @trace — async
# ---------------------------------------------------------------------------


def test_trace_async_emits_span(recorder: _RecordingSink) -> None:
    @trace
    async def async_add(a: int, b: int) -> int:
        await asyncio.sleep(0)
        return a + b

    result = asyncio.run(async_add(1, 2))
    assert result == 3

    spans = [e for e in recorder.events if e["type"] == "span"]
    assert len(spans) == 1
    assert spans[0]["span"]["name"] == "async_add"
    assert spans[0]["span"]["status"] == "ok"


def test_trace_async_reraises_exception(recorder: _RecordingSink) -> None:
    original = ValueError("async boom")

    @trace
    async def async_fail() -> None:
        raise original

    with pytest.raises(ValueError) as exc_info:
        asyncio.run(async_fail())

    assert exc_info.value is original


def test_trace_async_emits_error_and_span(recorder: _RecordingSink) -> None:
    @trace(name="async.op")
    async def async_op() -> None:
        raise RuntimeError("async error")

    with pytest.raises(RuntimeError):
        asyncio.run(async_op())

    errors = [e for e in recorder.events if e["type"] == "error"]
    spans = [e for e in recorder.events if e["type"] == "span"]
    assert len(errors) == 1
    assert len(spans) == 1
    assert spans[0]["span"]["name"] == "async.op"
    assert spans[0]["span"]["status"] == "error"


def test_trace_async_preserves_function_name(recorder: _RecordingSink) -> None:
    @trace
    async def my_async_func() -> None:
        pass

    assert my_async_func.__name__ == "my_async_func"


# ---------------------------------------------------------------------------
# span() context manager
# ---------------------------------------------------------------------------


def test_span_ok_emits_span(recorder: _RecordingSink) -> None:
    with span("db.query"):
        pass  # simulated work

    spans = [e for e in recorder.events if e["type"] == "span"]
    assert len(spans) == 1
    assert spans[0]["span"]["name"] == "db.query"
    assert spans[0]["span"]["status"] == "ok"
    assert spans[0]["span"]["duration_ms"] >= 0


def test_span_error_records_status_and_reraises(recorder: _RecordingSink) -> None:
    exc = ValueError("span inner error")

    with pytest.raises(ValueError) as exc_info, span("failing.block"):
        raise exc

    assert exc_info.value is exc  # exact same object
    spans = [e for e in recorder.events if e["type"] == "span"]
    assert spans[0]["span"]["status"] == "error"


def test_span_does_not_emit_error_event(recorder: _RecordingSink) -> None:
    """span() only emits a span event, not an error event (unlike @trace)."""
    with pytest.raises(RuntimeError), span("my.block"):
        raise RuntimeError("inner")

    errors = [e for e in recorder.events if e["type"] == "error"]
    assert len(errors) == 0


def test_span_duration_is_positive(recorder: _RecordingSink) -> None:
    import time

    with span("timed.block"):
        time.sleep(0.01)

    spans = [e for e in recorder.events if e["type"] == "span"]
    assert spans[0]["span"]["duration_ms"] >= 10.0  # at least 10ms


def test_span_before_init_is_silent() -> None:
    """span() with no active client must not raise."""
    from tracekit.client import _set_client

    _set_client(None)
    with span("no.client"):
        pass  # must not raise
