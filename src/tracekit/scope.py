"""
scope.py — Per-context user, tags, and breadcrumb state via contextvars.

Each thread and each asyncio Task gets its own isolated copy, so
set_user() in one task cannot bleed into another.
"""
