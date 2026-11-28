"""
tracekit — public API surface (PRD §1.5).

Only the symbols listed here are part of the public contract.
Internals live in sub-modules; this file stays thin.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from typing import Any

from tracekit.client import Client, _set_client, get_client
from tracekit.config import Config
from tracekit.hooks import install_asyncio_hook, install_hooks
from tracekit.integrations.logging import TraceKitHandler
from tracekit.scope import add_breadcrumb, set_tag, set_user
from tracekit.tracing import span, trace

__version__: str = "0.1.0"

__all__ = [
    "__version__",
    "init",
    "capture_exception",
    "capture_message",
    "install_asyncio_hook",
    "trace",
    "span",
    "set_user",
    "set_tag",
    "add_breadcrumb",
    "flush",
    "shutdown",
    "TraceKitHandler",
]


# ---------------------------------------------------------------------------
# init()
# ---------------------------------------------------------------------------


def init(
    output: str = "console",
    *,
    environment: str = "production",
    release: str | None = None,
    sample_rate: float = 1.0,
    ignore_errors: list[type[BaseException] | str] | None = None,
    before_send: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None,
    debug: bool = False,
) -> None:
    """
    Configure the SDK and install exception hooks.

    Call once at application startup. Calling again replaces the active client;
    the old client's background worker is shut down gracefully first so no
    events are lost.
    After calling init(), unhandled exceptions in the main thread and in
    worker threads are captured automatically.  For asyncio, also call
    tracekit.install_asyncio_hook(loop) once a loop is available.
    """
    try:
        config = Config(
            output=output,
            environment=environment,
            release=release,
            sample_rate=sample_rate,
            ignore_errors=ignore_errors if ignore_errors is not None else [],
            before_send=before_send,
            debug=debug,
        )
        # Shut down the previous client's transport before replacing it.
        old = get_client()
        if old is not None:
            old.shutdown()
        _set_client(Client(config))
        install_hooks()
    except Exception as e:
        # init() must never crash the host application.
        print(f"[TraceKit] init() failed: {e}", file=sys.stderr)


# ---------------------------------------------------------------------------
# capture_exception()
# ---------------------------------------------------------------------------


def capture_exception(exc: BaseException | None = None) -> None:
    """
    Manually report an exception.

    If exc is None and called from inside an except block, captures the
    current exception via sys.exc_info().  No-op when init() has not been
    called or there is no active exception to report.
    """
    try:
        client = get_client()
        if client is None:
            return
        client.capture_exception(exc)
    except Exception:
        pass  # public entry point: must never raise


# ---------------------------------------------------------------------------
# capture_message()
# ---------------------------------------------------------------------------


def capture_message(text: str, level: str = "info") -> None:
    """
    Report a free-form message event.

    level must be one of "debug", "info", "warning", "error".
    No-op when init() has not been called.
    """
    try:
        client = get_client()
        if client is None:
            return
        client.capture_message(text, level)
    except Exception:
        pass  # public entry point: must never raise


# ---------------------------------------------------------------------------
# flush() / shutdown()
# ---------------------------------------------------------------------------


def flush(timeout: float = 2.0) -> None:
    """
    Block until all queued events are delivered to the sink (or timeout expires).

    Safe to call before init() — it is a no-op in that case.
    Use this in scripts and tests to ensure events land before the process exits.
    """
    try:
        client = get_client()
        if client is not None:
            client.flush(timeout)
    except Exception:
        pass  # public entry point: must never raise


def shutdown() -> None:
    """
    Flush all pending events and stop the background worker thread.

    After this call the SDK is effectively disabled until init() is called again.
    Safe to call before init() or multiple times — it is idempotent.
    """
    try:
        client = get_client()
        if client is not None:
            client.shutdown()
    except Exception:
        pass  # public entry point: must never raise
