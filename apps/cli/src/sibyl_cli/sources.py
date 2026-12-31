"""Commands for documentation sources.

A source is a folder on the server, or a website that a version up to 1.11 crawled.
"""

from typing import Annotated

import typer
from rich.markup import escape

from sibyl_cli.client import SibylClientError, get_client
from sibyl_cli.common import (
    CORAL,
    ELECTRIC_PURPLE,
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
from sibyl_cli.document import app as document_app

app = typer.Typer(
    name="sources",
    help="Documentation that the server read from its folders",
    no_args_is_help=True,
)
app.add_typer(document_app, name="documents")


@app.command("list")
def list_sources(
    status: Annotated[str | None, typer.Option("--status", "-s", help="Filter by status")] = None,
    limit: Annotated[int, typer.Option("--limit", "-n", help="Max results")] = 20,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """List documentation sources."""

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

            table = create_table("Sources", "ID", "Name", "URL", "Status", "Docs", "Chunks")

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


@app.command("read")
def read_source(
    source_id: Annotated[str, typer.Argument(help="Source ID")],
    no_embed: Annotated[bool, typer.Option("--no-embed", help="Skip embedding generation")] = False,
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Read the folder of a source, and add the files that are new in it."""

    @run_async
    async def _read() -> None:
        client = get_client()

        try:
            response = await client.start_crawl(
                source_id=source_id, generate_embeddings=not no_embed
            )
            status = response.get("status", "unknown")

            if json_out:
                print_json_result(
                    response,
                    succeeded=status in {"queued", "started", "already_running"},
                )
                return

            if status in {"queued", "started"}:
                success("The server is going to read this source")
                info(f"Use 'sibyl sources status {escape(source_id)}' to check progress")
            elif status == "already_running":
                info("The server is reading this source already")
            else:
                error(f"Reading failed: {escape(str(response.get('message', 'Unknown error')))}")
                raise typer.Exit(1)

        except SibylClientError as e:
            handle_client_error(e)

    _read()


@app.command("status")
def source_status(
    source_id: Annotated[str, typer.Argument(help="Source ID")],
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Show what a source has, and whether the server is reading it."""

    @run_async
    async def _status() -> None:
        client = get_client()

        try:
            source = await client.get_crawl_source(source_id)
            status_response = await client.get_crawl_status(source_id)

            if json_out:
                status_data = {
                    "id": source.get("id"),
                    "name": source.get("name"),
                    "url": source.get("url"),
                    "crawl_status": status_response.get(
                        "crawl_status", source.get("crawl_status", "pending")
                    ),
                    "document_count": status_response.get(
                        "document_count", source.get("document_count", 0)
                    ),
                    "chunk_count": status_response.get("chunk_count", source.get("chunk_count", 0)),
                    "current_job_id": status_response.get("current_job_id"),
                    "last_crawled_at": status_response.get("last_crawled_at"),
                    "last_error": status_response.get("last_error"),
                }
                print_json(status_data)
                return

            console.print(f"\n[{ELECTRIC_PURPLE}]Source Status[/{ELECTRIC_PURPLE}]\n")
            console.print(
                f"  Name: [{NEON_CYAN}]{escape(str(source.get('name', '')))}[/{NEON_CYAN}]"
            )
            console.print(f"  URL: {escape(str(source.get('url', '-')))}")
            console.print(
                f"  Status: {status_response.get('crawl_status', source.get('crawl_status', 'pending'))}"
            )
            console.print(
                f"  Documents: {status_response.get('document_count', source.get('document_count', 0))}"
            )
            console.print(
                f"  Chunks: {status_response.get('chunk_count', source.get('chunk_count', 0))}"
            )
            console.print(
                f"  Last read: {status_response.get('last_crawled_at', source.get('last_crawled_at', 'never')) or 'never'}"
            )

            if status_response.get("current_job_id"):
                console.print(f"  Job ID: {status_response['current_job_id']}")
            if status_response.get("last_error"):
                error(f"Last Error: {escape(str(status_response['last_error']))}")

        except SibylClientError as e:
            handle_client_error(e)

    _status()


@app.command("delete")
def delete_source(
    source_id: Annotated[str, typer.Argument(help="Source ID to delete")],
    json_out: Annotated[bool, typer.Option("--json", "-j", help="Print JSON")] = False,
) -> None:
    """Delete a source and all its documents."""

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
    """Link the documents of sources into the graph."""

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
