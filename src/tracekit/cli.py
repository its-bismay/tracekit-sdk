"""
cli.py — Entry point for `tracekit tail` and `tracekit serve` sub-commands.

Uses only argparse and the stdlib; no third-party CLI framework.
`tracekit tail` is implemented here (Phase 5).
`tracekit serve` will be added in Phase 6.
"""

from __future__ import annotations

import argparse
import json
import sys
import time


def main() -> None:
    """Dispatch to the correct sub-command."""
    parser = argparse.ArgumentParser(
        prog="tracekit",
        description="TraceKit observability CLI",
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    # -- tail ----------------------------------------------------------------
    tail_p = sub.add_parser(
        "tail",
        help="Follow a JSONL event file and pretty-print new events in real time.",
    )
    tail_p.add_argument("file", help="Path to the .jsonl event file to watch.")

    # Phase 6 will add: sub.add_parser("serve", ...)

    args = parser.parse_args()

    if args.command == "tail":
        _cmd_tail(args.file)
    else:
        parser.print_help()


# ---------------------------------------------------------------------------
# tracekit tail
# ---------------------------------------------------------------------------


def _cmd_tail(path: str) -> None:
    """Open the JSONL file, seek to end, and print new lines as they appear."""
    try:
        f = open(path, encoding="utf-8")  # noqa: SIM115  (kept open intentionally)
    except FileNotFoundError:
        print(f"[tracekit] File not found: {path}", file=sys.stderr)
        sys.exit(1)

    # Seek to end so we only show events that arrive after `tail` starts.
    f.seek(0, 2)
    print(f"[tracekit tail] Watching {path} … (Ctrl+C to stop)", file=sys.stderr)
    try:
        while True:
            line = f.readline()
            if line:
                _print_event(line.strip())
            else:
                # No new data yet — pause briefly (not sleep-polling: 50 ms is
                # enough for interactive use and costs negligible CPU).
                time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        f.close()


def _print_event(raw: str) -> None:
    """
    Format one JSONL line as a human-readable string on stdout.

    Falls back to printing the raw line if parsing fails.
    """
    try:
        event = json.loads(raw)
        ts = event.get("timestamp", "")[:19].replace("T", " ")
        etype = event.get("type", "?")

        if etype == "error":
            exc = event.get("exception", {})
            exc_type = exc.get("type", "Exception")
            exc_msg = exc.get("message", "")
            print(f"[{ts}] ERROR   {exc_type}: {exc_msg}")

        elif etype == "message":
            level = event.get("level", "info").upper().ljust(7)
            print(f"[{ts}] {level} {event.get('message', '')}")

        elif etype == "span":
            span = event.get("span", {})
            dur = span.get("duration_ms", 0.0)
            status = span.get("status", "ok")
            print(f"[{ts}] SPAN    {span.get('name', '?')} ({dur:.2f}ms) {status}")

        else:
            # Unknown future event types — print compact JSON.
            print(f"[{ts}] {raw}")

    except Exception:
        # Malformed JSON — always show the raw line so users see something.
        print(raw)
