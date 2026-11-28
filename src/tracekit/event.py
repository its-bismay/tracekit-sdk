"""
event.py — Event dict builders and stack-frame extraction.

All serialisable event dicts are constructed here so the rest of the
SDK stays decoupled from the exact JSON schema defined in PRD §1.6.
"""

from __future__ import annotations

import platform
import uuid
from datetime import UTC, datetime
from types import TracebackType
from typing import Any

SDK_NAME: str = "tracekit"
SDK_VERSION: str = "0.1.0"

# Resource caps from PRD §1.10.
MAX_FRAMES: int = 50
MAX_STRING: int = 1000


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    """UTC time as ISO 8601 with milliseconds, e.g. 2026-11-28T10:15:30.123Z."""
    dt = datetime.now(UTC)
    ms = dt.microsecond // 1000
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{ms:03d}Z"


def _truncate(s: str) -> str:
    """Cap a string at MAX_STRING chars to bound per-event memory."""
    return s[:MAX_STRING] if len(s) > MAX_STRING else s


def _runtime_info() -> dict[str, str]:
    """Snapshot of the Python runtime; cheap — called once per event."""
    return {
        "python": platform.python_version(),
        "platform": platform.system(),
    }


# ---------------------------------------------------------------------------
# Frame extraction
# ---------------------------------------------------------------------------


def extract_frames(tb: TracebackType | None) -> list[dict[str, Any]]:
    """
    Walk a traceback and return up to MAX_FRAMES structured frame dicts.

    We keep the INNERMOST frames (like Sentry) so the actual error site is
    always present even when the call stack is very deep.
    """
    import traceback as _tb  # local to avoid any import-time circularity

    if tb is None:
        return []

    all_frames = _tb.extract_tb(tb)  # outermost → innermost
    if len(all_frames) > MAX_FRAMES:
        all_frames = all_frames[-MAX_FRAMES:]  # keep innermost MAX_FRAMES

    return [
        {
            "file": frame.filename,
            "function": frame.name,
            "line": frame.lineno,
            "code": _truncate(frame.line or ""),
        }
        for frame in all_frames
    ]


# ---------------------------------------------------------------------------
# Event builders
# ---------------------------------------------------------------------------


def _base_event(
    type_: str,
    level: str,
    environment: str,
    release: str | None,
) -> dict[str, Any]:
    """Fields present on every event regardless of type (PRD §1.6)."""
    event: dict[str, Any] = {
        "event_id": uuid.uuid4().hex,
        "type": type_,
        "timestamp": _now_iso(),
        "level": level,
        "environment": environment,
        "sdk": {"name": SDK_NAME, "version": SDK_VERSION},
        "runtime": _runtime_info(),
    }
    if release is not None:
        event["release"] = release
    return event


def build_error_event(
    exc: BaseException,
    *,
    environment: str,
    release: str | None,
    user: dict[str, Any] | None = None,
    tags: dict[str, str] | None = None,
    breadcrumbs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Build a complete error event dict from a live exception.

    Frames come from exc.__traceback__ so the traceback must still be
    attached (always true when called from an except block or excepthook).
    """
    event = _base_event("error", "error", environment, release)
    event["exception"] = {
        "type": type(exc).__name__,
        "message": _truncate(str(exc)),
        "frames": extract_frames(exc.__traceback__),
    }
    # PRD: "Fields that do not apply are omitted, not set to null."
    if user:
        event["user"] = user
    if tags:
        event["tags"] = tags
    if breadcrumbs:
        event["breadcrumbs"] = breadcrumbs
    return event


def build_span_event(
    name: str,
    duration_ms: float,
    status: str,
    *,
    environment: str,
    release: str | None,
    user: dict[str, Any] | None = None,
    tags: dict[str, str] | None = None,
    breadcrumbs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    Build a span event dict for @trace / span().

    level mirrors status so error spans show as errors in ConsoleSink.
    duration_ms is rounded to 3 decimal places (microsecond precision).
    """
    level = "error" if status == "error" else "info"
    event = _base_event("span", level, environment, release)
    event["span"] = {
        "name": name,
        "duration_ms": round(duration_ms, 3),
        "status": status,
    }
    if user:
        event["user"] = user
    if tags:
        event["tags"] = tags
    if breadcrumbs:
        event["breadcrumbs"] = breadcrumbs
    return event


def build_message_event(
    text: str,
    level: str = "info",
    *,
    environment: str,
    release: str | None,
    user: dict[str, Any] | None = None,
    tags: dict[str, str] | None = None,
    breadcrumbs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a message event dict for capture_message()."""
    event = _base_event("message", level, environment, release)
    event["message"] = _truncate(text)
    if user:
        event["user"] = user
    if tags:
        event["tags"] = tags
    if breadcrumbs:
        event["breadcrumbs"] = breadcrumbs
    return event
