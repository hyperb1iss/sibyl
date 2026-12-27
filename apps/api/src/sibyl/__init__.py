"""Sibyl API Server.

Shared memory and tasks for AI coding tools, stored in SurrealDB.
"""

import os
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from sibyl_core.logging import configure_logging

# Configure logging FIRST before any other modules use structlog
configure_logging(service_name="api")

from sibyl.config import Settings  # noqa: E402 - must come after logging config


def _read_version() -> str:
    """Read version from VERSION file in repo root."""
    if named := os.environ.get("SIBYL_VERSION", "").strip():
        return named

    # Try multiple locations for VERSION file
    for path in [
        Path(__file__).parent.parent.parent.parent.parent
        / "VERSION",  # From src/sibyl/__init__.py → repo root
        Path("/app/VERSION"),  # Docker container
        Path.cwd() / "VERSION",  # Current working directory
    ]:
        if path.exists():
            return path.read_text().strip()
    # Installed from a wheel, which has no such file.
    try:
        return version("sibyld")
    except PackageNotFoundError:
        return "0.0.0"


__version__ = _read_version()
__all__ = ["Settings", "__version__"]
