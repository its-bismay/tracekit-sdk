"""
integrations/logging.py — logging.Handler that feeds Python log records into TraceKit.

Records at ERROR+ become error events; lower levels become breadcrumbs.
"""
