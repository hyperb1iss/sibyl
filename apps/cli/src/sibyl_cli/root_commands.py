"""Canonical registration for root-level memory and recall commands."""

import typer

from sibyl_cli import memory, recall


def register_commands(root: typer.Typer) -> None:
    """Register root commands in their established public order."""
    root.command("brief")(recall.brief_context)
    root.command("context")(recall.recall_context)
    root.command(
        "search",
        help="Search project memory with sibyl context --compact.",
        context_settings={"default_map": {"compact": True}},
    )(recall.recall_context)
    root.command("remember")(memory.remember_memory)
    root.command("reflect")(memory.reflect_memory)
