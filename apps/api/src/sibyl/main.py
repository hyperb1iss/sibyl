"""Entry point for the Sibyl MCP Server daemon.

Hosts both MCP protocol at /mcp and REST API at /api/*.
"""

import contextlib
import os
import secrets
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import structlog
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Mount, Route, get_route_path
from starlette.types import ASGIApp, Receive, Scope, Send

from sibyl.config import settings
from sibyl.runtime_services import RuntimeServices
from sibyl_core.observability import telemetry_registry

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    import uvicorn
    from mcp.server import MCPServer


def _enable_dev_signal_diagnostics() -> None:
    enabled = os.getenv("SIBYL_DEV_DIAGNOSTICS", "").lower() in {"1", "true", "yes", "on"}
    if not enabled:
        return

    import faulthandler
    import signal

    sigusr1 = getattr(signal, "SIGUSR1", None)
    if sigusr1 is None:
        return

    with contextlib.suppress(RuntimeError):
        faulthandler.enable()

    with contextlib.suppress(OSError, RuntimeError, ValueError):
        faulthandler.register(sigusr1, all_threads=True)


_METRICS_MEDIA_TYPE = "text/plain; version=0.0.4; charset=utf-8"


async def _root_metrics(request: Request) -> PlainTextResponse:
    if not _root_metrics_authorized(request):
        return PlainTextResponse("not found\n", status_code=404)
    return PlainTextResponse(
        telemetry_registry().prometheus_text(),
        media_type=_METRICS_MEDIA_TYPE,
    )


def _root_metrics_authorized(request: Request) -> bool:
    token = settings.metrics_scrape_token.get_secret_value()
    if token:
        bearer = request.headers.get("authorization", "")
        candidate = ""
        if bearer.lower().startswith("bearer "):
            candidate = bearer[7:].strip()
        candidate = request.headers.get("x-sibyl-metrics-token", candidate)
        return secrets.compare_digest(candidate, token)
    if settings.environment != "development":
        return False
    client = request.client.host if request.client else ""
    return client in {"127.0.0.1", "::1", "localhost"}


def _mcp_transport_security(bind_host: str, bind_port: int) -> TransportSecuritySettings:
    """Allow loopback, bind, and configured public origins without disabling DNS protection."""
    allowed_hosts = {
        "127.0.0.1",
        "127.0.0.1:*",
        "localhost",
        "localhost:*",
        "[::1]",
        "[::1]:*",
    }
    allowed_origins = {
        "http://127.0.0.1:*",
        "http://localhost:*",
        "http://[::1]:*",
        "https://127.0.0.1:*",
        "https://localhost:*",
        "https://[::1]:*",
    }

    def add_host(hostname: str, *, port: int | None = None) -> None:
        if not hostname or hostname in {"0.0.0.0", "::"}:  # noqa: S104
            return
        host = f"[{hostname}]" if ":" in hostname and not hostname.startswith("[") else hostname
        allowed_hosts.add(host)
        allowed_hosts.add(f"{host}:*")
        if port is not None:
            allowed_hosts.add(f"{host}:{port}")

    add_host(bind_host, port=bind_port)
    for configured_url in (settings.server_url, settings.frontend_url):
        parsed = urlsplit(configured_url)
        if not parsed.scheme or not parsed.hostname:
            continue
        add_host(parsed.hostname, port=parsed.port)
        allowed_origins.add(f"{parsed.scheme}://{parsed.netloc}")

    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=sorted(allowed_hosts),
        allowed_origins=sorted(allowed_origins),
    )


_POST_ONLY = JSONResponse(
    {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32600, "message": "Method Not Allowed: this endpoint takes POST"},
    },
    status_code=405,
    headers={"Allow": "POST"},
)


def mcp_http_app(mcp: "MCPServer", host: str, port: int) -> ASGIApp:
    """Serve MCP over streamable HTTP with no per-process session state.

    Every request carries its own credential and protocol version, so any
    replica can answer any request and a load balancer needs no affinity.
    Sibyl's tools never call back into the client (no sampling, elicitation
    or server-initiated requests). A call lives only as long as its response
    stream, so write tools are marked uninterruptible and land whole even
    when the caller disconnects.

    With no session there is no standalone GET stream to offer and no session
    to DELETE, so the endpoint takes POST only. The SDK would otherwise park an
    idle stream and task per client on GET; the spec's answer is 405.
    """
    app = mcp.streamable_http_app(
        host=host,
        stateless_http=True,
        transport_security=_mcp_transport_security(host, port),
    )

    async def serve(scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope["method"] not in ("POST", "OPTIONS")
            and get_route_path(scope) == "/mcp"
        ):
            await _POST_ONLY(scope, receive, send)
            return
        await app(scope, receive, send)

    return serve


def create_combined_app(host: str | None = None, port: int | None = None) -> Starlette:
    """Create a combined Starlette app with MCP and REST API.

    Routes:
        /api/*  - FastAPI REST endpoints
        /mcp    - MCP protocol endpoint (streamable HTTP)
        /       - Root redirect to API docs

    Args:
        host: Bind host to include in MCP transport validation
        port: Bind port to include in MCP transport validation

    Returns:
        Combined Starlette application
    """
    from sibyl.api.app import create_api_app
    from sibyl.server import create_mcp_server

    # Use settings defaults if not specified
    host = host or settings.server_host
    port = port or settings.server_port

    # Create FastAPI app for REST endpoints
    api_app = create_api_app()

    # Create MCP server
    mcp = create_mcp_server()

    mcp_app = mcp_http_app(mcp, host, port)

    @asynccontextmanager
    async def lifespan(_app: Starlette) -> "AsyncGenerator[None]":
        """Combined lifespan that initializes MCP session manager."""
        log = structlog.get_logger()
        coordination_backend = settings.resolved_coordination_backend

        log.info(
            "coordination_backend_resolved",
            backend=coordination_backend,
            configured=settings.coordination_backend,
            store=settings.store,
        )

        # === Startup Validation ===
        # Check JWT secret when auth is enabled
        jwt_set = bool(settings.jwt_secret.get_secret_value())
        auth_required = settings.mcp_auth_mode == "on" or (
            settings.mcp_auth_mode == "auto" and jwt_set
        )
        if auth_required and not jwt_set:
            log.warning(
                "JWT secret not configured but auth is required",
                hint="Set SIBYL_JWT_SECRET or JWT_SECRET env var",
            )
        elif not jwt_set and not settings.disable_auth:
            log.info(
                "Running without JWT secret - MCP auth disabled",
                hint="Set SIBYL_JWT_SECRET for authenticated access",
            )

        runtime_services = RuntimeServices(log=log)
        await runtime_services.startup()

        # The session manager owns the task group that serves each MCP request.
        try:
            async with mcp.session_manager.run():
                yield
        finally:
            await runtime_services.shutdown()

    # Create combined app with both mounted
    # Note: streamable_http_app() already routes to /mcp internally
    return Starlette(
        routes=[
            Route("/metrics", _root_metrics, methods=["GET"]),
            Mount("/api", app=api_app, name="api"),
            Mount("/", app=mcp_app, name="mcp"),
        ],
        lifespan=lifespan,
    )


def run_server(
    host: str | None = None,
    port: int | None = None,
    transport: str = "streamable-http",
) -> None:
    """Run the MCP server.

    Args:
        host: Host to bind to (defaults to settings.server_host)
        port: Port to listen on (defaults to settings.server_port)
        transport: Transport type ('streamable-http', 'sse', or 'stdio')
    """
    from sibyl.banner import print_banner
    from sibyl_core.tools.admin import mark_server_started

    log = structlog.get_logger()

    # Use settings defaults if not specified
    host = host or settings.server_host
    port = port or settings.server_port

    # Print the gorgeous banner
    print_banner(component="server")

    mark_server_started()

    log.info(
        "Starting Sibyl Server",
        name=settings.server_name,
        transport=transport,
        host=host,
        port=port,
    )

    if transport == "stdio":
        # Legacy stdio mode - MCP only
        from sibyl.server import create_mcp_server

        mcp = create_mcp_server()
        mcp.run(transport="stdio")
    else:
        # HTTP mode - combined app with REST API + MCP
        import uvicorn

        app = create_combined_app(host, port)

        log.info(
            "Server endpoints",
            api=f"http://{host}:{port}/api",
            mcp=f"http://{host}:{port}/mcp",
            docs=f"http://{host}:{port}/api/docs",
        )

        server = uvicorn.Server(uvicorn_config(app, host, port))
        server.run()


def uvicorn_config(app: Starlette, host: str, port: int) -> "uvicorn.Config":
    """Uvicorn settings for the HTTP daemon, including which proxies may name the client."""
    import uvicorn

    from sibyl.proxy_trust import forwarded_allow_ips

    return uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",  # Suppress verbose uvicorn logs
        access_log=False,  # Use our own access logging
        forwarded_allow_ips=forwarded_allow_ips(),
        # Longer than a proxy keeps an idle connection (Caddy: 2 minutes), or a
        # request can arrive on one this server is closing and turn into a 502.
        timeout_keep_alive=130,
    )


def create_dev_app() -> Starlette:
    """Factory for dev mode, with signal diagnostics enabled."""
    from sibyl.proxy_trust import warn_if_trust_is_too_broad

    _enable_dev_signal_diagnostics()
    # Dev launchers hand uvicorn the list on its command line; warn from here so
    # every one of them, the moon dev script included, reports a too-broad trust list.
    warn_if_trust_is_too_broad()
    return create_combined_app()


def main() -> None:
    """Main entry point for CLI."""
    # Default to streamable-http daemon mode
    run_server()


if __name__ == "__main__":
    main()
