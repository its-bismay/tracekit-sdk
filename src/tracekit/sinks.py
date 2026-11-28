"""
sinks.py — ConsoleSink, FileSink, HttpSink.

Each sink exposes a single .emit(event: dict) -> None method.
ConsoleSink is implemented here (Phase 1).
FileSink and HttpSink are stubs filled in later phases.
"""

from __future__ import annotations

import contextlib
import json
import sys
import time
import urllib.request
from typing import Any

# ---------------------------------------------------------------------------
# ANSI helpers — only applied when stderr is a real TTY.
# ---------------------------------------------------------------------------

_RESET = "\033[0m"
_BOLD = "\033[1m"
_DIM = "\033[2m"
_RED = "\033[31m"
_YELLOW = "\033[33m"
_GREEN = "\033[32m"
_CYAN = "\033[36m"

_LEVEL_COLOR: dict[str, str] = {
    "error": _RED,
    "warning": _YELLOW,
    "info": _CYAN,
    "debug": _DIM,
}


def _c(text: str, code: str, use_color: bool) -> str:
    """Wrap text in an ANSI escape only when use_color is True."""
    return f"{code}{text}{_RESET}" if use_color else text


# ---------------------------------------------------------------------------
# ConsoleSink
# ---------------------------------------------------------------------------


class ConsoleSink:
    """
    Write one human-readable line per event to stderr.

    Format examples:
        [TraceKit 2026-11-28 10:15:30] ERROR   ValueError: bad input  app.py:12 in main
        [TraceKit 2026-11-28 10:15:30] INFO    Hello world
        [TraceKit 2026-11-28 10:15:30] SPAN    calculate_total (0.42ms) ok
    """

    def __init__(self) -> None:
        # Detect color support once at construction; avoids repeated isatty() calls.
        self._use_color: bool = (
            hasattr(sys.stderr, "isatty") and sys.stderr.isatty()
        )

    def emit(self, event: dict[str, Any]) -> None:
        """Format and print one line; silently swallows its own errors."""
        with contextlib.suppress(Exception):
            self._write(event)

    def _write(self, event: dict[str, Any]) -> None:  # noqa: C901 (complexity OK here)
        # "2026-11-28T10:15:30.123Z" → "2026-11-28 10:15:30"
        ts = event.get("timestamp", "")[:19].replace("T", " ")
        etype = event.get("type", "unknown")
        level = event.get("level", "info")
        prefix = _c(f"[TraceKit {ts}]", _DIM, self._use_color)

        if etype == "error":
            exc = event.get("exception", {})
            exc_type = exc.get("type", "Exception")
            exc_msg = exc.get("message", "")
            frames = exc.get("frames", [])
            location = ""
            if frames:
                last = frames[-1]
                loc_str = f"{last['file']}:{last['line']} in {last['function']}"
                location = "  " + _c(loc_str, _DIM, self._use_color)
            body = _c(f"ERROR   {exc_type}: {exc_msg}", _RED, self._use_color)
            print(f"{prefix} {body}{location}", file=sys.stderr)

        elif etype == "message":
            text = event.get("message", "")
            lvl = level.upper().ljust(7)
            color = _LEVEL_COLOR.get(level, "")
            body = _c(f"{lvl} {text}", color, self._use_color)
            print(f"{prefix} {body}", file=sys.stderr)

        elif etype == "span":
            span = event.get("span", {})
            name = span.get("name", "?")
            dur = span.get("duration_ms", 0.0)
            status = span.get("status", "ok")
            status_color = _GREEN if status == "ok" else _RED
            status_colored = _c(status, status_color, self._use_color)
            print(
                f"{prefix} SPAN    {name} ({dur:.2f}ms) {status_colored}",
                file=sys.stderr,
            )

        else:
            # Unknown future types: compact JSON fallback.
            print(f"{prefix} {json.dumps(event, default=str)}", file=sys.stderr)


# ---------------------------------------------------------------------------
# FileSink and HttpSink — implemented in Phase 5 and Phase 6 respectively.
# ---------------------------------------------------------------------------


class FileSink:
    """
    Append one JSON object per line to a file (JSONL).

    Opens and closes the file on every emit() call so that:
    - Multiple processes can safely share the same file.
    - The file is always readable even while the app is running.
    - No file descriptor is held open between events.
    """

    def __init__(self, path: str) -> None:
        self._path = path

    def emit(self, event: dict[str, Any]) -> None:
        """Serialise event as JSON and append one line; silently swallows errors."""
        try:
            line = json.dumps(event, default=str) + "\n"
            with open(self._path, "a", encoding="utf-8") as f:
                f.write(line)
        except Exception:
            pass  # broken FS must never surface into the worker thread


class HttpSink:
    """
    Buffer events and POST them in batches to an HTTP endpoint.

    Flushing happens when either:
    - The batch reaches MAX_BATCH_SIZE (20 events), or
    - More than FLUSH_INTERVAL_S (2 seconds) have elapsed since the last flush.

    Failed POSTs are retried up to MAX_RETRIES (3) times with exponential
    backoff starting at 0.5 s. After all retries fail the batch is dropped —
    never re-queued — so a dead endpoint cannot fill the buffer.

    emit() is called from the Transport worker thread, so sleeping here delays
    subsequent events but never touches the host application thread.
    """

    MAX_BATCH_SIZE: int = 20
    FLUSH_INTERVAL_S: float = 2.0
    MAX_RETRIES: int = 3
    INITIAL_BACKOFF_S: float = 0.5

    def __init__(self, url: str) -> None:
        self._url = url
        self._batch: list[dict[str, Any]] = []
        self._last_flush: float = time.monotonic()

    def emit(self, event: dict[str, Any]) -> None:
        """Add event to the batch; flush if size or time threshold is reached."""
        try:
            self._batch.append(event)
            age = time.monotonic() - self._last_flush
            if len(self._batch) >= self.MAX_BATCH_SIZE or age >= self.FLUSH_INTERVAL_S:
                self._flush()
        except Exception:
            pass  # sink errors must never surface to the worker

    def _flush(self) -> None:
        """POST the current batch; retries with exponential backoff on failure."""
        if not self._batch:
            return
        batch, self._batch = self._batch, []
        self._last_flush = time.monotonic()
        self._post_with_retry(batch)

    def _post_with_retry(self, batch: list[dict[str, Any]]) -> None:
        """Attempt to POST batch up to MAX_RETRIES times; drops on final failure."""
        payload = json.dumps(batch, default=str).encode()
        backoff = self.INITIAL_BACKOFF_S
        for attempt in range(self.MAX_RETRIES):
            try:
                req = urllib.request.Request(
                    self._url,
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    if resp.status < 300:
                        return  # success
            except Exception:
                pass  # fall through to retry
            if attempt < self.MAX_RETRIES - 1:
                time.sleep(backoff)
                backoff *= 2.0
        # All retries exhausted — drop the batch silently.
