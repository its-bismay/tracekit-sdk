"""
client.py — Client: builds events, applies filters, hands to transport.

Holds the single module-level _client holder used by the public API.
No global mutable state other than _client (PRD §1.10).
"""

from __future__ import annotations

import sys
from typing import Any

from tracekit.config import Config, parse_output
from tracekit.event import build_error_event, build_message_event, build_span_event
from tracekit.filters import apply_filters
from tracekit.sinks import ConsoleSink, FileSink, HttpSink
from tracekit.transport import Transport

# ---------------------------------------------------------------------------
# Module-level client holder (the ONE permitted piece of global mutable state).
# ---------------------------------------------------------------------------

_client: Client | None = None


def _set_client(c: Client | None) -> None:
    """Replace the active client; called only by tracekit.init()."""
    global _client
    _client = c


def get_client() -> Client | None:
    """Return the current client, or None if init() has not been called."""
    return _client


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class Client:
    """
    Co-ordinates event building, (future) filtering, and delivery.

    One instance exists per init() call; a re-call to init() replaces it.
    Delivery is asynchronous via Transport's daemon worker thread (Phase 5+).
    """

    def __init__(self, config: Config) -> None:
        self._config = config
        sink = self._make_sink(config)
        self._transport = Transport(sink)

    # ------------------------------------------------------------------
    # Public capture methods — both wrapped so SDK errors never escape.
    # ------------------------------------------------------------------

    def capture_exception(self, exc: BaseException | None = None) -> None:
        """
        Build and deliver an error event.

        If exc is None, uses sys.exc_info() so callers inside an except
        block don't need to pass the exception explicitly.
        Never raises.
        """
        try:
            resolved = exc if exc is not None else sys.exc_info()[1]
            if resolved is None:
                return  # no active exception and none supplied — silent no-op
            event = build_error_event(
                resolved,
                environment=self._config.environment,
                release=self._config.release,
                **self._scope_kwargs(),
            )
            self._send(event)
        except Exception as sdk_err:
            self._debug(f"capture_exception internal error: {sdk_err}")

    def capture_message(self, text: str, level: str = "info") -> None:
        """Build and deliver a message event. Never raises."""
        try:
            event = build_message_event(
                text,
                level,
                environment=self._config.environment,
                release=self._config.release,
                **self._scope_kwargs(),
            )
            self._send(event)
        except Exception as sdk_err:
            self._debug(f"capture_message internal error: {sdk_err}")

    def capture_span(
        self, name: str, duration_ms: float, status: str
    ) -> None:
        """Build and deliver a span event. Never raises."""
        try:
            event = build_span_event(
                name,
                duration_ms,
                status,
                environment=self._config.environment,
                release=self._config.release,
                **self._scope_kwargs(),
            )
            self._send(event)
        except Exception as sdk_err:
            self._debug(f"capture_span internal error: {sdk_err}")

    # ------------------------------------------------------------------
    # flush / shutdown — forwarded to Transport
    # ------------------------------------------------------------------

    def flush(self, timeout: float = 2.0) -> None:
        """Block until all queued events are delivered (or timeout expires)."""
        try:
            self._transport.flush(timeout)
        except Exception as sdk_err:
            self._debug(f"flush internal error: {sdk_err}")

    def shutdown(self) -> None:
        """Flush and stop the background worker thread. Safe to call multiple times."""
        try:
            self._transport.shutdown()
        except Exception as sdk_err:
            self._debug(f"shutdown internal error: {sdk_err}")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _scope_kwargs(self) -> dict[str, Any]:
        """
        Read the current context's scope and return only non-empty fields.

        Imported lazily to keep the import graph acyclic at module load time.
        Never raises — a broken scope must not suppress the event itself.
        """
        try:
            from tracekit.scope import get_scope_data  # noqa: PLC0415

            data = get_scope_data()
            return {
                k: v
                for k, v in {
                    "user": data["user"] or None,
                    "tags": data["tags"] or None,
                    "breadcrumbs": data["breadcrumbs"] or None,
                }.items()
                if v is not None
            }
        except Exception:
            return {}

    def _send(self, event: dict[str, Any]) -> None:
        """Apply filters then enqueue event for background delivery."""
        filtered = apply_filters(
            event,
            sample_rate=self._config.sample_rate,
            ignore_errors=self._config.ignore_errors,
            before_send=self._config.before_send,
        )
        if filtered is not None:
            self._transport.enqueue(filtered)

    def _debug(self, msg: str) -> None:
        """Print to stderr only when debug=True, so users never see SDK noise."""
        if self._config.debug:
            print(f"[TraceKit DEBUG] {msg}", file=sys.stderr)

    @staticmethod
    def _make_sink(config: Config) -> ConsoleSink | FileSink | HttpSink:
        """
        Construct the appropriate sink from config.output.

        Supports: console, file:<path>, http://<url>, https://<url>.
        Unknown kinds fall back to ConsoleSink with an optional debug warning.
        """
        kind, target = parse_output(config.output)
        if kind == "file" and target:
            return FileSink(target)
        if kind in ("http", "https") and target:
            return HttpSink(config.output)  # pass the full original URL
        if kind == "console":
            return ConsoleSink()
        # Unknown kind: warn in debug mode and fall back to console.
        if config.debug:
            print(
                f"[TraceKit] Sink '{kind}' not recognised; using ConsoleSink.",
                file=sys.stderr,
            )
        return ConsoleSink()
