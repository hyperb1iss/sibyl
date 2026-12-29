"""A new password ends the sessions and the sign-ins the old one opened."""

from __future__ import annotations

import re
import secrets
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from functools import partial
from itertools import count
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from mcp.server.auth.provider import AuthorizationParams, TokenError
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import AnyUrl

from sibyl.api.errors import VALIDATION_ERROR, http_exception_payload, sanitize_error_text
from sibyl.api.routes import auth as auth_routes, users as user_routes
from sibyl.auth.dependencies import get_auth_context
from sibyl.auth.jwt import create_access_token
from sibyl.auth.mcp_oauth import SibylMcpOAuthProvider
from sibyl.auth.passwords import hash_password
from sibyl.auth.primitives import DeviceTokenError
from sibyl.persistence.auth_common import UserNotFoundError
from sibyl.persistence.auth_runtime import request_user_deletion
from sibyl.persistence.surreal import organization_runtime
from sibyl.persistence.surreal.auth_runtime import _common as auth_common, users as auth_users
from sibyl.persistence.surreal.auth_runtime.api_keys import (
    create_api_key_for_user,
    revoke_api_key_for_user,
)
from sibyl.persistence.surreal.auth_runtime.device_authorization import (
    approve_device_authorization,
    exchange_device_code,
    start_device_authorization,
)
from sibyl.persistence.surreal.auth_runtime.login import (
    login_github_identity,
    login_local_user,
    login_oidc_identity,
)
from sibyl.persistence.surreal.auth_runtime.password_reset import (
    _hash_reset_token,
    confirm_password_reset,
)
from sibyl.persistence.surreal.auth_runtime.sessions import (
    create_session_record,
    list_user_sessions,
    revoke_all_user_sessions,
    validate_access_session,
)
from sibyl_core.auth import GitHubUserIdentity
from sibyl_core.backends.surreal import SurrealAuthClient, dedicated_client
from sibyl_core.backends.surreal.auth_schema import bootstrap_auth_schema
from sibyl_core.backends.surreal.records import normalize_records, utcnow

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
@pytest.mark.parametrize(
    ("account", "current_password", "status", "message"),
    [
        ("kind = 'user'", "a guess", 400, "Invalid current password"),
        ("kind = 'user'", None, 400, "Current password is required"),
        ("password_hash = NONE", "a guess", 400, "This account has no password to change"),
        ("kind = 'service'", "a guess", 403, "A bot has no email or password."),
    ],
)
async def test_a_refused_password_change_says_why(
    auth: SurrealAuthClient,
    account: str,
    current_password: str | None,
    status: int,
    message: str,
) -> None:
    await auth.execute_query(f"UPDATE users SET {account} WHERE uuid = $user;", user=str(USER))  # noqa: S608
    change = {"current_password": current_password, "new_password": "the new password"}
    async with _signed_in(auth) as client:
        refused = await client.patch("/auth/me", json=change)

    assert refused.status_code == status
    detail = refused.json()["detail"]
    assert http_exception_payload(HTTPException(status, detail), "request")["message"] == message
    assert sanitize_error_text(f"{message}: hunter2") == VALIDATION_ERROR


async def _reset_link() -> str:
    token = secrets.token_urlsafe()
    async with auth_common.surreal_auth_client_scope() as auth:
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
    return token


async def _reset(client: httpx.AsyncClient) -> httpx.Response:
    return await client.post(
        "/users/password/reset/confirm",
        json={"token": await _reset_link(), "new_password": "the new password"},
    )


@pytest.mark.asyncio
async def test_a_password_reset_ends_every_session(auth: SurrealAuthClient) -> None:
    async with _signed_in(auth) as client:
        response = await _reset(client)

    assert response.status_code == 204, response.text
    assert await _signed_in_devices(USER) == set()
    assert await _signed_in_devices(SOMEONE_ELSE) == {"other"}


async def _sign_out_elsewhere(client: httpx.AsyncClient) -> httpx.Response:
    return await client.delete("/users/me/sessions")


async def _delete_account(client: httpx.AsyncClient) -> httpx.Response:
    await request_user_deletion(user_id=USER, organization_id=None, request=None)
    return httpx.Response(204)


async def _browser(user: UUID) -> UUID:
    """The session of a browser this person is signed in with."""
    session = await create_session_record(
        user_id=user, token=secrets.token_urlsafe(), expires_at=utcnow() + timedelta(hours=1)
    )
    return session.id


async def _approved_device(user: UUID) -> str:
    """A device code its owner approved, before the device came back for its tokens."""
    pending, device_code = await start_device_authorization(
        client_name="a laptop",
        scope="mcp",
        expires_in=timedelta(minutes=10),
        poll_interval_seconds=5,
    )
    assert await approve_device_authorization(
        user_id=user,
        session_id=await _browser(user),
        user_code=pending.user_code,
        request=None,
    )
    return device_code


MCP_CLIENT = OAuthClientInformationFull(
    client_id="an-agent", redirect_uris=[AnyUrl("http://localhost:1455/callback")]
)


async def _mcp_request(provider: SibylMcpOAuthProvider) -> str:
    """The key of a sign-in an MCP client asked for."""
    login = await provider.authorize(
        MCP_CLIENT,
        AuthorizationParams(
            state=None,
            scopes=["mcp"],
            code_challenge="challenge",
            redirect_uri=AnyUrl("http://localhost:1455/callback"),
            redirect_uri_provided_explicitly=True,
        ),
    )
    return httpx.URL(login).params["req"]


async def _approved_mcp_code(provider: SibylMcpOAuthProvider, user: UUID) -> str:
    """An authorization code its owner approved, before the client exchanged it."""
    sent_back = await provider._issue_code(
        await _mcp_request(provider),
        user_id=user,
        session_id=await _browser(user),
        organization_id=uuid4(),
        require_authenticated=False,
    )
    return httpx.URL(sent_back.headers["location"]).params["code"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "end", [_change, _update_account, _reset, _sign_out_elsewhere, _delete_account]
)
async def test_a_sign_in_approved_earlier_ends_with_the_sessions(
    auth: SurrealAuthClient,
    monkeypatch: pytest.MonkeyPatch,
    end: Callable[[httpx.AsyncClient], Awaitable[httpx.Response]],
) -> None:
    """Whoever was let in a minute before the new password must not get in a minute after."""
    monkeypatch.setattr(
        auth_users, "soft_delete_private_raw_captures_for_user", AsyncMock(return_value=0)
    )
    monkeypatch.setattr(auth_users, "log_memory_audit_event", AsyncMock())
    provider = SibylMcpOAuthProvider()
    device_code = await _approved_device(USER)
    mcp_code = await _approved_mcp_code(provider, USER)
    other_device_code = await _approved_device(SOMEONE_ELSE)
    other_mcp_code = await _approved_mcp_code(provider, SOMEONE_ELSE)

    async with _signed_in(auth) as client:
        response = await end(client)
    assert response.is_success, response.text

    with pytest.raises(DeviceTokenError) as refused:
        await exchange_device_code(device_code=device_code)
    assert refused.value.error == "access_denied"
    assert await provider.load_authorization_code(MCP_CLIENT, mcp_code) is None
    assert await exchange_device_code(device_code=other_device_code)
    assert await provider.load_authorization_code(MCP_CLIENT, other_mcp_code)


async def _new_password() -> None:
    await auth_users.update_auth_user(
        user_id=USER,
        name=None,
        avatar_url=None,
        current_password="the old password",
        new_password="the new password",
        organization_id=None,
        request=None,
    )


async def _sign_out_everywhere() -> None:
    await revoke_all_user_sessions(user_id=USER)


# A sign-in in two parts: what overlaps the end of all sessions, and how the
# result becomes an access token once both are over.
type SignIn = tuple[Callable[[], Awaitable[object]], Callable[[object], Awaitable[str | None]]]


async def _collect_device(device_code: object) -> str | None:
    try:
        return str((await exchange_device_code(device_code=str(device_code)))["access_token"])
    except DeviceTokenError:
        return None


async def _collect_mcp(code: object) -> str | None:
    provider = SibylMcpOAuthProvider()
    approved = await provider.load_authorization_code(MCP_CLIENT, str(code))
    if approved is None:
        return None
    try:
        return (await provider.exchange_authorization_code(MCP_CLIENT, approved)).access_token
    except TokenError:
        return None


async def _collected(token: object) -> str | None:
    return token if isinstance(token, str) else None


async def _password_sign_in(auth: SurrealAuthClient) -> SignIn:
    old = hash_password("the old password")
    await auth.execute_query(
        "UPDATE users SET password_salt = $salt, password_hash = $hash WHERE uuid = $user;",
        salt=old.salt_hex,
        hash=old.hash_hex,
        user=str(USER),
    )

    async def sign_in() -> str | None:
        issued = await login_local_user(
            email="ada@example.test", password="the old password", request=None
        )
        return issued.access_token if issued else None

    return sign_in, _collected


async def _device_exchange(auth: SurrealAuthClient) -> SignIn:
    return partial(_collect_device, await _approved_device(USER)), _collected


async def _mcp_exchange(auth: SurrealAuthClient) -> SignIn:
    code = await _approved_mcp_code(SibylMcpOAuthProvider(), USER)
    return partial(_collect_mcp, code), _collected


async def _device_approval(auth: SurrealAuthClient) -> SignIn:
    session_id = await _browser(USER)
    pending, device_code = await start_device_authorization(
        client_name="a laptop",
        scope="mcp",
        expires_in=timedelta(minutes=10),
        poll_interval_seconds=5,
    )

    async def approve() -> str:
        await approve_device_authorization(
            user_id=USER, session_id=session_id, user_code=pending.user_code, request=None
        )
        return device_code

    return approve, _collect_device


async def _mcp_approval(auth: SurrealAuthClient, *, by_choosing: bool = False) -> SignIn:
    provider = SibylMcpOAuthProvider()
    session_id = await _browser(USER)
    request_id = await _mcp_request(provider)
    if by_choosing:
        await provider._authorizations.mark_authenticated(
            request_id, user_id=USER, authenticated_expires_at=utcnow() + timedelta(minutes=5)
        )

    async def approve() -> str | None:
        sent_back = await provider._issue_code(
            request_id,
            user_id=USER,
            session_id=session_id,
            organization_id=uuid4(),
            require_authenticated=by_choosing,
        )
        return httpx.URL(sent_back.headers.get("location", "")).params.get("code")

    return approve, _collect_mcp


async def _mcp_organization_choice(auth: SurrealAuthClient) -> SignIn:
    """Someone in several organizations signs in first, and picks one on the next page."""
    return await _mcp_approval(auth, by_choosing=True)


async def _run_with(
    auth: SurrealAuthClient,
    outer: Callable[[], Awaitable[object]],
    inner: Callable[[], Awaitable[object]],
    *,
    query_number: int,
    before: bool,
) -> tuple[object, object, bool]:
    """Run ``outer``, and all of ``inner`` right before or after one of its queries."""
    execute = auth.execute_query
    queries = count()
    inner_result: list[object] = []

    async def execute_beside_inner(query: str, **params: object) -> object:
        if next(queries) != query_number:
            return await execute(query, **params)
        with pytest.MonkeyPatch.context() as undisturbed:
            undisturbed.setattr(auth, "execute_query", execute)
            if before:
                inner_result.append(await inner())
            answer = await execute(query, **params)
            if not before:
                inner_result.append(await inner())
        return answer

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(auth, "execute_query", execute_beside_inner)
        outer_result = await outer()
    return outer_result, next(iter(inner_result), None), bool(inner_result)


@pytest.mark.asyncio
@pytest.mark.parametrize("before", [True, False], ids=["before_a_query", "after_a_query"])
@pytest.mark.parametrize("end_first", [True, False], ids=["end_overlapped", "sign_in_overlapped"])
@pytest.mark.parametrize(
    ("prepare", "end"),
    [
        (_password_sign_in, _new_password),
        (_device_exchange, _sign_out_everywhere),
        (_mcp_exchange, _sign_out_everywhere),
        (_device_approval, _sign_out_everywhere),
        (_mcp_approval, _sign_out_everywhere),
        (_mcp_organization_choice, _sign_out_everywhere),
    ],
)
async def test_no_sign_in_outlives_the_end_of_all_sessions_it_overlaps(
    auth: SurrealAuthClient,
    prepare: Callable[[SurrealAuthClient], Awaitable[SignIn]],
    end: Callable[[], Awaitable[None]],
    end_first: bool,
    before: bool,
) -> None:
    """One runs whole at every query of the other, so each order they can take is tried."""
    for query_number in count():
        sign_in, collect = await prepare(auth)
        outer, inner = (end, sign_in) if end_first else (sign_in, end)
        outer_result, inner_result, overlapped = await _run_with(
            auth, outer, inner, query_number=query_number, before=before
        )
        if not overlapped:
            assert end_first or await validate_access_session(await collect(outer_result) or "")
            break
        token = await collect(inner_result if end_first else outer_result)
        assert token is None or not await validate_access_session(token), query_number
        assert await _signed_in_devices(USER) == set(), query_number
    assert query_number, "the two never overlapped"


async def _rename() -> None:
    await auth_users.update_auth_user(
        user_id=USER,
        name="Ada",
        avatar_url=None,
        current_password=None,
        new_password=None,
        organization_id=None,
        request=None,
    )


async def _edit_profile() -> None:
    await auth_users.patch_auth_user(
        user_id=USER, updates={"bio": "hello"}, organization_id=None, request=None
    )


async def _github_sign_in() -> None:
    await login_github_identity(
        identity=GitHubUserIdentity(id=7, login="ada", email="ada@example.test"), request=None
    )


async def _delete_ada() -> None:
    await request_user_deletion(user_id=USER, organization_id=None, request=None)


async def _lost(call: Callable[[], Awaitable[object]]) -> bool:
    """Whether a call was refused because the account changed under it."""
    try:
        await call()
    except (HTTPException, UserNotFoundError, ValueError):
        return True
    return False


async def _ada(auth: SurrealAuthClient) -> dict[str, object]:
    rows = await auth.execute_query("SELECT * FROM users WHERE uuid = $user;", user=str(USER))
    return normalize_records(rows)[0]


async def _ada_again(auth: SurrealAuthClient) -> None:
    """Put the account back as each round starts, with one session."""
    old = hash_password("the old password")
    await auth.execute_query(
        "UPDATE users SET password_salt = $salt, password_hash = $hash, github_id = 7, "
        "deleted_at = NONE WHERE uuid = $user;",
        salt=old.salt_hex,
        hash=old.hash_hex,
        user=str(USER),
    )
    await _browser(USER)


@pytest.mark.asyncio
@pytest.mark.parametrize("lock_out", [_new_password, _delete_ada])
@pytest.mark.parametrize("write", [_rename, _edit_profile, _github_sign_in, _new_password])
async def test_no_other_write_undoes_a_new_password_or_a_deletion(
    auth: SurrealAuthClient,
    monkeypatch: pytest.MonkeyPatch,
    write: Callable[[], Awaitable[object]],
    lock_out: Callable[[], Awaitable[object]],
) -> None:
    """A stolen session can save the profile in a loop until one save overlaps the lockout."""
    monkeypatch.setattr(
        auth_users, "soft_delete_private_raw_captures_for_user", AsyncMock(return_value=0)
    )
    monkeypatch.setattr(auth_users, "log_memory_audit_event", AsyncMock())

    async def lock_out_and_look() -> dict[str, object] | None:
        return None if await _lost(lock_out) else await _ada(auth)

    for query_number in count():
        await _ada_again(auth)
        _, locked_out, overlapped = await _run_with(
            auth,
            partial(_lost, write),
            lock_out_and_look,
            query_number=query_number,
            before=False,
        )
        if not overlapped:
            break
        # Only another new password, saved first, may refuse the lockout.
        assert isinstance(locked_out, dict) or (write is lock_out and query_number)
        if isinstance(locked_out, dict):
            ada = await _ada(auth)
            for column in ("password_salt", "password_hash", "deleted_at"):
                assert ada.get(column) == locked_out.get(column), (query_number, column)
    assert query_number, "the two never overlapped"


@pytest.mark.asyncio
async def test_a_profile_edit_saves_what_it_names_and_nothing_else(
    auth: SurrealAuthClient,
) -> None:
    async def edit(**updates: object) -> dict[str, object]:
        await auth_users.patch_auth_user(
            user_id=USER, updates=updates, organization_id=None, request=None
        )
        return await _ada(auth)

    first = await edit(avatar_url="https://ada.test/a.png", bio="hello")
    second = await edit(avatar_url=None, timezone="Europe/London")

    assert first["avatar_url"] == "https://ada.test/a.png"
    assert second.get("avatar_url") is None
    assert second["timezone"] == "Europe/London"
    assert second["bio"] == "hello"
    named = {"avatar_url", "timezone", "updated_at"}
    assert {k: v for k, v in second.items() if k not in named} == {
        k: v for k, v in first.items() if k not in named
    }


@pytest.mark.asyncio
async def test_a_company_sign_in_keeps_the_admin_role_given_meanwhile(
    auth: SurrealAuthClient,
) -> None:
    await auth.execute_query(
        "CREATE organizations CONTENT $record;",
        record={"uuid": str(uuid4()), "name": "Acme", "slug": "acme", "is_personal": False},
    )

    async def sign_in() -> UUID:
        issued = await login_oidc_identity(
            provider_name="okta",
            issuer="https://example.okta.com",
            organization_slug="acme",
            subject="grace",
            subject_key="oidc:grace",
            email="grace@acme.test",
            name="Grace",
            avatar_url=None,
            role="member",
            claims={},
            request=Request({"type": "http", "headers": []}),
        )
        return issued.user.id

    grace = str(await sign_in())

    async def set_admin(value: bool) -> None:
        await auth.execute_query(
            "UPDATE users SET is_admin = $value WHERE uuid = $user;", value=value, user=grace
        )

    for query_number in count():
        await set_admin(False)
        _, _, overlapped = await _run_with(
            auth, sign_in, partial(set_admin, True), query_number=query_number, before=False
        )
        if not overlapped:
            break
        rows = await auth.execute_query("SELECT is_admin FROM users WHERE uuid = $u;", u=grace)
        assert rows == [{"is_admin": True}], query_number
    assert query_number, "the two never overlapped"


@pytest.mark.asyncio
async def test_one_reset_link_sets_one_password(auth: SurrealAuthClient) -> None:
    for query_number in count():
        token = await _reset_link()
        saved: list[str] = []

        async def reset(password: str, token: str = token, saved: list[str] = saved) -> None:
            await confirm_password_reset(token, password)
            saved.append(password)

        _, _, overlapped = await _run_with(
            auth,
            partial(_lost, partial(reset, "the first password")),
            partial(_lost, partial(reset, "the second password")),
            query_number=query_number,
            before=False,
        )
        assert len(saved) == 1, query_number
        assert await login_local_user(email="ada@example.test", password=saved[0], request=None)
        if not overlapped:
            break
    assert query_number, "the two never overlapped"


@pytest.mark.asyncio
async def test_a_deleted_account_cannot_be_reset(auth: SurrealAuthClient) -> None:
    token = await _reset_link()
    await auth.execute_query(
        "UPDATE users SET deleted_at = $now WHERE uuid = $user;", now=utcnow(), user=str(USER)
    )
    before = await _ada(auth)

    with pytest.raises(HTTPException) as refused:
        await confirm_password_reset(token, "the new password")

    assert refused.value.status_code == 400
    assert await _ada(auth) == before


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "staying"),
    [
        (_change, {"here"}),
        (_reset, set()),
        (_sign_out_elsewhere, {"here"}),
        (_delete_account, set()),
    ],
)
async def test_a_lockout_outlasts_whoever_keeps_writing_the_account(
    auth: SurrealAuthClient,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[httpx.AsyncClient], Awaitable[httpx.Response]],
    staying: set[str],
) -> None:
    """A stolen session writes the account so fast that the whole lockout loses every time."""
    monkeypatch.setattr(
        auth_users, "soft_delete_private_raw_captures_for_user", AsyncMock(return_value=0)
    )
    monkeypatch.setattr(auth_users, "log_memory_audit_event", AsyncMock())
    monkeypatch.setattr(dedicated_client, "_transaction_conflict_retry_delay", lambda _count: 0)
    send = auth._send_query
    refused: list[str] = []

    async def lose_to_the_thief(
        client: object, query: str, *, params: dict[str, object], raw: bool
    ) -> object:
        thief = "SELECT uuid FROM user_sessions WHERE device_name = 'thief' AND revoked_at = NONE;"
        if "LET $ended" in query and await send(client, thief, params={}, raw=False):
            refused.append(query)
            msg = "Transaction conflict: Write conflict. This transaction can be retried"
            raise RuntimeError(msg)
        return await send(client, query, params=params, raw=raw)

    monkeypatch.setattr(auth, "_send_query", lose_to_the_thief)
    async with _signed_in(auth) as client:
        response = await change(client)

    assert response.is_success, response.text
    assert refused, "the thief never won"
    assert await _signed_in_devices(USER) == staying


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [_change, _reset, _sign_out_elsewhere, lambda client: client.delete("/users/me")],
    ids=["change", "reset", "sign_out_elsewhere", "delete_account"],
)
async def test_a_lockout_that_gives_up_says_the_account_did_not_change(
    auth: SurrealAuthClient,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[httpx.AsyncClient], Awaitable[httpx.Response]],
) -> None:
    """It ends sessions as it tries, so whoever asked is signed out and must know why.

    The web app waits 30 seconds for the answer. Here every try takes two.
    """
    hide_memories = AsyncMock(return_value=0)
    monkeypatch.setattr(auth_users, "soft_delete_private_raw_captures_for_user", hide_memories)
    now = 0.0
    monkeypatch.setattr(auth_common, "time", SimpleNamespace(monotonic=lambda: now))
    execute = auth.execute_query

    async def always_lose(query: str, **params: object) -> object:
        nonlocal now
        if "LET $ended" in query:
            now += 2
            msg = "Transaction conflict: Write conflict. This transaction can be retried"
            raise RuntimeError(msg)
        return await execute(query, **params)

    before = await _ada(auth)
    with monkeypatch.context() as losing:
        losing.setattr(auth, "execute_query", always_lose)
        async with _signed_in(auth) as client:
            response = await change(client)

    assert now < 30
    assert response.status_code == 503, response.text
    shown = http_exception_payload(HTTPException(503, response.json()["detail"]), "request")
    assert shown["error"] == "account_busy"
    assert str(shown["message"]).startswith("Your account did not change")
    assert "signed out already" in str(shown["message"])
    assert await _ada(auth) == before
    hide_memories.assert_not_awaited()
    assert await _signed_in_devices(USER) <= {"here"}
    spent = "SELECT uuid FROM password_reset_tokens WHERE used_at != NONE;"
    assert not await auth.execute_query(spent), "the link is good for another try"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [_change, _reset, _delete_account])
async def test_a_lockout_that_cannot_end_the_sessions_changes_nothing(
    auth: SurrealAuthClient,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[httpx.AsyncClient], Awaitable[httpx.Response]],
) -> None:
    """A saved password beside sessions that live on looks like a lockout and is none."""
    monkeypatch.setattr(
        auth_users, "soft_delete_private_raw_captures_for_user", AsyncMock(return_value=0)
    )
    execute = auth.execute_query

    async def refuse_to_end_sessions(query: str, **params: object) -> object:
        broken_query = re.sub(
            r"(UPDATE user_sessions\s+SET revoked_at = )\$now", r"\1<datetime>'never'", query
        )
        return await execute(broken_query, **params)

    before = await _ada(auth)
    with monkeypatch.context() as broken:
        broken.setattr(auth, "execute_query", refuse_to_end_sessions)
        async with _signed_in(auth) as client:
            with pytest.raises(Exception, match="never"):
                await change(client)

    assert await _ada(auth) == before
    spent = "SELECT uuid FROM password_reset_tokens WHERE used_at != NONE;"
    assert not await auth.execute_query(spent), "the link is good for another try"


@pytest.mark.asyncio
async def test_revoking_a_key_does_not_bring_back_a_deleted_one(auth: SurrealAuthClient) -> None:
    """An organization can be deleted, keys and all, while one of them is being revoked."""
    organization_id = uuid4()
    for query_number in count():
        key, _ = await create_api_key_for_user(
            organization_id=organization_id,
            user_id=USER,
            name="a key",
            live=False,
            scopes=["mcp"],
            expires_at=None,
            request=None,
        )
        _, _, overlapped = await _run_with(
            auth,
            partial(
                revoke_api_key_for_user,
                api_key_id=key.id,
                organization_id=organization_id,
                actor_user_id=USER,
                actor_org_role="owner",
                request=None,
            ),
            partial(auth.execute_query, "DELETE api_keys;"),
            query_number=query_number,
            before=False,
        )
        left = normalize_records(await auth.execute_query("SELECT revoked_at FROM api_keys;"))
        if not overlapped:
            assert left[0]["revoked_at"] is not None
            break
        assert left == [], query_number
    assert query_number, "the two never overlapped"


@pytest.mark.asyncio
async def test_an_mcp_client_is_signed_out_with_the_other_sessions(
    auth: SurrealAuthClient,
) -> None:
    provider = SibylMcpOAuthProvider()
    code = await provider.load_authorization_code(
        MCP_CLIENT, await _approved_mcp_code(provider, USER)
    )
    assert code is not None
    tokens = await provider.exchange_authorization_code(MCP_CLIENT, code)
    assert tokens.refresh_token is not None
    assert await provider.load_access_token(tokens.access_token)
    assert await provider.load_refresh_token(MCP_CLIENT, tokens.refresh_token)

    async with _signed_in(auth) as client:
        assert (await _change(client)).is_success

    assert await provider.load_access_token(tokens.access_token) is None
    assert await provider.load_refresh_token(MCP_CLIENT, tokens.refresh_token) is None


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


@pytest.mark.asyncio
async def test_a_request_let_in_before_its_session_ended_gets_no_new_one(
    auth: SurrealAuthClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Moving to another organization replaces the session's tokens, never the session."""
    monkeypatch.setattr(
        organization_runtime, "surreal_auth_client_scope", auth_common.surreal_auth_client_scope
    )
    organization_id = uuid4()
    await auth.execute_query(
        "CREATE organizations CONTENT $organization; "
        "CREATE organization_members CONTENT $membership;",
        organization={"uuid": str(organization_id), "name": "Acme", "slug": "acme"},
        membership={
            "uuid": str(uuid4()),
            "organization_id": str(organization_id),
            "user_id": str(USER),
            "role": "member",
        },
    )
    session_id = uuid4()
    token = create_access_token(user_id=USER, session_id=session_id)
    await create_session_record(
        user_id=USER, token=token, expires_at=utcnow() + timedelta(hours=1), session_id=session_id
    )
    request = Request({"type": "http", "headers": [(b"authorization", f"Bearer {token}".encode())]})
    moved = await organization_runtime.switch_org(request=request, slug="acme", user_id=USER)
    assert await validate_access_session(moved.access_token)

    await _sign_out_everywhere()

    with pytest.raises(HTTPException) as refused:
        await organization_runtime.switch_org(request=request, slug="acme", user_id=USER)
    assert refused.value.status_code == 401
    assert await _signed_in_devices(USER) == set()
