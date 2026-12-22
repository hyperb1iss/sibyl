"""Global CLI state for context override and other session-level settings.

This module provides a way to pass global options (like --context) from the main
CLI to subcommands without modifying every command signature.
"""

from __future__ import annotations

import os

# Global context override set by --context flag
_context_override: str | None = None


def set_context_override(context_name: str | None) -> None:
    """Set the global context override for this CLI session."""
    global _context_override
    _context_override = context_name


_command_path: tuple[str, ...] = ()


def set_command_path(path: tuple[str, ...]) -> None:
    """Record the exact subcommand path click resolved for this invocation.

    Click hands the root callback only the first name, so `context` cannot be
    told apart from `config context list` there, and the two have opposite
    blast radii: one talks to the server, the other edits a local file.
    """
    global _command_path
    _command_path = path


def command_path() -> tuple[str, ...]:
    return _command_path


_wrote = False


def record_write() -> None:
    """Remember that this command tried to change something on the server."""
    global _wrote
    _wrote = True


def wrote() -> bool:
    return _wrote


_ignore_selection = False


def ignore_context_selection() -> None:
    """Drop a broken context selection for the rest of this invocation.

    The commands that repair a context have to keep working while the selection
    is broken, and they cannot do that if every resolver raises on the name.
    """
    global _ignore_selection
    _ignore_selection = True


def context_selection_ignored() -> bool:
    return _ignore_selection


def get_context_override() -> str | None:
    """Get the current context override.

    Priority:
    1. --context flag (set via set_context_override)
    2. SIBYL_CONTEXT environment variable
    3. None (use active context from config)
    """
    if _ignore_selection:
        return None
    if _context_override:
        return _context_override

    env_context = os.environ.get("SIBYL_CONTEXT", "").strip()
    if env_context:
        return env_context

    return None
