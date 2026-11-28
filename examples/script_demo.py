"""
examples/script_demo.py — Demonstrates @trace, span(), and capture_exception.

Run with:  uv run python examples/script_demo.py
"""

import tracekit

tracekit.init(output="console", environment="dev", release="0.1.0", debug=False)


@tracekit.trace
def add(a: int, b: int) -> int:
    """A simple traced function."""
    return a + b


@tracekit.trace(name="cart.calculate_total")
def calculate_total(items: list[float]) -> float:
    """Traced with a custom span name."""
    return sum(items)


@tracekit.trace
def risky_operation(value: int) -> int:
    """Traced function that raises — error event AND span event are emitted."""
    if value < 0:
        raise ValueError(f"value must be non-negative, got {value}")
    return value * 2


def main() -> None:
    # Normal traced calls
    result = add(3, 7)
    print(f"add(3, 7) = {result}")

    total = calculate_total([9.99, 4.99, 14.99])
    print(f"calculate_total = {total:.2f}")

    # Manual span around a code block
    with tracekit.span("data.processing"):
        data = list(range(1000))
        processed = [x * x for x in data]
        _ = processed  # use it

    # Manual capture_message
    tracekit.capture_message("Demo completed successfully", level="info")

    # Traced function that fails — exception propagates normally
    try:
        risky_operation(-1)
    except ValueError as e:
        print(f"Caught expected error: {e}")


if __name__ == "__main__":
    main()
