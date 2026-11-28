# TraceKit — Python Observability SDK

Minimal, zero-dependency Python error tracking and performance timing.

> **Status:** Work in progress — Phase 0 scaffold only.

## Quickstart

```python
pip install tracekit-sdk
```

```python
import tracekit

tracekit.init(output="console", environment="dev")

@tracekit.trace
def calculate_total():
    return 100 + 200
```

Full documentation and examples coming in later phases.
