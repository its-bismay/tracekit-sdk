"""
hooks.py — sys.excepthook, threading.excepthook, and asyncio exception handler.

Chains to any pre-existing hooks so TraceKit never swallows normal tracebacks.
"""
