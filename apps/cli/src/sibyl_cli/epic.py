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
    CORAL,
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


def _format_task_line(task: dict, include_id: bool = True) -> str:
    """Format a single task line with priority marker and full details."""
    meta = task.get("metadata", {})
    priority = meta.get("priority", "medium")
    task_id = task.get("id", "")
    name = escape(str(task.get("name", "")))

    priority_marker = {
        "critical": "[#ff6363]●[/#ff6363]",
        "high": f"[{CORAL}]●[/{CORAL}]",
        "medium": f"[{ELECTRIC_PURPLE}]○[/{ELECTRIC_PURPLE}]",
        "low": "[dim]○[/dim]",
        "someday": "[dim]·[/dim]",
    }.get(priority, "○")

    if include_id:
        return f"  {priority_marker} [{NEON_CYAN}]{task_id}[/{NEON_CYAN}]  {name}"
    return f"  {priority_marker} {name}"


@app.command("show")
def show_epic(
    epic_id: Annotated[str, typer.Argument(help="Epic ID or unambiguous prefix")],
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Show an epic with its tasks and related entities."""

    @run_async
    async def _show() -> None:
        client = get_client()

        try:
            resolved_id = await _resolve_epic_id(client, epic_id)
            entity = await client.get_entity(resolved_id)

            if json_out:
                print_json(entity)
                return

            meta = entity.get("metadata", {})
            total = meta.get("total_tasks", 0)
            completed = meta.get("completed_tasks", 0)
            pct = round((completed / total * 100) if total > 0 else 0, 1)

            # ══════════════════════════════════════════════════════════════════
            # HEADER
            # ══════════════════════════════════════════════════════════════════
            console.print()
            console.print(
                f"[bold {ELECTRIC_PURPLE}]═══ Epic: {escape(str(entity.get('name', '')))} ═══[/bold {ELECTRIC_PURPLE}]"
            )
            console.print()
            console.print(f"[{NEON_CYAN}]ID:[/{NEON_CYAN}]       {resolved_id}")
            console.print(
                f"[{NEON_CYAN}]Status:[/{NEON_CYAN}]   {format_epic_status(meta.get('status', 'planning'))}"
            )
            console.print(
                f"[{NEON_CYAN}]Priority:[/{NEON_CYAN}] {format_priority(meta.get('priority', 'medium'))}"
            )
            console.print(
                f"[{NEON_CYAN}]Progress:[/{NEON_CYAN}] {completed}/{total} tasks ({pct}%)"
            )

            if meta.get("project_id"):
                console.print(f"[{NEON_CYAN}]Project:[/{NEON_CYAN}]  {meta['project_id']}")

            if meta.get("assignees"):
                console.print(
                    f"[{NEON_CYAN}]Leads:[/{NEON_CYAN}]    {escape(', '.join(meta['assignees']))}"
                )

            if meta.get("tags"):
                console.print(
                    f"[{NEON_CYAN}]Tags:[/{NEON_CYAN}]     {escape(', '.join(meta['tags']))}"
                )

            # Description
            console.print()
            description = entity.get("description")
            desc = escape(description) if description else "[dim]No description[/dim]"
            console.print(f"[{CORAL}]Description:[/{CORAL}]")
            console.print(f"  {desc}")

            if meta.get("learnings"):
                console.print()
                console.print(f"[{CORAL}]Learnings:[/{CORAL}]")
                console.print(f"  {escape(str(meta['learnings']))}")

            # ══════════════════════════════════════════════════════════════════
            # TASKS - Full list with IDs
            # ══════════════════════════════════════════════════════════════════
            tasks_response = await client.explore(
                mode="list",
                types=["task"],
                epic=resolved_id,
                limit=200,
            )
            tasks = tasks_response.get("entities", [])

            if tasks:
                # Group by status
                by_status: dict[str, list] = {}
                for t in tasks:
                    t_status = t.get("metadata", {}).get("status", "todo")
                    if t_status not in by_status:
                        by_status[t_status] = []
                    by_status[t_status].append(t)

                # Sort each group by priority
                priority_order = {"critical": 0, "high": 1, "medium": 2, "low": 3, "someday": 4}
                for status_tasks in by_status.values():
                    status_tasks.sort(
                        key=lambda t: priority_order.get(
                            t.get("metadata", {}).get("priority", "medium"), 2
                        )
                    )

                # Status display order and labels
                status_order = ["doing", "blocked", "review", "todo", "done", "archived"]
                status_labels = {
                    "doing": f"[bold {ELECTRIC_PURPLE}]🔨 IN PROGRESS[/bold {ELECTRIC_PURPLE}]",
                    "blocked": "[bold #ff6363]🚫 BLOCKED[/bold #ff6363]",
                    "review": f"[bold {CORAL}]👀 IN REVIEW[/bold {CORAL}]",
                    "todo": f"[bold {NEON_CYAN}]📝 TODO[/bold {NEON_CYAN}]",
                    "done": "[bold #50fa7b]✅ DONE[/bold #50fa7b]",
                    "archived": "[dim]📦 ARCHIVED[/dim]",
                }

                console.print()
                console.print(
                    f"[bold {ELECTRIC_PURPLE}]═══ Tasks ({len(tasks)} total) ═══[/bold {ELECTRIC_PURPLE}]"
                )

                for status in status_order:
                    task_list = by_status.get(status, [])
                    if not task_list:
                        continue

                    console.print()
                    console.print(f"{status_labels.get(status, status)} ({len(task_list)})")

                    # Show all tasks - NO TRUNCATION
                    for t in task_list:
                        console.print(_format_task_line(t))

            # ══════════════════════════════════════════════════════════════════
            # RELATED KNOWLEDGE - Patterns, rules, and learnings from the graph
            # ══════════════════════════════════════════════════════════════════
            try:
                related_response = await client.explore(
                    mode="related",
                    entity_id=resolved_id,
                    depth=2,  # Go deeper to find meaningful connections
                    limit=100,
                )
                related = related_response.get("entities", [])

                # Only show entities with our typed ID prefixes (skip untyped bare-UUID nodes)
                # Also filter out noise: episodes, tasks (already shown), projects, the epic itself
                valid_prefixes = ("pattern_", "rule_", "document_", "source_", "template_", "tool_")
                task_ids = {t.get("id") for t in tasks}
                project_id = meta.get("project_id")

                filtered = []
                for r in related:
                    r_id = r.get("id", "")
                    r_type = r.get("type", "")

                    # Skip if no valid prefix (untyped archive entities carry bare UUIDs)
                    if not any(r_id.startswith(p) for p in valid_prefixes):
                        continue

                    # Skip tasks, episodes, projects, epics, and self
                    if r_type in ("task", "episode", "project", "epic"):
                        continue
                    if r_id == resolved_id or r_id in task_ids:
                        continue

                    # If we have project context, prefer same-project entities
                    # (but still show others - they might be cross-project patterns)
                    r_project = r.get("metadata", {}).get("project_id")
                    r["_same_project"] = r_project == project_id if project_id else True

                    filtered.append(r)

                # Sort: same-project first, then by type
                filtered.sort(key=lambda r: (not r.get("_same_project", True), r.get("type", "")))

                if filtered:
                    console.print()
                    console.print(
                        f"[bold {ELECTRIC_PURPLE}]═══ Related Knowledge ═══[/bold {ELECTRIC_PURPLE}]"
                    )

                    # Group by type
                    by_type: dict[str, list] = {}
                    for r in filtered:
                        r_type = r.get("type", "unknown")
                        if r_type not in by_type:
                            by_type[r_type] = []
                        by_type[r_type].append(r)

                    # Display order: patterns and rules first (most actionable)
                    type_order = ["pattern", "rule", "template", "tool", "document", "source"]
                    for r_type in type_order:
                        entities = by_type.get(r_type, [])
                        if not entities:
                            continue

                        console.print()
                        type_label = r_type.upper() + ("S" if len(entities) > 1 else "")
                        console.print(f"[{CORAL}]{type_label}[/{CORAL}]")

                        for e in entities[:10]:  # Cap at 10 per type
                            e_id = e.get("id", "")
                            e_name = escape(str(e.get("name", "")))
                            # Show cross-project indicator if relevant
                            cross_proj = (
                                ""
                                if e.get("_same_project", True)
                                else " [dim](other project)[/dim]"
                            )
                            console.print(
                                f"  [{NEON_CYAN}]{e_id}[/{NEON_CYAN}]  {e_name}{cross_proj}"
                            )

                        if len(entities) > 10:
                            console.print(f"  [dim]... and {len(entities) - 10} more[/dim]")

            except Exception:
                # Related lookup failed - not critical
                pass

            console.print()

        except SibylClientError as e:
            handle_client_error(e)

    _show()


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
        str, typer.Option("--priority", help="Priority: critical, high, medium, low, someday")
    ] = "medium",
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

            # Build metadata
            metadata: dict = {
                "project_id": effective_project,
                "priority": priority,
                "status": "planning",
            }
            if assignee_list:
                metadata["assignees"] = assignee_list
            if tag_list:
                metadata["tags"] = tag_list

            response = await client.create_entity(
                name=title,
                content=description or title,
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


@app.command("start")
def start_epic(
    epic_id: Annotated[str, typer.Argument(help="Epic ID or unambiguous prefix to start")],
    assignee: Annotated[str | None, typer.Option("--assignee", "-a", help="Epic lead")] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Start an epic (status 'in_progress')."""

    @run_async
    async def _start() -> None:
        client = get_client()

        try:
            resolved_id = await _resolve_epic_id(client, epic_id)

            # Build update data - status/assignees go in metadata
            metadata: dict = {"status": "in_progress"}
            if assignee:
                metadata["assignees"] = [assignee]

            response = await client.update_entity(resolved_id, metadata=metadata)

            if json_out:
                print_json_result(
                    response,
                    succeeded=bool(response.get("success") or response.get("id")),
                )
                return

            if response.get("success") or response.get("id"):
                success(f"Epic started: {epic_id}")
            else:
                error(
                    f"Failed to start epic: {escape(str(response.get('message', 'Unknown error')))}"
                )
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _start()


@app.command("complete")
def complete_epic(
    epic_id: Annotated[str, typer.Argument(help="Epic ID or unambiguous prefix to complete")],
    learnings: Annotated[
        str | None, typer.Option("--learnings", "-l", help="Key learnings from the epic")
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Complete an epic."""

    @run_async
    async def _complete() -> None:
        client = get_client()

        try:
            resolved_id = await _resolve_epic_id(client, epic_id)

            # Build update data - status/learnings go in metadata
            metadata: dict = {"status": "completed"}
            if learnings:
                metadata["learnings"] = learnings

            response = await client.update_entity(resolved_id, metadata=metadata)

            if json_out:
                print_json_result(
                    response,
                    succeeded=bool(response.get("success") or response.get("id")),
                )
                return

            if response.get("success") or response.get("id"):
                success(f"Epic completed: {epic_id}")
                if learnings:
                    info("Learnings captured")
            else:
                error(
                    "Failed to complete epic: "
                    f"{escape(str(response.get('message', 'Unknown error')))}"
                )
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _complete()


@app.command("archive")
def archive_epic(
    epic_id: Annotated[str, typer.Argument(help="Epic ID to archive")],
    reason: Annotated[str | None, typer.Option("--reason", "-r", help="Archive reason")] = None,
    _yes: Annotated[bool, typer.Option("--yes", "-y", hidden=True)] = False,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Archive an epic."""

    @run_async
    async def _archive() -> None:
        client = get_client()

        try:
            resolved_id = await _resolve_epic_id(client, epic_id)

            # Build update data - status/learnings go in metadata
            metadata: dict = {"status": "archived"}
            if reason:
                metadata["learnings"] = f"Archived: {reason}"

            response = await client.update_entity(resolved_id, metadata=metadata)

            if json_out:
                print_json_result(
                    response,
                    succeeded=bool(response.get("success") or response.get("id")),
                )
                return

            if response.get("success") or response.get("id"):
                success(f"Epic archived: {resolved_id}")
            else:
                error(
                    "Failed to archive epic: "
                    f"{escape(str(response.get('message', 'Unknown error')))}"
                )
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _archive()


@app.command("update")
def update_epic(
    epic_id: Annotated[str, typer.Argument(help="Epic ID to update")],
    status: Annotated[
        str | None,
        typer.Option("-s", "--status", help="Status: planning|in_progress|blocked|completed"),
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
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Change an epic's fields."""

    @run_async
    async def _update() -> None:
        client = get_client()

        try:
            # Check we have something to update
            if not any([status, priority, title, assignee, tags]):
                error(
                    "No fields to update. Use --status, --priority, --title, --assignee, or --tags"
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
            else:
                error(
                    "Failed to update epic: "
                    f"{escape(str(response.get('message', 'Unknown error')))}"
                )
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _update()
