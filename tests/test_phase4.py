"""
tests/test_phase4.py — Phase 4: scope with contextvars.

Key property under test: mutations in one thread or async task
must NEVER affect another context's scope.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

import pytest

import tracekit
from tracekit.scope import (
    MAX_BREADCRUMBS,
    add_breadcrumb,
    clear_scope,
    get_scope_data,
    set_tag,
    set_user,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class _RecordingSink:
    def __init__(self) -> None:
        self._raw: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    @property
    def events(self) -> list[dict[str, Any]]:
        """Flush transport then return events (worker may not have run yet)."""
        tracekit.flush(timeout=2.0)
        with self._lock:
            return list(self._raw)

    def emit(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._raw.append(event)


@pytest.fixture(autouse=True)
def reset_scope() -> None:
    """Clear scope before every test so state cannot leak between tests."""
    clear_scope()


@pytest.fixture
def recorder(monkeypatch: pytest.MonkeyPatch) -> _RecordingSink:
    tracekit.init(output="console", environment="test")
    from tracekit.client import get_client

    sink = _RecordingSink()
    client = get_client()
    assert client is not None
    monkeypatch.setattr(client._transport, "_sink", sink)
    return sink


# ---------------------------------------------------------------------------
# set_user
# ---------------------------------------------------------------------------


def test_set_user_id(recorder: _RecordingSink) -> None:
    set_user(id="42")
    tracekit.capture_message("hello")
    assert recorder.events[0]["user"] == {"id": "42"}


def test_set_user_extra_fields(recorder: _RecordingSink) -> None:
    set_user(id="1", email="a@b.com", role="admin")
    tracekit.capture_message("hi")
    user = recorder.events[0]["user"]
    assert user["id"] == "1"
    assert user["email"] == "a@b.com"
    assert user["role"] == "admin"


def test_set_user_no_id(recorder: _RecordingSink) -> None:
    set_user(username="alice")
    tracekit.capture_message("hi")
    user = recorder.events[0]["user"]
    assert "id" not in user
    assert user["username"] == "alice"


def test_set_user_replaces_previous(recorder: _RecordingSink) -> None:
    set_user(id="1")
    set_user(id="2")
    tracekit.capture_message("hi")
    assert recorder.events[0]["user"]["id"] == "2"


def test_no_user_field_absent_when_not_set(recorder: _RecordingSink) -> None:
    """PRD: fields that do not apply are omitted."""
    tracekit.capture_message("no user set")
    assert "user" not in recorder.events[0]


# ---------------------------------------------------------------------------
# set_tag
# ---------------------------------------------------------------------------


def test_set_tag_appears_on_events(recorder: _RecordingSink) -> None:
    set_tag("env", "staging")
    tracekit.capture_message("tagged")
    assert recorder.events[0]["tags"] == {"env": "staging"}


def test_set_tag_multiple(recorder: _RecordingSink) -> None:
    set_tag("feature", "checkout")
    set_tag("region", "eu-west")
    tracekit.capture_message("multi-tagged")
    tags = recorder.events[0]["tags"]
    assert tags["feature"] == "checkout"
    assert tags["region"] == "eu-west"


def test_set_tag_overwrites_key(recorder: _RecordingSink) -> None:
    set_tag("env", "dev")
    set_tag("env", "prod")
    tracekit.capture_message("overwrite")
    assert recorder.events[0]["tags"]["env"] == "prod"


def test_no_tags_field_absent_when_not_set(recorder: _RecordingSink) -> None:
    tracekit.capture_message("no tags")
    assert "tags" not in recorder.events[0]


# ---------------------------------------------------------------------------
# add_breadcrumb
# ---------------------------------------------------------------------------


def test_add_breadcrumb_appears_on_events(recorder: _RecordingSink) -> None:
    add_breadcrumb("user logged in", category="auth")
    tracekit.capture_message("after login")
    crumbs = recorder.events[0]["breadcrumbs"]
    assert len(crumbs) == 1
    assert crumbs[0]["message"] == "user logged in"
    assert crumbs[0]["category"] == "auth"
    assert "ts" in crumbs[0]


def test_add_breadcrumb_no_category(recorder: _RecordingSink) -> None:
    add_breadcrumb("simple crumb")
    tracekit.capture_message("hi")
    crumb = recorder.events[0]["breadcrumbs"][0]
    assert "category" not in crumb
    assert crumb["message"] == "simple crumb"


def test_breadcrumbs_ordered_oldest_first(recorder: _RecordingSink) -> None:
    add_breadcrumb("first")
    add_breadcrumb("second")
    add_breadcrumb("third")
    tracekit.capture_message("hi")
    crumbs = recorder.events[0]["breadcrumbs"]
    assert [c["message"] for c in crumbs] == ["first", "second", "third"]


def test_breadcrumbs_capped_at_max(recorder: _RecordingSink) -> None:
    for i in range(MAX_BREADCRUMBS + 5):
        add_breadcrumb(f"step {i}")
    tracekit.capture_message("after overflow")
    crumbs = recorder.events[0]["breadcrumbs"]
    assert len(crumbs) == MAX_BREADCRUMBS
    # Newest breadcrumbs must be kept, oldest dropped.
    assert crumbs[-1]["message"] == f"step {MAX_BREADCRUMBS + 4}"
    assert crumbs[0]["message"] == "step 5"


def test_no_breadcrumbs_field_absent_when_not_set(recorder: _RecordingSink) -> None:
    tracekit.capture_message("no crumbs")
    assert "breadcrumbs" not in recorder.events[0]


# ---------------------------------------------------------------------------
# Thread isolation
# ---------------------------------------------------------------------------


def test_set_user_isolated_across_threads(recorder: _RecordingSink) -> None:
    """
    Changes in a worker thread's scope must not affect the main thread's scope.
    Threads inherit the parent context *snapshot* at creation time, but writes
    in the child are local to the child.
    """
    set_user(id="main-thread")

    thread_scope: dict[str, Any] = {}
    barrier = threading.Barrier(2, timeout=5)

    def _worker() -> None:
        set_user(id="worker-thread")
        thread_scope["user"] = get_scope_data()["user"]
        barrier.wait()

    t = threading.Thread(target=_worker)
    t.start()
    barrier.wait()
    t.join(timeout=5)

    # Main thread still has its own user.
    main_scope = get_scope_data()
    assert main_scope["user"]["id"] == "main-thread"
    # Worker had a different user.
    assert thread_scope["user"]["id"] == "worker-thread"


def test_set_tag_isolated_across_threads() -> None:
    """Tag mutations in a thread must not pollute the parent context."""
    set_tag("shared", "original")

    thread_saw: dict[str, Any] = {}
    done = threading.Event()

    def _worker() -> None:
        set_tag("shared", "modified-in-thread")
        set_tag("thread-only", "yes")
        thread_saw["tags"] = get_scope_data()["tags"]
        done.set()

    t = threading.Thread(target=_worker)
    t.start()
    done.wait(timeout=5)
    t.join(timeout=5)

    # Main context unaffected.
    assert get_scope_data()["tags"]["shared"] == "original"
    assert "thread-only" not in get_scope_data()["tags"]
    # Thread had its own view.
    assert thread_saw["tags"]["shared"] == "modified-in-thread"


# ---------------------------------------------------------------------------
# Async-task isolation
# ---------------------------------------------------------------------------


def test_set_user_isolated_across_async_tasks() -> None:
    """
    asyncio.create_task copies the current context; writes in the task
    are not visible outside it.
    """

    async def _main() -> tuple[str, str]:
        set_user(id="outer")

        inner_id: str = ""

        async def _task() -> None:
            nonlocal inner_id
            set_user(id="inner")
            inner_id = get_scope_data()["user"]["id"]

        task = asyncio.create_task(_task())
        await task

        outer_id = get_scope_data()["user"]["id"]
        return outer_id, inner_id

    outer, inner = asyncio.run(_main())
    assert outer == "outer"
    assert inner == "inner"


def test_add_breadcrumb_isolated_across_async_tasks() -> None:
    """Breadcrumbs added inside a task should not appear in the parent."""

    async def _main() -> tuple[int, int]:
        add_breadcrumb("parent crumb")

        task_len: int = 0

        async def _task() -> None:
            nonlocal task_len
            add_breadcrumb("child crumb")
            task_len = len(get_scope_data()["breadcrumbs"])

        task = asyncio.create_task(_task())
        await task

        parent_len = len(get_scope_data()["breadcrumbs"])
        return parent_len, task_len

    parent, child = asyncio.run(_main())
    assert parent == 1   # only "parent crumb"
    assert child == 2    # inherited "parent crumb" + added "child crumb"


# ---------------------------------------------------------------------------
# Scope data appears on all event types
# ---------------------------------------------------------------------------


def test_scope_on_error_event(recorder: _RecordingSink) -> None:
    set_user(id="u1")
    set_tag("region", "us")
    try:
        raise ValueError("scoped error")
    except ValueError as e:
        tracekit.capture_exception(e)
    event = recorder.events[0]
    assert event["user"]["id"] == "u1"
    assert event["tags"]["region"] == "us"


def test_scope_on_span_event(recorder: _RecordingSink) -> None:
    set_user(id="u2")
    add_breadcrumb("before span")

    @tracekit.trace
    def my_func() -> int:
        return 1

    my_func()
    span_event = next(e for e in recorder.events if e["type"] == "span")
    assert span_event["user"]["id"] == "u2"
    assert len(span_event["breadcrumbs"]) == 1
