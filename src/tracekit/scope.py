"""
scope.py — Per-context user, tags, and breadcrumb state via contextvars.

Each thread and each asyncio Task inherits a snapshot of the creating
context at creation time, but mutations (set_user, set_tag, add_breadcrumb)
only apply to the current context — they never bleed upward or sideways.

Copy-on-write: we always call ContextVar.set() with a *new* object rather
than mutating the existing dict/list in place, so parent and sibling contexts
are never accidentally modified through shared references.
"""

from __future__ import annotations

from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

# ---------------------------------------------------------------------------
# Resource limit (PRD §1.10)
# ---------------------------------------------------------------------------

MAX_BREADCRUMBS: int = 20

# ---------------------------------------------------------------------------
# Module-level ContextVars — None default avoids sharing a mutable object
# across all contexts that have never called set_*. Each setter creates a
# fresh collection via copy-on-write, so contexts are always isolated.
# ---------------------------------------------------------------------------

_user: ContextVar[dict[str, Any] | None] = ContextVar("tracekit_user", default=None)
_tags: ContextVar[dict[str, str] | None] = ContextVar("tracekit_tags", default=None)
_breadcrumbs: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "tracekit_breadcrumbs", default=None
)


# ---------------------------------------------------------------------------
# Public setters
# ---------------------------------------------------------------------------


def set_user(id: str | None = None, **fields: Any) -> None:  # noqa: A002
    """
    Attach user information to events emitted from this context.

    Calling set_user() replaces any previously set user for this context.
    Pass keyword arguments for any extra fields (email, username, …).

    Example::

        tracekit.set_user(id="42", email="alice@example.com")
    """
    user: dict[str, Any] = {}
    if id is not None:
        user["id"] = id
    user.update(fields)
    _user.set(user)


def set_tag(key: str, value: str) -> None:
    """
    Add or update a string tag on the current context.

    Tags appear on every event emitted after this call in the same context.
    Copy-on-write ensures sibling contexts are unaffected.
    """
    updated = dict(_tags.get() or {})  # shallow copy from current or empty
    updated[key] = value
    _tags.set(updated)


def add_breadcrumb(
    message: str, category: str | None = None, **extra: Any
) -> None:
    """
    Append a breadcrumb to the current context's trail.

    Breadcrumbs are ordered oldest-to-newest; only the last MAX_BREADCRUMBS
    are kept.  They appear on every subsequent event in this context.
    Optional keyword arguments (e.g. level="warning") are stored in the crumb.
    """
    crumb: dict[str, Any] = {
        "ts": _now_ts(),
        "message": message,
    }
    if category is not None:
        crumb["category"] = category
    crumb.update(extra)  # e.g. level="warning" from the logging integration

    updated = list(_breadcrumbs.get() or [])  # shallow copy
    updated.append(crumb)
    if len(updated) > MAX_BREADCRUMBS:
        updated = updated[-MAX_BREADCRUMBS:]  # keep newest
    _breadcrumbs.set(updated)


# ---------------------------------------------------------------------------
# Reader used by the Client
# ---------------------------------------------------------------------------


def get_scope_data() -> dict[str, Any]:
    """
    Return the current context's scope fields, ready to merge into an event.

    Returns empty collections when nothing has been set; the caller
    (Client._scope_kwargs) drops empty values so they are omitted from events.
    """
    return {
        "user": _user.get() or {},
        "tags": _tags.get() or {},
        "breadcrumbs": _breadcrumbs.get() or [],
    }


def clear_scope() -> None:
    """
    Reset all scope variables to None defaults in the current context.

    Primarily used in tests to avoid state leaking between test cases.
    """
    _user.set(None)
    _tags.set(None)
    _breadcrumbs.set(None)


# ---------------------------------------------------------------------------
# Internal helper
# ---------------------------------------------------------------------------


def _now_ts() -> str:
    """UTC timestamp for breadcrumb entries (ISO 8601 with ms)."""
    dt = datetime.now(UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"
