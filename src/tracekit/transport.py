"""
transport.py — Bounded queue, lazy daemon worker thread, flush(), shutdown().

All sink I/O is dispatched through here so the host app is never blocked.
One Transport lives per Client; it owns exactly one daemon thread (started
lazily on the first enqueue) and one queue of maxsize 1 000.
"""

from __future__ import annotations

import atexit
import contextlib
import queue
import sys
import threading
from typing import Any

# Sentinel object — when the worker pulls this it exits cleanly.
_STOP: object = object()


class Transport:
    """
    Background delivery pipeline: enqueue → daemon thread → sink.emit().

    Design decisions:
    - Lazy thread start: no thread is created until the first event arrives.
    - Drop-on-full: put_nowait() is used so callers never block.
    - flush(): queue.Queue.join() has no timeout, so a daemon waiter thread
      + threading.Event is used to implement the timeout correctly.
    - shutdown(): marks stopped, flushes with a timeout, then sends _STOP
      so the worker exits even if the queue was already drained.
    - atexit: shutdown() is registered so events are flushed on normal exit.
    """

    def __init__(self, sink: Any) -> None:
        self._sink = sink
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=1000)
        self._thread: threading.Thread | None = None
        self._stopped: bool = False
        self._dropped: int = 0
        # Register shutdown so events are flushed when the interpreter exits.
        atexit.register(self._atexit)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def enqueue(self, event: dict[str, Any]) -> None:
        """
        Put event on the queue without blocking.

        Drops silently when the queue is full or already shut down.
        Never raises.
        """
        if self._stopped:
            return
        self._start_worker()
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            self._dropped += 1
        except Exception:
            pass  # belt-and-suspenders: unexpected errors must not reach caller

    def flush(self, timeout: float = 2.0) -> None:
        """
        Block until every enqueued event has been delivered, or timeout expires.

        queue.Queue.join() has no timeout parameter, so we run it on a short
        daemon waiter thread and wait on a threading.Event instead.
        Never raises.
        """
        try:
            if self._thread is None or not self._thread.is_alive():
                return
            done = threading.Event()

            def _waiter() -> None:
                try:
                    self._queue.join()
                finally:
                    done.set()

            threading.Thread(target=_waiter, daemon=True, name="tracekit-flush").start()
            done.wait(timeout=timeout)
        except Exception:
            pass

    def shutdown(self) -> None:
        """
        Flush remaining events, signal the worker to stop, then join it.

        Safe to call multiple times. Never raises.
        """
        try:
            if self._stopped:
                return
            self._stopped = True
            self.flush(timeout=2.0)
            if self._thread and self._thread.is_alive():
                with contextlib.suppress(queue.Full):
                    self._queue.put_nowait(_STOP)
                self._thread.join(timeout=1.0)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _start_worker(self) -> None:
        """Start the daemon thread on first use; no-op if already running."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._worker,
            name="tracekit-worker",
            daemon=True,
        )
        self._thread.start()

    def _worker(self) -> None:
        """
        Drain the queue and call sink.emit() for each event.

        Uses queue.get(timeout=…) so there is no sleep-polling loop.
        Sink errors are caught and silenced so they can never kill the worker.
        """
        while True:
            try:
                item = self._queue.get(timeout=0.05)
            except queue.Empty:
                continue
            except Exception:
                # Unexpected queue error — keep the worker alive.
                continue
            try:
                if item is _STOP:
                    return
                self._sink.emit(item)
            except Exception as e:
                # A broken sink must not stop delivery of subsequent events.
                with contextlib.suppress(Exception):
                    print(f"[TraceKit] sink.emit() error: {e}", file=sys.stderr)
            finally:
                # task_done() must be called even for _STOP so flush()'s
                # queue.join() unblocks correctly.
                with contextlib.suppress(Exception):
                    self._queue.task_done()

    def _atexit(self) -> None:
        """Called by atexit; silently flushes and stops the worker."""
        with contextlib.suppress(Exception):
            self.shutdown()
