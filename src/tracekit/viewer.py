"""
viewer.py — Minimal http.server-based local event viewer.

Serves POST /ingest (accepts event JSON), GET /events (returns ring buffer),
and a single self-contained HTML page that auto-refreshes every 2 seconds.
"""
