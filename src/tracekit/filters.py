"""
filters.py — Sampling, ignore_errors, field scrubbing, and before_send hook.

Applied in the Client before an event reaches the transport.
All functions return the (possibly mutated) event dict, or None to drop it.
"""

from __future__ import annotations

import random
from typing import Any

# ---------------------------------------------------------------------------
# Sensitive key names — values are replaced with [Filtered].
# ---------------------------------------------------------------------------

_SENSITIVE_KEYS: frozenset[str] = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "token",
        "api_key",
        "apikey",
        "authorization",
        "auth",
        "cookie",
        "cookies",
        "credit_card",
        "card_number",
        "cvv",
    }
)

_FILTERED = "[Filtered]"


# ---------------------------------------------------------------------------
# Individual filter steps
# ---------------------------------------------------------------------------


def _apply_sample_rate(
    event: dict[str, Any], sample_rate: float
) -> dict[str, Any] | None:
    """
    Drop span events randomly according to sample_rate ∈ [0.0, 1.0].

    Error and message events are always kept — sampling only applies to
    performance spans so engineers never miss a crash.
    """
    if event.get("type") != "span":
        return event
    if sample_rate >= 1.0:
        return event
    if sample_rate <= 0.0:
        return None
    return event if random.random() < sample_rate else None


def _apply_ignore_errors(
    event: dict[str, Any],
    ignore_errors: list[type[BaseException] | str],
) -> dict[str, Any] | None:
    """
    Drop error events whose exception type matches any entry in ignore_errors.

    Each entry may be an exception class (matched by name) or a string
    (matched as a suffix of the fully-qualified exception type name).
    Non-error events are always returned unchanged.
    """
    if event.get("type") != "error" or not ignore_errors:
        return event
    exc_type_name: str = event.get("exception", {}).get("type", "")
    for rule in ignore_errors:
        if isinstance(rule, str):
            # String match: "ValueError" matches "builtins.ValueError" or "ValueError"
            if exc_type_name == rule or exc_type_name.endswith(f".{rule}"):
                return None
        else:
            # Class match: compare by class __name__
            if exc_type_name == rule.__name__ or exc_type_name.endswith(
                f".{rule.__name__}"
            ):
                return None
    return event


def _scrub_value(value: Any) -> Any:
    """
    Recursively redact sensitive values in a nested structure.

    Dicts are traversed; lists/tuples are mapped; scalars are returned as-is.
    The original structure is NOT mutated — new dicts/lists are built.
    """
    if isinstance(value, dict):
        return {
            k: _FILTERED if k.lower() in _SENSITIVE_KEYS else _scrub_value(v)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_scrub_value(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub_value(item) for item in value)
    return value


def _apply_scrubbing(event: dict[str, Any]) -> dict[str, Any]:
    """Return a scrubbed copy of the event with sensitive fields replaced."""
    result = _scrub_value(event)
    # _scrub_value always returns a dict here (top-level is always a dict).
    return result  # type: ignore[return-value]


def _apply_before_send(
    event: dict[str, Any],
    before_send: Any,
) -> dict[str, Any] | None:
    """
    Pass the event through the user's before_send callback.

    The callback may return a mutated dict (kept) or None (dropped).
    If the callback raises, the original event is used — SDK errors
    must never suppress user events.
    """
    if before_send is None:
        return event
    try:
        result = before_send(event)
        return result  # None → dropped; dict → kept
    except Exception:
        return event  # callback failed: keep original event


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------


def apply_filters(
    event: dict[str, Any],
    *,
    sample_rate: float,
    ignore_errors: list[type[BaseException] | str],
    before_send: Any,
) -> dict[str, Any] | None:
    """
    Run all filter steps in order; return the event or None (drop).

    Order: sampling → ignore_errors → scrubbing → before_send.
    Scrubbing always runs (even if the event is eventually kept) so
    sensitive data is never accidentally logged.
    """
    event = _apply_sample_rate(event, sample_rate)
    if event is None:
        return None
    event = _apply_ignore_errors(event, ignore_errors)
    if event is None:
        return None
    event = _apply_scrubbing(event)
    event = _apply_before_send(event, before_send)
    return event
