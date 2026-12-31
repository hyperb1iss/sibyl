"""The root command group: how `sibyl` lists its commands and handles old names."""

from __future__ import annotations

from typing import Any

from typer.core import TyperGroup

from sibyl_cli import state
from sibyl_cli.common import PIPED

# Boxed help is three times as long as the same help in plain text.
MARKUP_MODE = None if PIPED else "rich"

# Help lists the sections in this order: what a session needs comes first.
MEMORY, WORK, AGENTS = "Memory", "Work", "Other agents"
SOURCES, CONNECT = "Bring knowledge in or out", "Connect this machine"
HOST, OPERATE = "Run a server", "Operate a server"
PANELS = (MEMORY, WORK, AGENTS, SOURCES, CONNECT, HOST, OPERATE)

# What to run instead of a command that no longer exists. Project instructions
# and an agent's own memory keep the old names long after the CLI drops them.
MOVED = {
    "add": 'remember "<title>" "<body>"',
    "admin memory inspect": "correct <id>",
    "archive": 'context "<words>" --raw',
    "archive show": "show raw_memory:<id>",
    "auth clear-token": "auth logout",
    "blame": "correct <id>",
    "brief": 'context "<goal>" --full --budget 1500',
    "capture": 'remember "<title>" "<body>"',
    "config context clear": 'config set active_context ""',
    "config context pack": 'context "<goal>" --full',
    "config context show": "config context list",
    "config edit": "config show",
    "config get": "config show",
    "config init": "setup",
    "config path": "config show",
    "config reset": "config set <key> <value>",
    "crawl": "sources",
    "crawl add": "docs add <page-url>",
    "crawl delete": "sources delete <source-id>",
    "crawl documents": "sources documents list",
    "crawl health": "sources status <source-id>",
    "crawl ingest": "sources read <source-id>",
    "crawl link-graph": "sources link-graph",
    "crawl link-status": "sources link-graph --dry-run",
    "crawl list": "sources list",
    "crawl show": "sources status <source-id>",
    "crawl stats": "sources list",
    "crawl status": "sources status <source-id>",
    "docker down": "down",
    "docker init": "up",
    "docker up": "up",
    "docs paste": "docs add -",
    "entity create": 'remember "<title>" "<body>" --kind <kind>',
    "entity get": "show <id>",
    "entity related": "explore related <id>",
    "entity show": "show <id>",
    "epic archive": "epic update <id> --status archived",
    "epic complete": "epic update <id> --status completed",
    "epic roadmap": "task list --epic <id>",
    "epic show": "show <id>",
    "epic start": "epic update <id> --status in_progress",
    "epic tasks": "task list --epic <id>",
    "explore path": "explore related <id>",
    "explore traverse": "explore related <id>",
    "init": "setup <server-url>",
    "local logs": "docker logs",
    "local reset": "down --destroy",
    "local setup": "setup",
    "local start": "up",
    "local status": "docker status",
    "local stop": "down",
    "login": "auth login",
    "logout": "auth logout",
    "logs stats": "logs tail",
    "note": 'task note <task-id> "<text>"',
    "pending-writes flush": "pending-writes retry <write-id>",
    "project progress": "show <id>",
    "project relink": "project link",
    "project show": "show <id>",
    "recall": 'context "<goal>"',
    "service": "serve --install",
    "service install": "serve --install",
    "service path": "serve --install",
    "start": "serve --background",
    "stats": "debug schema",
    "stop": "down",
    "synthesis plan": 'synthesis draft "<goal>" --outline',
    "synthesis remember": 'synthesis draft "<goal>" --save',
    "synthesis verify": 'synthesis draft "<goal>" --strict',
    "task add": 'task create --title "<title>"',
    "task get": "show <id>",
    "tasks": "task list",
    "version": "--version",
    "whoami": "auth status",
}


def _resolve_command_path(group: Any, ctx: Any, args: list[str]) -> tuple[str, ...]:
    """Walk the command tree as far as the arguments unambiguously reach.

    Resolution stops at the first token that is not a subcommand of the group
    reached so far, which leaves an option-interleaved invocation with a short
    path. Callers treat a short path as unrecognized, so the ambiguity fails
    closed rather than granting a leaf's privileges to its group.
    """
    path: list[str] = []
    command = group
    for arg in args:
        lookup = getattr(command, "get_command", None)
        if lookup is None:
            break
        sub = lookup(ctx, arg)
        if sub is None:
            break
        path.append(getattr(sub, "name", None) or arg)
        command = sub
    return tuple(path)


def _panel_rank(command: Any) -> int:
    panel = getattr(command, "rich_help_panel", None)
    return PANELS.index(panel) if panel in PANELS else len(PANELS)


class SibylRootGroup(TyperGroup):
    """Records the resolved subcommand path before any callback runs."""

    def parse_args(self, ctx: Any, args: list[str]) -> list[str]:
        rest = super().parse_args(ctx, args)
        words = [*ctx._protected_args, *ctx.args]
        path = _resolve_command_path(self, ctx, words)
        state.set_command_path(path)
        # One word past the real path is where an old name shows up, or two when
        # the group itself is gone.
        for length in (len(path) + 2, len(path) + 1):
            old = " ".join(words[:length])
            if length <= len(words) and (now := MOVED.get(old)):
                ctx.fail(f"'sibyl {old}' is now: sibyl {now}")
        return rest

    def list_commands(self, ctx: Any) -> list[str]:
        """Order commands by section; Typer lists every command before any group."""
        return sorted(super().list_commands(ctx), key=lambda name: _panel_rank(self.commands[name]))

    def format_commands(self, ctx: Any, formatter: Any) -> None:
        """List commands under their sections, as the rich help does."""
        rows: dict[str, list[tuple[str, str]]] = {}
        for name in self.list_commands(ctx):
            command = self.commands[name]
            if not command.hidden:
                row = (name, command.get_short_help_str(limit=90))
                rows.setdefault(str(command.rich_help_panel), []).append(row)
        for panel, listed in rows.items():
            with formatter.section(panel):
                formatter.write_dl(listed)
