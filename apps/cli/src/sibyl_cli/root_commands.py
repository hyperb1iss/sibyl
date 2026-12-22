"""Canonical registration for root-level memory and recall commands."""

import typer

from sibyl_cli import memory, recall


def register_commands(root: typer.Typer, panel: str) -> None:
    """Register the memory commands in the order a session uses them."""
    root.command("context", rich_help_panel=panel)(recall.recall_context)
    # Agents reach for this name first; it is `context` and says so nowhere else.
    root.command("search", hidden=True)(recall.recall_context)
    root.command("remember", rich_help_panel=panel)(memory.remember_memory)
    root.command("reflect", rich_help_panel=panel)(memory.reflect_memory)
    root.command("brief", rich_help_panel=panel)(recall.brief_context)
