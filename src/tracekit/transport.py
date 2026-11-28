"""
transport.py — Bounded queue, lazy daemon worker thread, flush(), shutdown().

All sink I/O is dispatched through here so the host app is never blocked.
"""
