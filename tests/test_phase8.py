"""
tests/test_phase8.py — Hardening: overhead benchmark and public API surface check.
"""

from __future__ import annotations

import timeit
from typing import Any

import pytest

import tracekit
from tracekit.client import _set_client, get_client
from tracekit.scope import clear_scope

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


class _NullSink:
    """Sink that discards events instantly — eliminates I/O from benchmarks."""

    def emit(self, event: dict[str, Any]) -> None:
        pass


@pytest.fixture(autouse=True)
def reset_state():
    clear_scope()
    old = get_client()
    yield
    clear_scope()
    current = get_client()
    if current is not None and current is not old:
        current.shutdown()
    _set_client(old)


@pytest.fixture
def null_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """init SDK with a null sink so benchmarks measure only SDK overhead."""
    tracekit.init(output="console", environment="bench")
    client = get_client()
    assert client is not None
    monkeypatch.setattr(client._transport, "_sink", _NullSink())


# ---------------------------------------------------------------------------
# Overhead benchmark: @trace must add < 50 µs per call on average
# ---------------------------------------------------------------------------


def test_trace_overhead_under_50us(null_client: None) -> None:
    """
    @trace decorator overhead (excluding the user function body) must be < 50 µs.

    We time a no-op function 1000 times with and without @trace; the
    difference is the pure SDK overhead per call.  50 µs is a generous
    budget — in practice it should be < 10 µs on modern hardware.
    """

    def _noop() -> None:
        pass

    @tracekit.trace
    def _traced_noop() -> None:
        pass

    runs = 1000
    # Warm up JIT / caches.
    for _ in range(50):
        _noop()
        _traced_noop()

    t_bare = timeit.timeit(_noop, number=runs)
    t_traced = timeit.timeit(_traced_noop, number=runs)

    overhead_us = (t_traced - t_bare) / runs * 1_000_000
    # Generous 50 µs limit — SDK must never be the bottleneck.
    assert overhead_us < 50.0, f"@trace overhead {overhead_us:.1f} µs ≥ 50 µs"


# ---------------------------------------------------------------------------
# Public API surface smoke-checks
# ---------------------------------------------------------------------------


def test_all_public_symbols_importable() -> None:
    """Every name in __all__ must be importable from the top-level package."""
    import importlib

    pkg = importlib.import_module("tracekit")
    for name in pkg.__all__:
        assert hasattr(pkg, name), f"tracekit.{name} missing from package"


def test_tracekit_handler_importable() -> None:
    from tracekit.integrations.logging import TraceKitHandler  # noqa: F401


def test_py_typed_marker_exists() -> None:
    """PEP 561 marker must exist so type checkers recognise the package."""
    import importlib.resources

    ref = importlib.resources.files("tracekit") / "py.typed"
    assert ref.is_file()


def test_version_is_semver() -> None:
    import re

    assert re.match(r"^\d+\.\d+\.\d+", tracekit.__version__)


# ---------------------------------------------------------------------------
# Resource limit checks (belt-and-suspenders; most covered in earlier phases)
# ---------------------------------------------------------------------------


def test_max_breadcrumbs_enforced() -> None:
    from tracekit.scope import MAX_BREADCRUMBS, add_breadcrumb, get_scope_data

    for i in range(MAX_BREADCRUMBS + 10):
        add_breadcrumb(f"crumb {i}")
    crumbs = get_scope_data()["breadcrumbs"]
    assert len(crumbs) == MAX_BREADCRUMBS


def test_string_truncation_at_1000_chars() -> None:
    from tracekit.event import _truncate

    long_str = "x" * 1500
    result = _truncate(long_str)
    assert len(result) == 1000  # hard-capped at MAX_STRING


def test_stack_frames_capped_at_50() -> None:
    from tracekit.event import MAX_FRAMES, extract_frames

    # Build a deep traceback via recursion.
    def recurse(n: int) -> None:
        if n == 0:
            raise RuntimeError("deep")
        recurse(n - 1)

    try:
        recurse(60)
    except RuntimeError as e:
        frames = extract_frames(e.__traceback__)
    assert len(frames) <= MAX_FRAMES


def test_capture_exception_no_sdk_error_propagation() -> None:
    """SDK errors must never surface into user code."""
    _set_client(None)
    # Must be a silent no-op — not raise.
    tracekit.capture_exception(ValueError("test"))
    tracekit.capture_message("test")
    tracekit.flush()
    tracekit.shutdown()
