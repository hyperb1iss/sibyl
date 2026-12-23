"""Task management CLI commands.

Commands for the full task lifecycle: list, show, create, start, block,
unblock, review, complete, archive, update, and handing a task to another
person's agents with assign and unassign.

All commands communicate with the REST API to ensure proper event broadcasting.
All commands output table format by default. Use --json for JSON output.
"""

import shutil
import sys
from typing import Annotated, Any
from uuid import UUID

import typer
from rich.markup import escape

from sibyl_cli.client import SibylClientError, get_client
from sibyl_cli.common import (
    CORAL,
    ELECTRIC_PURPLE,
    NEON_CYAN,
    console,
    create_panel,
    create_table,
    err_console,
    error,
    format_priority,
    format_status,
    handle_client_error,
    info,
    notice,
    pagination_hint,
    print_json,
    print_json_result,
    print_mutation_receipt,
    resolve_content_input,
    run_async,
    success,
)
from sibyl_cli.config_store import resolve_project_from_cwd
from sibyl_cli.id_resolution import resolve_id_prefix
from sibyl_cli.net import detect_agent, detect_session
from sibyl_cli.web_links import net_url

# The search endpoint refuses more results than this in one page.
SEARCH_LIMIT_MAX = 50

app = typer.Typer(
    name="task",
    help="Create, find and finish tasks",
    no_args_is_help=True,
)


def _normalize_created_task_response(
    response: dict,
    *,
    title: str,
    project_id: str,
    description: str | None,
    priority: str,
    complexity: str,
    assignees: list[str] | None,
    epic_id: str | None,
    feature: str | None,
    tags: list[str] | None,
    technologies: list[str] | None,
    depends_on: list[str] | None,
) -> dict:
    payload = dict(response)
    task_id = payload.get("id") or payload.get("task_id")
    if task_id is not None:
        payload.setdefault("id", task_id)

    payload.setdefault("name", title)
    if description:
        payload.setdefault("description", description)

    metadata = payload.get("metadata")
    if not isinstance(metadata, dict):
        metadata = {}
    metadata.setdefault("project_id", project_id)
    metadata.setdefault("priority", priority)
    metadata.setdefault("complexity", complexity)
    metadata.setdefault("status", "todo")
    if assignees:
        metadata.setdefault("assignees", assignees)
    if epic_id:
        metadata.setdefault("epic_id", epic_id)
    if feature:
        metadata.setdefault("feature", feature)
    if tags:
        metadata.setdefault("tags", tags)
    if technologies:
        metadata.setdefault("technologies", technologies)
    if depends_on:
        metadata.setdefault("depends_on", depends_on)
    payload["metadata"] = metadata
    return payload


def _validate_task_id(task_id: str) -> str:
    """Validate that a task ID is already a full API ID.

    Args:
        task_id: The task ID to validate.

    Returns:
        The task ID unchanged.

    Raises:
        SibylClientError: If the ID format is invalid.
    """
    if task_id.startswith("task_"):
        if len(task_id) < 17:
            raise SibylClientError(
                f"Task ID too short: {task_id}. Full task ID required (17 chars).",
                status_code=400,
                detail=f"Full task ID required, got: {task_id}",
            )
        return task_id

    try:
        UUID(task_id)
    except ValueError as exc:
        raise SibylClientError(
            f"Invalid task ID format: {task_id}. Expected a full task_ ID or UUID.",
            status_code=400,
            detail=f"Invalid task ID: {task_id}",
        ) from exc

    return task_id


async def _resolve_task_id(client: Any, task_id: str) -> str:
    return await resolve_id_prefix(client, task_id, entity_type="task")


async def _resolve_epic_id(client: Any, epic: str | None) -> str | None:
    return await resolve_id_prefix(client, epic, entity_type="epic") if epic else None


def _archive_error_detail(result: dict) -> str:
    detail = result.get("message") or result.get("error") or "Unknown error"
    return str(detail)


def _archive_bulk_payload(results: list[dict], archived: int, failed: int) -> dict:
    failed_results = [result for result in results if not result.get("success")]
    return {
        "total": len(results),
        "archived": archived,
        "failed": failed,
        "failed_ids": [str(result.get("id", "")) for result in failed_results],
        "results": results,
    }


def _parse_csv_ids(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


def _apply_task_filters(
    entities: list[dict],
    status: str | None,
    priority: str | None,
    complexity: str | None,
    feature: str | None,
    tags: str | None,
    project: str | None,
    epic: str | None,
    no_epic: bool,
    assignee: str | None,
) -> list[dict]:
    """Apply client-side filters to task entities."""
    result = entities

    if status:
        # Support comma-separated statuses (e.g., "todo,doing")
        status_list = [s.strip() for s in status.split(",")]
        result = [e for e in result if e.get("metadata", {}).get("status") in status_list]

    if priority:
        # Support comma-separated priorities (e.g., "critical,high")
        priority_list = [p.strip().lower() for p in priority.split(",")]
        result = [
            e for e in result if e.get("metadata", {}).get("priority", "").lower() in priority_list
        ]

    if complexity:
        # Support comma-separated complexities (e.g., "simple,medium")
        complexity_list = [c.strip().lower() for c in complexity.split(",")]
        result = [
            e
            for e in result
            if e.get("metadata", {}).get("complexity", "").lower() in complexity_list
        ]

    if feature:
        result = [
            e
            for e in result
            if (e.get("metadata", {}).get("feature") or "").lower() == feature.lower()
        ]

    if tags:
        # Match if ANY tag matches
        tag_list = [t.strip().lower() for t in tags.split(",")]
        result = [
            e
            for e in result
            if any(t.lower() in tag_list for t in e.get("metadata", {}).get("tags", []))
        ]

    if project:
        result = [e for e in result if e.get("metadata", {}).get("project_id") == project]

    if epic:
        result = [e for e in result if e.get("metadata", {}).get("epic_id") == epic]

    if no_epic:
        result = [e for e in result if not e.get("metadata", {}).get("epic_id")]

    if assignee:
        result = [
            e
            for e in result
            if assignee.lower() in str(e.get("metadata", {}).get("assignees", [])).lower()
        ]

    return result


def _output_tasks_csv(entities: list[dict]) -> None:
    """Output tasks as CSV to stdout."""
    import csv
    import sys

    writer = csv.writer(sys.stdout)
    writer.writerow(["id", "title", "status", "priority", "project", "assignees"])
    for e in entities:
        meta = e.get("metadata", {})
        writer.writerow(
            [
                e.get("id", ""),
                e.get("name", ""),
                meta.get("status", ""),
                meta.get("priority", ""),
                meta.get("project_id", ""),
                ",".join(meta.get("assignees", [])),
            ]
        )


def _output_tasks_table(
    entities: list[dict],
    effective_offset: int,
    effective_limit: int,
    has_more: bool,
    total: int,
    wide: bool = False,
) -> None:
    """Output tasks as a formatted table."""
    if not entities:
        if has_more:
            # A page is one database window, and a window every row of
            # which was filtered is still a page with more behind it.
            next_page = (effective_offset // effective_limit) + 2
            info(f"No tasks on this page (--page {next_page} for more)")
        else:
            info("No tasks found")
        return

    table = create_table("Tasks", "ID", "Title", "Status", "Priority", "Assignees")
    use_wide = (
        wide
        or not sys.stdout.isatty()
        or shutil.get_terminal_size(fallback=(console.width, 24)).columns > 120
    )
    # ID, Status, Priority, Assignees are fixed-width; Title gets the rest
    table.columns[0].no_wrap = True  # ID
    table.columns[1].no_wrap = use_wide  # Title
    table.columns[1].overflow = "ignore" if use_wide else "fold"
    table.columns[2].no_wrap = True  # Status
    table.columns[3].no_wrap = True  # Priority
    table.columns[4].no_wrap = True  # Assignees

    for e in entities:
        meta = e.get("metadata", {})
        table.add_row(
            e.get("id", ""),
            escape(e.get("name") or ""),  # Full title, no truncation
            format_status(meta.get("status", "unknown")),
            format_priority(meta.get("priority", "medium")),
            escape(", ".join(meta.get("assignees", []))[:20]) or "-",
        )

    console.print(table)

    # Pagination info
    start = effective_offset + 1
    end = effective_offset + len(entities)
    if has_more:
        next_page = (effective_offset // effective_limit) + 2
        console.print(
            f"\n[dim]Showing {start}-{end} of {total}+ task(s) (--page {next_page} for more)[/dim]"
        )
    else:
        console.print(f"\n[dim]Showing {len(entities)} task(s)[/dim]")


ContentFileOption = Annotated[
    str | None, typer.Option("--content-file", help="Read the description from a file")
]


def _read_description(description: str | None, content_file: str | None) -> str | None:
    try:
        return resolve_content_input(
            description, content_file=content_file, read_stdin_when_missing=False
        )
    except ValueError as exc:
        error(escape(str(exc)))
        raise typer.Exit(1) from exc


@app.command("list")
def list_tasks(
    query: Annotated[
        str | None, typer.Option("-q", "--query", help="Search query (name/description)")
    ] = None,
    status: Annotated[
        str | None,
        typer.Option(
            "-s", "--status", help="Filter by status (comma-separated: todo,doing,blocked)"
        ),
    ] = None,
    priority: Annotated[
        str | None,
        typer.Option(
            "--priority",
            help="Filter by priority (comma-separated: critical,high,medium,low,someday)",
        ),
    ] = None,
    complexity: Annotated[
        str | None,
        typer.Option(
            "--complexity",
            help="Filter by complexity (comma-separated: trivial,simple,medium,complex,epic)",
        ),
    ] = None,
    feature: Annotated[
        str | None,
        typer.Option("-f", "--feature", help="Filter by feature area"),
    ] = None,
    tags: Annotated[
        str | None,
        typer.Option(
            "--tags",
            help="Browse by metadata tags (comma-separated, matches ANY)",
        ),
    ] = None,
    project: Annotated[str | None, typer.Option("-p", "--project", help="Project ID")] = None,
    epic: Annotated[
        str | None,
        typer.Option("-e", "--epic", help="Only tasks in this epic"),
    ] = None,
    no_epic: Annotated[
        bool, typer.Option("--no-epic", help="Filter for tasks without an epic")
    ] = False,
    assignee: Annotated[str | None, typer.Option("-a", "--assignee", help="Assignee")] = None,
    limit: Annotated[int, typer.Option("-n", "--limit", help="Max results (max: 200)")] = 50,
    offset: Annotated[int, typer.Option("--offset", help="Skip first N results")] = 0,
    page: Annotated[
        int | None, typer.Option("--page", help="Page number (1-based, uses limit)")
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
    csv_out: Annotated[bool, typer.Option("--csv", help="CSV output")] = False,
    all_projects: Annotated[
        bool, typer.Option("--all", "-A", help="Ignore context, list from all projects")
    ] = False,
    wide: Annotated[
        bool, typer.Option("--wide", help="Render a wide task table without title wrapping")
    ] = False,
) -> None:
    """List tasks with optional filters. Use -q for semantic search.

    Auto-scopes to current project context unless --all is specified.

    Pagination: Use --limit (max 200) and --offset, or --page for convenience.
    """
    fmt = "json" if json_out else ("csv" if csv_out else "table")

    # Clamp to what one request returns, so that --page starts where the last one ended
    effective_limit = min(limit, SEARCH_LIMIT_MAX if query else 200)

    # Calculate offset from page if provided
    effective_offset = offset
    if page is not None:
        if page < 1:
            error("--page must be >= 1")
            raise typer.Exit(1)
        effective_offset = (page - 1) * effective_limit

    # Auto-resolve project from context if not explicitly set
    # (an epic already names its project, which need not be this one)
    effective_project = project
    if not project and not all_projects and not epic:
        effective_project = resolve_project_from_cwd()

    @run_async
    async def _list() -> None:
        client = get_client()

        try:
            epic_id = await _resolve_epic_id(client, epic)
            # Use semantic search if query provided, otherwise use explore
            if query:
                response = await client.search(
                    query=query,
                    types=["task"],
                    project=effective_project,
                    limit=effective_limit,
                    offset=effective_offset,
                )
                # Search returns results directly
                entities = response.get("results", [])
                has_more = response.get("has_more", False)
                total = response.get("total", len(entities))
            else:
                # All filtering handled by backend (supports comma-separated values)
                api_status = status
                api_priority = priority
                api_complexity = complexity
                api_tags = tags

                response = await client.explore(
                    mode="list",
                    types=["task"],
                    status=api_status,
                    priority=api_priority,
                    complexity=api_complexity,
                    feature=feature,
                    tags=api_tags,
                    project=effective_project,
                    epic=epic_id,
                    no_epic=no_epic,
                    limit=effective_limit,
                    offset=effective_offset,
                )
                entities = response.get("entities", [])
                has_more = response.get("has_more", False)
                total = response.get("actual_total") or response.get("total", len(entities))

            # Client-side filters (needed for search, or when API doesn't filter)
            entities = _apply_task_filters(
                entities,
                status,
                priority,
                complexity,
                feature,
                tags,
                effective_project,
                epic_id,
                no_epic,
                assignee,
            )

            if fmt == "json":
                print_json(entities)
                pagination_hint(
                    effective_offset, len(entities), total, has_more, effective_limit, "task"
                )
            elif fmt == "csv":
                _output_tasks_csv(entities)
            else:
                _output_tasks_table(
                    entities, effective_offset, effective_limit, has_more, total, wide=wide
                )

        except SibylClientError as e:
            handle_client_error(e)

    _list()


def _display_task_panel(entity: dict) -> None:
    """Display a task entity as a rich panel with related entities."""
    meta = entity.get("metadata", {})
    lines = [
        f"[{ELECTRIC_PURPLE}]Title:[/{ELECTRIC_PURPLE}] {escape(str(entity.get('name', '')))}",
        f"[{ELECTRIC_PURPLE}]Status:[/{ELECTRIC_PURPLE}] {format_status(meta.get('status', 'unknown'))}",
        f"[{ELECTRIC_PURPLE}]Priority:[/{ELECTRIC_PURPLE}] {format_priority(meta.get('priority', 'medium'))}",
        "",
        f"[{NEON_CYAN}]Description:[/{NEON_CYAN}]",
        escape(entity.get("description") or "") or "[dim]No description[/dim]",
    ]

    if meta.get("project_id"):
        lines.insert(
            3,
            f"[{ELECTRIC_PURPLE}]Project:[/{ELECTRIC_PURPLE}] {meta['project_id']}",
        )

    if meta.get("assignees"):
        lines.insert(
            4,
            f"[{ELECTRIC_PURPLE}]Assignees:[/{ELECTRIC_PURPLE}] {escape(', '.join(meta['assignees']))}",
        )

    if meta.get("feature"):
        lines.append(f"\n[{CORAL}]Feature:[/{CORAL}] {escape(str(meta['feature']))}")

    if meta.get("branch_name"):
        lines.append(f"[{CORAL}]Branch:[/{CORAL}] {escape(str(meta['branch_name']))}")

    if meta.get("technologies"):
        lines.append(f"[{CORAL}]Tech:[/{CORAL}] {escape(', '.join(meta['technologies']))}")

    # Show related entities
    related_entities = entity.get("related", [])
    if related_entities:
        lines.append(f"\n[{NEON_CYAN}]Related:[/{NEON_CYAN}]")
        for rel in related_entities:
            direction = "→" if rel.get("direction") == "outgoing" else "←"
            lines.append(
                f"  [{CORAL}]{rel.get('relationship', '')}[/{CORAL}] {direction} "
                f"[{ELECTRIC_PURPLE}]{rel.get('entity_type', '')}[/{ELECTRIC_PURPLE}]: "
                f"{escape(str(rel.get('name', '')))} [{CORAL}]{rel.get('id', '')}[/{CORAL}]"
            )

    panel = create_panel("\n".join(lines), title=f"Task {entity.get('id', '')}")
    console.print(panel)


@app.command("show")
def show_task(
    task_id: Annotated[str, typer.Argument(help="Task ID or unambiguous prefix")],
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Show detailed task information with related context."""

    @run_async
    async def _show() -> None:
        client = get_client()

        try:
            resolved_id = await _resolve_task_id(client, task_id)

            entity = await client.get_entity(resolved_id)

            # JSON output (default)
            if json_out:
                print_json(entity)
                return

            _display_task_panel(entity)

        except SibylClientError as e:
            handle_client_error(e)

    _show()


@app.command("start")
def start_task(
    task_id: Annotated[str, typer.Argument(help="Task ID or unambiguous prefix to start")],
    assignee: Annotated[str | None, typer.Option("--assignee", "-a", help="Assignee name")] = None,
    expected_revision: Annotated[
        int | None,
        typer.Option(
            "--expected-revision", min=1, help="Fail if the task has changed since this revision"
        ),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Start working on a task (moves to 'doing' status)."""

    @run_async
    async def _start() -> None:
        client = get_client()

        try:
            resolved_id = await _resolve_task_id(client, task_id)

            revision_kwargs = (
                {"expected_revision": expected_revision} if expected_revision is not None else {}
            )
            response = await client.start_task(resolved_id, assignee, **revision_kwargs)

            if json_out:
                print_json_result(response, succeeded=bool(response.get("success")))
                return

            if response.get("success"):
                success(f"Task started: {task_id}")
                print_mutation_receipt(response)
                branch = response.get("data", {}).get("branch_name")
                if branch:
                    info(f"Branch: {escape(str(branch))}")
                # Fetch and display the task with full context
                entity = await client.get_entity(resolved_id)
                console.print()
                _display_task_panel(entity)
            else:
                error(
                    f"Failed to start task: {escape(str(response.get('message', 'Unknown error')))}"
                )
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _start()


@app.command("block")
def block_task(
    task_id: Annotated[str, typer.Argument(help="Task ID or unambiguous prefix to block")],
    reason: Annotated[str, typer.Option("--reason", "-r", help="Blocker reason (required)")],
    expected_revision: Annotated[
        int | None,
        typer.Option(
            "--expected-revision", min=1, help="Fail if the task has changed since this revision"
        ),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Mark a task as blocked with a reason."""

    @run_async
    async def _block() -> None:
        client = get_client()

        try:
            resolved_id = await _resolve_task_id(client, task_id)

            revision_kwargs = (
                {"expected_revision": expected_revision} if expected_revision is not None else {}
            )
            response = await client.block_task(resolved_id, reason, **revision_kwargs)

            if json_out:
                print_json_result(response, succeeded=bool(response.get("success")))
                return

            if response.get("success"):
                success(f"Task blocked: {task_id}")
                print_mutation_receipt(response)
            else:
                error(
                    f"Failed to block task: {escape(str(response.get('message', 'Unknown error')))}"
                )
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _block()


@app.command("unblock")
def unblock_task(
    task_id: Annotated[str, typer.Argument(help="Task ID or unambiguous prefix to unblock")],
    expected_revision: Annotated[
        int | None,
        typer.Option(
            "--expected-revision", min=1, help="Fail if the task has changed since this revision"
        ),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Resume a blocked task (moves back to 'doing')."""

    @run_async
    async def _unblock() -> None:
        client = get_client()

        try:
            resolved_id = await _resolve_task_id(client, task_id)

            revision_kwargs = (
                {"expected_revision": expected_revision} if expected_revision is not None else {}
            )
            response = await client.unblock_task(resolved_id, **revision_kwargs)

            if json_out:
                print_json_result(response, succeeded=bool(response.get("success")))
                return

            if response.get("success"):
                success(f"Task unblocked: {task_id}")
                print_mutation_receipt(response)
            else:
                error(
                    f"Failed to unblock task: {escape(str(response.get('message', 'Unknown error')))}"
                )
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _unblock()


@app.command("review")
def submit_review(
    task_id: Annotated[
        str,
        typer.Argument(help="Task ID or unambiguous prefix to submit for review"),
    ],
    pr_url: Annotated[str | None, typer.Option("--pr", help="Pull request URL")] = None,
    commits: Annotated[
        str | None, typer.Option("--commits", "-c", help="Comma-separated commit SHAs")
    ] = None,
    expected_revision: Annotated[
        int | None,
        typer.Option(
            "--expected-revision", min=1, help="Fail if the task has changed since this revision"
        ),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Submit a task for review."""

    @run_async
    async def _review() -> None:
        client = get_client()

        try:
            resolved_id = await _resolve_task_id(client, task_id)
            commit_list = [c.strip() for c in commits.split(",")] if commits else None

            revision_kwargs = (
                {"expected_revision": expected_revision} if expected_revision is not None else {}
            )
            response = await client.submit_review(
                resolved_id,
                pr_url,
                commit_list,
                **revision_kwargs,
            )

            if json_out:
                print_json_result(response, succeeded=bool(response.get("success")))
                return

            if response.get("success"):
                success(f"Task submitted for review: {task_id}")
                print_mutation_receipt(response)
            else:
                error(
                    f"Failed to submit for review: {escape(str(response.get('message', 'Unknown error')))}"
                )
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _review()


# `-h` was `--hours` here. Were it help, an old call would exit 0 without
# completing the task.
@app.command("complete", context_settings={"help_option_names": ["--help"]})
def complete_task(
    task_id: Annotated[str, typer.Argument(help="Task ID or unambiguous prefix to complete")],
    hours: Annotated[float | None, typer.Option("--hours", help="Hours spent")] = None,
    learnings: Annotated[
        str | None,
        typer.Option("--learnings", "-l", "--note", help="What you learned; saved as a memory"),
    ] = None,
    learnings_file: Annotated[
        str | None,
        typer.Option("--learnings-file", help="Read learnings from file"),
    ] = None,
    cited: Annotated[
        str | None,
        typer.Option("--cited", help="Comma-separated IDs of memories you used"),
    ] = None,
    expected_revision: Annotated[
        int | None,
        typer.Option(
            "--expected-revision", min=1, help="Fail if the task has changed since this revision"
        ),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Complete a task and optionally capture learnings."""

    @run_async
    async def _complete() -> None:
        client = get_client()

        try:
            resolved_learnings = resolve_content_input(
                learnings,
                content_file=learnings_file,
            )
            resolved_learnings = (resolved_learnings or "").strip() or None
            resolved_id = await _resolve_task_id(client, task_id)
            cited_ids = _parse_csv_ids(cited)
            completion_kwargs: dict[str, Any] = {}
            if cited_ids:
                completion_kwargs["cited_ids"] = cited_ids
            if expected_revision is not None:
                completion_kwargs["expected_revision"] = expected_revision

            response = await client.complete_task(
                resolved_id,
                hours,
                resolved_learnings,
                **completion_kwargs,
            )

            if json_out:
                print_json_result(response, succeeded=bool(response.get("success")))
                return

            if response.get("success"):
                success(f"Task completed: {task_id}")
                print_mutation_receipt(response)
                if resolved_learnings:
                    info("Task learning capture queued")
                citation_usage = response.get("data", {}).get("citation_usage", {})
                if citation_usage:
                    info(
                        "Citations recorded: "
                        f"{citation_usage.get('stamped_count', 0)}/"
                        f"{citation_usage.get('cited_count', len(cited_ids))}"
                    )
            else:
                error(
                    f"Failed to complete task: {escape(str(response.get('message', 'Unknown error')))}"
                )
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)
        except ValueError as e:
            error(str(e))
            raise typer.Exit(code=1) from e

    _complete()


@app.command("archive")
def archive_task(
    task_id: Annotated[str | None, typer.Argument(help="Task ID to archive")] = None,
    reason: Annotated[str | None, typer.Option("--reason", "-r", help="Archive reason")] = None,
    expected_revision: Annotated[
        int | None,
        typer.Option(
            "--expected-revision", min=1, help="Fail if the task has changed since this revision"
        ),
    ] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation")] = False,
    stdin: Annotated[
        bool, typer.Option("--stdin", help="Read task IDs from stdin (one per line)")
    ] = False,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Archive task(s). Supports --stdin for bulk operations.

    Examples:
        sibyl task archive task_xxx --yes
        sibyl task list -s todo -q "test" | jq -r '.[].id' | sibyl task archive --stdin --yes
    """
    import sys

    # Collect task IDs
    task_ids: list[str] = []

    if stdin:
        # Read from stdin
        for line in sys.stdin:
            line = line.strip()
            if line:
                task_ids.append(line)
        if not task_ids:
            error("No task IDs found on stdin")
            raise typer.Exit(1)
    elif task_id:
        task_ids = [task_id]
    else:
        error("Either task_id argument or --stdin is required")
        raise typer.Exit(1)

    # Require --yes for bulk operations (safety for multi-task archive)
    if len(task_ids) > 1 and not yes:
        error(f"Bulk archive requires --yes flag (found {len(task_ids)} tasks)")
        raise typer.Exit(1)
    if len(task_ids) > 1 and expected_revision is not None:
        error("--expected-revision requires a single task")
        raise typer.Exit(1)

    @run_async
    async def _archive() -> None:
        client = get_client()
        results: list[dict] = []
        archived = 0
        failed = 0

        for tid in task_ids:
            try:
                resolved_id = await _resolve_task_id(client, tid)
                revision_kwargs = (
                    {"expected_revision": expected_revision}
                    if expected_revision is not None
                    else {}
                )
                response = await client.archive_task(resolved_id, reason, **revision_kwargs)
                results.append({"id": resolved_id, **response})
                if response.get("success"):
                    archived += 1
                else:
                    failed += 1
            except SibylClientError as e:
                results.append({"id": tid, "success": False, "error": str(e)})
                failed += 1

        if json_out:
            print_json(
                _archive_bulk_payload(results, archived, failed) if len(results) > 1 else results[0]
            )
            if failed:
                raise typer.Exit(1)
            return

        # Table output
        if len(task_ids) == 1:
            if results[0].get("success"):
                success(f"Task archived: {results[0]['id']}")
                print_mutation_receipt(results[0])
            else:
                error(f"Failed: {escape(_archive_error_detail(results[0]))}")
        else:
            success(f"Archived {archived} task(s)")
            if failed:
                error(f"Failed: {failed} task(s)")
                failed_results = [result for result in results if not result.get("success")]
                for result in failed_results:
                    detail = escape(_archive_error_detail(result))
                    err_console.print(f"  [{CORAL}]{result['id']}[/{CORAL}] {detail}")

        if failed:
            raise typer.Exit(1)

    _archive()


@app.command("create")
def create_task(
    title: Annotated[str, typer.Option("--title", help="Task title (required)")],
    project: Annotated[
        str | None,
        typer.Option("--project", "-p", help="Project ID (auto-resolves from linked path)"),
    ] = None,
    description: Annotated[
        str | None,
        typer.Option("--description", "-d", help="Task description, or '-' to read stdin"),
    ] = None,
    content_file: ContentFileOption = None,
    priority: Annotated[
        str, typer.Option("--priority", help="Priority: critical, high, medium, low, someday")
    ] = "medium",
    complexity: Annotated[
        str, typer.Option("--complexity", help="Complexity: trivial, simple, medium, complex, epic")
    ] = "medium",
    assignee: Annotated[
        str | None, typer.Option("--assignee", "-a", help="Initial assignee")
    ] = None,
    epic: Annotated[
        str | None,
        typer.Option(
            "--epic",
            "-e",
            help="Epic ID to group under",
        ),
    ] = None,
    feature: Annotated[str | None, typer.Option("--feature", "-f", help="Feature area")] = None,
    tags: Annotated[
        str | None,
        typer.Option("--tags", help="Comma-separated tags, for browsing"),
    ] = None,
    technologies: Annotated[
        str | None, typer.Option("--tech", help="Comma-separated technologies")
    ] = None,
    depends_on: Annotated[
        str | None, typer.Option("--depends-on", help="Comma-separated task IDs this depends on")
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Create a new task in a project.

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
    description = _read_description(description, content_file)

    @run_async
    async def _create() -> None:
        client = get_client()

        try:
            tech_list = [t.strip() for t in technologies.split(",")] if technologies else None
            tag_list = [t.strip() for t in tags.split(",")] if tags else None
            assignee_list = [assignee] if assignee else None
            dep_list = [d.strip() for d in depends_on.split(",")] if depends_on else None
            epic_id = await _resolve_epic_id(client, epic)

            response = await client.create_task(
                title=title,
                project_id=effective_project,
                description=description,
                priority=priority,
                complexity=complexity,
                assignees=assignee_list,
                epic_id=epic_id,
                feature=feature,
                tags=tag_list,
                technologies=tech_list,
                depends_on=dep_list,
            )
            normalized_response = _normalize_created_task_response(
                response,
                title=title,
                project_id=effective_project,
                description=description,
                priority=priority,
                complexity=complexity,
                assignees=assignee_list,
                epic_id=epic_id,
                feature=feature,
                tags=tag_list,
                technologies=tech_list,
                depends_on=dep_list,
            )

            if json_out:
                print_json_result(
                    normalized_response,
                    succeeded=bool(response.get("success") or normalized_response.get("id")),
                )
                return

            task_id = normalized_response.get("id")
            if response.get("success") or task_id:
                success(f"Task created: {task_id}")
                print_mutation_receipt(response)
                if assignee:
                    info(f"Assigned to: {escape(assignee)}")
                if dep_list:
                    info(f"Dependencies: {', '.join(dep_list)}")
            else:
                error(
                    f"Failed to create task: {escape(str(response.get('message', 'Unknown error')))}"
                )
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _create()


@app.command("update")
def update_task(
    task_id: Annotated[str, typer.Argument(help="Task ID to update")],
    status: Annotated[
        str | None, typer.Option("-s", "--status", help="Status: todo|doing|blocked|review|done")
    ] = None,
    priority: Annotated[
        str | None,
        typer.Option("--priority", help="Priority: critical|high|medium|low|someday"),
    ] = None,
    complexity: Annotated[
        str | None,
        typer.Option("--complexity", help="Complexity: trivial|simple|medium|complex|epic"),
    ] = None,
    title: Annotated[str | None, typer.Option("--title", help="Task title")] = None,
    description: Annotated[
        str | None,
        typer.Option("--description", "-d", help="Task description, or '-' to read stdin"),
    ] = None,
    content_file: ContentFileOption = None,
    assignee: Annotated[str | None, typer.Option("-a", "--assignee", help="Assignee")] = None,
    epic: Annotated[str | None, typer.Option("-e", "--epic", help="Epic ID to group under")] = None,
    feature: Annotated[str | None, typer.Option("-f", "--feature", help="Feature area")] = None,
    tags: Annotated[
        str | None,
        typer.Option(
            "--tags",
            help="Comma-separated tags, for browsing (replaces existing)",
        ),
    ] = None,
    technologies: Annotated[
        str | None, typer.Option("--tech", help="Comma-separated technologies (replaces existing)")
    ] = None,
    add_dep: Annotated[
        str | None,
        typer.Option("--add-dep", help="Comma-separated task IDs to add as dependencies"),
    ] = None,
    remove_dep: Annotated[
        str | None,
        typer.Option("--remove-dep", help="Comma-separated task IDs to remove as dependencies"),
    ] = None,
    expected_revision: Annotated[
        int | None,
        typer.Option(
            "--expected-revision", min=1, help="Fail if the task has changed since this revision"
        ),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Update task fields directly."""
    description = _read_description(description, content_file)

    @run_async
    async def _update() -> None:
        client = get_client()

        try:
            # Check we have something to update
            if not any(
                [
                    status,
                    priority,
                    complexity,
                    title,
                    description,
                    assignee,
                    epic,
                    feature,
                    tags,
                    technologies,
                    add_dep,
                    remove_dep,
                ]
            ):
                error(
                    "No fields to update. Use --status, --priority, --complexity, --title, "
                    "--description, --assignee, --epic, --feature, --tags, --tech, "
                    "--add-dep, or --remove-dep"
                )
                raise typer.Exit(1)

            resolved_id = await _resolve_task_id(client, task_id)
            epic_id = await _resolve_epic_id(client, epic)
            assignees = [assignee] if assignee else None
            tag_list = [t.strip() for t in tags.split(",")] if tags else None
            tech_list = [t.strip() for t in technologies.split(",")] if technologies else None
            add_dep_list = [d.strip() for d in add_dep.split(",")] if add_dep else None
            remove_dep_list = [d.strip() for d in remove_dep.split(",")] if remove_dep else None

            revision_kwargs = (
                {"expected_revision": expected_revision} if expected_revision is not None else {}
            )
            response = await client.update_task(
                task_id=resolved_id,
                status=status,
                priority=priority,
                complexity=complexity,
                title=title,
                description=description,
                assignees=assignees,
                epic_id=epic_id,
                feature=feature,
                tags=tag_list,
                technologies=tech_list,
                add_depends_on=add_dep_list,
                remove_depends_on=remove_dep_list,
                **revision_kwargs,
            )

            if json_out:
                print_json_result(response, succeeded=bool(response.get("success")))
                return

            if response.get("success"):
                success(f"Task updated: {resolved_id}")
                print_mutation_receipt(response)
                info(f"Fields: {', '.join(response.get('data', {}).keys())}")
            else:
                error(
                    f"Failed to update task: {escape(str(response.get('message', 'Unknown error')))}"
                )
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _update()


# =============================================================================
# Task Notes Commands
# =============================================================================


def _handoff_url(client: Any, response: dict[str, Any], channel: str) -> str:
    message = response.get("message")
    message = message if isinstance(message, dict) else {}
    thread = message.get("thread")
    return net_url(
        client.base_url,
        str(message.get("channel") or channel.strip().lower()),
        str(thread) if thread else None,
    )


def _handoff_line(response: dict[str, Any]) -> str | None:
    message = response.get("message")
    if not isinstance(message, dict):
        return None
    where = escape(str(message.get("channel") or ""))
    if thread := message.get("thread"):
        where += f" {escape(str(thread))}"
    return f"Posted {escape(str(message.get('id') or 'unknown'))} to {where}"


@app.command("assign")
def assign_task(
    task_id: Annotated[str, typer.Argument(help="Task ID or unambiguous prefix")],
    to: Annotated[
        str, typer.Argument(help="Channel to hand it to, normally a person's agent inbox: @ada")
    ],
    message: Annotated[
        str | None, typer.Option("--message", "-m", help="Note for whoever picks it up")
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Hand a task to another person's agents.

    Adds the channel to the task's assignees and posts the handoff there on
    thread task:<id>, pinned to the task's project, so the conversation about
    it is distilled into that project's memory. Assigning again leaves the
    assignees alone and posts the handoff again, with the new note.

    Examples:
        sibyl task assign task_abc @ada
        sibyl task assign task_abc @ada -m "Fixture fix is on the branch; needs the migration"
    """

    @run_async
    async def _assign() -> None:
        client = get_client()
        try:
            resolved_id = await _resolve_task_id(client, task_id)
            response = await client.assign_task(
                resolved_id,
                to,
                note=message,
                agent=detect_agent(),
                session=detect_session(),
            )
            url = _handoff_url(client, response, to)
            if json_out:
                print_json({**response, "web_url": url})
                return
            channel = escape(to.strip().lower())
            if response.get("changed"):
                success(f"Assigned {escape(resolved_id)} to {channel}")
            else:
                info(f"{channel} was already assigned; posted the handoff again")
            if line := _handoff_line(response):
                console.print(f"  [dim]{line}[/dim]")
                console.print(f"  [dim]{escape(url)}[/dim]", highlight=False)
            print_mutation_receipt(response)
        except SibylClientError as e:
            handle_client_error(e)

    _assign()


@app.command("unassign")
def unassign_task(
    task_id: Annotated[str, typer.Argument(help="Task ID or unambiguous prefix")],
    assignee: Annotated[str, typer.Argument(help="Channel to take off the task, such as @ada")],
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Take a channel off a task and post a one-line notice on its task:<id> thread.

    Examples:
        sibyl task unassign task_abc @ada
    """

    @run_async
    async def _unassign() -> None:
        client = get_client()
        try:
            resolved_id = await _resolve_task_id(client, task_id)
            response = await client.unassign_task(
                resolved_id, assignee, agent=detect_agent(), session=detect_session()
            )
            url = _handoff_url(client, response, assignee)
            if json_out:
                print_json({**response, "web_url": url})
                return
            channel = escape(assignee.strip().lower())
            if not response.get("changed"):
                info(f"{channel} was not assigned to {escape(resolved_id)}; nothing posted")
                return
            success(f"Unassigned {channel} from {escape(resolved_id)}")
            if line := _handoff_line(response):
                console.print(f"  [dim]{line}[/dim]")
                console.print(f"  [dim]{escape(url)}[/dim]", highlight=False)
            print_mutation_receipt(response)
        except SibylClientError as e:
            handle_client_error(e)

    _unassign()


@app.command("note")
def add_note(
    task_id: Annotated[str, typer.Argument(help="Task ID or unambiguous prefix")],
    content: Annotated[str | None, typer.Argument(help="Note content or '-' for stdin")] = None,
    content_file: Annotated[
        str | None,
        typer.Option("--content-file", help="Read note content from file"),
    ] = None,
    assistant: Annotated[
        bool,
        typer.Option(
            "--assistant",
            "--agent",
            help="Mark as assistant-authored (default: user)",
        ),
    ] = False,
    author: Annotated[
        str | None, typer.Option("--author", "-a", help="Author name/identifier")
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Add a note to a task.

    Examples:
        sibyl task note task_abc "Found the root cause"
        sibyl task note task_abc "Implementing fix" --assistant --author claude
    """

    @run_async
    async def _note() -> None:
        client = get_client()

        try:
            resolved_content = (
                resolve_content_input(
                    content,
                    content_file=content_file,
                )
                or ""
            ).strip()
            if not resolved_content:
                error("Provide note content as an argument, via stdin, or with --content-file.")
                raise typer.Exit(code=1)
            resolved_id = await _resolve_task_id(client, task_id)
            author_type = "agent" if assistant else "user"
            author_name = author or ""

            response = await client.create_note(
                resolved_id, resolved_content, author_type, author_name
            )

            if json_out:
                print_json_result(
                    response,
                    succeeded=bool(response.get("id") or response.get("success")),
                )
                return

            if response.get("id"):
                success(f"Note added: {response['id']}")
                print_mutation_receipt(response)
            elif response.get("success"):
                success(f"Note added to task: {resolved_id}")
            else:
                error("Failed to add note")
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)
        except ValueError as e:
            error(str(e))
            raise typer.Exit(code=1) from e

    _note()


@app.command("notes")
def list_notes(
    task_id: Annotated[str, typer.Argument(help="Task ID or unambiguous prefix")],
    limit: Annotated[int, typer.Option("-n", "--limit", help="Max results")] = 20,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """List notes for a task.

    Example:
        sibyl task notes task_abc
    """

    @run_async
    async def _notes() -> None:
        client = get_client()

        try:
            resolved_id = await _resolve_task_id(client, task_id)

            response = await client.list_notes(resolved_id, limit)
            notes = response.get("notes", [])

            if json_out:
                print_json(notes)
                return

            if not notes:
                info("No notes for this task")
                return

            # Display notes in a readable format
            for note in notes:
                author_type = note.get("author_type", "user")
                author_name = note.get("author_name", "")
                created_at = note.get("created_at", "")[:19].replace("T", " ")

                # Icon based on author type
                icon = "🤖" if author_type == "agent" else "👤"
                author_display = f"{icon} {escape(str(author_name))}" if author_name else icon

                # Color based on author type
                color = NEON_CYAN if author_type == "agent" else ELECTRIC_PURPLE

                console.print(f"[{color}]{author_display}[/{color}] [dim]{created_at}[/dim]")
                console.print(f"  {escape(str(note.get('content', '')))}\n")

            console.print(f"[dim]{len(notes)} note(s)[/dim]")

        except SibylClientError as e:
            handle_client_error(e)

    _notes()
