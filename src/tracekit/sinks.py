"""
sinks.py — ConsoleSink, FileSink, HttpSink.

Each sink has a single .emit(event: dict) -> None method.
ConsoleSink and FileSink are synchronous; HttpSink does HTTP via urllib.
"""
