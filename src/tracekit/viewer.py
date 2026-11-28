"""
viewer.py — Minimal http.server-based local event viewer.

Serves POST /ingest (accepts event JSON), GET /events (returns ring buffer),
and a single self-contained HTML page that auto-refreshes every 2 seconds.
"""

from __future__ import annotations

import collections
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# ---------------------------------------------------------------------------
# In-memory ring buffer
# ---------------------------------------------------------------------------

_MAX_EVENTS: int = 500


class _EventStore:
    """Thread-safe ring buffer of the last _MAX_EVENTS events."""

    def __init__(self) -> None:
        self._buf: collections.deque[dict[str, Any]] = collections.deque(
            maxlen=_MAX_EVENTS
        )
        self._lock = threading.Lock()

    def add(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._buf.append(event)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._buf)


# ---------------------------------------------------------------------------
# HTTP request handler
# ---------------------------------------------------------------------------

_HTML_PAGE = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="2">
<title>TraceKit Viewer</title>
<style>
  body { font-family: monospace; background:#111; color:#eee; margin:1rem 2rem; }
  h1   { color:#7dd3fc; }
  .event { border-left:3px solid #444; margin:.4rem 0; padding:.3rem .6rem; }
  .error { border-color:#f87171; }
  .span  { border-color:#34d399; }
  .message { border-color:#7dd3fc; }
  .ts  { color:#888; font-size:.85em; margin-right:.5rem; }
  .badge { font-size:.8em; padding:.1rem .4rem; border-radius:3px; margin-right:.5rem; }
  .badge-error   { background:#991b1b; color:#fca5a5; }
  .badge-span    { background:#065f46; color:#6ee7b7; }
  .badge-message { background:#1e3a5f; color:#93c5fd; }
  .detail { color:#ccc; }
</style>
</head>
<body>
<h1>TraceKit Viewer</h1>
<p style="color:#888">Auto-refreshes every 2 s &mdash; <strong id="count"></strong></p>
<div id="events"></div>
<script>
fetch('/events').then(r=>r.json()).then(events=>{
  document.getElementById('count').textContent = events.length + ' event(s)';
  const c = document.getElementById('events');
  events.slice().reverse().forEach(e=>{
    const ts  = (e.timestamp||'').slice(0,19).replace('T',' ');
    let badge='', text='';
    if(e.type==='error'){
      badge=`<span class="badge badge-error">ERROR</span>`;
      text=`${(e.exception||{}).type||'?'}: ${(e.exception||{}).message||''}`;
    } else if(e.type==='span'){
      badge=`<span class="badge badge-span">SPAN</span>`;
      const s=e.span||{};
      text=`${s.name||'?'} (${(s.duration_ms||0).toFixed(2)}ms) ${s.status||''}`;
    } else {
      const lvl = (e.level||'info').toUpperCase();
      badge=`<span class="badge badge-message">${lvl}</span>`;
      text=e.message||'';
    }
    c.innerHTML += `<div class="event ${e.type}">
      <span class="ts">${ts}</span>${badge}<span class="detail">${text}</span></div>`;
  });
});
</script>
</body>
</html>
"""


class _Handler(BaseHTTPRequestHandler):
    """Handle GET / , GET /events, and POST /ingest."""

    # Injected by ViewerServer before starting.
    store: _EventStore

    # Silence the default access-log noise from BaseHTTPRequestHandler.
    def log_message(self, fmt: str, *args: object) -> None:  # noqa: ARG002
        pass

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/events":
            body = json.dumps(self.store.snapshot(), default=str).encode()
            self._respond(200, "application/json", body)
        elif self.path in ("/", "/index.html"):
            self._respond(200, "text/html; charset=utf-8", _HTML_PAGE.encode())
        else:
            self._respond(404, "text/plain", b"Not found")

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/ingest":
            self._respond(404, "text/plain", b"Not found")
            return
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)
        try:
            payload = json.loads(raw)
            # Accept either a single event dict or a list (batch).
            if isinstance(payload, list):
                for event in payload:
                    self.store.add(event)
            elif isinstance(payload, dict):
                self.store.add(payload)
            self._respond(200, "application/json", b'{"ok":true}')
        except Exception:
            self._respond(400, "application/json", b'{"error":"bad json"}')

    def _respond(self, code: int, ctype: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


# ---------------------------------------------------------------------------
# Public server class
# ---------------------------------------------------------------------------


class ViewerServer:
    """
    Wraps ThreadingHTTPServer so it starts on a daemon thread and can be stopped.

    Usage::

        server = ViewerServer(port=8765)
        server.start()      # non-blocking
        ...
        server.stop()
    """

    def __init__(self, port: int = 8765) -> None:
        self._port = port
        self._store = _EventStore()

        # Bind the store to the handler class (one store per server instance).
        # We create a new handler subclass so multiple ViewerServer instances
        # don't share state.
        store = self._store

        class BoundHandler(_Handler):
            pass

        BoundHandler.store = store  # type: ignore[attr-defined]

        self._httpd = ThreadingHTTPServer(("127.0.0.1", port), BoundHandler)
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start serving in a background daemon thread."""
        self._thread = threading.Thread(
            target=self._httpd.serve_forever,
            name="tracekit-viewer",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        """Shut down the server and wait for the thread to exit."""
        self._httpd.shutdown()
        if self._thread is not None:
            self._thread.join(timeout=2.0)

    @property
    def port(self) -> int:
        return self._port

    @property
    def store(self) -> _EventStore:
        return self._store
