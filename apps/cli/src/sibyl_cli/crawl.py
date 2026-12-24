"""Web crawling and documentation ingestion CLI commands.

Commands for crawling documentation sites and managing the ingestion pipeline.
All commands communicate with the REST API.
"""

from typing import Annotated

import typer
from rich.markup import escape

from sibyl_cli.client import SibylClientError, get_client
from sibyl_cli.common import (
    CORAL,
    ELECTRIC_YELLOW,
    NEON_CYAN,
    PIPED,
    SUCCESS_GREEN,
    console,
    create_table,
    error,
    handle_client_error,
    info,
    print_json,
    print_json_result,
    run_async,
    success,
    truncate,
)
from sibyl_cli.crawl_shared import (
    add_crawl_source,
    show_source_status,
    start_crawl_source,
)
from sibyl_cli.document import app as document_app

app = typer.Typer(
    name="crawl",
    help="Crawl websites and read what they returned",
    no_args_is_help=True,
)
app.add_typer(document_app, name="documents")


@app.command("list")
def list_sources(
    status: Annotated[str | None, typer.Option("--status", "-s", help="Filter by status")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max results")] = 20,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """List crawl sources."""

    @run_async
    async def _list() -> None:
        client = get_client()

        try:
            response = await client.list_crawl_sources(status=status, limit=limit)
            sources = response.get("sources", [])

            # JSON output (default)
            if json_out:
                print_json(response)
                return

            # Table output
            if not sources:
                info("No sources found")
                return

            table = create_table("Crawl Sources", "ID", "Name", "URL", "Status", "Docs", "Chunks")

            for src in sources:
                status_val = src.get("crawl_status", "pending")
                status_color = {
                    "completed": SUCCESS_GREEN,
                    "in_progress": ELECTRIC_YELLOW,
                    "failed": "red",
                    "partial": ELECTRIC_YELLOW,
                    "pending": "dim",
                }.get(status_val, "white")

                table.add_row(
                    src.get("id", ""),
                    escape(truncate(src.get("name", ""), 20)),
                    escape(src.get("url", "") if PIPED else truncate(src.get("url", ""), 30)),
                    f"[{status_color}]{status_val}[/{status_color}]",
                    str(src.get("document_count", 0)),
                    str(src.get("chunk_count", 0)),
                )

            console.print(table)
            console.print(f"\n[dim]Showing {len(sources)} source(s)[/dim]")

        except SibylClientError as e:
            handle_client_error(e)

    _list()


@app.command("add")
def add_source(
    url: Annotated[str, typer.Argument(help="Documentation URL to add")],
    name: Annotated[str | None, typer.Option("--name", "-n", help="Source name")] = None,
    source_type: Annotated[
        str, typer.Option("--type", "-T", help="Source type: website, github, api_docs")
    ] = "website",
    depth: Annotated[int, typer.Option("--depth", "-d", help="Crawl depth")] = 2,
    pattern: Annotated[
        list[str] | None,
        typer.Option(
            "--pattern",
            "--include",
            "-p",
            help="URL patterns to include",
        ),
    ] = None,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Add a new documentation source."""
    add_crawl_source(
        url,
        name=name,
        source_type=source_type,
        depth=depth,
        include_patterns=pattern,
        json_out=json_out,
        next_step_command="sibyl crawl ingest",
    )


@app.command("ingest")
def ingest(
    source_id: Annotated[str, typer.Argument(help="Source ID to crawl")],
    max_pages: Annotated[
        int, typer.Option("--max-pages", "-p", help="Maximum pages to crawl")
    ] = 50,
    max_depth: Annotated[
        int | None,
        typer.Option("--depth", "-d", help="Maximum link depth. Default: the one of the source"),
    ] = None,
    no_embed: Annotated[bool, typer.Option("--no-embed", help="Skip embedding generation")] = False,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Start crawling a documentation source.

    Examples:
        sibyl crawl ingest abc123 --max-pages 100
        sibyl crawl ingest abc123 --depth 2 --no-embed
    """

    start_crawl_source(
        source_id,
        max_pages=max_pages,
        max_depth=max_depth,
        generate_embeddings=not no_embed,
        json_out=json_out,
        status_command="sibyl crawl status <source_id>",
    )


@app.command("status")
def crawl_status(
    source_id: Annotated[str, typer.Argument(help="Source ID")],
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Show how far a source's crawl has got."""
    show_source_status(
        source_id,
        json_out=json_out,
    )


@app.command("delete")
def delete_source(
    source_id: Annotated[str, typer.Argument(help="Source ID to delete")],
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Delete a crawl source and all its documents."""

    @run_async
    async def _delete() -> None:
        client = get_client()

        try:
            response = await client.delete_crawl_source(source_id)

            # JSON output (default)
            if json_out:
                print_json_result(response, succeeded=bool(response.get("deleted")))
                return

            # Table output
            if response.get("deleted"):
                success(f"Source deleted: {source_id}")
            else:
                error("Failed to delete source")
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _delete()


@app.command("link-graph")
def link_graph(
    source_id: Annotated[
        str | None, typer.Argument(help="Source ID (or 'all' for all sources)")
    ] = None,
    batch_size: Annotated[int, typer.Option("--batch", "-b", help="Batch size")] = 50,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", "-n", help="Show what would be processed")
    ] = False,
    create_new_entities: Annotated[
        bool,
        typer.Option("--create-new", help="Create graph entities for unlinked extractions"),
    ] = False,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Link crawled chunks into the graph."""

    @run_async
    async def _link() -> None:
        client = get_client()
        sid = None if source_id == "all" else source_id

        try:
            response = await client.link_graph(
                source_id=sid,
                batch_size=batch_size,
                dry_run=dry_run,
                create_new_entities=create_new_entities,
            )
        except SibylClientError as e:
            handle_client_error(e)
            return

        status = response.get("status", "unknown")

        if json_out:
            print_json_result(response, succeeded=status != "error")
            return

        if status == "dry_run":
            sources_processed = response.get("sources_processed", [])
            chunks = response.get("chunks_processed", 0)
            waiting = response.get("chunks_remaining", chunks)
            for src in sources_processed:
                console.print(
                    f"Would process chunks from [{NEON_CYAN}]{escape(str(src))}[/{NEON_CYAN}]"
                )
            console.print(
                f"\nThis run: [{CORAL}]{chunks}[/{CORAL}] of "
                f"[{CORAL}]{waiting}[/{CORAL}] chunks not linked yet"
            )
            return

        if status == "no_chunks":
            info("No unprocessed chunks found")
            return

        if status == "error":
            error(escape(str(response.get("error", "Unknown error"))))
            raise typer.Exit(1)

        console.print(f"\n[{SUCCESS_GREEN}]✓[/{SUCCESS_GREEN}] Graph integration complete\n")
        console.print(
            f"  Chunks processed: [{CORAL}]{response.get('chunks_processed', 0)}[/{CORAL}]"
        )
        console.print(
            f"  Entities extracted: [{CORAL}]{response.get('entities_extracted', 0)}[/{CORAL}]"
        )
        console.print(f"  Entities linked: [{CORAL}]{response.get('entities_linked', 0)}[/{CORAL}]")
        if create_new_entities or response.get("new_entities_created", 0) > 0:
            console.print(
                f"  New entities created: [{CORAL}]{response.get('new_entities_created', 0)}[/{CORAL}]"
            )

        remaining = response.get("chunks_remaining", 0)
        if remaining > 0:
            console.print(
                f"\n  Remaining: [{NEON_CYAN}]{remaining}[/{NEON_CYAN}] chunks still pending"
            )

    _link()
