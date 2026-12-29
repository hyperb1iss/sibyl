"""Entity CRUD CLI commands.

Generic commands for all entity types: list, show, create, update, delete, related.
All commands communicate with the REST API to ensure proper event broadcasting.
"""

from typing import Annotated, cast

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
    error,
    handle_client_error,
    info,
    notice,
    print_json,
    run_async,
    success,
    truncate,
)
from sibyl_cli.memory_display import RAW_MEMORY_REFERENCE_PREFIX, format_memory_preview
from sibyl_core.models.entities import EntityType

app = typer.Typer(
    name="entity",
    help="List, delete and trace graph entities",
    no_args_is_help=True,
)

# Valid entity types - derived from canonical EntityType enum
ENTITY_TYPES = [e.value for e in EntityType]


# What a reader acts on. The rest of an entity's metadata is bookkeeping, which
# --json still carries.
_DETAIL_FIELDS = (
    ("Status", "status"),
    ("Tasks", "task_summary"),
    ("Priority", "priority"),
    ("Project", "project_id"),
    ("Epic", "epic_id"),
    ("Assignees", "assignees"),
    ("Feature", "feature"),
    ("Branch", "branch_name"),
    ("New memories", "default_scope"),
    ("Scope", "memory_scope"),
    ("Basis", "basis"),
    ("State", "lifecycle_state"),
    ("Revision", "raw_revision"),
    ("Expires", "expires_at"),
    ("Superseded by", "superseded_by_raw_memory_id"),
    ("Distilled from", "raw_source_ids"),
)


def _detail_lines(entity: dict[str, object]) -> list[str]:
    metadata = cast("dict[str, object]", entity.get("metadata") or {})
    metadata = {**metadata, "task_summary": _task_summary(metadata)}
    fields = [(label, metadata.get(key)) for label, key in _DETAIL_FIELDS]
    fields += [("Tags", entity.get("tags")), ("Created", str(entity.get("created_at") or "")[:10])]
    lines = []
    for label, value in fields:
        text = ", ".join(map(str, value[:5])) if isinstance(value, list) else str(value or "")
        if text and (label, text) != ("State", "active"):
            lines.append(f"[{ELECTRIC_PURPLE}]{label}:[/{ELECTRIC_PURPLE}] {escape(text)}")
    return lines


def _task_summary(metadata: dict[str, object]) -> str:
    """How far along a project or an epic is."""
    if isinstance(counts := metadata.get("status_counts"), dict):
        return ", ".join(f"{count} {status}" for status, count in counts.items() if count)
    if total := metadata.get("total_tasks"):
        return f"{metadata.get('completed_tasks') or 0} of {total} done"
    return ""


def _body_text(entity: dict[str, object]) -> str:
    """The content, after the description unless that is only its opening words."""
    description, content = str(entity.get("description") or ""), str(entity.get("content") or "")
    if " ".join(description.split()) in " ".join(content.split()):
        description = ""
    metadata = cast("dict[str, object]", entity.get("metadata") or {})
    learnings = f"Learnings: {metadata['learnings']}" if metadata.get("learnings") else ""
    return "\n\n".join(text for text in (description, content, learnings) if text)


def _links(entity: dict[str, object]) -> list[dict[str, object]]:
    """Links worth following: not the project named above, nor a long memory's own passages."""
    related = entity.get("related")
    if not isinstance(related, list):
        return []
    links = [cast("dict[str, object]", item) for item in related if isinstance(item, dict)]
    return [
        link
        for link in links
        if link.get("entity_type") != "passage"
        and (link.get("entity_type"), link.get("direction")) != ("project", "outgoing")
    ]


def print_entity_details(entity: dict[str, object]) -> None:
    lines = [
        f"[{ELECTRIC_PURPLE}]Name:[/{ELECTRIC_PURPLE}] {escape(str(entity.get('name', '')))}",
        f"[{ELECTRIC_PURPLE}]Type:[/{ELECTRIC_PURPLE}] {entity.get('entity_type', '')}",
        f"[{ELECTRIC_PURPLE}]ID:[/{ELECTRIC_PURPLE}] {entity.get('id', '')}",
        *_detail_lines(entity),
        "",
        escape(_body_text(entity)) or "[dim]No content[/dim]",
    ]

    if links := _links(entity):
        lines.extend(["", f"[{NEON_CYAN}]Related:[/{NEON_CYAN}]"])
    for link in links:
        direction = "→" if link.get("direction") == "outgoing" else "←"
        lines.append(
            f"  [{CORAL}]{link.get('relationship', '')}[/{CORAL}] {direction} "
            f"[{ELECTRIC_PURPLE}]{link.get('entity_type', '')}[/{ELECTRIC_PURPLE}]: "
            f"{escape(str(link.get('name', '')))} [{CORAL}]{link.get('id', '')}[/{CORAL}]"
        )

    console.print(create_panel("\n".join(str(line) for line in lines)))


def print_raw_memory(memory: dict[str, object], *, preview: bool = False) -> None:
    """A raw memory, laid out like the graph entity made from it."""
    lifecycle = cast("dict[str, object]", memory.get("lifecycle") or {})
    metadata = cast("dict[str, object]", memory.get("metadata") or {})
    content = str(memory.get("raw_content") or "")
    if memory.get("content_redacted"):
        visibility = cast("dict[str, object]", memory.get("visibility") or {})
        content = (
            "Redacted or deleted."
            if visibility.get("content_visible")
            else "Hidden from you by its scope."
        )
    print_entity_details(
        {
            **memory,
            "name": memory.get("title"),
            "content": format_memory_preview(content) if preview else content,
            "metadata": {
                **metadata,
                **memory,
                "lifecycle_state": lifecycle.get("state"),
                "raw_revision": memory.get("revision"),
            },
        }
    )


@app.command("list")
def list_entities(
    entity_type: Annotated[
        str, typer.Option("--type", "-T", help="Entity type to list")
    ] = "pattern",
    language: Annotated[
        str | None, typer.Option("--language", "-l", help="Filter by language")
    ] = None,
    category: Annotated[
        str | None, typer.Option("--category", "-c", help="Filter by category")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max results")] = 50,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
    csv_out: Annotated[bool, typer.Option("--csv", help="CSV output")] = False,
) -> None:
    """List entities by type with optional filters."""
    format_ = "json" if json_out else ("csv" if csv_out else "table")
    if entity_type not in ENTITY_TYPES:
        error(f"Invalid entity type: {escape(entity_type)}")
        notice(f"Valid types: {', '.join(ENTITY_TYPES)}")
        raise typer.Exit(1)

    @run_async
    async def _list() -> None:
        client = get_client()

        try:
            response = await client.explore(
                mode="list",
                types=[entity_type],
                language=language,
                category=category,
                limit=limit,
            )
            entities = response.get("entities", [])

            if format_ == "json":
                print_json(entities)
                return

            if format_ == "csv":
                import csv
                import sys

                writer = csv.writer(sys.stdout)
                writer.writerow(["id", "name", "type", "description"])
                for e in entities:
                    writer.writerow(
                        [
                            e.get("id", ""),
                            e.get("name", ""),
                            e.get("type", ""),
                            truncate(e.get("description") or "", 100),
                        ]
                    )
                return

            if not entities:
                info(f"No {entity_type}s found")
                return

            table = create_table(f"{entity_type.title()}s", "ID", "Name", "Description")
            for e in entities:
                table.add_row(
                    e.get("id", ""),
                    escape(truncate(e.get("name", ""), 35)),
                    escape(truncate(e.get("description") or "", 50)),
                )

            console.print(table)
            console.print(f"\n[dim]Showing {len(entities)} {entity_type}(s)[/dim]")

        except SibylClientError as e:
            handle_client_error(e)

    _list()


def _raw_delete_hint(raw_id: str) -> str:
    return (
        "Delete it through the correction lifecycle, which records a reason and a receipt: "
        f'sibyl correct {raw_id} --action delete --reason "<why>" --yes'
    )


async def _is_raw_memory(client: object, raw_id: str) -> bool:
    blame = getattr(client, "memory_blame", None)
    if blame is None:
        return False
    try:
        await blame(raw_id)
    except SibylClientError:
        return False
    return True


@app.command("delete")
def delete_entity(
    entity_id: Annotated[str, typer.Argument(help="Entity ID to delete")],
    _yes: Annotated[bool, typer.Option("--yes", "-y", hidden=True)] = False,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Delete an entity from the graph.

    The notes on a task or an epic go with it, and so does what a finished task
    taught, unless somebody edited that or linked an entry to it. What you may
    not delete stays.

    Agents still recall the note a memory was saved from. To take a memory out
    of recall, use 'sibyl correct <id> --action delete'.
    """
    candidate = entity_id.strip()
    if candidate.lower().startswith(RAW_MEMORY_REFERENCE_PREFIX):
        # A raw memory is not a graph entity. Sending it here can only fail, and
        # a failed write is buffered for replay, so refuse before any request.
        raw_id = candidate[len(RAW_MEMORY_REFERENCE_PREFIX) :]
        error(f"{entity_id} is a raw memory, not a graph entity; entity delete cannot remove it.")
        notice(_raw_delete_hint(raw_id))
        raise typer.Exit(code=1)

    @run_async
    async def _delete() -> None:
        client = get_client()

        try:
            try:
                await client.delete_entity(entity_id)
            except SibylClientError as exc:
                # `sibyl remember` prints a raw memory's id bare, so a bare id
                # reaches this route too. Only on the miss is it worth one read
                # to say which command removes it.
                if exc.status_code == 404 and await _is_raw_memory(client, candidate):
                    error(
                        f"{entity_id} is a raw memory, not a graph entity; "
                        "entity delete cannot remove it."
                    )
                    notice(_raw_delete_hint(candidate))
                    raise typer.Exit(code=1) from exc
                raise

            # JSON output (default)
            if json_out:
                response = {"deleted": True, "id": entity_id}
                print_json(response)
                return

            # Table output
            success(f"Entity deleted: {entity_id}")

        except SibylClientError as e:
            handle_client_error(e)

    _delete()


@app.command("history")
def entity_history(
    entity_id: Annotated[str, typer.Argument(help="Entity ID")],
    as_of: Annotated[
        str | None,
        typer.Option("--as-of", "-d", help="Point-in-time (ISO date, e.g. 2025-03-15)"),
    ] = None,
    mode: Annotated[
        str,
        typer.Option("--mode", "-m", help="history|timeline|conflicts"),
    ] = "history",
    include_expired: Annotated[
        bool, typer.Option("--include-expired", "-e", help="Include expired edges")
    ] = False,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max results")] = 50,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Show how an entity and its links changed over time.

    Modes:
      history  - Edges as they existed at a point in time (use --as-of)
      timeline - All versions of edges over time (shows evolution)
      conflicts - Find invalidated/superseded facts

    Examples:
      sibyl entity history <id>                          # Current edges
      sibyl entity history <id> --as-of 2025-03-15      # As of March 15
      sibyl entity history <id> --mode timeline         # Full history
      sibyl entity history <id> --mode conflicts        # Superseded facts
    """

    @run_async
    async def _history() -> None:
        client = get_client()

        try:
            response = await client.temporal_query(
                mode=mode,
                entity_id=entity_id,
                as_of=as_of,
                include_expired=include_expired,
                limit=limit,
            )

            edges = response.get("edges", [])
            message = response.get("message")

            if json_out:
                print_json(response)
                return

            if not edges:
                if message:
                    info(escape(str(message)))
                else:
                    info(f"No edges found for {entity_id}")
                return

            # Build table based on mode
            if mode == "conflicts":
                table = create_table(
                    "Invalidated Facts",
                    "Source",
                    "Relationship",
                    "Target",
                    "Expired At",
                )
                for e in edges:
                    expired = e.get("expired_at") or e.get("invalid_at") or "-"
                    if isinstance(expired, str) and len(expired) > 10:
                        expired = expired[:10]  # Just date part
                    table.add_row(
                        escape(truncate(e.get("source_name", ""), 20)),
                        escape(e.get("name") or ""),
                        escape(truncate(e.get("target_name", ""), 20)),
                        str(expired),
                    )
            else:
                table = create_table(
                    f"Temporal History ({mode})",
                    "Source",
                    "Relationship",
                    "Target",
                    "Created",
                    "Status",
                )
                for e in edges:
                    created = e.get("created_at") or "-"
                    if isinstance(created, str) and len(created) > 10:
                        created = created[:10]
                    status = (
                        "[green]current[/green]" if e.get("is_current") else "[dim]expired[/dim]"
                    )
                    table.add_row(
                        escape(truncate(e.get("source_name", ""), 18)),
                        escape(e.get("name") or ""),
                        escape(truncate(e.get("target_name", ""), 18)),
                        str(created),
                        status,
                    )

            console.print(table)

            if message:
                console.print(f"\n[dim]{escape(str(message))}[/dim]")
            else:
                console.print(f"\n[dim]Found {len(edges)} edge(s)[/dim]")

            if as_of:
                console.print(f"[dim]Point-in-time: {as_of}[/dim]")

        except SibylClientError as e:
            handle_client_error(e)

    _history()
