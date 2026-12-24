"""An open WebSocket closes when the session or the membership behind it ends."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from starlette.routing import WebSocketRoute

from sibyl.api import websocket as sockets
from sibyl.api.routes import logs as log_routes
from sibyl.auth import websocket as socket_auth
from sibyl.auth.jwt import create_access_token
from sibyl.auth.passwords import hash_password
from sibyl.auth.session_cache import access_session_cache
from sibyl.auth.websocket import RECHECK_SECONDS, LiveAccess
from sibyl.persistence.auth_runtime import request_user_deletion
from sibyl.persistence.surreal import organization_runtime
from sibyl.persistence.surreal.auth_runtime import _common as auth_common
from sibyl.persistence.surreal.auth_runtime.sessions import (
    revoke_access_session,
    revoke_all_user_sessions,
    validate_access_session,
)
from sibyl.persistence.surreal.auth_runtime.users import update_auth_user
from sibyl_core.backends.surreal import SurrealAuthClient
from sibyl_core.backends.surreal.auth_schema import bootstrap_auth_schema
from sibyl_core.backends.surreal.records import utcnow
from sibyl_core.logging import LogBuffer

ADA, GRACE, ORG = uuid4(), uuid4(), uuid4()
LAPTOP, PHONE, GRACES = uuid4(), uuid4(), uuid4()


def _token(user: UUID, session: UUID, **lifetime: timedelta) -> str:
    return create_access_token(user_id=user, organization_id=ORG, session_id=session, **lifetime)


@pytest.fixture
async def auth(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SurrealAuthClient]:
    client = SurrealAuthClient(url="memory://", namespace=f"live_{uuid4().hex}")
    await bootstrap_auth_schema(client)

    @asynccontextmanager
    async def scope() -> AsyncIterator[SurrealAuthClient]:
        yield client

    monkeypatch.setattr(auth_common, "surreal_auth_client_scope", scope)
    monkeypatch.setattr(organization_runtime, "surreal_auth_client_scope", scope)
    access_session_cache.clear()
    password = hash_password("the old password")
    rows: list[tuple[str, dict[str, Any]]] = [
        ("organizations", {"uuid": str(ORG), "name": "Acme", "slug": "acme"})
    ]
    for user, name, role in ((ADA, "ada", "owner"), (GRACE, "grace", "member")):
        account = {
            "uuid": str(user),
            "email": f"{name}@example.test",
            "name": name,
            "is_admin": user == ADA,
            "password_salt": password.salt_hex,
            "password_hash": password.hash_hex,
            "password_iterations": password.iterations,
        }
        membership = {
            "uuid": str(uuid4()),
            "organization_id": str(ORG),
            "user_id": str(user),
            "role": role,
        }
        rows += [("users", account), ("organization_members", membership)]
    for table, record in rows:
        await client.execute_query(f"CREATE {table} CONTENT $record;", record=record)
    sessions = auth_common.SurrealSessionRepository.from_client(client)
    for user, session in ((ADA, LAPTOP), (ADA, PHONE), (GRACE, GRACES)):
        await sessions.create_session(
            user_id=user,
            organization_id=ORG,
            token=_token(user, session),
            expires_at=utcnow() + timedelta(hours=1),
            session_id=session,
        )
    try:
        yield client
    finally:
        access_session_cache.clear()
        await client.close()


class Socket:
    """One client of the real routes, on the test's own event loop."""

    def __init__(self, path: str, token: str) -> None:
        self.path, self.token = path, token
        self.received: list[dict[str, Any]] = []
        self.closed: int | None = None
        self._inbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._news = asyncio.Event()

    async def _send(self, message: dict[str, Any]) -> None:
        if message["type"] == "websocket.send":
            self.received.append(json.loads(message["text"]))
        elif message["type"] == "websocket.close":
            self.closed = message["code"]
            self._inbox.put_nowait({"type": "websocket.disconnect", "code": message["code"]})
        self._news.set()

    async def until(self, holds: Callable[[Socket], bool]) -> None:
        async with asyncio.timeout(5):
            while not holds(self):
                self._news.clear()
                await self._news.wait()

    def heard(self, event: str) -> bool:
        return any(message.get("event") == event for message in self.received)

    @asynccontextmanager
    async def open(self, app: FastAPI) -> AsyncIterator[Socket]:
        scope = {
            "type": "websocket",
            "path": self.path,
            "headers": [(b"authorization", f"Bearer {self.token}".encode())],
            "query_string": b"",
            "subprotocols": [],
        }
        self._inbox.put_nowait({"type": "websocket.connect"})
        served = asyncio.create_task(app(scope, self._inbox.get, self._send))
        await self._news.wait()
        try:
            yield self
        finally:
            self._inbox.put_nowait({"type": "websocket.disconnect", "code": 1000})
            served.cancel()
            await asyncio.gather(served, return_exceptions=True)


@pytest.fixture
async def app(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FastAPI]:
    manager = sockets.ConnectionManager()
    monkeypatch.setattr(sockets, "_manager", manager)
    app = FastAPI()
    app.include_router(log_routes.router)
    app.routes.append(WebSocketRoute("/ws", sockets.websocket_handler))
    yield app
    await manager.shutdown()


async def _announce(event: str) -> None:
    await sockets.broadcast_event(event, {"id": "note_1", "entity_type": "note"}, org_id=str(ORG))


async def _sign_out() -> None:
    await revoke_access_session(_token(ADA, PHONE))


async def _sign_out_everywhere_else() -> None:
    await revoke_all_user_sessions(user_id=ADA, exclude_session_id=LAPTOP)


async def _change_the_password() -> None:
    await update_auth_user(
        user_id=ADA,
        name=None,
        avatar_url=None,
        current_password="the old password",
        new_password="the new password",
        organization_id=ORG,
        request=_request(LAPTOP),
    )


def _request(session: UUID) -> MagicMock:
    request = MagicMock()
    request.headers = {"authorization": f"Bearer {_token(ADA, session)}"}
    request.cookies = {}
    request.client.host = "127.0.0.1"
    return request


@pytest.mark.asyncio
@pytest.mark.parametrize("end", [_sign_out, _sign_out_everywhere_else, _change_the_password])
async def test_an_ended_session_hears_nothing_more(
    auth: SurrealAuthClient, app: FastAPI, end: Callable[[], Awaitable[None]]
) -> None:
    phone, laptop, grace = (
        Socket("/ws", _token(user, session))
        for user, session in ((ADA, PHONE), (ADA, LAPTOP), (GRACE, GRACES))
    )
    async with phone.open(app), laptop.open(app), grace.open(app):
        await _announce("entity_created")
        for socket in (phone, laptop, grace):
            await socket.until(lambda s: s.heard("entity_created"))

        await end()
        await _announce("entity_updated")

        for socket in (laptop, grace):
            await socket.until(lambda s: s.heard("entity_updated"))
            assert socket.closed is None
        await phone.until(lambda s: s.closed is not None)
        assert phone.closed == 1008
        assert not phone.heard("entity_updated")


@pytest.mark.asyncio
async def test_deleting_an_account_closes_its_connections(
    auth: SurrealAuthClient, app: FastAPI
) -> None:
    grace = Socket("/ws", _token(GRACE, GRACES))
    async with grace.open(app):
        await request_user_deletion(user_id=GRACE, organization_id=ORG, request=None)
        await _announce("entity_updated")

        await grace.until(lambda s: s.closed is not None)
        assert grace.closed == 1008
        assert not grace.heard("entity_updated")


@pytest.mark.asyncio
async def test_a_removed_member_hears_nothing_more_and_cannot_come_back(
    auth: SurrealAuthClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    tell_other_servers = AsyncMock()
    monkeypatch.setattr(organization_runtime, "announce_sessions_invalidated", tell_other_servers)
    ada, grace, again = (
        Socket("/ws", _token(user, session))
        for user, session in ((ADA, LAPTOP), (GRACE, GRACES), (GRACE, GRACES))
    )
    async with ada.open(app), grace.open(app):
        await _announce("entity_created")
        await grace.until(lambda s: s.heard("entity_created"))

        await organization_runtime.remove_org_member(
            slug="acme", actor_id=ADA, target_user_id=GRACE, request=_request(LAPTOP)
        )
        tell_other_servers.assert_awaited_once_with(user_ids=[GRACE])
        await _announce("entity_updated")

        await ada.until(lambda s: s.heard("entity_updated"))
        await grace.until(lambda s: s.closed is not None)
        assert grace.closed == 1008
        assert not grace.heard("entity_updated")

    async with again.open(app):
        await again.until(lambda s: s.closed is not None)
        assert again.closed == 1008


async def _renewable_until(auth: SurrealAuthClient, session: UUID, end: timedelta) -> None:
    """The last access token has aged out; the session itself goes on until ``end`` from now."""
    await auth.execute_query(
        "UPDATE user_sessions SET expires_at = $aged, refresh_token_expires_at = $end "
        "WHERE uuid = $uuid;",
        aged=utcnow() - timedelta(minutes=1),
        end=utcnow() + end,
        uuid=str(session),
    )


@pytest.mark.asyncio
async def test_a_session_outlives_the_access_token_its_connection_opened_with(
    auth: SurrealAuthClient, app: FastAPI
) -> None:
    ada = Socket("/ws", _token(ADA, LAPTOP, expires_in=timedelta(seconds=1)))
    async with ada.open(app):
        await asyncio.sleep(1.1)
        await _renewable_until(auth, LAPTOP, timedelta(days=30))
        # What a lost and regained Redis connection does: every answer is forgotten.
        access_session_cache.clear()
        await _announce("entity_updated")

        await ada.until(lambda s: s.heard("entity_updated"))
        assert ada.closed is None
        # The renewed token has to work, so asking may not have ended the session.
        assert await validate_access_session(_token(ADA, LAPTOP))

        late = Socket("/ws", ada.token)
        async with late.open(app):
            await late.until(lambda s: s.closed is not None)
            assert late.closed == 1008

        await _renewable_until(auth, LAPTOP, timedelta(seconds=-1))
        access_session_cache.clear()
        await _announce("entity_deleted")
        await ada.until(lambda s: s.closed is not None)
        assert ada.closed == 1008
        assert not ada.heard("entity_deleted")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "dropped", "asks"),
    [
        ("/ws", 1011, (socket_auth, "validate_access_session")),
        ("/ws", 1011, (sockets, "resolve_auth_context")),
        ("/logs/stream", 1013, (socket_auth, "validate_access_session")),
        ("/logs/stream", 1013, (log_routes, "get_user_by_id")),
    ],
)
async def test_a_store_that_does_not_answer_refuses_nobody(
    auth: SurrealAuthClient,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    dropped: int,
    asks: tuple[object, str],
) -> None:
    """1008 tells a client that its access has ended, so an outage needs another code."""
    buffer = LogBuffer()
    monkeypatch.setattr(LogBuffer, "get", lambda *_: buffer)
    ada, late = Socket(path, _token(ADA, LAPTOP)), Socket(path, _token(ADA, LAPTOP))
    async with ada.open(app):
        await asyncio.sleep(0)
        monkeypatch.setattr(*asks, AsyncMock(side_effect=TimeoutError))
        await _announce("entity_updated")
        _write(buffer, "a line")

        await ada.until(lambda s: s.closed is not None)
        assert ada.closed == dropped
        assert ada.received == []

    async with late.open(app):
        await late.until(lambda s: s.closed is not None)
        assert late.closed == 1013


def _write(buffer: LogBuffer, line: str) -> None:
    entry = MagicMock()
    entry.to_dict.return_value = {"event": line}
    buffer.append(entry)


@pytest.mark.asyncio
async def test_the_log_stream_ends_with_the_administrators_session(
    auth: SurrealAuthClient, app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    buffer = LogBuffer()
    monkeypatch.setattr(LogBuffer, "get", lambda *_: buffer)

    phone = Socket("/logs/stream", _token(ADA, PHONE))
    async with phone.open(app):
        await asyncio.sleep(0)
        _write(buffer, "before")
        await phone.until(lambda s: s.heard("before"))

        await _sign_out()
        _write(buffer, "after")

        await phone.until(lambda s: s.closed is not None)
        assert phone.closed == 1008
        assert not phone.heard("after")


@pytest.mark.asyncio
async def test_access_is_asked_about_again_only_when_it_may_have_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now, asked = 1000.0, 0
    monkeypatch.setattr(socket_auth.time, "monotonic", lambda: now)

    async def allowed() -> bool:
        nonlocal asked
        asked += 1
        if asked == 2:
            access_session_cache.invalidate(uuid4())
        return True

    access = LiveAccess(allowed)
    for _ in range(3):
        assert await access.holds()
    assert asked == 1

    access_session_cache.invalidate(uuid4())
    for _ in range(3):
        assert await access.holds()
    # The second answer was overtaken by a change while it was being given.
    assert asked == 3

    now += RECHECK_SECONDS
    for _ in range(3):
        assert await access.holds()
    assert asked == 4
