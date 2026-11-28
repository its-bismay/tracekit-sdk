"""
tracing.py — @trace decorator (sync + async) and span() context manager.

@trace records duration and any exception, then always re-raises the original
exception unchanged — the SDK never swallows user errors.
"""

from __future__ import annotations

import contextlib
import functools
import inspect
import time
from collections.abc import Callable, Generator
from typing import Any, overload

# ---------------------------------------------------------------------------
# trace — usable as @trace OR @trace(name="custom")
# ---------------------------------------------------------------------------


@overload
def trace[F: Callable[..., Any]](func: F) -> F: ...


@overload
def trace(func: None = ..., *, name: str | None = ...) -> Callable[[Any], Any]: ...


def trace[F: Callable[..., Any]](
    func: F | None = None,
    *,
    name: str | None = None,
) -> F | Callable[[F], F]:
    """
    Decorator that records duration and exceptions for a function.

    Usage::

        @trace                      # bare — uses func.__name__
        def calculate_total(): ...

        @trace(name="cart.total")  # parameterised — custom span name
        def calculate_total(): ...

        @trace
        async def fetch_user(): ...

    Exceptions are captured as error events and then re-raised unchanged.
    The span event is always emitted regardless of success or failure.
    """
    if func is None:
        # @trace(name="x") — return a one-shot decorator.
        def _decorator(f: F) -> F:
            return _make_wrapper(f, name)

        return _decorator  # type: ignore[return-value]

    # @trace — applied directly to the function.
    return _make_wrapper(func, name)


def _make_wrapper[F: Callable[..., Any]](func: F, span_name: str | None) -> F:
    """Choose sync or async wrapper based on the function type."""
    resolved_name = span_name or func.__name__
    if inspect.iscoroutinefunction(func):
        return _async_wrapper(func, resolved_name)  # type: ignore[return-value]
    return _sync_wrapper(func, resolved_name)  # type: ignore[return-value]


def _sync_wrapper[F: Callable[..., Any]](func: F, span_name: str) -> F:
    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter()
        status = "ok"
        try:
            return func(*args, **kwargs)
        except BaseException as exc:
            status = "error"
            # Only capture Exception subclasses; KeyboardInterrupt / SystemExit
            # are intentional signals, not bugs.
            if isinstance(exc, Exception):
                _emit_exception(exc)
            raise
        finally:
            duration_ms = (time.perf_counter() - start) * 1000
            _emit_span(span_name, duration_ms, status)

    return wrapper  # type: ignore[return-value]


def _async_wrapper[F: Callable[..., Any]](func: F, span_name: str) -> F:
    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter()
        status = "ok"
        try:
            return await func(*args, **kwargs)  # type: ignore[misc]
        except BaseException as exc:
            status = "error"
            if isinstance(exc, Exception):
                _emit_exception(exc)
            raise
        finally:
            duration_ms = (time.perf_counter() - start) * 1000
            _emit_span(span_name, duration_ms, status)

    return wrapper  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# span() — context manager for timing an arbitrary code block
# ---------------------------------------------------------------------------


@contextlib.contextmanager
def span(name: str) -> Generator[None, None, None]:
    """
    Context manager that times a code block and emits a span event.

    Usage::

        with tracekit.span("db.query"):
            rows = db.execute(query)

    Exceptions propagate unchanged — span records status "error" and re-raises.
    Unlike @trace, span() does NOT emit a separate error event; the caller is
    expected to handle or propagate the exception itself.
    """
    start = time.perf_counter()
    status = "ok"
    try:
        yield
    except BaseException:
        status = "error"
        raise
    finally:
        duration_ms = (time.perf_counter() - start) * 1000
        _emit_span(name, duration_ms, status)


# ---------------------------------------------------------------------------
# Internal helpers — lazy client access to avoid circular imports
# ---------------------------------------------------------------------------


def _emit_span(name: str, duration_ms: float, status: str) -> None:
    """Forward a span to the active client. Never raises."""
    try:
        from tracekit.client import get_client  # noqa: PLC0415

        client = get_client()
        if client is not None:
            client.capture_span(name, duration_ms, status)
    except Exception:
        pass


def _emit_exception(exc: Exception) -> None:
    """Forward an exception to the active client. Never raises."""
    try:
        from tracekit.client import get_client  # noqa: PLC0415

        client = get_client()
        if client is not None:
            client.capture_exception(exc)
    except Exception:
        pass
