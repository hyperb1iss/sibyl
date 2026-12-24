"""One log line and one metric for each HTTP request, whichever app serves it."""

import time

import structlog
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from sibyl.api.errors import get_request_id
from sibyl.services.telemetry import schedule_runtime_rollup_persist
from sibyl_core.observability import telemetry_registry

log = structlog.get_logger()


def record_request(
    request: Request, *, route: str, status_code: int, duration_ms: float, request_id: str
) -> None:
    """Log a finished request and count it."""
    log.info(
        "request",
        request_id=request_id,
        method=request.method,
        path=request.url.path,
        status=status_code,
        duration_ms=round(duration_ms, 2),
        client=request.client.host if request.client else None,
    )
    telemetry_registry().record_api_request(
        method=request.method,
        route=route,
        status_code=status_code,
        duration_ms=duration_ms,
    )
    schedule_runtime_rollup_persist()


class McpAccessLog:
    """Record requests to the MCP app, timed to the last byte.

    An MCP answer can be a stream that opens before the tool has run, so the
    first byte says nothing about the call. This wraps the ASGI messages
    directly because BaseHTTPMiddleware would sit between the tool and the
    client's disconnect.
    """

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        started = time.perf_counter()
        request = Request(scope)
        request_id = get_request_id(request)
        mount = scope.get("endpoint")
        status_code = 500

        async def send_noting_status(message: Message) -> None:
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            await send(message)

        try:
            await self._app(scope, receive, send_noting_status)
        finally:
            # The SDK's routes take no parameters, so a matched path is its own
            # label. Anything else is whatever a scanner asked for.
            matched = scope.get("endpoint") is not mount or request.url.path == "/mcp"
            record_request(
                request,
                route=request.url.path if matched else "/unmatched",
                status_code=status_code,
                duration_ms=(time.perf_counter() - started) * 1000,
                request_id=request_id,
            )
