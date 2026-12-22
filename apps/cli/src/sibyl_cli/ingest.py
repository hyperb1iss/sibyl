"""Source ingestion CLI commands."""

from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.markup import escape

from sibyl_cli import agent_memories, config_store
from sibyl_cli.client import SibylClientError, get_client, resolve_client_context_name
from sibyl_cli.common import (
    console,
    create_table,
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
    for result in outcomes:
        counts = by_agent.setdefault(result.item.memory.agent, dict.fromkeys(_OUTCOME_LABELS, 0))
        counts[result.outcome] += 1
    for memory in job.settled:
        counts = by_agent.setdefault(memory.agent, dict.fromkeys(_OUTCOME_LABELS, 0))
        counts["unchanged"] += 1
    totals = agent_memories.tally(outcomes)
    totals["unchanged"] += len(job.settled)
    return {
        "found": len(job.discovery.memories),
        "outcomes": totals,
        "by_agent": by_agent,
        "elsewhere": dict(job.plan.elsewhere),
        "skipped_files": [
            {"file": str(skip.file), "reason": skip.reason} for skip in job.discovery.skipped
        ],
        "failures": [
            {"file": str(result.item.memory.file), "error": result.detail}
            for result in outcomes
            if result.outcome == "failed"
        ],
        "attached_to_projects": sum(1 for result in outcomes if result.item.project_id),
        "recalled": {
            "files_skipped": sum(
                skip.reason == agent_memories.RECALLED for skip in job.discovery.skipped
            ),
            "passages_removed": sum(memory.recalled for memory in job.discovery.memories),
        },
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
    if removed := summary["recalled"]["passages_removed"]:
        info(f"{removed} memories recalled from Sibyl left out of the files that quote them")
    for failure in summary["failures"][:10]:
        warn(f"{escape(str(failure['file']))}: {escape(str(failure['error']))}")


async def run_memory_import(
    *,
    agents: list[str],
    claude_dir: Path | None,
    codex_dir: Path | None,
    share: bool,
    confirm: Any,
    context_name: str | None = None,
    sync: bool = False,
    record: bool = True,
) -> agent_memories.MemoryImport | None:
    """Plan an import, ask ``confirm`` (a callable taking the plan), then apply.

    Imports into ``context_name``, or the context this CLI talks to here.
    Returns None when nothing was found. ``confirm`` returning False stops
    after the preview. With ``sync``, files unchanged since the last recorded
    run are settled without asking the server; with ``record``, the files the
    server now agrees with are recorded for the next sync.
    """
    claude_home, claude_config, codex_home = agent_memory_paths(claude_dir, codex_dir)
    target = context_name or resolve_client_context_name()
    context = config_store.get_context(target) if target else None
    server = f"{context.server_url}|{context.org_slug or ''}" if context else ""
    async with get_client(context_name) as client:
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
                target_context=target,
                share=share,
                synced=agent_memories.load_synced(context.name, server)
                if sync and context
                else None,
            )
            if not job.discovery.memories:
                # Files that only repeat Sibyl's answers were found all the same.
                recalled = any(
                    skip.reason == agent_memories.RECALLED for skip in job.discovery.skipped
                )
                return job if recalled else None
            if job.pending and confirm(job):
                await agent_memories.apply_memory_import(client, job)
            if record and context:
                try:
                    agent_memories.save_synced(
                        context.name,
                        agent_memories.SyncState(
                            server=server, owner=job.owner, files=job.settled_fingerprints()
                        ),
                    )
                except OSError as exc:
                    # The import itself is done. Without the record, the next
                    # sync only has to ask about these files again.
                    job.unrecorded = exc.strerror or str(exc)
            return job
        finally:
            client.buffer_writes = buffering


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
                "Sync as the session-start hook does: only when this context keeps "
                "agent memories in sync, quietly, asking the server only about changed files"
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
    if keep_synced is not None and not dry_run:
        if context_name is None:
            error("Keeping agent memories in sync needs a named context: run sibyl init")
            raise typer.Exit(1)
        try:
            config_store.update_context(context_name, sync_agent_memories=keep_synced)
        except ValueError as exc:
            error(escape(str(exc)))
            raise typer.Exit(1) from exc
        except OSError as exc:
            path = escape(str(config_store.config_path()))
            error(f"Cannot save the sync setting in {path}: {escape(exc.strerror or str(exc))}")
            raise typer.Exit(1) from exc
        if not keep_synced:
            if not json_out:
                success(f"Context '{escape(context_name)}' stops syncing agent memories")
            return
    if sync:
        context = config_store.get_context(context_name) if context_name else None
        if context is None or not context.sync_agent_memories:
            return

    def confirm(job: agent_memories.MemoryImport) -> bool:
        if dry_run:
            return False
        if sync:
            return True
        if yes or json_out or job.stopped or not (sys.stdin.isatty() and sys.stdout.isatty()):
            return True
        _print_memory_summary(job, title="Agent Memories (preview)")
        counts = agent_memories.tally(job.preview)
        new = counts["created"] + counts["relinked"]
        visibility = "visible to their linked projects" if share else "private to you"
        return typer.confirm(
            f"Import {new} new and update {counts['updated']} memories, {visibility}?",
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
                context_name=context_name,
                sync=sync,
                record=not dry_run,
            )
        except SibylClientError as exc:
            handle_client_error(exc, invalid_request_label="Import rejected")
            return
        except ValueError as exc:
            error(escape(str(exc)))
            raise typer.Exit(1) from exc
        if job is None:
            if json_out:
                print_json({"found": 0})
            else:
                info("No Claude Code or Codex memory files found on this machine")
            return
        summary = _memory_summary(job)
        if sync and not json_out:
            if summary["outcomes"]["failed"]:
                raise typer.Exit(1)
            return
        if json_out:
            print_json({**summary, "dry_run": dry_run, "applied": bool(job.results)})
        else:
            title = "Agent Memories (dry run)" if dry_run else "Agent Memories"
            _print_memory_summary(job, title=title)
            if failed := summary["outcomes"]["failed"]:
                error(f"{failed} memories failed; run the import again to retry them")
            elif job.results:
                success("Imported agent memories")
            elif not job.pending:
                success("Agent memories are already up to date")
            if keep_synced:
                info("Claude Code sessions will keep these in sync as they start")
            context = config_store.get_context(context_name) if context_name else None
            if job.unrecorded and context and context.sync_agent_memories:
                warn(
                    f"Could not save what was synced ({escape(job.unrecorded)}); "
                    "the next sync asks about these files again"
                )
        if summary["outcomes"]["failed"]:
            raise typer.Exit(1)

    _run()
