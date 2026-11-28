"""
tests/test_phase1.py — Phase 1: event schema, manual capture, ConsoleSink.
"""

from __future__ import annotations

import pytest

import tracekit
from tracekit.config import parse_output
from tracekit.event import (
    MAX_FRAMES,
    MAX_STRING,
    _truncate,
    build_error_event,
    build_message_event,
    extract_frames,
)
from tracekit.sinks import ConsoleSink

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_exc_with_tb(msg: str = "test error") -> Exception:
    """Return a live exception that has a __traceback__ attached."""
    try:
        raise ValueError(msg)
    except ValueError as e:
        return e


def _deep_exc(depth: int) -> Exception:
    """Return an exception with a ~depth-frame traceback via recursion."""

    def _recurse(n: int) -> None:
        if n == 0:
            raise RuntimeError("deep")
        _recurse(n - 1)

    try:
        _recurse(depth)
    except RuntimeError as e:
        return e
    raise AssertionError("unreachable")


# ---------------------------------------------------------------------------
# parse_output
# ---------------------------------------------------------------------------


def test_parse_output_console() -> None:
    assert parse_output("console") == ("console", "")


def test_parse_output_file() -> None:
    assert parse_output("file:events.jsonl") == ("file", "events.jsonl")


def test_parse_output_http() -> None:
    kind, target = parse_output("http://localhost:8765/ingest")
    assert kind == "http"
    assert target == "http://localhost:8765/ingest"


def test_parse_output_https() -> None:
    kind, _ = parse_output("https://example.com/ingest")
    assert kind == "http"


def test_parse_output_unknown_falls_back() -> None:
    assert parse_output("redis://whatever") == ("console", "")


# ---------------------------------------------------------------------------
# _truncate
# ---------------------------------------------------------------------------


def test_truncate_short_string_unchanged() -> None:
    s = "hello"
    assert _truncate(s) == s


def test_truncate_long_string_clipped() -> None:
    s = "x" * (MAX_STRING + 100)
    result = _truncate(s)
    assert len(result) == MAX_STRING


def test_truncate_exact_boundary_unchanged() -> None:
    s = "y" * MAX_STRING
    assert _truncate(s) == s


# ---------------------------------------------------------------------------
# extract_frames
# ---------------------------------------------------------------------------


def test_extract_frames_none_returns_empty() -> None:
    assert extract_frames(None) == []


def test_extract_frames_has_expected_keys() -> None:
    exc = _make_exc_with_tb()
    frames = extract_frames(exc.__traceback__)
    assert len(frames) >= 1
    for frame in frames:
        assert "file" in frame
        assert "function" in frame
        assert "line" in frame
        assert "code" in frame


def test_extract_frames_capped_at_max() -> None:
    # Generate a stack deeper than MAX_FRAMES.
    exc = _deep_exc(MAX_FRAMES + 20)
    frames = extract_frames(exc.__traceback__)
    assert len(frames) <= MAX_FRAMES


def test_extract_frames_keeps_innermost() -> None:
    """The innermost (error-site) frame must be present even when capped."""
    exc = _deep_exc(MAX_FRAMES + 10)
    frames = extract_frames(exc.__traceback__)
    # The innermost frame is the _recurse function that raised.
    assert frames[-1]["function"] == "_recurse"


# ---------------------------------------------------------------------------
# build_error_event
# ---------------------------------------------------------------------------


def test_build_error_event_required_keys() -> None:
    exc = _make_exc_with_tb()
    event = build_error_event(exc, environment="test", release=None)
    required = ("event_id", "type", "timestamp", "level",
                "environment", "sdk", "runtime", "exception")
    for key in required:
        assert key in event, f"missing key: {key}"


def test_build_error_event_type_and_level() -> None:
    exc = _make_exc_with_tb()
    event = build_error_event(exc, environment="test", release=None)
    assert event["type"] == "error"
    assert event["level"] == "error"


def test_build_error_event_exception_block() -> None:
    exc = _make_exc_with_tb("boom")
    event = build_error_event(exc, environment="test", release=None)
    ex = event["exception"]
    assert ex["type"] == "ValueError"
    assert ex["message"] == "boom"
    assert isinstance(ex["frames"], list)


def test_build_error_event_release_included_when_set() -> None:
    exc = _make_exc_with_tb()
    event = build_error_event(exc, environment="prod", release="1.2.3")
    assert event["release"] == "1.2.3"


def test_build_error_event_release_omitted_when_none() -> None:
    exc = _make_exc_with_tb()
    event = build_error_event(exc, environment="prod", release=None)
    assert "release" not in event


def test_build_error_event_optional_fields_omitted_when_empty() -> None:
    exc = _make_exc_with_tb()
    event = build_error_event(exc, environment="test", release=None)
    # user/tags/breadcrumbs must be absent, not null.
    assert "user" not in event
    assert "tags" not in event
    assert "breadcrumbs" not in event


def test_build_error_event_optional_fields_included_when_provided() -> None:
    exc = _make_exc_with_tb()
    event = build_error_event(
        exc,
        environment="test",
        release=None,
        user={"id": "42"},
        tags={"env": "ci"},
        breadcrumbs=[{"message": "step1"}],
    )
    assert event["user"] == {"id": "42"}
    assert event["tags"] == {"env": "ci"}
    assert event["breadcrumbs"] == [{"message": "step1"}]


def test_build_error_event_sdk_block() -> None:
    exc = _make_exc_with_tb()
    event = build_error_event(exc, environment="test", release=None)
    assert event["sdk"]["name"] == "tracekit"
    assert event["sdk"]["version"] == tracekit.__version__


def test_build_error_event_message_truncated() -> None:
    long_msg = "z" * (MAX_STRING + 500)
    try:
        raise ValueError(long_msg)
    except ValueError as exc:
        event = build_error_event(exc, environment="test", release=None)
        assert len(event["exception"]["message"]) == MAX_STRING


# ---------------------------------------------------------------------------
# build_message_event
# ---------------------------------------------------------------------------


def test_build_message_event_required_keys() -> None:
    event = build_message_event("hello", environment="test", release=None)
    required = ("event_id", "type", "timestamp", "level",
                "environment", "sdk", "runtime", "message")
    for key in required:
        assert key in event, f"missing key: {key}"


def test_build_message_event_type_and_default_level() -> None:
    event = build_message_event("hi", environment="test", release=None)
    assert event["type"] == "message"
    assert event["level"] == "info"


def test_build_message_event_custom_level() -> None:
    event = build_message_event(
        "warn!", level="warning", environment="test", release=None
    )
    assert event["level"] == "warning"


def test_build_message_event_text_truncated() -> None:
    event = build_message_event(
        "a" * (MAX_STRING + 1), environment="test", release=None
    )
    assert len(event["message"]) == MAX_STRING


# ---------------------------------------------------------------------------
# ConsoleSink
# ---------------------------------------------------------------------------


def test_console_sink_error_event_writes_to_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sink = ConsoleSink()
    exc = _make_exc_with_tb("oops")
    event = build_error_event(exc, environment="test", release=None)
    sink.emit(event)
    captured = capsys.readouterr()
    assert "ERROR" in captured.err
    assert "ValueError" in captured.err
    assert "oops" in captured.err


def test_console_sink_message_event_writes_to_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    sink = ConsoleSink()
    event = build_message_event("hello world", environment="test", release=None)
    sink.emit(event)
    captured = capsys.readouterr()
    assert "hello world" in captured.err


def test_console_sink_swallows_own_exceptions() -> None:
    """ConsoleSink.emit() must never raise, even if given a broken event."""
    sink = ConsoleSink()
    # Pass something that will cause json.dumps to fail inside _write.
    sink.emit({"type": object()})  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# tracekit.init() / capture_exception() / capture_message()
# ---------------------------------------------------------------------------


def test_init_creates_client() -> None:
    tracekit.init(output="console", environment="test")
    from tracekit.client import get_client
    assert get_client() is not None


def test_capture_exception_explicit(capsys: pytest.CaptureFixture[str]) -> None:
    tracekit.init(output="console", environment="test")
    exc = _make_exc_with_tb("explicit")
    tracekit.capture_exception(exc)
    tracekit.flush()
    captured = capsys.readouterr()
    assert "explicit" in captured.err


def test_capture_exception_from_exc_info(capsys: pytest.CaptureFixture[str]) -> None:
    """capture_exception() with no arg should use sys.exc_info() inside except."""
    tracekit.init(output="console", environment="test")
    try:
        raise TypeError("from exc_info")
    except TypeError:
        tracekit.capture_exception()
    tracekit.flush()
    captured = capsys.readouterr()
    assert "TypeError" in captured.err
    assert "from exc_info" in captured.err


def test_capture_exception_no_active_exc_is_silent(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Calling capture_exception() with no active exception must be a no-op."""
    tracekit.init(output="console", environment="test")
    tracekit.capture_exception()  # no except context, no exc arg
    captured = capsys.readouterr()
    assert captured.err == ""


def test_capture_message(capsys: pytest.CaptureFixture[str]) -> None:
    tracekit.init(output="console", environment="test")
    tracekit.capture_message("deployment started", level="info")
    tracekit.flush()
    captured = capsys.readouterr()
    assert "deployment started" in captured.err


def test_capture_before_init_is_silent(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Public functions must be no-ops (not raise) before init() is called."""
    from tracekit.client import _set_client
    _set_client(None)
    tracekit.capture_exception(_make_exc_with_tb())
    tracekit.capture_message("hi")
    captured = capsys.readouterr()
    assert captured.err == ""


def test_init_does_not_raise_on_bad_output() -> None:
    """init() with an unsupported output must not raise."""
    tracekit.init(output="redis://whatever", environment="test")
