"""sibyl-cli: Command-line interface for Sibyl knowledge graph.

This package provides the client-side CLI for interacting with a Sibyl server.
All commands communicate via REST API - no direct database access.

Server commands (serve, db, generate, etc.) are in the sibyl-server package.
"""

from importlib.metadata import version as pkg_version


def __getattr__(name: str) -> object:
    """Lazy attribute access for expensive CLI globals."""
    if name == "__version__":
        try:
            return pkg_version("sibyl-dev")
        except Exception:
            return "unknown"
    if name == "app":
        from sibyl_cli.main import app

        return app
    if name == "main":
        from sibyl_cli.entrypoint import main

        return main
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["__version__", "app", "main"]
