"""
tests/test_phase6.py — HttpSink (batching, retry/backoff) + ViewerServer.

All network tests use a real loopback server started in a background thread,
so there is no mocking of urllib — the full HTTP path is exercised.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import pytest

import tracekit
from tracekit.client import _set_client, get_client
from tracekit.sinks import HttpSink
from tracekit.viewer import ViewerServer

# ---------------------------------------------------------------------------
# Helpers — a minimal capture server for HttpSink tests
# ---------------------------------------------------------------------------


class _CaptureServer:
    """
    A tiny HTTP server that records every POST /ingest body it receives.

    start() / stop() bracket the test; .batches holds received payloads.
    """

    def __init__(self, status: int = 200) -> None:
        self.batches: list[list[dict[str, Any]]] = []
        self._lock = threading.Lock()
        self._status = status

        capture = self  # closure reference

        class _Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:  # noqa: ARG002
                pass

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                raw = self.rfile.read(length)
                payload = json.loads(raw)
                with capture._lock:
                    if isinstance(payload, list):
                        capture.batches.append(payload)
                    else:
                        capture.batches.append([payload])
                self.send_response(capture._status)
                self.send_header("Content-Length", "0")
                self.end_headers()

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port: int = self._httpd.server_address[1]
        self.url: str = f"http://127.0.0.1:{self.port}"
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        if self._thread:
            self._thread.join(timeout=2.0)

    def all_events(self) -> list[dict[str, Any]]:
        with self._lock:
            return [e for batch in self.batches for e in batch]


@pytest.fixture()
def capture_server():
    srv = _CaptureServer()
    srv.start()
    yield srv
    srv.stop()


@pytest.fixture(autouse=True)
def reset_client():
    old = get_client()
    yield
    current = get_client()
    if current is not None and current is not old:
        current.shutdown()
    _set_client(old)


# ---------------------------------------------------------------------------
# HttpSink — unit tests (direct emit calls, no Transport)
# ---------------------------------------------------------------------------


def test_httpsink_delivers_single_event(capture_server: _CaptureServer) -> None:
    """Reaching the batch size threshold must trigger a POST."""
    sink = HttpSink(capture_server.url)
    # Emit MAX_BATCH_SIZE events to trigger flush by size.
    for i in range(HttpSink.MAX_BATCH_SIZE):
        sink.emit({"type": "message", "i": i})
    # Allow a moment for the HTTP request to complete.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not capture_server.all_events():
        time.sleep(0.05)
    events = capture_server.all_events()
    assert len(events) == HttpSink.MAX_BATCH_SIZE


def test_httpsink_flushes_on_time_threshold(capture_server: _CaptureServer) -> None:
    """Events must be flushed when FLUSH_INTERVAL_S elapses, even without 20 events."""
    sink = HttpSink(capture_server.url)
    # Backdate last flush so the time threshold triggers immediately.
    sink._last_flush = time.monotonic() - HttpSink.FLUSH_INTERVAL_S - 0.1
    sink.emit({"type": "message", "text": "timeout flush"})
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not capture_server.all_events():
        time.sleep(0.05)
    assert len(capture_server.all_events()) == 1


def test_httpsink_batches_up_to_max(capture_server: _CaptureServer) -> None:
    """Fewer than MAX_BATCH_SIZE events should not be flushed until size is reached."""
    sink = HttpSink(capture_server.url)
    # Only emit 5 — should not flush yet.
    for i in range(5):
        sink.emit({"type": "message", "i": i})
    # Give the network a moment in case something did fire.
    time.sleep(0.1)
    # Still no POST unless time threshold fired (unlikely in 0.1s since default is 2s).
    assert len(capture_server.all_events()) == 0
    # Now fill to max — should flush.
    for i in range(5, HttpSink.MAX_BATCH_SIZE):
        sink.emit({"type": "message", "i": i})
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and not capture_server.all_events():
        time.sleep(0.05)
    assert len(capture_server.all_events()) == HttpSink.MAX_BATCH_SIZE


def test_httpsink_drops_after_max_retries() -> None:
    """
    When the endpoint always returns 500, the batch is dropped after MAX_RETRIES.
    The sink must not raise and must not block indefinitely.
    """
    srv = _CaptureServer(status=500)
    srv.start()
    try:
        sink = HttpSink(srv.url)
        # Speed up retries for the test: tiny backoff.
        sink.INITIAL_BACKOFF_S = 0.01  # type: ignore[assignment]
        sink._last_flush = time.monotonic() - HttpSink.FLUSH_INTERVAL_S - 0.1
        start = time.monotonic()
        sink.emit({"type": "message"})  # triggers flush via time threshold
        elapsed = time.monotonic() - start
        # Must complete in reasonable time (3 retries × 0.01s backoff + network).
        assert elapsed < 5.0
    finally:
        srv.stop()


def test_httpsink_bad_url_does_not_raise() -> None:
    """A completely unreachable URL must not let errors escape emit()."""
    sink = HttpSink("http://127.0.0.1:1")  # port 1 is not open
    sink.INITIAL_BACKOFF_S = 0.001  # type: ignore[assignment]
    sink._last_flush = time.monotonic() - HttpSink.FLUSH_INTERVAL_S - 0.1
    sink.emit({"type": "message"})  # must not raise


# ---------------------------------------------------------------------------
# Full pipeline through public API: init(output="http://...")
# ---------------------------------------------------------------------------


def test_full_pipeline_httpsink(capture_server: _CaptureServer) -> None:
    """init(output='http://...') should route events to the HTTP ingest endpoint."""
    tracekit.init(output=capture_server.url, environment="test")
    tracekit.capture_message("hello via http")
    # Force flush via time threshold by backdating.
    client = get_client()
    assert client is not None
    sink = client._transport._sink
    assert isinstance(sink, HttpSink)
    sink._last_flush = time.monotonic() - HttpSink.FLUSH_INTERVAL_S - 0.1
    tracekit.capture_message("second")  # this emit triggers the time-based flush
    tracekit.flush(timeout=3.0)
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and len(capture_server.all_events()) < 2:
        time.sleep(0.05)
    events = capture_server.all_events()
    assert len(events) >= 1
    assert any(e.get("message") == "hello via http" for e in events)


# ---------------------------------------------------------------------------
# ViewerServer
# ---------------------------------------------------------------------------


@pytest.fixture()
def viewer():
    """Start a ViewerServer on an ephemeral port, yield it, then stop it."""
    # Use port 0 to let the OS pick a free port.
    srv = ViewerServer(port=0)
    actual_port = srv._httpd.server_address[1]
    srv._port = actual_port
    srv.start()
    # Wait for server to be ready.
    base_url = f"http://127.0.0.1:{actual_port}"
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline:
        try:
            urllib.request.urlopen(f"{base_url}/events", timeout=0.5)
            break
        except Exception:
            time.sleep(0.05)
    yield srv, base_url
    srv.stop()


def _get(url: str) -> tuple[int, bytes]:
    try:
        with urllib.request.urlopen(url, timeout=3) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def _post(url: str, body: bytes) -> tuple[int, bytes]:
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def test_viewer_get_root_returns_html(viewer) -> None:
    srv, base_url = viewer
    status, body = _get(f"{base_url}/")
    assert status == 200
    assert b"TraceKit" in body


def test_viewer_get_events_empty(viewer) -> None:
    srv, base_url = viewer
    status, body = _get(f"{base_url}/events")
    assert status == 200
    assert json.loads(body) == []


def test_viewer_post_ingest_single_event(viewer) -> None:
    srv, base_url = viewer
    event = {"type": "message", "message": "hello viewer"}
    status, _ = _post(
        f"{base_url}/ingest",
        json.dumps(event).encode(),
    )
    assert status == 200
    # Retrieve and verify.
    _, body = _get(f"{base_url}/events")
    events = json.loads(body)
    assert len(events) == 1
    assert events[0]["message"] == "hello viewer"


def test_viewer_post_ingest_batch(viewer) -> None:
    srv, base_url = viewer
    batch = [
        {"type": "message", "message": "first"},
        {"type": "message", "message": "second"},
    ]
    status, _ = _post(f"{base_url}/ingest", json.dumps(batch).encode())
    assert status == 200
    _, body = _get(f"{base_url}/events")
    events = json.loads(body)
    assert len(events) == 2


def test_viewer_ring_buffer_caps_at_500(viewer) -> None:
    srv, base_url = viewer
    # Inject 510 events in batches of 50.
    for start in range(0, 510, 50):
        end = min(start + 50, 510)
        batch = [{"type": "message", "i": i} for i in range(start, end)]
        _post(f"{base_url}/ingest", json.dumps(batch).encode())
    _, body = _get(f"{base_url}/events")
    events = json.loads(body)
    assert len(events) == 500


def test_viewer_post_bad_json_returns_400(viewer) -> None:
    srv, base_url = viewer
    req = urllib.request.Request(
        f"{base_url}/ingest",
        data=b"not json{{{",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(req, timeout=3)
        pytest.fail("Expected HTTP 400")
    except urllib.error.HTTPError as e:
        assert e.code == 400


def test_viewer_unknown_path_returns_404(viewer) -> None:
    srv, base_url = viewer
    status, _ = _get(f"{base_url}/no-such-path")
    assert status == 404


# ---------------------------------------------------------------------------
# HttpSink → ViewerServer integration
# ---------------------------------------------------------------------------


def test_httpsink_delivers_to_viewer(viewer) -> None:
    """HttpSink POSTing to the viewer's /ingest endpoint should be retrievable."""
    srv, base_url = viewer
    sink = HttpSink(f"{base_url}/ingest")
    # Backdate to trigger time-threshold flush immediately.
    sink._last_flush = time.monotonic() - HttpSink.FLUSH_INTERVAL_S - 0.1
    sink.emit({"type": "message", "message": "end-to-end"})
    # Wait for event to arrive.
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        _, body = _get(f"{base_url}/events")
        events = json.loads(body)
        if events:
            break
        time.sleep(0.05)
    assert any(e.get("message") == "end-to-end" for e in events)
