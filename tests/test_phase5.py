"""
tests/test_phase5.py — Background transport, FileSink, flush/shutdown, CLI tail.
"""

from __future__ import annotations

import json
import queue
import threading
import time
from typing import Any

import pytest

import tracekit
from tracekit.client import _set_client, get_client
from tracekit.sinks import FileSink
from tracekit.transport import Transport

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class RecordingSink:
    """Collects emitted events for deterministic inspection in tests."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def emit(self, event: dict[str, Any]) -> None:
        with self._lock:
            self.events.append(event)


@pytest.fixture(autouse=True)
def reset_client():
    """Ensure no client leaks between tests."""
    old = get_client()
    yield
    # Shut down any client created during the test.
    current = get_client()
    if current is not None and current is not old:
        current.shutdown()
    _set_client(old)


# ---------------------------------------------------------------------------
# Transport — basic delivery
# ---------------------------------------------------------------------------


def test_transport_delivers_events() -> None:
    """Events enqueued on transport must arrive at the sink after flush."""
    sink = RecordingSink()
    transport = Transport(sink)
    for i in range(5):
        transport.enqueue({"type": "message", "i": i})
    transport.flush(timeout=2.0)
    transport.shutdown()
    assert len(sink.events) == 5


def test_transport_drops_when_full(monkeypatch) -> None:
    """put_nowait raising queue.Full must increment _dropped, not raise."""
    sink = RecordingSink()
    transport = Transport(sink)

    def _always_full(item: Any) -> None:
        raise queue.Full

    monkeypatch.setattr(transport._queue, "put_nowait", _always_full)
    transport.enqueue({"type": "message"})
    transport.shutdown()
    assert transport._dropped == 1


def test_transport_does_not_block_on_full(monkeypatch) -> None:
    """enqueue() must return in well under 100 ms even when the queue is full."""
    sink = RecordingSink()
    transport = Transport(sink)

    def _always_full(item: Any) -> None:
        raise queue.Full

    monkeypatch.setattr(transport._queue, "put_nowait", _always_full)
    start = time.monotonic()
    transport.enqueue({"type": "message"})
    elapsed = time.monotonic() - start
    transport.shutdown()
    assert elapsed < 0.1


def test_transport_single_daemon_thread() -> None:
    """Only one worker thread should be alive for a single transport instance."""
    sink = RecordingSink()
    transport = Transport(sink)
    for _ in range(20):
        transport.enqueue({"type": "message", "text": "hi"})
    # Give the worker a moment to start.
    time.sleep(0.05)
    # Check that this transport has at most one live thread (not global count).
    thread = transport._thread
    assert thread is not None
    assert thread.is_alive()
    assert thread.name == "tracekit-worker"
    transport.shutdown()
    # After shutdown, start a second wave — still only one thread.
    transport2 = Transport(sink)
    transport2.enqueue({"type": "message"})
    time.sleep(0.05)
    assert transport2._thread is not None
    transport2.shutdown()


def test_transport_shutdown_stops_worker() -> None:
    """After shutdown(), the worker thread must be dead."""
    sink = RecordingSink()
    transport = Transport(sink)
    transport.enqueue({"type": "message"})
    transport.flush(timeout=2.0)
    transport.shutdown()
    if transport._thread is not None:
        assert not transport._thread.is_alive()


def test_transport_shutdown_idempotent() -> None:
    """Calling shutdown() twice must not raise."""
    sink = RecordingSink()
    transport = Transport(sink)
    transport.enqueue({"type": "message"})
    transport.shutdown()
    transport.shutdown()  # second call must be silent


def test_transport_enqueue_after_shutdown_is_silent() -> None:
    """Enqueuing after shutdown() must be a no-op, not raise."""
    sink = RecordingSink()
    transport = Transport(sink)
    transport.shutdown()
    transport.enqueue({"type": "message"})  # must not raise


def test_transport_sink_error_does_not_kill_worker() -> None:
    """If the sink raises, the worker must continue processing subsequent events."""

    class FailOnceSink:
        def __init__(self) -> None:
            self.calls = 0
            self.events: list[dict[str, Any]] = []

        def emit(self, event: dict[str, Any]) -> None:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("boom")
            self.events.append(event)

    sink = FailOnceSink()
    transport = Transport(sink)
    transport.enqueue({"type": "message", "n": 1})  # will fail in sink
    transport.enqueue({"type": "message", "n": 2})  # must still be delivered
    transport.flush(timeout=2.0)
    transport.shutdown()
    assert len(sink.events) == 1
    assert sink.events[0]["n"] == 2


# ---------------------------------------------------------------------------
# FileSink
# ---------------------------------------------------------------------------


def test_filesink_writes_jsonl(tmp_path) -> None:
    """FileSink must write one valid JSON object per line."""
    path = str(tmp_path / "events.jsonl")
    sink = FileSink(path)
    sink.emit({"type": "message", "message": "hello"})
    sink.emit({"type": "span", "span": {"name": "fetch"}})
    lines = (tmp_path / "events.jsonl").read_text().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["type"] == "message"
    assert json.loads(lines[1])["type"] == "span"


def test_filesink_creates_file_if_not_exists(tmp_path) -> None:
    """FileSink must create the file on first emit."""
    path = tmp_path / "new.jsonl"
    assert not path.exists()
    sink = FileSink(str(path))
    sink.emit({"type": "message"})
    assert path.exists()


def test_filesink_appends_across_instances(tmp_path) -> None:
    """Two separate FileSink instances on the same path must both append."""
    path = str(tmp_path / "shared.jsonl")
    FileSink(path).emit({"type": "message", "n": 1})
    FileSink(path).emit({"type": "message", "n": 2})
    lines = (tmp_path / "shared.jsonl").read_text().splitlines()
    assert len(lines) == 2


def test_filesink_bad_path_does_not_raise() -> None:
    """FileSink must swallow errors from an unwritable path."""
    sink = FileSink("/no/such/directory/events.jsonl")
    sink.emit({"type": "message"})  # must not raise


# ---------------------------------------------------------------------------
# Full pipeline through public API
# ---------------------------------------------------------------------------


def test_full_pipeline_with_filesink(tmp_path) -> None:
    """init(output='file:...') → capture_message → flush → readable JSONL."""
    path = str(tmp_path / "pipeline.jsonl")
    tracekit.init(output=f"file:{path}", environment="test")
    tracekit.capture_message("hello from file sink")
    tracekit.flush(timeout=2.0)
    lines = (tmp_path / "pipeline.jsonl").read_text().splitlines()
    assert len(lines) == 1
    event = json.loads(lines[0])
    assert event["type"] == "message"
    assert event["message"] == "hello from file sink"
    assert event["environment"] == "test"


def test_full_pipeline_error_event(tmp_path) -> None:
    """capture_exception writes an error event with 'type' == 'error'."""
    path = str(tmp_path / "errors.jsonl")
    tracekit.init(output=f"file:{path}", environment="test")
    try:
        raise ValueError("oops")
    except ValueError:
        tracekit.capture_exception()
    tracekit.flush(timeout=2.0)
    lines = (tmp_path / "errors.jsonl").read_text().splitlines()
    assert len(lines) == 1
    event = json.loads(lines[0])
    assert event["type"] == "error"
    assert event["exception"]["type"] == "ValueError"


def test_reinit_shuts_down_old_transport(tmp_path) -> None:
    """Calling init() twice must gracefully shut down the first transport."""
    path1 = str(tmp_path / "first.jsonl")
    path2 = str(tmp_path / "second.jsonl")
    tracekit.init(output=f"file:{path1}", environment="test")
    tracekit.capture_message("from first")
    # Second init() should shut down the first transport before replacing it.
    tracekit.init(output=f"file:{path2}", environment="test")
    tracekit.capture_message("from second")
    tracekit.flush(timeout=2.0)
    # Second file must have exactly one event.
    lines2 = (tmp_path / "second.jsonl").read_text().splitlines()
    assert len(lines2) == 1
    assert json.loads(lines2[0])["message"] == "from second"


# ---------------------------------------------------------------------------
# flush / shutdown called before init() — must be silent no-ops
# ---------------------------------------------------------------------------


def test_flush_before_init_is_silent() -> None:
    """flush() with no active client must be a no-op, not raise."""
    _set_client(None)
    tracekit.flush()  # must not raise


def test_shutdown_before_init_is_silent() -> None:
    """shutdown() with no active client must be a no-op, not raise."""
    _set_client(None)
    tracekit.shutdown()  # must not raise


# ---------------------------------------------------------------------------
# tracekit tail — CLI helper
# ---------------------------------------------------------------------------


def test_print_event_message(capsys) -> None:
    """_print_event must format a message event onto stdout."""
    from tracekit.cli import _print_event

    raw = json.dumps(
        {
            "type": "message",
            "timestamp": "2026-11-28T10:00:00Z",
            "level": "info",
            "message": "hi",
        }
    )
    _print_event(raw)
    out = capsys.readouterr().out
    assert "hi" in out
    assert "INFO" in out


def test_print_event_error(capsys) -> None:
    """_print_event must format an error event onto stdout."""
    from tracekit.cli import _print_event

    raw = json.dumps(
        {
            "type": "error",
            "timestamp": "2026-11-28T10:00:00Z",
            "exception": {"type": "ValueError", "message": "bad"},
        }
    )
    _print_event(raw)
    out = capsys.readouterr().out
    assert "ERROR" in out
    assert "ValueError" in out


def test_print_event_span(capsys) -> None:
    """_print_event must format a span event onto stdout."""
    from tracekit.cli import _print_event

    raw = json.dumps(
        {
            "type": "span",
            "timestamp": "2026-11-28T10:00:00Z",
            "span": {"name": "fetch", "duration_ms": 12.5, "status": "ok"},
        }
    )
    _print_event(raw)
    out = capsys.readouterr().out
    assert "SPAN" in out
    assert "fetch" in out
    assert "12.50ms" in out


def test_print_event_malformed_json(capsys) -> None:
    """_print_event must print the raw string when JSON is invalid."""
    from tracekit.cli import _print_event

    _print_event("not-json{{{")
    out = capsys.readouterr().out
    assert "not-json{{{" in out


def test_cmd_tail_missing_file(tmp_path) -> None:
    """_cmd_tail must exit(1) with a helpful message when the file is absent."""
    from tracekit.cli import _cmd_tail

    with pytest.raises(SystemExit) as exc_info:
        _cmd_tail(str(tmp_path / "nonexistent.jsonl"))
    assert exc_info.value.code == 1
