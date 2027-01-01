"""Sibyld CLI - Server daemon commands.

This is the entry point for the sibyld daemon CLI.
Server-only commands: serve, worker, db, bootstrap, export, generate, migrate.

For client commands (task, search, add, etc.), use the `sibyl` CLI.
"""

import asyncio
import contextlib
import os
import sys
import time
from pathlib import Path
from typing import Annotated

import typer

from sibyl.cli.bootstrap import app as bootstrap_app
from sibyl.cli.common import (
    ELECTRIC_PURPLE,
    NEON_CYAN,
    console,
    create_panel,
    get_version,
    info,
)

# Import server-only subcommand apps
from sibyl.cli.db import app as db_app
from sibyl.cli.export import app as export_app
from sibyl.cli.generate import app as generate_app
from sibyl.cli.migrate import app as migrate_app

# How long a service waits before it tries again to convert an embedded database.
_SECONDS_BETWEEN_CONVERSIONS = 300

# Main app
app = typer.Typer(
    name="sibyld",
    help="The Sibyl server. Collective intelligence for your whole team of agents.",
    add_completion=False,
    no_args_is_help=True,
)

# Register subcommand groups
app.add_typer(db_app, name="db")
app.add_typer(bootstrap_app, name="bootstrap")
app.add_typer(export_app, name="export")
app.add_typer(generate_app, name="generate")
app.add_typer(migrate_app, name="migrate")


def version_callback(value: bool) -> None:
    if value:
        console.print(f"sibyld {get_version()}")
        raise typer.Exit


@app.callback()
def root(
    show_version: Annotated[
        bool,
        typer.Option(
            "--version",
            help="Show version and exit",
            callback=version_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    del show_version


# ============================================================================
# Server commands
# ============================================================================


@app.command()
def serve(
    host: str | None = typer.Option(
        None, "--host", "-h", help="Host to bind to (env: SIBYL_SERVER_HOST)"
    ),
    port: int | None = typer.Option(
        None, "--port", "-p", help="Port to listen on (env: SIBYL_SERVER_PORT)"
    ),
    transport: str = typer.Option("streamable-http", "--transport", "-t", hidden=True),
    reload: Annotated[
        bool, typer.Option("--reload", "-r", help="Enable hot reload (dev mode)")
    ] = False,
    embedded: Annotated[
        bool,
        typer.Option(
            "--embedded",
            help="Run single-writer embedded SurrealDB from ~/.sibyl/data/surreal",
        ),
    ] = False,
) -> None:
    """Start the Sibyl server: the REST API and the MCP endpoint.

    Examples:
        sibyld serve                   # Production mode
        sibyld serve --reload          # Dev mode with hot reload
        sibyld serve -p 9000           # Custom port
    """
    from sibyl.cli.common import error

    # Service files that `sibyl serve --install` wrote name this transport, and
    # nothing rewrites them on an upgrade, so the option has to stay.
    if transport != "streamable-http":
        error("sibyld serves MCP over streamable HTTP only. Leave out --transport.")
        raise typer.Exit(1)

    if embedded and reload:
        error("--embedded cannot be combined with --reload")
        raise typer.Exit(1)

    if embedded:
        _configure_embedded_environment()

    from sibyl.config import settings
    from sibyl.embedded import EmbeddedStoreInUseError, embedded_store_lock
    from sibyl_core.backends.surreal.embedded_files import EmbeddedFilesError

    # Use settings defaults if not specified
    host = host or settings.server_host
    port = port or settings.server_port

    try:
        with embedded_store_lock(settings.resolved_surreal_url) as embedded_folder:
            if embedded_folder is not None:
                info(f"Embedded SurrealDB: {embedded_folder}")
                from sibyl.embedded_conversion import convert_embedded_database

                convert_embedded_database(embedded_folder, say=info)
            if reload:
                _serve_with_reload(host, port)
                return

            from sibyl.main import run_server

            run_server(host=host, port=port)
    except EmbeddedStoreInUseError as refused:
        error(str(refused))
        raise typer.Exit(1) from None
    except EmbeddedFilesError as refused:
        error(str(refused))
        if not sys.stdout.isatty():
            # A service starts the server again at once. This needs somebody to do something,
            # or a network that comes back, and every try can fetch and copy a lot.
            time.sleep(_SECONDS_BETWEEN_CONVERSIONS)
        raise typer.Exit(1) from None
    except KeyboardInterrupt:
        console.print(f"\n[{NEON_CYAN}]Shutting down...[/{NEON_CYAN}]")


def _configure_embedded_environment(data_dir: Path | None = None) -> Path:
    from sibyl.config import reload_settings_from_env
    from sibyl.embedded import default_embedded_data_dir

    resolved_data_dir = data_dir or Path(
        os.environ.get("SIBYL_EMBEDDED_DATA_DIR", "") or default_embedded_data_dir()
    )
    resolved_data_dir = resolved_data_dir.expanduser()
    os.environ.setdefault("SIBYL_STORE", "surreal")
    os.environ.setdefault("SIBYL_AUTH_STORE", "surreal")
    os.environ.setdefault("SIBYL_COORDINATION_BACKEND", "local")
    os.environ.setdefault("SIBYL_ALLOW_EMBEDDED_SINGLE_WRITER", "1")
    os.environ.setdefault("SIBYL_SURREAL_URL", f"surrealkv://{resolved_data_dir}")
    reload_settings_from_env()
    return resolved_data_dir


def _reload_dir_args() -> list[str]:
    """Watch the server's own code and sibyl_core, which it runs in process."""
    import sibyl
    import sibyl_core

    args: list[str] = []
    for package in (sibyl, sibyl_core):
        root = Path(str(package.__file__)).resolve().parent
        args += ["--reload-dir", str(root.parent if root.parent.name == "src" else root)]
    return args


def _serve_with_reload(host: str, port: int) -> None:
    """Start server with hot reload using uvicorn."""
    import os
    import subprocess
    import sys

    console.print(f"[{ELECTRIC_PURPLE}]Starting Sibyl in dev mode...[/{ELECTRIC_PURPLE}]")
    console.print(f"[{NEON_CYAN}]Hot reload enabled - watching for changes[/{NEON_CYAN}]")
    console.print(f"[dim]API: http://{host}:{port}/api[/dim]")
    console.print(f"[dim]MCP: http://{host}:{port}/mcp[/dim]")
    console.print(f"[dim]Docs: http://{host}:{port}/api/docs[/dim]")
    console.print("[dim]Debug stacks: kill -USR1 <api-child-pid>[/dim]\n")

    from sibyl.proxy_trust import forwarded_allow_ips_cli_args

    env = os.environ.copy()
    env.setdefault("PYTHONFAULTHANDLER", "1")
    env.setdefault("SIBYL_DEV_DIAGNOSTICS", "1")

    process = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            "-m",
            "uvicorn",
            "sibyl.main:create_dev_app",
            "--factory",
            "--host",
            host,
            "--port",
            str(port),
            "--reload",
            *_reload_dir_args(),
            "--timeout-graceful-shutdown",
            "5",
            "--log-level",
            "warning",
            *forwarded_allow_ips_cli_args(),
        ],
        env=env,
    )

    def stop_process() -> None:
        try:
            process.terminate()
            process.wait(timeout=3)
        except (ProcessLookupError, OSError, subprocess.TimeoutExpired):
            with contextlib.suppress(ProcessLookupError, OSError):
                process.kill()

    try:
        process.wait()
    except KeyboardInterrupt:
        console.print(f"\n[{NEON_CYAN}]Shutting down...[/{NEON_CYAN}]")
        stop_process()


@app.command()
def worker(
    burst: Annotated[
        bool, typer.Option("--burst", "-b", help="Process jobs and exit (don't run continuously)")
    ] = False,
    require_redis: Annotated[
        bool,
        typer.Option(
            "--require-redis",
            help="Fail instead of exiting quietly when coordination is not redis",
        ),
    ] = False,
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Exit 0 while a worker heartbeat is live in Redis, 1 otherwise",
        ),
    ] = False,
) -> None:
    """Start the background job worker.

    Reads documentation, writes backups, and does other background work.
    Uses Redis/Valkey for job persistence and retries when configured.

    Examples:
        sibyld worker                  # Run continuously (production)
        sibyld worker --burst          # Process pending jobs and exit
        sibyld worker --require-redis  # In a worker-only container
        sibyld worker --check          # Container health check

    For dev mode with hot reload, use arq directly:
        arq sibyl.jobs.worker.WorkerSettings --watch src
    """
    from sibyl.config import settings

    local = settings.resolved_coordination_backend == "local"
    if check:
        raise typer.Exit(0 if not local and _worker_heartbeat_live() else 1)
    if local and require_redis:
        from sibyl.cli.common import error

        # A worker container next to an API on local coordination would poll
        # an empty queue forever while the API runs every job itself.
        error(
            "This worker needs redis coordination, but it resolves to local here. "
            "Set SIBYL_COORDINATION_BACKEND=redis (and the SIBYL_REDIS_* address) "
            "on the API and on this worker, or stop the worker: under local "
            "coordination the API runs background jobs in-process."
        )
        raise typer.Exit(1)
    if local:
        console.print(
            f"[{NEON_CYAN}]Local coordination runs background jobs in-process under "
            f"[{ELECTRIC_PURPLE}]sibyld serve[/{ELECTRIC_PURPLE}].[/{NEON_CYAN}]"
        )
        return

    from arq import run_worker

    from sibyl.jobs.worker import WorkerSettings

    # Python 3.14+ requires an explicit event loop before arq's run_worker
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        run_worker(WorkerSettings, burst=burst, ctx={"burst": burst})
    except KeyboardInterrupt:
        info("Worker stopped")
    finally:
        loop.close()


def _worker_heartbeat_live() -> bool:
    """Whether arq's worker heartbeat key is live in the coordination Redis."""
    from sibyl.coordination._redis.broker import RedisQueueBroker

    async def heartbeat() -> bool:
        broker = RedisQueueBroker()
        try:
            return bool((await broker.health())["worker_healthy"])
        finally:
            await broker.close_pool()

    return asyncio.run(heartbeat())


@app.command()
def version() -> None:
    """Show version information."""
    console.print(
        create_panel(
            f"[{ELECTRIC_PURPLE}]Sibyld[/{ELECTRIC_PURPLE}] [{NEON_CYAN}]Sibyl Daemon[/{NEON_CYAN}]\n"
            f"Version {get_version()}\n"
            f"[dim]collective intelligence[/dim]"
        )
    )


def main() -> None:
    """Entry point for the CLI."""
    from sibyl.cli.common import error
    from sibyl_core.backends.surreal.embedded_files import EmbeddedFilesError

    try:
        app()
    except EmbeddedFilesError as refused:
        error(str(refused))
        sys.exit(1)


if __name__ == "__main__":
    main()
