"""
client.py — Client: builds events, applies filters, hands to transport.

Holds the single module-level _client holder used by the public API.
No global mutable state other than _client (PRD §1.10).
"""

from __future__ import annotations

import sys
from typing import Any

from tracekit.config import Config, parse_output
from tracekit.event import build_error_event, build_message_event
from tracekit.sinks import ConsoleSink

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
    In Phase 1 delivery is synchronous (sink called directly).
    Phase 5 will introduce the background worker thread.
    """

    def __init__(self, config: Config) -> None:
        self._config = config
        self._sink = self._make_sink(config)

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
            )
            self._send(event)
        except Exception as sdk_err:
            self._debug(f"capture_message internal error: {sdk_err}")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _send(self, event: dict[str, Any]) -> None:
        """Deliver event to the sink (synchronous in Phase 1)."""
        self._sink.emit(event)

    def _debug(self, msg: str) -> None:
        """Print to stderr only when debug=True, so users never see SDK noise."""
        if self._config.debug:
            print(f"[TraceKit DEBUG] {msg}", file=sys.stderr)

    @staticmethod
    def _make_sink(config: Config) -> ConsoleSink:
        """
        Construct the appropriate sink from config.output.

        FileSink and HttpSink are created in Phase 5/6; for now unknown
        kinds fall back to ConsoleSink with an optional debug warning.
        """
        kind, _target = parse_output(config.output)
        if kind == "console":
            return ConsoleSink()
        # Phases 5/6 will replace this branch with real sinks.
        if config.debug:
            print(
                f"[TraceKit] Sink '{kind}' not yet available; using ConsoleSink.",
                file=sys.stderr,
            )
        return ConsoleSink()
