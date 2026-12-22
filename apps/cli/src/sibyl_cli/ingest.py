"""Source ingestion CLI commands."""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.markup import escape

from sibyl_cli import agent_memories, config_store, doctor
from sibyl_cli.client import SibylClientError, get_client, resolve_client_context_name
from sibyl_cli.common import (
    ERROR_RED,
    console,
    create_table,
    err_console,
    error,
    handle_client_error,
    info,
    print_json,
    run_async,
    success,
    warn,
)
from sibyl_cli.source_imports import finish_import

app = typer.Typer(
    name="ingest",
    help="Import local agent memories and source archives",
    no_args_is_help=True,
)


def _resolve_source_path(source: Path) -> str:
    path = source.expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    if path.is_symlink():
        error(f"Transcript source cannot be a symlink: {escape(str(path))}")
        raise typer.Exit(1)
    path = path.resolve()
    if not path.exists():
        error(f"Transcript source not found: {escape(str(path))}")
        raise typer.Exit(1)
    return str(path)


async def _start_transcript_import(
    *,
    adapter_name: str,
    source: Path,
    scope: str,
    scope_key: str | None,
    source_identity: str | None,
    batch_size: int,
    drain: bool,
    poll_interval: float,
    timeout: float | None,
    json_out: bool,
) -> None:
    source_uri = _resolve_source_path(source)
    options: dict[str, object] = {}
    if source_identity:
        options["source_identity"] = source_identity

    try:
        async with get_client() as client:
            data = await client.start_source_import(
                source_uri=source_uri,
                adapter_name=adapter_name,
                target_memory_scope=scope,
                target_scope_key=scope_key,
                options=options,
                batch_size=batch_size,
                promotion_preview_approved=False,
            )
            await finish_import(
                client,
                data,
                noun="Import",
                title="Source Import",
                default_scope="private",
                drain=drain,
                poll_interval=poll_interval,
                timeout=timeout,
                json_out=json_out,
            )
    except SibylClientError as exc:
        handle_client_error(exc, invalid_request_label="Import rejected")


@app.command("claude-code")
def ingest_claude_code(
    source: Annotated[Path, typer.Argument(help="Claude Code JSONL file or directory")],
    scope: Annotated[str, typer.Option("--scope", help="Target memory scope")] = "private",
    scope_key: Annotated[
        str | None,
        typer.Option("--scope-key", help="Target scope key for project/team/shared scopes"),
    ] = None,
    source_identity: Annotated[
        str | None,
        typer.Option("--source-identity", help="Stable identity for moved transcript exports"),
    ] = None,
    batch_size: Annotated[int, typer.Option("--batch-size", help="Import batch size")] = 100,
    drain: Annotated[bool, typer.Option("--drain", help="Wait for the background drain")] = False,
    poll_interval: Annotated[
        float,
        typer.Option("--poll-interval", help="Seconds between drain status checks"),
    ] = 1.0,
    timeout: Annotated[
        float | None,
        typer.Option("--timeout", help="Maximum seconds to wait when draining"),
    ] = None,
    json_out: Annotated[
        bool, typer.Option("--json", "-j", help="JSON output for scripting")
    ] = False,
) -> None:
    """Import Claude Code transcript JSONL."""

    @run_async
    async def _run() -> None:
        await _start_transcript_import(
            adapter_name="claude_code_jsonl",
            source=source,
            scope=scope,
            scope_key=scope_key,
            source_identity=source_identity,
            batch_size=batch_size,
            drain=drain,
            poll_interval=poll_interval,
            timeout=timeout,
            json_out=json_out,
        )

    _run()


@app.command("codex")
def ingest_codex(
    source: Annotated[Path, typer.Argument(help="Codex JSONL file or directory")],
    scope: Annotated[str, typer.Option("--scope", help="Target memory scope")] = "private",
    scope_key: Annotated[
        str | None,
        typer.Option("--scope-key", help="Target scope key for project/team/shared scopes"),
    ] = None,
    source_identity: Annotated[
        str | None,
        typer.Option("--source-identity", help="Stable identity for moved transcript exports"),
    ] = None,
    batch_size: Annotated[int, typer.Option("--batch-size", help="Import batch size")] = 100,
    drain: Annotated[bool, typer.Option("--drain", help="Wait for the background drain")] = False,
    poll_interval: Annotated[
        float,
        typer.Option("--poll-interval", help="Seconds between drain status checks"),
    ] = 1.0,
    timeout: Annotated[
        float | None,
        typer.Option("--timeout", help="Maximum seconds to wait when draining"),
    ] = None,
    json_out: Annotated[
        bool, typer.Option("--json", "-j", help="JSON output for scripting")
    ] = False,
) -> None:
    """Import Codex transcript JSONL."""

    @run_async
    async def _run() -> None:
        await _start_transcript_import(
            adapter_name="codex_jsonl",
            source=source,
            scope=scope,
            scope_key=scope_key,
            source_identity=source_identity,
            batch_size=batch_size,
            drain=drain,
            poll_interval=poll_interval,
            timeout=timeout,
            json_out=json_out,
        )

    _run()


_OUTCOME_LABELS = {
    "created": "New",
    "updated": "Changed",
    "relinked": "Attached",
    "unchanged": "Unchanged",
    "kept": "Left alone",
    "failed": "Failed",
}


def agent_memory_paths(claude_dir: Path | None, codex_dir: Path | None) -> tuple[Path, Path, Path]:
    """The Claude Code home, its ``.claude.json``, and the Codex home."""
    home = Path.home()
    claude_home = (claude_dir or home / ".claude").expanduser()
    claude_config = claude_home.parent / ".claude.json"
    codex_home = (codex_dir or home / ".codex").expanduser()
    return claude_home, claude_config, codex_home


def _memory_summary(job: agent_memories.MemoryImport) -> dict[str, Any]:
    outcomes = job.outcomes()
    by_agent: dict[str, dict[str, int]] = {}
    for item in outcomes:
        counts = by_agent.setdefault(item.memory.agent, dict.fromkeys(_OUTCOME_LABELS, 0))
        counts[item.outcome] += 1
    return {
        "found": len(job.discovery.memories),
        "outcomes": agent_memories.tally(outcomes),
        "by_agent": by_agent,
        "elsewhere": dict(job.plan.elsewhere),
        "skipped_files": [
            {"file": str(skip.file), "reason": skip.reason} for skip in job.discovery.skipped
        ],
        "failures": [
            {"file": str(item.memory.file), "error": item.detail}
            for item in outcomes
            if item.outcome == "failed"
        ],
        "attached_to_projects": sum(1 for item in outcomes if item.project_id),
    }


def _print_memory_summary(job: agent_memories.MemoryImport, *, title: str) -> None:
    summary = _memory_summary(job)
    table = create_table(title, "Agent", *_OUTCOME_LABELS.values(), expand=False)
    for agent, counts in sorted(summary["by_agent"].items()):
        table.add_row(agent, *(str(counts[key]) for key in _OUTCOME_LABELS))
    console.print(table)
    attached = summary["attached_to_projects"]
    if attached:
        info(f"{attached} memories attach to the Sibyl project their repository is linked to")
    for context, count in sorted(summary["elsewhere"].items()):
        info(
            f"{count} memories come from repositories pinned to context '{escape(context)}': "
            f"sibyl -C {escape(context)} ingest memories"
        )
    if reasons := Counter(skip["reason"] for skip in summary["skipped_files"]):
        detail = ", ".join(f"{count} {reason}" for reason, count in reasons.most_common())
        info(f"{reasons.total()} files skipped: {escape(detail)}")
    for failure in summary["failures"][:10]:
        warn(f"{escape(str(failure['file']))}: {escape(str(failure['error']))}")


async def run_memory_import(
    *,
    agents: list[str],
    claude_dir: Path | None,
    codex_dir: Path | None,
    share: bool,
    confirm: Any,
    context: config_store.Context | None = None,
) -> agent_memories.MemoryImport | None:
    """Plan an import, ask ``confirm`` (a callable taking the plan), then apply.

    Imports into ``context`` as the caller read it, or into what this CLI talks
    to here. Agreement covers that destination only, so an import whose context
    points somewhere else by now is refused. Returns None when nothing was
    found. ``confirm`` returning False stops after the plan.
    """
    claude_home, claude_config, codex_home = agent_memory_paths(claude_dir, codex_dir)
    async with get_client(context.name if context else None) as client:
        if context:
            # The client keeps the destination it was just built with.
            now = config_store.get_context(context.name)
            if now is None or now.destination != context.destination:
                msg = f"context '{context.name}' points somewhere else now; nothing was imported"
                raise ValueError(msg)
        # Clients are cached per context, so restore buffering for whatever
        # else this process sends.
        buffering = client.buffer_writes
        client.buffer_writes = False
        try:
            job = await agent_memories.plan_memory_import(
                client,
                agents=agents,
                claude_home=claude_home,
                claude_config=claude_config,
                codex_home=codex_home,
                target_context=context.name if context else resolve_client_context_name(),
                share=share,
            )
            if not job.discovery.memories:
                return None
            if job.pending and confirm(job):
                await agent_memories.apply_memory_import(client, job)
            return job
        finally:
            client.buffer_writes = buffering


def _save_sync_setting(context_name: str, destination: str | None, account: str = "") -> bool:
    try:
        return config_store.set_agent_memory_sync(context_name, destination, account)
    except (OSError, ValueError) as exc:
        path = escape(str(config_store.config_path()))
        reason = getattr(exc, "strerror", None) or str(exc)
        error(f"Cannot save the sync setting in {path}: {escape(reason)}")
        raise typer.Exit(1) from exc


def _who_will_see(job: agent_memories.MemoryImport) -> str:
    """Say who can read what an import writes. A stored copy keeps its scope."""
    scopes = [item.current.scope if item.current else item.scope for item in job.pending]
    shared = scopes.count("project")
    if not shared:
        return "private to you"
    if shared == len(scopes):
        return "visible to their linked projects"
    return f"{shared} visible to their linked projects and the rest private to you"


@app.command("memories")
def ingest_memories(
    agent: Annotated[
        list[str] | None,
        typer.Option(
            "--from",
            help="Agent to import from: claude-code or codex (repeatable; default both)",
        ),
    ] = None,
    share: Annotated[
        bool,
        typer.Option(
            "--share",
            help=(
                "Make memories from linked repositories visible to that project "
                "instead of private (personal memories always stay private)"
            ),
        ),
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show what would change without writing")
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Don't ask before writing")] = False,
    keep_synced: Annotated[
        bool | None,
        typer.Option(
            "--keep-synced/--no-keep-synced",
            help=(
                "Keep this context's import in sync at each Claude Code session start, "
                "or stop syncing (--no-keep-synced changes only the setting)"
            ),
        ),
    ] = None,
    sync: Annotated[
        bool,
        typer.Option(
            "--sync",
            help=(
                "Import as the session-start hook does: quietly, and only when this "
                "context keeps agent memories in sync"
            ),
        ),
    ] = False,
    claude_dir: Annotated[
        Path | None,
        typer.Option("--claude-dir", help="Claude Code home (default ~/.claude)"),
    ] = None,
    codex_dir: Annotated[
        Path | None,
        typer.Option("--codex-dir", help="Codex home (default ~/.codex)"),
    ] = None,
    json_out: Annotated[
        bool, typer.Option("--json", "-j", help="JSON output for scripting")
    ] = False,
) -> None:
    """Import the memory files Claude Code and Codex keep on this machine.

    Each Claude Code memory file and Codex session summary lands as one raw
    memory carrying its kind (feedback as a rule, a reference as an artifact,
    a session as a session), private by default. A memory attaches to the
    project its repository is linked to. Re-running revises changed files in
    place and skips unchanged ones. With --keep-synced, the Claude Code
    session-start hook keeps doing that in the background.
    """
    agents = agent or list(agent_memories.AGENTS)
    unknown = [name for name in agents if name not in agent_memories.AGENTS]
    if unknown:
        error(f"Unknown agent: {escape(', '.join(unknown))} (choose claude-code or codex)")
        raise typer.Exit(1)

    context_name = resolve_client_context_name()
    context = config_store.get_context(context_name) if context_name else None
    if keep_synced is not None and not dry_run:
        if context_name is None:
            error("Keeping agent memories in sync needs a named context: run sibyl init")
            raise typer.Exit(1)
        if context is None:
            error(f"Context '{escape(context_name)}' not found")
            raise typer.Exit(1)
        if not keep_synced:
            _save_sync_setting(context_name, None)
            if not json_out:
                success(f"Context '{escape(context_name)}' stops syncing agent memories")
            return
    if sync and not keep_synced and (context is None or not context.syncs_agent_memories):
        return
    quiet = sync and not json_out

    def confirm(job: agent_memories.MemoryImport) -> bool:
        if dry_run:
            return False
        if sync and not keep_synced:
            # Nobody is asked here, so the account has to be the one agreed to.
            return context is not None and context.syncs_agent_memories_as(job.account)
        if yes or json_out or not (sys.stdin.isatty() and sys.stdout.isatty()):
            return True
        _print_memory_summary(job, title="Agent Memories (preview)")
        counts = agent_memories.tally(job.plan.imports)
        new = counts["created"] + counts["relinked"]
        return typer.confirm(
            f"Import {new} new and update {counts['updated']} memories, {_who_will_see(job)}?",
            default=True,
        )

    @run_async
    async def _run() -> None:
        try:
            job = await run_memory_import(
                agents=agents,
                claude_dir=claude_dir,
                codex_dir=codex_dir,
                share=share,
                confirm=confirm,
                context=context,
            )
        except (SibylClientError, ValueError) as exc:
            if isinstance(exc, SibylClientError) and not quiet:
                handle_client_error(exc, invalid_request_label="Import rejected")
            if not quiet:
                error(escape(str(exc)))
            raise typer.Exit(1) from exc
        failed = 0
        if job is None:
            if json_out:
                print_json({"found": 0})
            elif not quiet:
                info("No Claude Code or Codex memory files found on this machine")
        else:
            summary = _memory_summary(job)
            failed = summary["outcomes"]["failed"]
            if json_out:
                print_json({**summary, "dry_run": dry_run, "applied": bool(job.results)})
            elif not quiet:
                title = "Agent Memories (dry run)" if dry_run else "Agent Memories"
                _print_memory_summary(job, title=title)
                if failed:
                    error(f"{failed} memories failed; run the import again to retry them")
                elif job.results:
                    success("Imported agent memories")
                elif not job.pending:
                    success("Agent memories are already up to date")
        # Declining the import declines keeping it in sync too.
        declined = job is not None and bool(job.pending) and not job.results
        if keep_synced and context and not dry_run and not declined:
            # Where these memories went, whatever the context points at by now.
            if job is None:
                refused = "The sync stays off until there is something to import"
            elif not _save_sync_setting(context.name, context.destination, job.account):
                refused = (
                    f"Context '{escape(context.name)}' points somewhere else now, "
                    "so its agent memories do not sync"
                )
            else:
                refused = ""
            if refused:
                if not quiet:
                    err_console.print(f"[{ERROR_RED}]✗[/{ERROR_RED}] {refused}")
                raise typer.Exit(1)
            if not json_out and not quiet:
                if doctor.session_hook_ready():
                    info("Claude Code sessions will keep these in sync as they start")
                else:
                    warn("To keep these in sync, run sibyl setup: it installs the session hook")
        if failed:
            raise typer.Exit(1)

    _run()
