"""A new password ends the sessions the old one opened."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from sibyl.api.routes import auth as auth_routes, users as user_routes
from sibyl.auth.dependencies import get_auth_context
from sibyl.auth.jwt import create_access_token
from sibyl.auth.passwords import hash_password
from sibyl.persistence.surreal.auth_runtime import _common as auth_common
from sibyl.persistence.surreal.auth_runtime.password_reset import _hash_reset_token
from sibyl.persistence.surreal.auth_runtime.sessions import list_user_sessions
from sibyl_core.backends.surreal import SurrealAuthClient
from sibyl_core.backends.surreal.auth_schema import bootstrap_auth_schema
from sibyl_core.backends.surreal.records import utcnow

USER = UUID("00000000-0000-0000-0000-0000000000aa")
SOMEONE_ELSE = UUID("00000000-0000-0000-0000-0000000000bb")
HERE = UUID("00000000-0000-0000-0000-0000000000cc")


@pytest.fixture
async def auth(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SurrealAuthClient]:
    client = SurrealAuthClient(url="memory://", namespace=f"passwords_{uuid4().hex}")
    await bootstrap_auth_schema(client)

    @asynccontextmanager
    async def scope() -> AsyncIterator[SurrealAuthClient]:
        yield client

    monkeypatch.setattr(auth_common, "surreal_auth_client_scope", scope)
    password = hash_password("the old password")
    for user, name in ((USER, "ada"), (SOMEONE_ELSE, "grace")):
        await client.execute_query(
            "CREATE users CONTENT $record;",
            record={
                "uuid": str(user),
                "email": f"{name}@example.test",
                "name": name,
                "password_salt": password.salt_hex,
                "password_hash": password.hash_hex,
                "password_iterations": password.iterations,
            },
        )
    sessions = auth_common.SurrealSessionRepository.from_client(client)
    for user, device in (
        (USER, "here"),
        (USER, "phone"),
        (USER, "thief"),
        (SOMEONE_ELSE, "other"),
    ):
        session_id = HERE if device == "here" else uuid4()
        await sessions.create_session(
            user_id=user,
            token=create_access_token(user_id=user, session_id=session_id),
            expires_at=utcnow() + timedelta(hours=1),
            session_id=session_id,
            device_name=device,
        )
    try:
        yield client
    finally:
        await client.close()


def _token_from_before_a_refresh() -> str:
    """Still valid, but no longer the one its session stores."""
    return create_access_token(user_id=USER, session_id=HERE, expires_in=timedelta(minutes=1))


@asynccontextmanager
async def _signed_in(auth: SurrealAuthClient) -> AsyncIterator[httpx.AsyncClient]:
    app = FastAPI()
    app.include_router(user_routes.router)
    app.include_router(auth_routes.router)
    app.dependency_overrides[get_auth_context] = lambda: SimpleNamespace(
        user=SimpleNamespace(id=USER),
        organization=None,
        api_key_id=None,
        api_key_project_ids=None,
        api_key_memory_space_ids=None,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {_token_from_before_a_refresh()}"},
    ) as client:
        yield client


async def _signed_in_devices(user: UUID) -> set[str | None]:
    return {session.device_name for session in await list_user_sessions(user_id=user)}


async def _change(client: httpx.AsyncClient) -> httpx.Response:
    return await client.post(
        "/users/me/password",
        json={"current_password": "the old password", "new_password": "the new password"},
    )


async def _update_account(client: httpx.AsyncClient) -> httpx.Response:
    return await client.patch(
        "/auth/me",
        json={"current_password": "the old password", "new_password": "the new password"},
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [_change, _update_account])
async def test_a_password_change_keeps_only_the_session_that_made_it(
    auth: SurrealAuthClient, change: Callable[[httpx.AsyncClient], Awaitable[httpx.Response]]
) -> None:
    async with _signed_in(auth) as client:
        response = await change(client)

    assert response.is_success, response.text
    assert await _signed_in_devices(USER) == {"here"}
    assert await _signed_in_devices(SOMEONE_ELSE) == {"other"}


@pytest.mark.asyncio
async def test_signing_out_everywhere_else_keeps_the_session_that_asked(
    auth: SurrealAuthClient,
) -> None:
    async with _signed_in(auth) as client:
        before = await client.get("/users/me/sessions")
        response = await client.delete("/users/me/sessions")

    assert [s["id"] for s in before.json() if s["is_current"]] == [str(HERE)]
    assert response.json() == {"revoked": 2}
    assert await _signed_in_devices(USER) == {"here"}


@pytest.mark.asyncio
async def test_a_refused_password_change_signs_nobody_out(auth: SurrealAuthClient) -> None:
    async with _signed_in(auth) as client:
        refused = await client.post(
            "/users/me/password",
            json={"current_password": "a guess", "new_password": "the new password"},
        )
        renamed = await client.patch("/auth/me", json={"name": "Ada"})

    assert refused.status_code == 400
    assert renamed.is_success, renamed.text
    assert await _signed_in_devices(USER) == {"here", "phone", "thief"}


@pytest.mark.asyncio
async def test_a_password_reset_ends_every_session(auth: SurrealAuthClient) -> None:
    token = secrets.token_urlsafe()
    await auth.execute_query(
        "CREATE password_reset_tokens CONTENT $record;",
        record={
            "uuid": str(uuid4()),
            "user_id": str(USER),
            "token_hash": _hash_reset_token(token),
            "expires_at": utcnow() + timedelta(minutes=5),
            "created_at": utcnow(),
        },
    )

    async with _signed_in(auth) as client:
        response = await client.post(
            "/users/password/reset/confirm",
            json={"token": token, "new_password": "the new password"},
        )

    assert response.status_code == 204, response.text
    assert await _signed_in_devices(USER) == set()
    assert await _signed_in_devices(SOMEONE_ELSE) == {"other"}


@pytest.mark.asyncio
async def test_a_signed_in_browser_cannot_move_the_account_to_another_address(
    auth: SurrealAuthClient,
) -> None:
    """Resets are mailed to it, so whoever moves it owns the account."""
    async with _signed_in(auth) as client:
        alone = await client.patch("/auth/me", json={"email": "thief@example.test"})
        beside_a_name = await client.patch(
            "/auth/me", json={"email": "thief@example.test", "name": "Ada"}
        )

    assert alone.status_code == 400
    assert beside_a_name.json()["user"]["email"] == "ada@example.test"
    assert beside_a_name.json()["user"]["name"] == "Ada"
