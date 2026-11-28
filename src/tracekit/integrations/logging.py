"""
integrations/logging.py — logging.Handler that feeds Python log records into TraceKit.

Records at ERROR+ become error or message events; lower levels become breadcrumbs.
Install with::

    import logging
    import tracekit
    from tracekit.integrations.logging import TraceKitHandler

    tracekit.init(...)
    logging.getLogger().addHandler(TraceKitHandler())
"""

from __future__ import annotations

import contextlib
import logging
from typing import Any


class TraceKitHandler(logging.Handler):
    """
    A stdlib logging.Handler that bridges Python's logging into TraceKit.

    Routing:
    - ERROR / CRITICAL with exc_info  → capture_exception()
    - ERROR / CRITICAL without exc_info → capture_message(level="error")
    - WARNING                           → add_breadcrumb(level="warning")
    - INFO and below                    → add_breadcrumb(level="info" / "debug")

    Breadcrumbs give the error event context about what happened before a crash.
    Errors/criticals are surfaced as full events so they appear in any sink.

    The handler never raises — if TraceKit is not initialised or anything
    goes wrong, it silently skips the record.
    """

    def emit(self, record: logging.LogRecord) -> None:
        """Route one log record into TraceKit. Never raises."""
        with contextlib.suppress(Exception):
            self._route(record)

    def _route(self, record: logging.LogRecord) -> None:
        # Import lazily to avoid a circular import at module load time.
        from tracekit.client import get_client  # noqa: PLC0415

        client = get_client()
        if client is None:
            return  # SDK not initialised — silent no-op

        message = self.format(record)
        level_name = record.levelname.lower()

        if record.levelno >= logging.ERROR:
            if record.exc_info and record.exc_info[1] is not None:
                # An actual exception is attached — capture it as an error event.
                client.capture_exception(record.exc_info[1])
            else:
                client.capture_message(message, level="error")
        else:
            # WARNING, INFO, DEBUG → breadcrumb so the error gets context.
            breadcrumb_level = (
                "warning" if record.levelno >= logging.WARNING else level_name
            )
            self._add_breadcrumb(message, breadcrumb_level, record)

    def _add_breadcrumb(
        self, message: str, level: str, record: logging.LogRecord
    ) -> None:
        """Call add_breadcrumb with logger name as the category."""
        from tracekit.scope import add_breadcrumb  # noqa: PLC0415

        kwargs: dict[str, Any] = {"category": record.name}
        add_breadcrumb(message, level=level, **kwargs)
