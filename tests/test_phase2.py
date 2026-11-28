"""
tests/test_phase2.py — Phase 2: automatic exception hooks.

We test the hooks by calling them directly (never by actually crashing
the process) and by using a real thread so threading.excepthook fires
through the actual threading machinery.
"""

from __future__ import annotations

import asyncio
import sys
import threading

import pytest

import tracekit
from tracekit.hooks import (
    _capture,
    _install_sys_excepthook,
    _install_threading_excepthook,
    install_asyncio_hook,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_exc(msg: str = "test") -> Exception:
    """Return an exception with a live __traceback__."""
    try:
        raise ValueError(msg)
    except ValueError as e:
        return e


def _reset_client() -> None:
    """Put the SDK back to un-initialized state between tests."""
    from tracekit.client import _set_client

    _set_client(None)


# ---------------------------------------------------------------------------
# _capture() helper
# ---------------------------------------------------------------------------


def test_capture_no_client_is_silent() -> None:
    """_capture() must not raise when no client is active."""
    _reset_client()
    _capture(_make_exc("no client"))  # must not raise


def test_capture_with_client_emits(capsys: pytest.CaptureFixture[str]) -> None:
    tracekit.init(output="console", environment="test")
    _capture(_make_exc("direct capture"))
    tracekit.flush()
    out = capsys.readouterr()
    assert "ValueError" in out.err
    assert "direct capture" in out.err


# ---------------------------------------------------------------------------
# sys.excepthook
# ---------------------------------------------------------------------------


def test_sys_hook_captures_exception(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Calling the installed sys.excepthook should emit a TraceKit event."""
    tracekit.init(output="console", environment="test")
    # Capture the installed hook so we can call it directly.
    installed_hook = sys.excepthook
    exc = _make_exc("unhandled!")
    # Call directly — simulates what Python does on unhandled exceptions.
    installed_hook(type(exc), exc, exc.__traceback__)
    tracekit.flush()
    out = capsys.readouterr()
    assert "ERROR" in out.err
    assert "unhandled!" in out.err


def test_sys_hook_chains_to_previous(monkeypatch: pytest.MonkeyPatch) -> None:
    """The previous sys.excepthook must be called after TraceKit's hook."""
    tracekit.init(output="console", environment="test")

    # Install a sentinel hook *after* tracekit so it appears as "previous"
    # for the *next* install_hooks call.
    sentinel_hook = sys.excepthook  # capture what tracekit installed
    previous_calls: list[bool] = []

    def _sentinel(et: type, ev: BaseException, tb: object) -> None:
        previous_calls.append(True)
        sentinel_hook(et, ev, tb)  # keep the chain going

    monkeypatch.setattr(sys, "excepthook", _sentinel)
    _install_sys_excepthook()  # re-install so _sentinel is now the "previous"

    exc = _make_exc("chained")
    sys.excepthook(type(exc), exc, exc.__traceback__)
    assert previous_calls, "previous hook was not called"


def test_sys_hook_does_not_swallow_systemexit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SystemExit should be passed through; we don't generate an error event for it."""
    tracekit.init(output="console", environment="test")
    captured_types: list[type] = []

    def _spy(et: type, ev: BaseException, tb: object) -> None:
        captured_types.append(et)

    monkeypatch.setattr(sys, "excepthook", _spy)
    _install_sys_excepthook()

    se = SystemExit(0)
    sys.excepthook(SystemExit, se, None)
    # SystemExit should still be forwarded to the previous hook.
    assert SystemExit in captured_types


# ---------------------------------------------------------------------------
# threading.excepthook
# ---------------------------------------------------------------------------


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_threading_hook_captures_exception(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unhandled exception in a worker thread should emit a TraceKit event."""
    tracekit.init(output="console", environment="test")

    # Barrier so we know the thread body has actually run before we check.
    barrier = threading.Barrier(2, timeout=5)

    def _bad() -> None:
        try:
            raise RuntimeError("thread crashed")
        except RuntimeError:
            barrier.wait()
            raise  # let threading.excepthook fire

    t = threading.Thread(target=_bad)
    t.start()
    barrier.wait()   # wait until the exception is about to propagate
    t.join(timeout=5)
    tracekit.flush()
    out = capsys.readouterr()
    assert "RuntimeError" in out.err
    assert "thread crashed" in out.err


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_threading_hook_ignores_systemexit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """SystemExit in a thread must NOT produce a TraceKit error event."""
    tracekit.init(output="console", environment="test")

    done = threading.Event()

    def _exiting() -> None:
        done.set()
        raise SystemExit(0)

    t = threading.Thread(target=_exiting)
    t.start()
    done.wait(timeout=5)
    t.join(timeout=5)

    out = capsys.readouterr()
    # Must not contain an ERROR line from TraceKit about SystemExit.
    assert "SystemExit" not in out.err or "ERROR" not in out.err


def test_threading_hook_chains_to_previous(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Previous threading.excepthook must still be called."""
    tracekit.init(output="console", environment="test")
    previous_calls: list[bool] = []

    def _sentinel(args: threading.ExceptHookArgs) -> None:
        previous_calls.append(True)

    monkeypatch.setattr(threading, "excepthook", _sentinel)
    _install_threading_excepthook()  # re-install with sentinel as previous

    exc = _make_exc("chain-thread")
    args = threading.ExceptHookArgs(
        (type(exc), exc, exc.__traceback__, threading.current_thread())
    )
    threading.excepthook(args)
    assert previous_calls, "previous threading.excepthook was not called"


# ---------------------------------------------------------------------------
# asyncio exception handler
# ---------------------------------------------------------------------------


def test_asyncio_hook_captures_exception(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """
    Simulates what asyncio does when a Task raises and nobody retrieves the result.
    We call loop.call_exception_handler() directly — that invokes our handler
    synchronously without needing to run the event loop.
    """
    tracekit.init(output="console", environment="test")

    loop = asyncio.new_event_loop()
    try:
        install_asyncio_hook(loop)
        exc = RuntimeError("async unhandled")
        loop.call_exception_handler(
            {
                "exception": exc,
                "message": "Task exception was never retrieved",
            }
        )
    finally:
        loop.close()

    tracekit.flush()
    out = capsys.readouterr()
    assert "RuntimeError" in out.err
    assert "async unhandled" in out.err


def test_asyncio_hook_chains_to_previous(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The loop's default exception handler must still be called after ours."""
    tracekit.init(output="console", environment="test")
    previous_calls: list[bool] = []

    loop = asyncio.new_event_loop()
    try:
        # Install a sentinel as the existing handler before TraceKit.
        def _sentinel(lp: asyncio.AbstractEventLoop, ctx: dict) -> None:
            previous_calls.append(True)

        loop.set_exception_handler(_sentinel)
        install_asyncio_hook(loop)  # now wraps _sentinel

        exc = RuntimeError("chained async")
        loop.call_exception_handler({"exception": exc, "message": "test"})
    finally:
        loop.close()

    assert previous_calls, "previous asyncio handler was not called"


def test_asyncio_hook_no_loop_is_silent() -> None:
    """install_asyncio_hook(None) must not raise when no loop is running."""
    # In Python 3.10+ get_event_loop() raises if there's no current loop.
    # Either way, the call must be a no-op.
    try:
        install_asyncio_hook(None)
    except Exception as e:  # noqa: BLE001
        pytest.fail(f"install_asyncio_hook raised: {e}")


def test_asyncio_hook_ignores_systemexit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """SystemExit in an async context must NOT generate an error event."""
    tracekit.init(output="console", environment="test")
    loop = asyncio.new_event_loop()
    try:
        install_asyncio_hook(loop)
        se = SystemExit(0)
        loop.call_exception_handler({"exception": se, "message": "exit"})
    finally:
        loop.close()

    out = capsys.readouterr()
    assert "SystemExit" not in out.err or "ERROR" not in out.err
