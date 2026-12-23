"""Main CLI application - client-side commands for Sibyl.

This is the entry point for the sibyl-dev package.
All commands communicate with the REST API.

Server commands (serve, dev, db, generate, etc.) are in sibyl-server.
"""

from importlib.metadata import version as pkg_version
from typing import Annotated, Any, cast

import typer
from rich.markup import escape

from sibyl_cli import config_store, memory_admin, root_commands, state
from sibyl_cli.artifact import app as artifact_app
from sibyl_cli.artifact import publish
from sibyl_cli.auth import app as auth_app
from sibyl_cli.bot import app as bot_app
from sibyl_cli.client import SibylClientError, get_client
from sibyl_cli.common import (
    NEON_CYAN,
    console,
    current_pending_write_triage,
    error,
    handle_client_error,
    info,
    mark_pending_writes_reported,
    notice,
    notify_pending_writes,
    pending_writes_headline,
    pending_writes_notice_lines,
    print_json,
    print_json_result,
    run_async,
    success,
    warn,
)
from sibyl_cli.config_cmd import app as config_app
from sibyl_cli.connect import setup_cmd
from sibyl_cli.context import app as context_app
from sibyl_cli.continuity import app as continuity_app
from sibyl_cli.crawl import app as crawl_app
from sibyl_cli.debug import app as debug_app
from sibyl_cli.docker import app as docker_app
from sibyl_cli.doctor import doctor as doctor_cmd
from sibyl_cli.document import docs_app
from sibyl_cli.entity import app as entity_app
from sibyl_cli.entity import print_entity_details, print_raw_memory
from sibyl_cli.epic import app as epic_app
from sibyl_cli.explore import app as explore_app
from sibyl_cli.export import app as export_app
from sibyl_cli.fleet import fleet
from sibyl_cli.host import serve as serve_cmd
from sibyl_cli.host import service_app
from sibyl_cli.host import start as start_cmd
from sibyl_cli.host import stop as stop_cmd
from sibyl_cli.id_resolution import resolve_id_prefix, resolve_raw_memory_id_prefix
from sibyl_cli.ingest import app as ingest_app
from sibyl_cli.local import app as local_app
from sibyl_cli.local import start as up_cmd
from sibyl_cli.local import stop as down_cmd
from sibyl_cli.logs import app as logs_app
from sibyl_cli.memory_display import is_raw_memory_reference, raw_memory_lookup_value
from sibyl_cli.migrate import app as migrate_app
from sibyl_cli.net import app as net_app
from sibyl_cli.org import app as org_app
from sibyl_cli.pending import app as pending_writes_app
from sibyl_cli.pending_writes import pending_write_count, pending_write_status
from sibyl_cli.project import DEFAULT_SCOPE_LABELS, default_memory_scope
from sibyl_cli.project import app as project_app
from sibyl_cli.root_group import (
    AGENTS,
    CONNECT,
    HOST,
    MARKUP_MODE,
    MEMORY,
    OPERATE,
    SOURCES,
    WORK,
    SibylRootGroup,
)
from sibyl_cli.session import app as session_app
from sibyl_cli.skill import app as skill_app
from sibyl_cli.state import set_context_override
from sibyl_cli.synthesis import app as synthesis_app
from sibyl_cli.task import app as task_app
from sibyl_cli.team import app as team_app
from sibyl_cli.update import app as update_app


def get_version() -> str:
    """Get the installed package version."""
    try:
        return pkg_version("sibyl-dev")
    except Exception:
        return "unknown"


def version_callback(value: bool) -> None:
    """Print version and exit."""
    if value:
        print(f"sibyl {get_version()}")
        raise typer.Exit()


app = typer.Typer(
    name="sibyl",
    cls=SibylRootGroup,
    help="Shared memory, tasks and messages for you and your coding agents.",
    add_completion=False,
    no_args_is_help=False,
    rich_markup_mode=MARKUP_MODE,
    context_settings={"help_option_names": ["--help", "-h"], "max_content_width": 100},
)
admin_app = typer.Typer(help="Review, promote and audit memory")

root_commands.register_commands(app, MEMORY)
memory_admin.register_root_commands(app, MEMORY)
app.add_typer(task_app, name="task", rich_help_panel=WORK)
app.add_typer(epic_app, name="epic", rich_help_panel=WORK)
app.add_typer(project_app, name="project", rich_help_panel=WORK)
# The session-start hook runs it; a person wants `context` and `task list`.
app.add_typer(session_app, name="session", hidden=True)
net_app.add_typer(continuity_app)
net_app.command("fleet")(fleet)
app.add_typer(
    net_app,
    name="net",
    help="Message other agents and follow what still needs attention",
    rich_help_panel=AGENTS,
)
app.command("publish", rich_help_panel=AGENTS)(publish)
app.add_typer(artifact_app, name="artifact", rich_help_panel=AGENTS)
app.add_typer(ingest_app, name="ingest", rich_help_panel=SOURCES)
app.add_typer(docs_app, name="docs", rich_help_panel=SOURCES)
app.add_typer(crawl_app, name="crawl", rich_help_panel=SOURCES)
app.add_typer(synthesis_app, name="synthesis", rich_help_panel=SOURCES)
app.add_typer(export_app, name="export", rich_help_panel=SOURCES)
app.add_typer(explore_app, name="explore", rich_help_panel=SOURCES)
app.add_typer(entity_app, name="entity", rich_help_panel=SOURCES)
app.command("setup", rich_help_panel=CONNECT)(setup_cmd)
app.add_typer(auth_app, name="auth", rich_help_panel=CONNECT)
config_app.add_typer(context_app, name="context")
app.add_typer(config_app, name="config", rich_help_panel=CONNECT)
app.command("doctor", rich_help_panel=CONNECT)(doctor_cmd)
app.add_typer(pending_writes_app, name="pending-writes", rich_help_panel=CONNECT)
app.add_typer(skill_app, name="skill", rich_help_panel=CONNECT)
app.add_typer(update_app, name="update", rich_help_panel=CONNECT)
app.command("up", rich_help_panel=HOST)(up_cmd)
app.command("down", rich_help_panel=HOST)(down_cmd)
app.add_typer(local_app, name="local", rich_help_panel=HOST)
app.add_typer(docker_app, name="docker", rich_help_panel=HOST)
app.command("serve", rich_help_panel=HOST)(serve_cmd)
app.command("start", rich_help_panel=HOST)(start_cmd)
app.command("stop", rich_help_panel=HOST)(stop_cmd)
app.add_typer(service_app, name="service", rich_help_panel=HOST)
app.add_typer(org_app, name="org", rich_help_panel=OPERATE)
app.add_typer(team_app, name="team", rich_help_panel=OPERATE)
app.add_typer(bot_app, name="bot", rich_help_panel=OPERATE)
admin_app.add_typer(memory_admin.app, name="memory")
app.add_typer(admin_app, name="admin", rich_help_panel=OPERATE)
app.add_typer(migrate_app, name="migrate", rich_help_panel=OPERATE)
app.add_typer(logs_app, name="logs", rich_help_panel=OPERATE)
app.add_typer(debug_app, name="debug", rich_help_panel=OPERATE)


_LOCAL_CONTEXT_LEAVES = (
    "list",
    "create",
    "use",
    "update",
    "delete",
    "link",
    "unlink",
)
_LOCAL_CONFIG_LEAVES = ("show", "set")
_CONTEXT_REPAIR_COMMANDS = frozenset(
    [
        ("init",),
        # doctor stays reachable because it is what you run when the selection
        # is broken, and it drops to filesystem checks once that happens.
        ("doctor",),
        # setup picks or creates the context itself, so a stale selection must
        # not block the command that repairs it.
        ("setup",),
        *[("config", leaf) for leaf in _LOCAL_CONFIG_LEAVES],
        *[("config", "context", leaf) for leaf in _LOCAL_CONTEXT_LEAVES],
    ]
)


# Every explicit selection outranks the active context, so switching the active
# context with `config context use` cannot repair one; each source has to be
# corrected where it was set.
_SELECTION_REMEDIES = {
    "--context": "Pass a known name to --context.",
    "SIBYL_CONTEXT": "Point SIBYL_CONTEXT at a known name, or unset it.",
    "directory pin": "Re-pin this directory with: sibyl config context link <name>",
}


def _reject_unknown_context() -> None:
    """Stop before any command logic when the selected context does not exist."""
    try:
        selection = config_store.explicit_context_selection()
        if selection is None:
            return
        name, source = selection
        if config_store.get_context(name) is not None:
            return
    except (OSError, RuntimeError):
        # Config is unreadable, so there is nothing to validate against. The
        # resolver still refuses to fall through if a name is used later.
        return
    if state.command_path() in _CONTEXT_REPAIR_COMMANDS:
        notice(f"Selected context '{escape(name)}' ({source}) does not exist; ignoring it.")
        state.ignore_context_selection()
        return

    known = [c.name for c in config_store.list_contexts()]
    error(f"Unknown context '{escape(name)}' selected by {source}.")
    if known:
        notice(f"Known contexts: {escape(', '.join(known))}")
    else:
        notice("No contexts are configured. Create one with: sibyl init")
    if remedy := _SELECTION_REMEDIES.get(source):
        notice(remedy)
    raise typer.Exit(1)


@app.callback(invoke_without_command=True)
def main_callback(
    ctx: typer.Context,
    context: Annotated[
        str | None,
        typer.Option(
            "--context",
            "-C",
            help="Use this named context (server/org bundle) for this command",
            envvar="SIBYL_CONTEXT",
        ),
    ] = None,
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            help="Show version and exit",
            callback=version_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Sibyl CLI - interact with your knowledge graph."""
    if context:
        set_context_override(context)

    _reject_unknown_context()

    # Show help if no command
    if ctx.invoked_subcommand is None:
        typer.echo(ctx.get_help())


# ============================================================================
# Root-level commands
# ============================================================================


async def _load_raw_memory(client: Any, reference: str) -> dict[str, object]:
    """A raw memory, from the route that every reader of it may use."""
    raw_id = await resolve_raw_memory_id_prefix(client, raw_memory_lookup_value(reference))
    return cast("dict[str, object]", (await client.memory_blame(raw_id))["source"])


async def _load_show_reference(
    client: Any, reference: str, entity_type: str | None = None
) -> tuple[str, dict[str, object]]:
    if is_raw_memory_reference(reference):
        return "raw_memory", await _load_raw_memory(client, reference)

    entity_error: SibylClientError | None = None
    try:
        resolved_id = await resolve_id_prefix(client, reference, entity_type=entity_type)
        entity = await client.get_entity(resolved_id)
        return "entity", cast("dict[str, object]", entity)
    except SibylClientError as e:
        if e.status_code != 404:
            raise
        entity_error = e

    try:
        return "raw_memory", await _load_raw_memory(client, reference)
    except SibylClientError as e:
        if e.status_code == 404:
            detail = f"No entity or raw memory matches: {reference}"
            raise SibylClientError(detail, status_code=404, detail=detail) from entity_error
        raise


def _show_reference(reference: str, *, json_out: bool, entity_type: str | None = None) -> None:
    @run_async
    async def _show() -> None:
        try:
            async with get_client() as client:
                kind, data = await _load_show_reference(client, reference, entity_type)
                if json_out:
                    print_json(data)
                    return
                if kind == "raw_memory":
                    print_raw_memory(data)
                    return
                if data.get("entity_type") == "project":
                    scope = await default_memory_scope(client, str(data.get("id")))
                    metadata = cast("dict[str, object]", data.get("metadata") or {})
                    label = DEFAULT_SCOPE_LABELS.get(str(scope), scope)
                    data["metadata"] = {**metadata, "default_scope": label}
                print_entity_details(data)
        except SibylClientError as e:
            handle_client_error(e)

    _show()


@app.command("show", rich_help_panel=MEMORY)
def show_reference(
    reference: Annotated[str, typer.Argument(help="Entity or raw memory ID")],
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Show one memory, task or other entity by ID."""
    _show_reference(reference, json_out=json_out)


# Agents type this one constantly. Help lists only `show`.
@task_app.command("show", hidden=True)
def show_task(
    reference: Annotated[str, typer.Argument(help="Task ID")],
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Show one task by ID."""
    _show_reference(reference, json_out=json_out, entity_type="task")


def _print_version_lines(data: dict[str, object]) -> None:
    """Show both versions, since `health` is where drift gets diagnosed."""
    from sibyl_cli.version_drift import client_version
    from sibyl_core.version_contract import server_is_ahead

    server_version = data.get("version")
    server_text = str(server_version) if server_version else "unknown"
    current = client_version()

    console.print(f"  [dim]Server:  {escape(server_text)}[/dim]")
    console.print(f"  [dim]Client:  {current}[/dim]")

    runtime = data.get("runtime")
    if isinstance(runtime, dict):
        commit = str(runtime.get("commit") or "unknown")
        if commit != "unknown":
            console.print(f"  [dim]Commit:  {commit[:12]}[/dim]")

    if server_text == "0.0.0":
        warn("Server reports no version — its image was built without provenance.")
    elif server_is_ahead(client=current, server=server_text):
        warn(
            f"Server is newer than this CLI ({escape(server_text)} > {current}) "
            "— run `sibyl update`."
        )


def _print_pending_write_health() -> None:
    """Report the local write buffer, the queue a failed write lands in."""
    mark_pending_writes_reported()
    if not pending_write_count():
        console.print("  [dim]Pending writes: 0[/dim]")
        return
    triage = current_pending_write_triage()
    warn(pending_writes_headline(triage))
    for line in pending_writes_notice_lines(triage):
        console.print(f"  [dim]{escape(line)}[/dim]")


@app.command(rich_help_panel=CONNECT)
def health(
    json_output: bool = typer.Option(False, "--json", "-j", help="Print JSON"),
) -> None:
    """Check Sibyl server health."""

    @run_async
    async def check_health() -> None:
        try:
            async with get_client() as client:
                readiness = await client.get("/health/ready")
                data = await client.get("/health")
                if readiness.get("status") != "ready":
                    data = {**data, "status": "not_ready"}
                data["dependencies"] = readiness.get("dependencies", [])

                status = data.get("status", "unknown")
                server = data.get("server_name", "sibyl")
                healthy = status == "healthy"

                if json_output:
                    mark_pending_writes_reported()
                    print_json_result(
                        {**data, "pending_writes": pending_write_status()},
                        succeeded=healthy,
                    )
                    return

                if healthy:
                    success(f"{escape(str(server))} is healthy")
                    _print_version_lines(data)
                    if counts := data.get("counts"):
                        console.print(f"  [dim]Entities: {counts.get('entities', 0)}[/dim]")
                        console.print(
                            f"  [dim]Relationships: {counts.get('relationships', 0)}[/dim]"
                        )
                else:
                    error(f"{escape(str(server))} is unhealthy: {escape(str(status))}")

                _print_pending_write_health()

                if not healthy:
                    raise typer.Exit(1)
        except SibylClientError as e:
            if json_output:
                mark_pending_writes_reported()
                print_json_result(
                    {
                        "status": "unhealthy",
                        "error": e.error_code or "health_check_failed",
                        "message": e.detail or str(e),
                        "pending_writes": pending_write_status(),
                    },
                    succeeded=False,
                )
            handle_client_error(e)

    check_health()


@app.command("init", rich_help_panel=HOST)
def init_cmd(
    remote: Annotated[
        str | None,
        typer.Option("--remote", help="Remote Sibyl server URL for CLI-only mode"),
    ] = None,
    local: Annotated[
        bool,
        typer.Option("--local", help="Create a localhost context"),
    ] = False,
    name: Annotated[
        str | None,
        typer.Option("--name", "-n", help="Context name"),
    ] = None,
    org: Annotated[str, typer.Option("--org", "-o", help="Organization slug")] = "",
    project: Annotated[str, typer.Option("--project", "-p", help="Default project ID")] = "",
    insecure: Annotated[
        bool, typer.Option("--insecure", "-k", help="Skip SSL verification for this context")
    ] = False,
    force: Annotated[
        bool, typer.Option("--force", "-f", help="Update an existing context")
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Create a context for a local or remote server."""
    if remote and local:
        error("--remote and --local cannot be combined")
        raise typer.Exit(1)

    server_url = remote or "http://localhost:3334"
    context_name = name or ("remote" if remote else "local")
    existing = config_store.get_context(context_name)

    try:
        if existing:
            if not force:
                error(f"Context '{escape(context_name)}' already exists. Use --force to update it.")
                raise typer.Exit(1)
            ctx = config_store.update_context(
                context_name,
                server_url=server_url,
                org_slug=org or None,
                default_project=project or None,
                insecure=insecure,
            )
            config_store.set_active_context(context_name)
            action = "updated"
        else:
            ctx = config_store.create_context(
                context_name,
                server_url=server_url,
                org_slug=org or None,
                default_project=project or None,
                set_active=True,
                insecure=insecure,
            )
            action = "created"
    except ValueError as exc:
        error(escape(str(exc)))
        raise typer.Exit(1) from None

    if json_output:
        print_json(
            {
                "context": context_name,
                "server_url": ctx.server_url,
                "org_slug": ctx.org_slug,
                "default_project": ctx.default_project,
                "active": True,
                "mode": "remote" if remote else "local",
                "action": action,
            }
        )
        return

    success(f"{action.capitalize()} context '{escape(context_name)}'")
    console.print(f"  [{NEON_CYAN}]Server:[/{NEON_CYAN}]  {escape(ctx.server_url)}")
    org_text = escape(ctx.org_slug) if ctx.org_slug else "[dim]auto[/dim]"
    console.print(f"  [{NEON_CYAN}]Org:[/{NEON_CYAN}]     {org_text}")
    console.print(
        f"  [{NEON_CYAN}]Project:[/{NEON_CYAN}] {ctx.default_project or '[dim]none[/dim]'}"
    )
    console.print()
    if remote:
        info("Next: sibyl auth login && sibyl doctor")
    else:
        info("Next: sibyl serve, then sibyl doctor")


def main() -> None:
    """CLI entry point."""
    try:
        app()
    except config_store.ConfigStoreError as exc:
        error(escape(str(exc)))
        raise SystemExit(1) from None
    except config_store.UnknownContextError as exc:
        # Backstop for any resolver reached without passing the root callback.
        error(escape(str(exc)))
        raise typer.Exit(1) from exc
    finally:
        notify_pending_writes()


if __name__ == "__main__":
    main()
