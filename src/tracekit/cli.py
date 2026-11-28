"""
cli.py — Entry point for `tracekit tail` and `tracekit serve` sub-commands.

Uses only argparse and the stdlib; no third-party CLI framework.
"""


def main() -> None:
    """Dispatch to the correct sub-command."""
