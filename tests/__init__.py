"""Smoke test: package is importable and exposes __version__."""
import tracekit


def test_version_exists() -> None:
    """__version__ must be a non-empty string."""
    assert isinstance(tracekit.__version__, str)
    assert len(tracekit.__version__) > 0


def test_version_format() -> None:
    """__version__ should follow semver major.minor.patch."""
    parts = tracekit.__version__.split(".")
    assert len(parts) == 3
    assert all(p.isdigit() for p in parts)
