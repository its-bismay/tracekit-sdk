"""
config.py — Config dataclass and output-string parsing.

Knows nothing about sinks or transport; it only holds settings.
Parsing lives here so client.py and sinks.py stay decoupled.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Config:
    """All SDK settings in one immutable-ish place; created once per init() call."""

    output: str = "console"
    environment: str = "production"
    release: str | None = None
    sample_rate: float = 1.0
    # Exception types or fully-qualified names (e.g. "ValueError") to skip.
    ignore_errors: list[type[BaseException] | str] = field(default_factory=list)
    # Return None from before_send to drop an event entirely.
    before_send: Callable[[dict[str, Any]], dict[str, Any] | None] | None = None
    debug: bool = False


def parse_output(output: str) -> tuple[str, str]:
    """
    Split an output string into (kind, target).

    "console"             → ("console", "")
    "file:events.jsonl"   → ("file", "events.jsonl")
    "http://host/ingest"  → ("http", "http://host/ingest")
    "https://…"           → ("http", "https://…")

    Unknown strings fall back to ("console", "") so the app never crashes.
    """
    if output == "console":
        return ("console", "")
    if output.startswith("file:"):
        return ("file", output[len("file:") :])
    if output.startswith("http://") or output.startswith("https://"):
        return ("http", output)
    return ("console", "")
