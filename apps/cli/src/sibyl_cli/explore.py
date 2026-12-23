"""Follow the links between graph entities."""

from typing import Annotated

import typer
from rich.markup import escape

from sibyl_cli.client import SibylClientError, get_client
from sibyl_cli.common import (
    CORAL,
    ELECTRIC_PURPLE,
    NEON_CYAN,
    console,
    create_table,
    format_status,
    handle_client_error,
    info,
    print_json,
    run_async,
    truncate,
)

app = typer.Typer(
    name="explore",
    help="Follow the links between entities",
    no_args_is_help=True,
)


@app.command("related")
def explore_related(
    entity_id: Annotated[str, typer.Argument(help="Starting entity ID")],
    relationship_types: Annotated[
        str | None, typer.Option("--rel", "-r", help="Relationship types (comma-sep)")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max results")] = 20,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Find directly connected entities (1-hop)."""

    @run_async
    async def _related() -> None:
        client = get_client()

        try:
            rel_list = (
                [r.strip() for r in relationship_types.split(",")] if relationship_types else None
            )

            response = await client.explore(
                mode="related",
                entity_id=entity_id,
                relationship_types=rel_list,
                limit=limit,
            )
            entities = response.get("entities", [])

            if json_out:
                print_json(entities)
                return

            if not entities:
                info("No related entities found")
                return

            table = create_table(
                "Related Entities", "ID", "Name", "Type", "Relationship", "Direction"
            )
            for e in entities:
                table.add_row(
                    e.get("id", ""),
                    escape(truncate(e.get("name", ""), 35)),
                    e.get("type", ""),
                    e.get("relationship", ""),
                    e.get("direction", ""),
                )

            console.print(table)

        except SibylClientError as e:
            handle_client_error(e)

    _related()


@app.command("dependencies")
def explore_dependencies(
    entity_id: Annotated[str, typer.Argument(help="Task ID")],
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """List what a task depends on, in the order to do it."""

    @run_async
    async def _deps() -> None:
        client = get_client()

        try:
            response = await client.explore(
                mode="dependencies",
                entity_id=entity_id,
            )
            # The server lists the starting task first; the work runs the other way.
            entities = list(reversed(response.get("entities", [])))
            has_cycles = bool((response.get("filters") or {}).get("circular_dependencies"))

            if json_out:
                print_json({"entities": entities, "has_cycles": has_cycles})
                return

            if not entities:
                info("No dependencies found")
                return

            if has_cycles:
                console.print(f"[{CORAL}]Warning: Circular dependencies detected![/{CORAL}]\n")

            console.print(
                f"[{ELECTRIC_PURPLE}]Do these in order, top to bottom:[/{ELECTRIC_PURPLE}]\n"
            )

            for i, e in enumerate(entities, 1):
                meta = e.get("metadata", {})
                status = meta.get("status", "unknown") if meta else "unknown"
                console.print(
                    f"  {i:3}. [{NEON_CYAN}]{e.get('id', '')}[/{NEON_CYAN}] "
                    f"{escape(truncate(e.get('name', ''), 40))} "
                    f"{format_status(status)}"
                )

            console.print(f"\n[dim]Total: {len(entities)} task(s) in dependency order[/dim]")

        except SibylClientError as e:
            handle_client_error(e)

    _deps()
