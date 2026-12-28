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
    """The version of this server, wherever it runs from."""
    if named := os.environ.get("SIBYL_VERSION", "").strip():
        return named

    # Not the current folder: a server starts anywhere, also beside the VERSION
    # file of another project.
    for path in [
        Path(__file__).parents[4] / "VERSION",  # A checkout
        Path("/app/VERSION"),  # The Docker image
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
