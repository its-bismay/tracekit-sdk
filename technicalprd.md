Part 1: Technical PRD
1.1 What it is
TraceKit is a tiny Python library. A developer installs it, adds one init() line and a @tracekit.trace decorator, and gets structured events for errors and function timings. Events show up in real time in the terminal, in a file, or on a small local web page.
It is an SDK, not a platform. There is no database, no queue, no framework, no dashboard app.
1.2 Goals and non-goals
Goals
• Install and use in under one minute.
• Annotation-first usage: @tracekit.trace on a function and it is monitored.
• Real-time visibility with zero setup: terminal, JSONL file, or a local viewer.
• Very low resource use: one background thread, bounded memory, no busy loops.
• Pure Python standard library at runtime. Zero third-party dependencies.
• Never crash or block the host application.
Non-goals
• No FastAPI, Redis, PostgreSQL, ClickHouse, React, Docker.
• No issue grouping, no authentication, no multi-user dashboard.
• No distributed tracing, no framework middleware.
1.3 Where it is used
• Plain Python scripts, cron jobs, data pipelines.
• Backend services (any framework), since the core is framework-agnostic.
• Async code, through async def support in the decorator.
1.4 User experience
Install
pip install tracekit-sdk
Use
import tracekit

tracekit.init(output="console", environment="dev")

@tracekit.trace
def calculate_total():
    return 100 + 200

@tracekit.trace
async def fetch_user():
    ...

def main():
    calculate_total()
    raise ValueError("Payment failed")  # captured automatically

main()
Output modes (chosen with output=)
Value
Behavior
"console"
Pretty one-line-per-event output to stderr. Default.
"file:events.jsonl"
Append one JSON object per line. Watch live with tracekit tail.
"http://localhost:8765/ingest"
Send in batches to the local viewer server.
Viewing live data
tracekit tail events.jsonl     # live colored terminal stream
tracekit serve                 # local page at http://localhost:8765
1.5 Public API (v0.1)
Function
Purpose
tracekit.init(output, environment, release, sample_rate, ignore_errors, before_send, debug)
Configure the SDK and install the exception hooks.
tracekit.trace
Decorator for sync and async functions. Records duration and any exception. Usable as @trace or @trace(name="x").
tracekit.span(name)
Context manager that times a code block.
tracekit.capture_exception(exc=None)
Manually report an exception (defaults to the current one).
tracekit.capture_message(text, level="info")
Report a message event.
tracekit.add_breadcrumb(message, category=None)
Add a trail entry (last 20 kept).
tracekit.set_user(id=None, **fields)
Attach user info to later events.
tracekit.set_tag(key, value)
Attach a tag to later events.
tracekit.flush(timeout=2.0)
Block until queued events are delivered.
tracekit.shutdown()
Flush and stop the worker thread.
1.6 Event schema
All events are plain dicts serialized as JSON.
{
  "event_id": "uuid4 hex",
  "type": "error | message | span",
  "timestamp": "2026-11-27T10:15:30.123Z",
  "level": "error | warning | info",
  "environment": "dev",
  "release": "1.0.0",
  "sdk": {"name": "tracekit", "version": "0.1.0"},
  "runtime": {"python": "3.12.4", "platform": "Linux"},
  "exception": {
    "type": "ValueError",
    "message": "Payment failed",
    "frames": [
      {"file": "app.py", "function": "main", "line": 12, "code": "raise ValueError(...)"}
    ]
  },
  "span": {"name": "calculate_total", "duration_ms": 0.42, "status": "ok | error"},
  "message": null,
  "user": {"id": "42"},
  "tags": {"feature": "checkout"},
  "breadcrumbs": [{"ts": "...", "category": "db", "message": "loaded cart"}]
}
Fields that do not apply to an event type are omitted, not set to null.
1.7 Architecture
user code
   |
   |  @trace / span / capture_* / excepthook
   v
Client  --(filters: sample, ignore, scrub, before_send)-->  Transport
                                                              |
                                          bounded queue.Queue(maxsize=1000)
                                                              |
                                              one daemon worker thread
                                                              |
                              +---------------+---------------+
                              v               v               v
                          ConsoleSink      FileSink        HttpSink
• Scope uses contextvars, so user, tags and breadcrumbs are correct per thread and per async task.
• Console and file sinks also go through the worker thread so the app is never blocked by I/O.
• HttpSink batches up to 20 events or 2 seconds, retries up to 3 times with exponential backoff, then drops.
1.8 Package layout
tracekit/
  pyproject.toml
  README.md
  src/tracekit/
    __init__.py        # public API only
    config.py          # Config dataclass, output parsing
    client.py          # Client: builds events, applies filters, hands to transport
    scope.py           # contextvars: user, tags, breadcrumbs
    event.py           # event builders, stack frame extraction
    tracing.py         # trace decorator, span context manager
    hooks.py           # sys.excepthook, threading.excepthook, asyncio handler
    transport.py       # queue, worker thread, batching, retry
    sinks.py           # ConsoleSink, FileSink, HttpSink
    filters.py         # sampling, ignore_errors, scrubbing
    cli.py             # `tracekit tail` and `tracekit serve`
    viewer.py          # stdlib http.server app and single HTML page
    integrations/
      logging.py       # logging.Handler
  tests/
  examples/
    script_demo.py
    async_demo.py
1.9 Tech decisions
Area
Choice
Python
3.12+
Project manager
uv
Build backend
hatchling
Runtime dependencies
none
Dev dependencies
pytest, ruff (optional: mypy)
Typing
Full type hints, py.typed marker
HTTP
urllib.request for sending, http.server for viewer
Concurrency
one threading.Thread plus queue.Queue
Serialization
json with default=str fallback
1.10 Resource and safety requirements
• Exactly one background thread, started lazily on first event, daemon mode.
• Queue bounded at 1000. When full, drop the new event and increment a dropped counter. Never block.
• Worker waits with queue.get(timeout=...). No sleep polling loops.
• Overhead target: @trace adds under 50 microseconds per call on the happy path (when sampled out, near zero).
• Stack frames capped at 50 per event. Strings longer than 1000 chars are truncated. Breadcrumbs capped at 20.
• Every public entry point and every worker iteration is wrapped in try/except Exception. SDK failures are swallowed (and printed to stderr only when debug=True).
• Exceptions raised in user code must always propagate unchanged. @trace records and re-raises.
• atexit hook calls flush() with a short timeout.
1.11 Filtering
• sample_rate (0.0 to 1.0) applies to span events. Error events are always kept.
• ignore_errors: list of exception classes or names to skip.
• Scrubbing: values for keys matching password, secret, token, api_key, authorization, cookie become [Filtered] in tags, user and extra data.
• before_send(event) -> event | None: return None to drop.
1.12 Quality bar ("good enough for a portfolio")
• All tests pass with uv run pytest.
• uv run ruff check is clean.
• README has a 30-second quickstart, an output example and a short architecture section.
• A demo script that shows all three output modes.
• Unit tests cover: event building, decorator sync and async, exception propagation, hook installation, queue overflow, retry logic, scrubbing.
Part 2: Phased build plan
Each phase is small. After each phase the agent stops, explains, and waits for you to say continue.
Phase 0: Scaffold
• uv init --lib tracekit, set name to tracekit-sdk, import name tracekit, Python >=3.12, hatchling backend, src layout.
• Add dev group: pytest, ruff.
• Empty module files with docstrings, py.typed, .gitignore.
• You can verify: uv run python -c "import tracekit; print(tracekit.__version__)" and uv run pytest (one smoke test).
Phase 1: Event schema and manual capture
• event.py: build error and message events, extract stack frames.
• sinks.py: ConsoleSink. config.py: Config.
• client.py and __init__.py: init(), capture_exception(), capture_message(). Synchronous for now.
• You can verify: run a script that catches an exception, calls capture_exception(), and prints a complete event to the terminal.
Phase 2: Automatic capture
• hooks.py: sys.excepthook, threading.excepthook, asyncio exception handler. Chain to the previous hooks so existing behavior is kept.
• You can verify: a script that crashes with no try/except now prints a TraceKit event and still shows the normal traceback.
Phase 3: @trace and span()
• tracing.py: decorator for sync and async, span() context manager, span events with duration and status. Exceptions are recorded then re-raised.
• You can verify: examples/script_demo.py and examples/async_demo.py print span events with timings.
Phase 4: Scope
• scope.py: set_user, set_tag, add_breadcrumb with contextvars. Events now include them.
• You can verify: a demo with two threads or async tasks showing isolated context.
Phase 5: Background transport and file sink
• transport.py: bounded queue, lazy daemon worker, flush(), shutdown(), atexit. FileSink writing JSONL.
• Move all sinks behind the worker.
• You can verify: output="file:events.jsonl", run a demo, then tracekit tail events.jsonl (added in this phase as a minimal command) shows events live.
Phase 6: HTTP sink and local viewer
• HttpSink with batching and exponential-backoff retry.
• viewer.py and cli.py: tracekit serve with POST /ingest, GET /events, and one HTML page that refreshes every 2 seconds. In-memory ring buffer of the last 500 events.
• You can verify: start tracekit serve, run the demo with the http output, watch events appear in the browser.
Phase 7: Filtering and logging integration
• filters.py: sampling, ignore_errors, scrubbing, before_send.
• integrations/logging.py: handler that turns logging.error(...) into events and lower levels into breadcrumbs.
• You can verify: demo that shows a password being scrubbed and an ignored error being dropped.
Phase 8: Hardening and docs
• Test gaps filled, ruff clean, overhead micro-benchmark script, README, uv build produces a wheel.
• You can verify: uv run pytest, uv run ruff check, uv build.