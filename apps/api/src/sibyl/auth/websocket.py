"""Who may hold a WebSocket, asked at the handshake and for as long as it stays open."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable

from starlette.websockets import WebSocket

from sibyl.auth.http import select_access_token
from sibyl.auth.jwt import JwtError, verify_access_token
from sibyl.auth.session_cache import access_session_cache
from sibyl.persistence.auth_runtime import validate_access_session

# How long an answer holds when nothing announced a change. It bounds what the
# session cache never hears of, such as a session that simply runs out.
RECHECK_SECONDS = 300.0


async def resolve_active_websocket_claims(
    websocket: WebSocket, *, opening: bool = True
) -> dict[str, object] | None:
    """Return claims only for a valid, active access-token session.

    A connection outlives the access token it opened with, because a client
    renews that token without reconnecting. With ``opening=False`` the token's
    age is therefore overlooked, and only its session has to be active.
    """
    token = select_access_token(
        authorization=websocket.headers.get("authorization"),
        cookie_token=websocket.cookies.get("sibyl_access_token"),
    )
    if not token:
        return None

    try:
        claims = verify_access_token(token, verify_expiry=opening)
    except JwtError:
        return None

    try:
        if not await validate_access_session(token):
            return None
    except TimeoutError:
        return None

    return dict(claims)


class LiveAccess:
    """Whether an open connection may still be served.

    Ending a session and removing a member both move the session cache's
    generation on, in every process. So ``allowed`` is asked again as soon as
    that happens, and otherwise once per ``RECHECK_SECONDS``: asking before
    every message costs a comparison.
    """

    def __init__(self, allowed: Callable[[], Awaitable[bool]]) -> None:
        self._allowed = allowed
        self._generation: int | None = None
        self._asked_at = 0.0

    async def holds(self) -> bool:
        # Read before asking, so a change that lands meanwhile is asked about again.
        generation, now = access_session_cache.generation, time.monotonic()
        if generation == self._generation and now - self._asked_at < RECHECK_SECONDS:
            return True
        if not await self._allowed():
            return False
        self._generation, self._asked_at = generation, now
        return True
