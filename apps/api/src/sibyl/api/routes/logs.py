"""Log streaming endpoints for developer introspection.

Provides access to captured log entries for debugging and monitoring.
Requires global admin access.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Annotated
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketException, status

from sibyl.auth.websocket import LiveAccess, resolve_active_websocket_claims
from sibyl.config import settings
from sibyl.persistence.auth_runtime import get_user_by_id
from sibyl.persistence.operations_runtime import require_global_admin
from sibyl_core.logging import LogBuffer

log = structlog.get_logger()

router = APIRouter(
    prefix="/logs",
    tags=["logs"],
)


@router.get(
    "",
    dependencies=[Depends(require_global_admin)],
)
async def get_logs(
    limit: Annotated[int, Query(ge=1, le=500, description="Max entries to return")] = 50,
    service: Annotated[str | None, Query(description="Filter by service name")] = None,
    level: Annotated[str | None, Query(description="Filter by log level")] = None,
) -> list[dict]:
    """Get recent log entries.

    Returns log entries captured from the server's ring buffer.
    Requires global admin access.

    Args:
        limit: Maximum entries to return (1-500)
        service: Filter by service name. A separate worker logs on its own host
        level: Filter by log level (info, error, warning, debug)

    Returns:
        List of log entries, newest last
    """
    buffer = LogBuffer.get()
    entries = buffer.tail(n=limit, service=service, level=level)
    return [e.to_dict() for e in entries]


@router.get(
    "/stats",
    dependencies=[Depends(require_global_admin)],
)
async def get_log_stats() -> dict:
    """Get log buffer statistics.

    Returns current buffer size and subscriber count.
    """
    buffer = LogBuffer.get()
    return {
        "buffer_size": buffer.size,
        "subscriber_count": buffer.subscriber_count,
    }


async def _validate_owner_websocket(websocket: WebSocket, *, opening: bool = True) -> bool:
    """Validate that a WebSocket session belongs to a global admin."""
    if settings.disable_auth:
        return True

    claims = await resolve_active_websocket_claims(websocket, opening=opening)
    if claims is None:
        return False

    try:
        user_id = UUID(str(claims.get("sub", "")))
    except ValueError:
        return False
    user = await get_user_by_id(user_id)
    return bool(user and user.is_admin)


async def _refusal(allowed: Awaitable[bool]) -> int | None:
    """The code to close a log stream with, or None when it may go on."""
    try:
        return None if await allowed else status.WS_1008_POLICY_VIOLATION
    except TimeoutError:
        return status.WS_1013_TRY_AGAIN_LATER


@router.websocket("/stream")
async def stream_logs(websocket: WebSocket) -> None:
    """Stream log entries in real-time via WebSocket.

    Requires authentication via an Authorization header or access-token cookie.

    Messages are JSON objects with: timestamp, service, level, event, context.
    The stream ends with code 1008 once the session, or the right to read logs, does.
    """
    if refusal := await _refusal(_validate_owner_websocket(websocket)):
        raise WebSocketException(code=refusal)

    await websocket.accept()
    log.info("log_stream_connected", client=str(websocket.client))

    access = LiveAccess(lambda: _validate_owner_websocket(websocket, opening=False))
    buffer = LogBuffer.get()
    queue = buffer.subscribe()

    try:
        while True:
            entry = await queue.get()
            if refusal := await _refusal(access.holds()):
                await websocket.close(code=refusal)
                break
            try:
                await websocket.send_json(entry.to_dict())
            except Exception:
                # Client disconnected
                break
    finally:
        buffer.unsubscribe(queue)
        log.info("log_stream_disconnected", client=str(websocket.client))
