"""Epic management CLI commands.

Commands for epic lifecycle: list, show, create, start, complete, archive.

Epics group related tasks within a project. They have a simpler lifecycle
than tasks: planning -> in_progress -> completed/archived.
"""

from typing import Annotated, Any

import typer
from rich.markup import escape

from sibyl_cli.client import SibylClientError, get_client
from sibyl_cli.common import (
    ELECTRIC_PURPLE,
    NEON_CYAN,
    console,
    create_table,
    error,
    format_priority,
    handle_client_error,
    info,
    notice,
    print_json,
    print_json_result,
    print_warnings,
    run_async,
    success,
)
from sibyl_cli.config_store import resolve_project_from_cwd
from sibyl_cli.id_resolution import resolve_id_prefix

app = typer.Typer(
    name="epic",
    help="Epics: named groups of tasks inside a project",
    no_args_is_help=True,
)


def format_epic_status(status: str) -> str:
    """Format epic status with colors."""
    colors = {
        "planning": NEON_CYAN,
        "in_progress": ELECTRIC_PURPLE,
        "blocked": "#ff6363",
        "completed": "#50fa7b",
        "archived": "#888888",
    }
    color = colors.get(status, "#888888")
    return f"[{color}]{status}[/{color}]"


def _validate_epic_id(epic_id: str) -> str:
    """Validate that an epic ID is already a full API ID.

    Args:
        epic_id: The epic ID to validate.

    Returns:
        The epic ID unchanged.

    Raises:
        SibylClientError: If the ID format is invalid.
    """
    if not epic_id.startswith("epic_"):
        raise SibylClientError(
            f"Invalid epic ID format: {epic_id}. Expected format: epic_<12 hex chars>",
            status_code=400,
            detail=f"Invalid epic ID: {epic_id}",
        )
    if len(epic_id) < 17:
        raise SibylClientError(
            f"Epic ID too short: {epic_id}. Full epic ID required (17 chars).",
            status_code=400,
            detail=f"Full epic ID required, got: {epic_id}",
        )
    return epic_id


async def _resolve_epic_id(client: Any, epic_id: str) -> str:
    return await resolve_id_prefix(client, epic_id, entity_type="epic")


@app.command("list")
def list_epics(
    project: Annotated[str | None, typer.Option("-p", "--project", help="Project ID")] = None,
    status: Annotated[
        str | None, typer.Option("-s", "--status", help="planning|in_progress|blocked|completed")
    ] = None,
    limit: Annotated[int, typer.Option("-n", "--limit", help="Max results")] = 50,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
    all_projects: Annotated[
        bool, typer.Option("--all", "-A", help="Ignore context, list from all projects")
    ] = False,
) -> None:
    """List epics. Default: table output.

    Auto-scopes to current project context unless --all is specified.
    """
    # Auto-resolve project from context if not explicitly set
    effective_project = project
    if not project and not all_projects:
        effective_project = resolve_project_from_cwd()

    @run_async
    async def _list() -> None:
        client = get_client()

        try:
            response = await client.explore(
                mode="list",
                types=["epic"],
                status=status,
                project=effective_project,
                limit=limit,
            )

            entities = response.get("entities", [])

            # Client-side filters (when API doesn't filter)
            if status:
                entities = [e for e in entities if e.get("metadata", {}).get("status") == status]
            if effective_project:
                entities = [
                    e
                    for e in entities
                    if e.get("metadata", {}).get("project_id") == effective_project
                ]

            if json_out:
                print_json(entities)
                return

            # Table format
            if not entities:
                info("No epics found")
                return

            table = create_table("Epics", "ID", "Title", "Status", "Priority", "Progress")
            # ID, Status, Priority, Progress are fixed-width; Title gets the rest
            table.columns[0].no_wrap = True  # ID
            table.columns[2].no_wrap = True  # Status
            table.columns[3].no_wrap = True  # Priority
            table.columns[4].no_wrap = True  # Progress
            # Title column auto-sizes and can wrap if needed
            for e in entities:
                meta = e.get("metadata", {})
                total = meta.get("total_tasks", 0)
                completed = meta.get("completed_tasks", 0)
                progress_str = f"{completed}/{total}" if total > 0 else "-"
                table.add_row(
                    e.get("id", ""),
                    escape(e.get("name") or ""),  # Full title, no truncation
                    format_epic_status(meta.get("status", "planning")),
                    format_priority(meta.get("priority", "medium")),
                    progress_str,
                )

            console.print(table)
            console.print(f"\n[dim]Showing {len(entities)} epic(s)[/dim]")

        except SibylClientError as e:
            handle_client_error(e)

    _list()


@app.command("create")
def create_epic(
    title: Annotated[str, typer.Option("--title", "-n", help="Epic title (required)")],
    project: Annotated[
        str | None,
        typer.Option("--project", "-p", help="Project ID (auto-resolves from linked path)"),
    ] = None,
    description: Annotated[
        str | None, typer.Option("--description", "-d", help="Epic description")
    ] = None,
    priority: Annotated[
        str | None,
        typer.Option("--priority", help="Priority: critical, high, medium (if new), low, someday"),
    ] = None,
    assignee: Annotated[
        str | None, typer.Option("--assignee", "-a", help="Epic lead/owner")
    ] = None,
    tags: Annotated[
        str | None,
        typer.Option("--tags", help="Comma-separated tags, for browsing"),
    ] = None,
    sync: Annotated[
        bool,
        typer.Option("--sync", help="Wait for epic creation (slower but immediately available)"),
    ] = False,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Create a new epic in a project. Default: table output.

    Project is auto-resolved from linked directory if not specified.
    Use 'sibyl project link' to link a directory to a project.
    """
    # Auto-resolve project from linked path if not provided
    effective_project = project
    if not effective_project:
        effective_project = resolve_project_from_cwd()
    if not effective_project:
        error("No project specified and no linked project for current directory")
        notice("Either use --project/-p or link this directory: sibyl project link <project_id>")
        raise typer.Exit(1)

    @run_async
    async def _create() -> None:
        client = get_client()

        try:
            tag_list = [t.strip() for t in tags.split(",")] if tags else None
            assignee_list = [assignee] if assignee else None

            # Only what was asked for: the title can be an epic that exists,
            # and the server keeps what this leaves out.
            metadata: dict = {"project_id": effective_project}
            if priority:
                metadata["priority"] = priority
            if assignee_list:
                metadata["assignees"] = assignee_list
            if tag_list:
                metadata["tags"] = tag_list

            response = await client.create_entity(
                name=title,
                content=description or "",
                entity_type="epic",
                metadata=metadata,
                sync=sync,
            )

            if json_out:
                print_json_result(response, succeeded=bool(response.get("id")))
                return

            if response.get("id"):
                success(f"Epic created: {response['id']}")
                if assignee:
                    info(f"Lead: {escape(assignee)}")
            else:
                error("Failed to create epic")
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _create()


@app.command("update")
def update_epic(
    epic_id: Annotated[str, typer.Argument(help="Epic ID to update")],
    status: Annotated[
        str | None,
        typer.Option(
            "-s", "--status", help="Status: planning|in_progress|blocked|completed|archived"
        ),
    ] = None,
    priority: Annotated[
        str | None,
        typer.Option("-p", "--priority", help="Priority: critical|high|medium|low|someday"),
    ] = None,
    title: Annotated[str | None, typer.Option("--title", help="Epic title")] = None,
    assignee: Annotated[str | None, typer.Option("-a", "--assignee", help="Epic lead")] = None,
    tags: Annotated[
        str | None,
        typer.Option("--tags", help="Comma-separated tags, for browsing"),
    ] = None,
    learnings: Annotated[
        str | None, typer.Option("--learnings", "-l", help="What the epic taught you")
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Change an epic's status or fields."""

    @run_async
    async def _update() -> None:
        client = get_client()

        try:
            # Check we have something to update
            if not any([status, priority, title, assignee, tags, learnings]):
                error(
                    "No fields to update. Use --status, --priority, --title, --assignee, --tags "
                    "or --learnings"
                )
                raise typer.Exit(1)

            resolved_id = await _resolve_epic_id(client, epic_id)

            # Build update data - status/priority/assignees go in metadata
            updates: dict = {}
            metadata: dict = {}

            if status:
                metadata["status"] = status
            if priority:
                metadata["priority"] = priority
            if assignee:
                metadata["assignees"] = [assignee]
            if learnings:
                metadata["learnings"] = learnings

            # Top-level fields supported by EntityUpdate schema
            if title:
                updates["name"] = title
            if tags:
                updates["tags"] = [t.strip() for t in tags.split(",")]
            if metadata:
                updates["metadata"] = metadata

            response = await client.update_entity(resolved_id, **updates)

            if json_out:
                print_json_result(
                    response,
                    succeeded=bool(response.get("success") or response.get("id")),
                )
                return

            if response.get("success") or response.get("id"):
                success(f"Epic updated: {resolved_id}")
                info(f"Fields: {', '.join(updates.keys())}")
                print_warnings(response)
            else:
                error(
                    "Failed to update epic: "
                    f"{escape(str(response.get('message', 'Unknown error')))}"
                )
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _update()
