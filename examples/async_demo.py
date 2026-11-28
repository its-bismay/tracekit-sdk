"""
examples/async_demo.py — Demonstrates @trace and span() with async functions.

Run with:  uv run python examples/async_demo.py
"""

import asyncio

import tracekit

tracekit.init(output="console", environment="dev", release="0.1.0")


@tracekit.trace
async def fetch_user(user_id: int) -> dict[str, object]:
    """Simulated async DB fetch — traced automatically."""
    await asyncio.sleep(0.01)  # simulate I/O
    return {"id": user_id, "name": "Alice"}


@tracekit.trace(name="api.fetch_orders")
async def fetch_orders(user_id: int) -> list[int]:
    """Async fetch with custom span name."""
    await asyncio.sleep(0.005)
    return [101, 102, 103]


@tracekit.trace
async def failing_task() -> None:
    """Async function that raises — error event is emitted, exception re-raised."""
    await asyncio.sleep(0.001)
    raise RuntimeError("downstream service unavailable")


async def main() -> None:
    # Normal async traced calls
    user = await fetch_user(42)
    print(f"Fetched user: {user}")

    orders = await fetch_orders(42)
    print(f"Fetched orders: {orders}")

    # Span around an async block
    async with asyncio.timeout(5):
        with tracekit.span("async.processing"):
            await asyncio.sleep(0.002)

    # Install asyncio hook for truly unhandled task exceptions
    tracekit.install_asyncio_hook()

    # Traced coroutine that fails
    try:
        await failing_task()
    except RuntimeError as e:
        print(f"Caught expected async error: {e}")

    tracekit.capture_message("Async demo complete", level="info")


if __name__ == "__main__":
    asyncio.run(main())
