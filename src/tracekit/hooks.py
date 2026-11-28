"""
hooks.py — sys.excepthook, threading.excepthook, and asyncio exception handler.

Each hook chains to whatever was installed before TraceKit so we never
suppress normal traceback output or break existing hook users.
"""

from __future__ import annotations

import sys
import threading
from types import TracebackType
from typing import Any

# ---------------------------------------------------------------------------
# Public entry point called by init()
# ---------------------------------------------------------------------------


def install_hooks() -> None:
    """
    Install sys and threading exception hooks.

    The asyncio hook cannot be installed here because there may be no
    running event loop yet.  Call install_asyncio_hook(loop) explicitly
    inside any async entry-point, or just after creating a loop.
    """
    _install_sys_excepthook()
    _install_threading_excepthook()


# ---------------------------------------------------------------------------
# sys.excepthook
# ---------------------------------------------------------------------------


def _install_sys_excepthook() -> None:
    """
    Replace sys.excepthook with a chained version.

    We capture before calling the previous hook so the event is built
    while exc.__traceback__ is still intact.
    """
    previous = sys.excepthook

    def _tracekit_sys_hook(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_tb: TracebackType | None,
    ) -> None:
        _capture(exc_value)
        previous(exc_type, exc_value, exc_tb)

    sys.excepthook = _tracekit_sys_hook


# ---------------------------------------------------------------------------
# threading.excepthook
# ---------------------------------------------------------------------------


def _install_threading_excepthook() -> None:
    """
    Replace threading.excepthook with a chained version (Python 3.8+).

    threading.ExceptHookArgs carries exc_type, exc_value, exc_tb, thread.
    SystemExit is excluded — it means the thread called sys.exit(), which
    is intentional and should not generate an error event.
    """
    previous = threading.excepthook

    def _tracekit_threading_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is not None and not isinstance(args.exc_value, SystemExit):
            _capture(args.exc_value)
        previous(args)

    threading.excepthook = _tracekit_threading_hook


# ---------------------------------------------------------------------------
# asyncio exception handler
# ---------------------------------------------------------------------------


def install_asyncio_hook(loop: Any | None = None) -> None:
    """
    Install the TraceKit exception handler on an asyncio event loop.

    If loop is None we try asyncio.get_event_loop(); if that returns no
    running loop we do nothing (the caller should retry once a loop exists).

    The previous handler (or the loop's default) is always chained so
    asyncio's own "Task exception was never retrieved" logging is preserved.

    Usage::

        loop = asyncio.new_event_loop()
        tracekit.install_asyncio_hook(loop)

        # or inside async code:
        async def main():
            tracekit.install_asyncio_hook()
    """
    import asyncio

    target: asyncio.AbstractEventLoop | None = loop
    if target is None:
        try:
            target = asyncio.get_event_loop()
        except RuntimeError:
            return  # no loop available — caller should retry

    previous_handler = target.get_exception_handler()

    def _tracekit_asyncio_handler(
        event_loop: asyncio.AbstractEventLoop,
        context: dict[str, Any],
    ) -> None:
        exc = context.get("exception")
        if exc is not None and not isinstance(exc, SystemExit):
            _capture(exc)
        # Chain: call the previous handler, or the loop default if none.
        if previous_handler is not None:
            previous_handler(event_loop, context)
        else:
            event_loop.default_exception_handler(context)

    target.set_exception_handler(_tracekit_asyncio_handler)


# ---------------------------------------------------------------------------
# Shared capture helper
# ---------------------------------------------------------------------------


def _capture(exc: BaseException) -> None:
    """
    Forward an exception to the active client.

    Imported lazily every call to avoid circular imports at module load,
    and wrapped so a broken SDK never crashes the hook machinery.
    """
    try:
        from tracekit.client import get_client  # noqa: PLC0415

        client = get_client()
        if client is not None:
            client.capture_exception(exc)
    except Exception:
        pass  # hooks must never raise under any circumstances
