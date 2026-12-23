from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException

from sibyl.auth.api_key_common import api_key_prefix, hash_api_key
from sibyl.auth.passwords import hash_password, verify_password
from sibyl.auth.primitives import DeviceTokenError
from sibyl.auth.session_cache import access_session_cache
from sibyl.persistence import graph_runtime
from sibyl.persistence.surreal import auth as surreal_auth, auth_runtime as surreal_auth_runtime
from sibyl.persistence.surreal.auth_runtime import (
    _common as auth_common,
    api_keys as auth_api_keys,
    login as auth_login,
    users as auth_users,
)
from sibyl_core.auth import AuthSession, OrganizationRole, ProjectRole

pytestmark = pytest.mark.usefixtures("scripted_membership_writes")


class _StaticAuthClientScope:
    def __init__(self, client: object) -> None:
        self._client = client

    async def __aenter__(self) -> object:
        return self._client

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        return False


class _RecordingAuthClient:
    def __init__(self, response: object) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **kwargs: object) -> object:
        self.calls.append((query, kwargs))
        return self.response


class _SequenceAuthClient:
    def __init__(self, responses: list[object]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **kwargs: object) -> object:
        self.calls.append((query, kwargs))
        if not self.responses:
            raise AssertionError("unexpected query")
        return self.responses.pop(0)

    async def execute_query_raw(self, query: str, **kwargs: object) -> object:
        self.calls.append((query, kwargs))
        if not self.responses:
            raise AssertionError("unexpected query")
        return self.responses.pop(0)


@pytest.mark.asyncio
async def test_authenticate_local_user_burns_password_check_for_missing_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _RecordingAuthClient([])
    burn = MagicMock()
    monkeypatch.setattr(auth_users, "_auth_client_scope", lambda: _StaticAuthClientScope(client))
    monkeypatch.setattr(auth_users, "verify_password_timing_floor", burn)

    result = await auth_users.authenticate_local_user(
        email="missing@example.com",
        password="candidate-password",
    )

    assert result is None
    burn.assert_called_once_with(
        "candidate-password",
        iterations=auth_users.config_module.settings.password_iterations,
    )


@pytest.mark.asyncio
async def test_authenticate_local_user_burns_password_check_for_empty_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _RecordingAuthClient([])
    burn = MagicMock()
    monkeypatch.setattr(auth_users, "_auth_client_scope", lambda: _StaticAuthClientScope(client))
    monkeypatch.setattr(auth_users, "verify_password_timing_floor", burn)

    result = await auth_users.authenticate_local_user(
        email="nova@example.com",
        password="",
    )

    assert result is None
    assert client.calls == []
    burn.assert_called_once_with(
        "",
        iterations=auth_users.config_module.settings.password_iterations,
    )


@pytest.mark.asyncio
async def test_replace_record_preserves_full_record_when_surreal_returns_id_only() -> None:
    record_id = uuid4()
    client = _RecordingAuthClient([{"id": f"users:{record_id.hex}"}])
    repo = surreal_auth_runtime._SurrealRepository(client)
    record = {
        "uuid": str(record_id),
        "email": "bliss@example.com",
        "name": "Bliss",
        "bio": None,
        "timezone": "America/Los_Angeles",
    }

    written = await repo.replace_record("users", uuid=record_id, record=record)

    assert written["email"] == "bliss@example.com"
    assert written["bio"] is None
    assert written["timezone"] == "America/Los_Angeles"


def test_auth_user_namespace_defaults_missing_optional_profile_fields() -> None:
    user_id = uuid4()
    created_at = datetime.now(UTC).replace(tzinfo=None)

    user = surreal_auth_runtime._auth_user_namespace(
        {
            "uuid": str(user_id),
            "email": "bliss@example.com",
            "name": "Bliss",
            "created_at": created_at,
        }
    )

    assert user is not None
    assert user.id == user_id
    assert user.avatar_url is None
    assert user.bio is None
    assert user.timezone == "UTC"
    assert user.preferences == {}
    assert user.email_verified_at is None
    assert user.created_at == created_at


def test_device_request_namespace_defaults_missing_optional_fields() -> None:
    # client_name is option<string>; rows predating the scope/status defaults
    # also omit those keys. The approval and exchange paths read them directly.
    request_row = auth_common._device_request_namespace(
        {
            "uuid": str(uuid4()),
            "user_code": "ABCD-1234",
            "device_code_hash": "hash",
            "created_at": datetime.now(UTC).replace(tzinfo=None),
            "expires_at": datetime.now(UTC) + timedelta(minutes=5),
        }
    )

    assert request_row is not None
    assert request_row.user_code == "ABCD-1234"
    assert request_row.client_name is None
    assert request_row.scope is None
    assert request_row.status is None


def _auth_session(*, organization_id=None) -> AuthSession:
    return AuthSession(
        id=uuid4(),
        user_id=uuid4(),
        organization_id=organization_id,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
        refresh_token_expires_at=datetime.now(UTC) + timedelta(days=30),
        last_active_at=datetime.now(UTC),
        device_name="mcp_oauth",
        device_type="mcp",
    )


@pytest.fixture(autouse=True)
def clear_access_session_cache() -> Iterator[None]:
    access_session_cache.clear()
    yield
    access_session_cache.clear()


@pytest.mark.asyncio
async def test_surreal_auth_client_scope_reuses_shared_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clients: list[SimpleNamespace] = []

    async def close_client(client: SimpleNamespace) -> None:
        client.closed = True

    def build_client() -> SimpleNamespace:
        client = SimpleNamespace(closed=False)
        client.close = lambda: close_client(client)
        clients.append(client)
        return client

    await surreal_auth.close_shared_surreal_auth_client()
    monkeypatch.setattr(surreal_auth, "build_surreal_auth_client", build_client)

    try:
        async with (
            surreal_auth.surreal_auth_client_scope() as first,
            surreal_auth.surreal_auth_client_scope() as second,
        ):
            assert first is second
        assert clients == [first]
        assert clients[0].closed is False
    finally:
        await surreal_auth.close_shared_surreal_auth_client()

    assert clients[0].closed is True


def test_surreal_auth_builder_uses_configured_pool_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    class FakeSurrealAuthClient:
        def __init__(self, **kwargs: object) -> None:
            captured.update(kwargs)

    monkeypatch.setattr(surreal_auth, "SurrealAuthClient", FakeSurrealAuthClient)
    monkeypatch.setattr(surreal_auth.config_module.settings, "surreal_pool_size", 8)
    monkeypatch.setattr(surreal_auth.config_module.settings, "surreal_auth_pool_size", 13)

    surreal_auth.build_surreal_auth_client()

    assert captured["pool_size"] == 13


def test_surreal_auth_runtime_exports_neutral_surface() -> None:
    assert "start_device_authorization" in surreal_auth_runtime.__all__
    assert "exchange_device_code" in surreal_auth_runtime.__all__
    assert "list_accessible_project_graph_ids" in surreal_auth_runtime.__all__
    assert "create_memory_space" in surreal_auth_runtime.__all__
    assert "add_memory_space_member" in surreal_auth_runtime.__all__
    assert "list_memory_space_members" in surreal_auth_runtime.__all__
    assert "create_team_record" in surreal_auth_runtime.__all__
    assert "add_team_member_record" in surreal_auth_runtime.__all__
    assert "link_team_project_record" in surreal_auth_runtime.__all__
    assert "resolve_auth_context" in surreal_auth_runtime.__all__
    assert "validate_access_session" in surreal_auth_runtime.__all__
    assert "load_oauth_client_registration" in surreal_auth_runtime.__all__
    assert "save_oauth_client_registration" in surreal_auth_runtime.__all__
    assert "request_user_deletion" in surreal_auth_runtime.__all__


def test_deleting_a_patched_seam_restores_every_submodule() -> None:
    name = "_ensure_personal_org_membership_record"
    submodules = (auth_common, auth_login, auth_users)
    original = getattr(auth_common, name)
    fake = object()

    setattr(surreal_auth_runtime, name, fake)
    try:
        assert [getattr(module, name) for module in submodules] == [fake] * 3
    finally:
        delattr(surreal_auth_runtime, name)

    assert [getattr(module, name) for module in submodules] == [original] * 3
    assert name not in vars(surreal_auth_runtime)
    assert getattr(surreal_auth_runtime, name) is original


def test_assigning_a_seam_back_leaves_nothing_for_a_delete_to_undo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = "_ensure_personal_org_membership_record"
    original = getattr(auth_common, name)
    rebound = object()

    setattr(surreal_auth_runtime, name, object())
    setattr(surreal_auth_runtime, name, original)
    assert getattr(auth_login, name) is original

    monkeypatch.setattr(auth_login, name, rebound)
    delattr(surreal_auth_runtime, name)

    assert getattr(auth_login, name) is rebound


def test_coerce_datetime_normalizes_aware_datetime_instances() -> None:
    aware = datetime(2026, 4, 23, 16, 0, tzinfo=UTC)

    actual = surreal_auth_runtime._coerce_datetime(aware)

    assert actual == aware.replace(tzinfo=None)
    assert actual is not None
    assert actual.tzinfo is None


def test_surreal_session_repository_accepts_aware_expiry_datetimes() -> None:
    repo = surreal_auth_runtime.SurrealSessionRepository(object())
    record = {
        "expires_at": datetime.now(UTC) + timedelta(minutes=5),
        "refresh_token_expires_at": datetime.now(UTC) + timedelta(days=1),
        "revoked_at": None,
    }

    assert repo._is_session_active(record) is True
    assert repo._has_refresh_session(record) is True


@pytest.mark.asyncio
async def test_session_record_helpers_return_repository_session_without_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _auth_session(organization_id=uuid4())
    sessions = SimpleNamespace(
        create_session=AsyncMock(return_value=session),
        get_session_by_refresh_token=AsyncMock(return_value=session),
        rotate_tokens=AsyncMock(return_value=session),
    )
    select_one = AsyncMock(side_effect=AssertionError("unexpected session reload"))

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(object()),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealSessionRepository,
        "from_client",
        lambda client: sessions,
    )
    monkeypatch.setattr(surreal_auth_runtime._SurrealRepository, "select_one", select_one)

    created = await surreal_auth_runtime.create_session_record(
        user_id=session.user_id,
        organization_id=session.organization_id,
        token="access-token",
        expires_at=session.expires_at,
    )
    loaded = await surreal_auth_runtime.load_refresh_session_record("refresh-token")
    rotated = await surreal_auth_runtime.rotate_refresh_session_record(
        "refresh-token",
        new_access_token="new-access",
        new_access_expires_at=session.expires_at,
        new_refresh_token="new-refresh",
        new_refresh_expires_at=session.refresh_token_expires_at,
    )

    assert created.id == session.id
    assert loaded.id == session.id
    assert rotated.id == session.id
    assert created.user_id == session.user_id
    assert created.organization_id == session.organization_id
    select_one.assert_not_awaited()


@pytest.mark.asyncio
async def test_token_revoke_helpers_revoke_loaded_session_without_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _auth_session()
    sessions = SimpleNamespace(
        get_session_by_token=AsyncMock(return_value=session),
        get_session_by_refresh_token=AsyncMock(return_value=session),
        revoke_loaded_session=AsyncMock(return_value=True),
    )
    select_one = AsyncMock(side_effect=AssertionError("unexpected session reload"))

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(object()),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealSessionRepository,
        "from_client",
        lambda client: sessions,
    )
    monkeypatch.setattr(surreal_auth_runtime._SurrealRepository, "select_one", select_one)
    monkeypatch.setattr(
        surreal_auth_runtime,
        "verify_access_token",
        lambda token, **kwargs: {"sub": str(session.user_id)},
    )

    await surreal_auth_runtime.revoke_access_session("access-token")
    await surreal_auth_runtime.revoke_refresh_session_record("refresh-token")

    assert sessions.revoke_loaded_session.await_count == 2
    sessions.revoke_loaded_session.assert_any_await(session)
    select_one.assert_not_awaited()


@pytest.mark.asyncio
async def test_oauth_client_registration_helpers_round_trip_payload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registration_id = uuid4()
    created_at = datetime.now(UTC)
    payload = {
        "client_id": "client1",
        "redirect_uris": ["http://127.0.0.1:9911/callback"],
        "scope": "mcp",
    }
    saved = {
        "uuid": str(registration_id),
        "client_id": "client1",
        "client_info": payload,
        "created_at": created_at,
        "updated_at": created_at,
    }
    client = _SequenceAuthClient([[], [saved], [saved]])
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    await surreal_auth_runtime.save_oauth_client_registration(
        client_id="client1",
        client_info=payload,
    )
    loaded = await surreal_auth_runtime.load_oauth_client_registration("client1")

    assert loaded == payload
    assert len(client.calls) == 3
    assert "SELECT * FROM oauth_client_registrations" in client.calls[0][0]
    assert "UPSERT oauth_client_registrations" in client.calls[1][0]
    assert client.calls[1][1]["record"]["client_info"] == payload
    assert client.calls[2][1] == {"client_id": "client1"}


@pytest.mark.asyncio
async def test_revoke_access_session_uses_sid_when_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _auth_session()
    sessions = SimpleNamespace(
        get_session_by_id=AsyncMock(return_value=session),
        get_session_by_token=AsyncMock(return_value=None),
        revoke_loaded_session=AsyncMock(return_value=True),
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(object()),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealSessionRepository,
        "from_client",
        lambda client: sessions,
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "verify_access_token",
        lambda token, **kwargs: {"sid": str(session.id), "sub": str(session.user_id)},
    )

    await surreal_auth_runtime.revoke_access_session("access-token")

    sessions.get_session_by_id.assert_awaited_once_with(session.id, include_inactive=True)
    sessions.get_session_by_token.assert_not_awaited()
    sessions.revoke_loaded_session.assert_awaited_once_with(session)
    # Marking the cache and announcing belong to revoke_loaded_session, mocked
    # here; test_session_reannouncement.py covers them against a real store.
    assert access_session_cache.get(session.id) is None


@pytest.mark.asyncio
async def test_validate_access_session_checks_active_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _auth_session()
    sessions = SimpleNamespace(get_session_by_token=AsyncMock(return_value=session))

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(object()),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealSessionRepository,
        "from_client",
        lambda client: sessions,
    )

    assert await surreal_auth_runtime.validate_access_session("access-token") is True
    sessions.get_session_by_token.assert_awaited_once_with("access-token")


@pytest.mark.asyncio
async def test_validate_access_session_uses_sid_when_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _auth_session()
    sessions = SimpleNamespace(
        get_session_by_id=AsyncMock(return_value=session),
        get_session_by_token=AsyncMock(return_value=None),
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(object()),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealSessionRepository,
        "from_client",
        lambda client: sessions,
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "decode_token_unverified",
        lambda token: {"sid": str(session.id)},
    )

    assert await surreal_auth_runtime.validate_access_session("access-token") is True
    sessions.get_session_by_id.assert_awaited_once_with(session.id)
    sessions.get_session_by_token.assert_not_awaited()


@pytest.mark.asyncio
async def test_validate_access_session_reuses_sid_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _auth_session()
    sessions = SimpleNamespace(
        get_session_by_id=AsyncMock(return_value=session),
        get_session_by_token=AsyncMock(return_value=None),
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(object()),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealSessionRepository,
        "from_client",
        lambda client: sessions,
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "decode_token_unverified",
        lambda token: {"sid": str(session.id)},
    )

    assert await surreal_auth_runtime.validate_access_session("access-token") is True
    assert await surreal_auth_runtime.validate_access_session("access-token") is True
    sessions.get_session_by_id.assert_awaited_once_with(session.id)
    sessions.get_session_by_token.assert_not_awaited()


@pytest.mark.asyncio
async def test_validate_access_session_skips_auth_scope_on_cache_hit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _auth_session()
    access_session_cache.store_session(session)

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: (_ for _ in ()).throw(AssertionError("unexpected auth scope")),
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "decode_token_unverified",
        lambda token: {"sid": str(session.id)},
    )

    assert await surreal_auth_runtime.validate_access_session("access-token") is True


@pytest.mark.asyncio
async def test_validate_access_session_rejects_cached_revocation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _auth_session()
    sessions = SimpleNamespace(
        get_session_by_id=AsyncMock(return_value=session),
        get_session_by_token=AsyncMock(return_value=None),
    )
    access_session_cache.mark_revoked(session.id)

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(object()),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealSessionRepository,
        "from_client",
        lambda client: sessions,
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "decode_token_unverified",
        lambda token: {"sid": str(session.id)},
    )

    assert await surreal_auth_runtime.validate_access_session("access-token") is False
    sessions.get_session_by_id.assert_not_awaited()
    sessions.get_session_by_token.assert_not_awaited()


@pytest.mark.asyncio
async def test_validate_access_session_rejects_revoked_or_missing_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sessions = SimpleNamespace(get_session_by_token=AsyncMock(return_value=None))

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(object()),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealSessionRepository,
        "from_client",
        lambda client: sessions,
    )

    assert await surreal_auth_runtime.validate_access_session("access-token") is False
    sessions.get_session_by_token.assert_awaited_once_with("access-token")


@pytest.mark.asyncio
async def test_get_session_by_id_uses_uuid_lookup() -> None:
    session_id = uuid4()
    user_id = uuid4()
    session_record = {
        "uuid": str(session_id),
        "user_id": str(user_id),
        "expires_at": datetime.now(UTC) + timedelta(minutes=5),
        "refresh_token_expires_at": datetime.now(UTC) + timedelta(days=30),
        "revoked_at": None,
    }
    client = _RecordingAuthClient([session_record])
    repo = surreal_auth_runtime.SurrealSessionRepository(client)

    session = await repo.get_session_by_id(session_id)

    assert session is not None
    assert session.id == session_id
    assert session.user_id == user_id
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "WHERE uuid = $uuid" in query
    assert "token_hash" not in query
    assert params == {"uuid": str(session_id)}


@pytest.mark.asyncio
async def test_rotate_tokens_updates_loaded_session_without_reload() -> None:
    session = _auth_session(organization_id=uuid4())
    new_access_expires_at = datetime.now(UTC) + timedelta(minutes=10)
    new_refresh_expires_at = datetime.now(UTC) + timedelta(days=30)
    updated_record = {
        "uuid": str(session.id),
        "user_id": str(session.user_id),
        "organization_id": str(session.organization_id),
        "expires_at": new_access_expires_at,
        "refresh_token_expires_at": new_refresh_expires_at,
        "revoked_at": None,
        "version": 1,
    }
    client = _RecordingAuthClient([updated_record])
    repo = surreal_auth_runtime.SurrealSessionRepository(client)

    rotated = await repo.rotate_tokens(
        session,
        new_access_token="new-access",
        new_access_expires_at=new_access_expires_at,
        new_refresh_token="new-refresh",
        new_refresh_expires_at=new_refresh_expires_at,
    )

    assert rotated.id == session.id
    assert rotated.user_id == session.user_id
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert query.lstrip().startswith("UPDATE user_sessions")
    assert "SELECT * FROM user_sessions" not in query
    assert "UPSERT user_sessions" not in query
    assert "version = $next_version" in query
    assert "version = $expected_version" in query
    assert params["uuid"] == str(session.id)
    assert params["expected_version"] == 0
    assert params["next_version"] == 1
    assert params["token_hash"] == repo.hash_token("new-access")
    assert params["refresh_token_hash"] == repo.hash_token("new-refresh")
    assert params["last_active_at"] == params["updated_at"]
    assert rotated.version == 1


@pytest.mark.asyncio
async def test_rotate_tokens_raises_lookup_error_on_version_conflict() -> None:
    session = _auth_session()
    client = _RecordingAuthClient([])
    repo = surreal_auth_runtime.SurrealSessionRepository(client)

    with pytest.raises(LookupError):
        await repo.rotate_tokens(
            session,
            new_access_token="new-access",
            new_access_expires_at=datetime.now(UTC) + timedelta(minutes=10),
            new_refresh_token="new-refresh",
            new_refresh_expires_at=datetime.now(UTC) + timedelta(days=30),
        )

    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_rotate_refresh_exchange_returns_none_on_rotation_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _auth_session(organization_id=uuid4())
    sessions = SimpleNamespace(
        get_session_by_refresh_token=AsyncMock(side_effect=[session, None]),
        rotate_tokens=AsyncMock(side_effect=LookupError("conflict")),
    )
    audit = AsyncMock()

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(object()),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealSessionRepository,
        "from_client",
        lambda client: sessions,
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "create_access_token",
        lambda **kwargs: "access-token",
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "create_refresh_token",
        lambda **kwargs: ("refresh-token", datetime.now(UTC) + timedelta(days=30)),
    )
    monkeypatch.setattr(surreal_auth_runtime, "_log_audit_event", audit)

    rotation = await surreal_auth_runtime.rotate_refresh_exchange(
        refresh_token="old-refresh",
        user_id=session.user_id,
        organization_id=session.organization_id,
        request=None,
    )

    assert rotation is None
    assert sessions.get_session_by_refresh_token.await_count == 2
    sessions.rotate_tokens.assert_awaited_once()
    audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_surreal_repository_replace_record_uses_single_upsert_statement() -> None:
    session_id = uuid4()
    record = {"uuid": str(session_id), "token_hash": "token"}
    client = _RecordingAuthClient([record])
    repo = surreal_auth_runtime._SurrealRepository(client)

    saved = await repo.replace_record("user_sessions", uuid=session_id, record=record)

    assert saved["uuid"] == str(session_id)
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "UPSERT user_sessions CONTENT $record WHERE uuid = $uuid" in query
    assert "DELETE FROM user_sessions" not in query
    assert params == {"uuid": str(session_id), "record": record}


@pytest.mark.asyncio
async def test_log_memory_audit_event_records_bounded_receipt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = object()
    audit = AsyncMock()
    user_id = uuid4()
    organization_id = uuid4()

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(surreal_auth_runtime, "_log_audit_event", audit)

    await surreal_auth_runtime.log_memory_audit_event(
        action="memory.recall",
        user_id=str(user_id),
        organization_id=str(organization_id),
        request=None,
        memory_scope="project",
        scope_key="p" * 600,
        project_id="project_123",
        source_surface="raw_recall",
        source_ids=[f"source-{index}" for index in range(25)],
        derived_ids=[f"memory-{index}" for index in range(22)],
        policy_allowed=True,
        policy_reason="project_read_allowed",
        details={
            "long": "x" * 600,
            "wide": {f"k{index}": index for index in range(45)},
            "nested": {"a": {"b": {"c": {"d": "deep"}}}},
        },
    )

    audit.assert_awaited_once()
    assert audit.await_args is not None
    assert audit.await_args.args == (client,)
    payload = audit.await_args.kwargs["details"]

    assert audit.await_args.kwargs["action"] == "memory.recall"
    assert audit.await_args.kwargs["user_id"] == user_id
    assert audit.await_args.kwargs["organization_id"] == organization_id
    assert payload["memory_scope"] == "project"
    assert payload["scope_key"] == "p" * 500
    assert payload["project_id"] == "project_123"
    assert payload["source_surface"] == "raw_recall"
    assert payload["source_ids"] == [f"source-{index}" for index in range(20)]
    assert payload["source_ids_truncated"] == 5
    assert payload["derived_ids"] == [f"memory-{index}" for index in range(20)]
    assert payload["derived_ids_truncated"] == 2
    assert payload["policy_allowed"] is True
    assert payload["policy_reason"] == "project_read_allowed"
    assert payload["details"]["long"] == "x" * 500
    assert payload["details"]["wide"]["truncated"] == 5
    assert isinstance(payload["details"]["nested"]["a"]["b"], str)


@pytest.mark.asyncio
async def test_request_user_deletion_schedules_private_memory_purge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _auth_session(organization_id=uuid4())
    user_id = session.user_id
    organization_id = session.organization_id
    now = datetime.now(UTC).replace(tzinfo=None)
    user_record = {
        "uuid": str(user_id),
        "email": "nova@example.com",
        "name": "Nova",
        "created_at": now,
        "updated_at": now,
    }
    client = _SequenceAuthClient(
        [
            [user_record],
            [user_record],
            [{**user_record, "deleted_at": now}],
            [{"uuid": str(uuid4())}],
            [{"uuid": str(session.id)}, {"uuid": str(uuid4())}],
            [],
            [],
        ]
    )
    soft_delete = AsyncMock(return_value=4)
    access_session_cache.store_session(session)

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "soft_delete_private_raw_captures_for_user",
        soft_delete,
    )

    result = await surreal_auth_runtime.request_user_deletion(
        user_id=user_id,
        organization_id=organization_id,
        request=None,
    )

    assert result.user_id == user_id
    assert result.private_memories_scheduled == 4
    assert result.api_keys_revoked == 1
    assert result.sessions_revoked == 2
    assert result.purge_after > now + timedelta(days=29)
    assert access_session_cache.get(session.id) is None
    soft_delete.assert_awaited_once()
    assert soft_delete.await_args.kwargs["user_id"] == user_id
    assert soft_delete.await_args.kwargs["purge_after"] == result.purge_after

    queries = [query for query, _params in client.calls]
    assert any("UPSERT users CONTENT $record" in query for query in queries)
    assert any("UPDATE api_keys" in query for query in queries)
    assert any("UPDATE user_sessions" in query for query in queries)
    audit_records = [
        params["record"]
        for query, params in client.calls
        if query == "CREATE audit_logs CONTENT $record;"
    ]
    assert [record["action"] for record in audit_records] == [
        "auth.user.delete_requested",
        "memory.delete.personal_scheduled",
    ]
    assert audit_records[0]["details"]["private_memories_scheduled"] == 4
    assert audit_records[1]["details"]["memory_scope"] == "private"


@pytest.mark.asyncio
async def test_log_audit_event_records_request_attribution() -> None:
    client = SimpleNamespace(execute_query=AsyncMock())
    request = SimpleNamespace(
        client=SimpleNamespace(host="10.0.0.5"),
        headers={"user-agent": "SibylTest/1.0"},
    )

    await surreal_auth_runtime._log_audit_event(
        client,
        action="memory.recall",
        user_id=None,
        organization_id=None,
        request=request,
        details={},
    )

    record = client.execute_query.await_args.kwargs["record"]
    assert record["ip_address"] == "10.0.0.5"
    assert record["user_agent"] == "SibylTest/1.0"


@pytest.mark.asyncio
async def test_log_audit_event_skips_transient_query_id_failure() -> None:
    client = SimpleNamespace(
        execute_query=AsyncMock(side_effect=KeyError("c87ffcce-66d3-4c07-aa06-7e40f3a9e67f"))
    )

    await surreal_auth_runtime._log_audit_event(
        client,
        action="auth.login",
        user_id=None,
        organization_id=None,
        request=None,
        details={},
    )

    client.execute_query.assert_awaited_once()


@pytest.mark.asyncio
async def test_log_audit_event_raises_non_transient_keyerror() -> None:
    client = SimpleNamespace(execute_query=AsyncMock(side_effect=KeyError("missing_field")))

    with pytest.raises(KeyError):
        await surreal_auth_runtime._log_audit_event(
            client,
            action="auth.login",
            user_id=None,
            organization_id=None,
            request=None,
            details={},
        )


@pytest.mark.asyncio
async def test_list_memory_audit_events_filters_memory_receipts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization_id = uuid4()
    matching = {
        "uuid": "audit-1",
        "organization_id": str(organization_id),
        "user_id": str(uuid4()),
        "action": "memory.remember",
        "details": {
            "memory_scope": "project",
            "project_id": "project_123",
            "source_ids": ["source-1"],
            "derived_ids": ["memory-1"],
            "policy_allowed": True,
        },
    }
    client = _RecordingAuthClient(
        [
            matching,
            {
                "uuid": "audit-2",
                "organization_id": str(organization_id),
                "action": "auth.login",
                "details": {},
            },
            {
                "uuid": "audit-3",
                "organization_id": str(organization_id),
                "action": "memory.recall",
                "details": {
                    "memory_scope": "private",
                    "source_ids": ["other-source"],
                    "policy_allowed": True,
                },
            },
        ]
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    rows = await surreal_auth_runtime.list_memory_audit_events(
        organization_id=organization_id,
        source_id="source-1",
        memory_scope="project",
        policy_allowed=True,
        limit=5,
    )

    assert rows == [matching]
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "SELECT * FROM audit_logs" in query
    assert "action >= $memory_action_prefix" in query
    assert "action < $memory_action_ceiling" in query
    assert "ORDER BY created_at DESC LIMIT $scan_limit" in query
    assert params["organization_id"] == str(organization_id)
    assert params["memory_action_prefix"] == "memory."
    assert params["memory_action_ceiling"] == "memory/"
    assert params["scan_limit"] == 100


@pytest.mark.asyncio
async def test_list_memory_audit_events_rejects_non_memory_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _RecordingAuthClient([])
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    rows = await surreal_auth_runtime.list_memory_audit_events(
        organization_id=uuid4(),
        action="auth.login",
    )

    assert rows == []
    assert client.calls == []


@pytest.mark.asyncio
async def test_local_login_audits_break_glass_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    org_id = uuid4()
    user = SimpleNamespace(
        id=user_id,
        email="break-glass@example.com",
        name="Break Glass",
        avatar_url=None,
        github_id=None,
        is_admin=False,
        bio=None,
        timezone="UTC",
        preferences={},
    )
    users = SimpleNamespace(authenticate_local=AsyncMock(return_value=user))
    issued = surreal_auth_runtime.IssuedAuthSession(
        user=SimpleNamespace(id=user_id),
        organization=SimpleNamespace(id=org_id),
        session_id=uuid4(),
        access_token="access-token",
        refresh_token="refresh-token",
        refresh_expires=datetime.now(UTC) + timedelta(days=30),
    )
    issue_session = AsyncMock(return_value=issued)

    monkeypatch.setattr(
        surreal_auth_runtime, "_auth_client_scope", lambda: _StaticAuthClientScope(object())
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealUserRepository,
        "from_client",
        lambda client: users,
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_ensure_personal_org_membership_record",
        AsyncMock(return_value={"uuid": str(org_id), "slug": "org", "name": "Org", "settings": {}}),
    )
    monkeypatch.setattr(surreal_auth_runtime, "_issue_auth_session", issue_session)
    monkeypatch.setattr(
        surreal_auth_runtime.config_module.settings,
        "break_glass_enabled",
        True,
    )
    break_glass_expires_at = datetime.now(UTC) + timedelta(hours=3)
    monkeypatch.setattr(
        surreal_auth_runtime.config_module.settings,
        "break_glass_expires_at",
        break_glass_expires_at,
    )

    result = await surreal_auth_runtime.login_local_user(
        email="break-glass@example.com",
        password="super-secret",
        request=None,
        break_glass_reason="INC-123 IdP outage",
    )

    assert result is issued
    issue_session.assert_awaited_once()
    assert issue_session.await_args.kwargs["action"] == "auth.break_glass.login"
    details = issue_session.await_args.kwargs["details"]
    assert details["break_glass"] is True
    assert details["email"] == "break-glass@example.com"
    assert details["actor_name"] == "Break Glass"
    assert details["reason"] == "INC-123 IdP outage"
    assert details["expires_at"] == break_glass_expires_at.isoformat()
    assert datetime.fromisoformat(details["started_at"]).tzinfo is not None


def test_break_glass_audit_details_requires_reason() -> None:
    user = SimpleNamespace(email="break-glass@example.com", name="Break Glass")

    with pytest.raises(ValueError, match="Break-glass reason is required"):
        surreal_auth_runtime._break_glass_audit_details(user=user, reason=" ")


@pytest.mark.asyncio
async def test_authenticate_api_key_batches_last_used_and_project_scopes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_key = "sk_live_test-key"
    salt_hex, hash_hex = hash_api_key(raw_key)
    api_key_id = uuid4()
    user_id = uuid4()
    organization_id = uuid4()
    project_record_id = uuid4()
    memory_space_id = uuid4()
    client = _SequenceAuthClient(
        [
            [
                {
                    "uuid": str(api_key_id),
                    "user_id": str(user_id),
                    "organization_id": str(organization_id),
                    "key_prefix": api_key_prefix(raw_key),
                    "key_salt": salt_hex,
                    "key_hash": hash_hex,
                    "scopes": ["api:read"],
                    "revoked_at": None,
                    "expires_at": None,
                }
            ],
            [
                {
                    "uuid": str(uuid4()),
                    "api_key_id": str(api_key_id),
                    "project_id": str(project_record_id),
                }
            ],
            [
                {
                    "uuid": str(project_record_id),
                    "graph_project_id": "project-alpha",
                }
            ],
            [
                {
                    "uuid": str(uuid4()),
                    "api_key_id": str(api_key_id),
                    "memory_space_id": str(memory_space_id),
                }
            ],
            [
                {
                    "uuid": str(memory_space_id),
                    "memory_scope": "project",
                    "scope_key": "project-alpha",
                }
            ],
            [],
        ]
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    auth = await surreal_auth_runtime.authenticate_api_key(raw_key)

    assert auth is not None
    assert auth.api_key_id == api_key_id
    assert auth.user_id == user_id
    assert auth.organization_id == organization_id
    assert auth.scopes == ["api:read"]
    assert auth.project_ids == ["project-alpha"]
    assert auth.memory_space_ids == [memory_space_id]
    assert auth.memory_spaces is not None
    assert auth.memory_spaces[0].policy_key.endswith("project-alpha")
    # The request path reads the key and its scopes; the last_used_at write
    # lands afterwards, off the request.
    assert len(client.calls) == 5
    project_scope_query, project_scope_params = client.calls[1]
    assert "SELECT * FROM api_key_project_scopes" in project_scope_query
    assert project_scope_params["api_key_id"] == str(api_key_id)
    memory_scope_query, memory_scope_params = client.calls[3]
    assert "SELECT * FROM api_key_memory_space_scopes" in memory_scope_query
    assert memory_scope_params["api_key_id"] == str(api_key_id)
    await auth_api_keys.drain_last_used_writes()
    assert len(client.calls) == 6
    scope_query, scope_params = client.calls[5]
    assert "UPDATE api_keys" in scope_query
    assert "revoked_at = NONE" in scope_query
    assert "UPSERT api_keys" not in scope_query
    assert scope_params["api_key_id"] == str(api_key_id)
    assert scope_params["last_used_at"] == scope_params["updated_at"]


@pytest.mark.asyncio
async def test_create_api_key_writes_project_and_memory_space_scopes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization_id = uuid4()
    user_id = uuid4()
    project_record_id = uuid4()
    memory_space_id = uuid4()
    created_key_id = uuid4()
    client = _SequenceAuthClient(
        [
            [
                {
                    "uuid": str(project_record_id),
                    "graph_project_id": "project-alpha",
                }
            ],
            [{"uuid": str(memory_space_id)}],
            [
                {
                    "uuid": str(created_key_id),
                    "organization_id": str(organization_id),
                    "user_id": str(user_id),
                    "name": "Scoped key",
                    "key_prefix": "sk_live_scoped",
                    "scopes": ["mcp"],
                    "expires_at": None,
                    "revoked_at": None,
                    "last_used_at": None,
                }
            ],
            [],
            [],
            [],
        ]
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    record, raw = await surreal_auth_runtime.create_api_key_for_user(
        organization_id=organization_id,
        user_id=user_id,
        name="Scoped key",
        live=True,
        scopes=["mcp"],
        project_ids=["project-alpha"],
        memory_space_ids=[memory_space_id],
        expires_at=None,
        request=None,
    )

    assert raw.startswith("sk_live_")
    assert record.project_ids == ["project-alpha"]
    assert record.memory_space_ids == [str(memory_space_id)]
    assert len(client.calls) == 6
    project_query, project_params = client.calls[0]
    assert "FROM projects" in project_query
    assert project_query.startswith("SELECT uuid, graph_project_id, created_at")
    assert project_params["project_ids"] == ["project-alpha"]
    memory_query, memory_params = client.calls[1]
    assert "FROM memory_spaces" in memory_query
    assert memory_query.startswith("SELECT uuid, created_at")
    assert memory_params["memory_space_ids"] == [str(memory_space_id)]
    scope_query, scope_params = client.calls[3]
    assert scope_query == "CREATE api_key_project_scopes CONTENT $record;"
    assert scope_params["record"]["api_key_id"] == str(created_key_id)
    assert scope_params["record"]["project_id"] == str(project_record_id)
    memory_scope_query, memory_scope_params = client.calls[4]
    assert memory_scope_query == "CREATE api_key_memory_space_scopes CONTENT $record;"
    assert memory_scope_params["record"]["api_key_id"] == str(created_key_id)
    assert memory_scope_params["record"]["memory_space_id"] == str(memory_space_id)
    audit_query, audit_params = client.calls[5]
    assert audit_query == "CREATE audit_logs CONTENT $record;"
    assert audit_params["record"]["action"] == "auth.api_key.create"
    assert audit_params["record"]["user_id"] == str(user_id)
    assert audit_params["record"]["organization_id"] == str(organization_id)
    assert "raw" not in str(audit_params["record"]["details"])
    assert audit_params["record"]["details"]["project_scope_count"] == 1
    assert audit_params["record"]["details"]["memory_space_scope_count"] == 1


@pytest.mark.asyncio
async def test_revoke_api_key_audits_revoke_action(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization_id = uuid4()
    actor_user_id = uuid4()
    api_key_id = uuid4()
    key_record = {
        "uuid": str(api_key_id),
        "organization_id": str(organization_id),
        "user_id": str(actor_user_id),
        "name": "CLI",
        "key_prefix": "sk_live_abcd",
        "key_salt": "salt",
        "key_hash": "hash",
        "scopes": ["mcp"],
        "expires_at": None,
        "revoked_at": None,
        "last_used_at": None,
    }
    client = _SequenceAuthClient([key_record, {**key_record, "revoked_at": datetime.now(UTC)}, []])

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    await surreal_auth_runtime.revoke_api_key_for_user(
        api_key_id=api_key_id,
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_org_role=OrganizationRole.MEMBER,
        request=None,
    )

    assert len(client.calls) == 3
    audit_query, audit_params = client.calls[2]
    assert audit_query == "CREATE audit_logs CONTENT $record;"
    assert audit_params["record"]["action"] == "auth.api_key.revoke"
    assert audit_params["record"]["user_id"] == str(actor_user_id)
    assert audit_params["record"]["organization_id"] == str(organization_id)
    assert audit_params["record"]["details"] == {"api_key_id": str(api_key_id)}


@pytest.mark.asyncio
async def test_mark_current_updates_session_flags_without_loading_all_sessions() -> None:
    user_id = uuid4()
    session_id = uuid4()
    token = "access-token"
    repo = surreal_auth_runtime.SurrealSessionRepository(object())
    session_record = {
        "uuid": str(session_id),
        "user_id": str(user_id),
        "token_hash": repo.hash_token(token),
        "expires_at": datetime.now(UTC) + timedelta(minutes=5),
        "refresh_token_expires_at": datetime.now(UTC) + timedelta(days=30),
        "revoked_at": None,
    }
    client = _SequenceAuthClient(
        [
            [session_record],
            {
                "result": [
                    {"status": "OK", "result": []},
                    {"status": "OK", "result": [session_record]},
                ]
            },
        ]
    )
    repo = surreal_auth_runtime.SurrealSessionRepository(client)

    result = await repo.mark_current(token)

    assert result is True
    assert len(client.calls) == 2
    assert "ORDER BY created_at" not in " ".join(query for query, _ in client.calls)
    assert client.calls[1][0].count("UPDATE user_sessions") == 2
    assert "is_current = false" in client.calls[1][0]
    assert "is_current = true" in client.calls[1][0]
    assert client.calls[1][1]["user_id"] == str(user_id)
    assert client.calls[1][1]["uuid"] == str(session_id)


@pytest.mark.asyncio
async def test_update_activity_uses_single_conditional_update() -> None:
    token = "access-token"
    repo = surreal_auth_runtime.SurrealSessionRepository(object())
    session_record = {
        "uuid": str(uuid4()),
        "token_hash": repo.hash_token(token),
        "expires_at": datetime.now(UTC) + timedelta(minutes=5),
        "revoked_at": None,
    }
    client = _RecordingAuthClient([session_record])
    repo = surreal_auth_runtime.SurrealSessionRepository(client)

    result = await repo.update_activity(token)

    assert result is True
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert query.startswith("UPDATE user_sessions SET last_active_at")
    assert "SELECT * FROM user_sessions" not in query
    assert "UPSERT user_sessions" not in query
    assert "expires_at > $now" in query
    assert params["token_hash"] == repo.hash_token(token)
    assert params["last_active_at"] == params["updated_at"] == params["now"]


@pytest.mark.asyncio
async def test_revoke_session_uses_single_conditional_update() -> None:
    user_id = uuid4()
    session_id = uuid4()
    session_record = {
        "uuid": str(session_id),
        "user_id": str(user_id),
        "revoked_at": datetime.now(UTC).replace(tzinfo=None),
    }
    client = _RecordingAuthClient([session_record])
    repo = surreal_auth_runtime.SurrealSessionRepository(client)

    result = await repo.revoke_session(session_id, user_id)

    assert result is True
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert query.startswith("UPDATE user_sessions SET revoked_at")
    assert "SELECT * FROM user_sessions" not in query
    assert "UPSERT user_sessions" not in query
    assert "revoked_at = NONE" in query
    assert params["uuid"] == str(session_id)
    assert params["user_id"] == str(user_id)
    assert params["revoked_at"] == params["updated_at"]


@pytest.mark.asyncio
async def test_repository_list_user_sessions_filters_active_rows_in_query() -> None:
    user_id = uuid4()
    session_record = {
        "uuid": str(uuid4()),
        "user_id": str(user_id),
        "expires_at": datetime.now(UTC) + timedelta(minutes=5),
        "revoked_at": None,
    }
    client = _RecordingAuthClient([session_record])
    repo = surreal_auth_runtime.SurrealSessionRepository(client)

    sessions = await repo.list_user_sessions(user_id)

    assert [session.id for session in sessions] == [UUID(session_record["uuid"])]
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "revoked_at = NONE" in query
    assert "expires_at > $now" in query
    assert params["user_id"] == str(user_id)
    assert "now" in params


@pytest.mark.asyncio
async def test_list_user_sessions_filters_active_rows_in_surreal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    session_id = uuid4()
    client = _RecordingAuthClient(
        [
            {
                "uuid": str(session_id),
                "user_id": str(user_id),
                "token_hash": "hash",
                "expires_at": datetime.now(UTC) + timedelta(minutes=5),
                "last_active_at": datetime.now(UTC).replace(tzinfo=None),
                "created_at": datetime.now(UTC).replace(tzinfo=None),
                "revoked_at": None,
            }
        ]
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    sessions = await surreal_auth_runtime.list_user_sessions(user_id=user_id)

    assert [session.id for session in sessions] == [session_id]
    assert sessions[0].token_hash == "hash"
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "revoked_at = NONE" in query
    assert "expires_at > $now" in query
    assert params["user_id"] == str(user_id)
    assert "now" in params


@pytest.mark.asyncio
async def test_list_user_sessions_defaults_missing_device_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Sessions created before device metadata capture (and NONE columns that
    # SurrealDB omits from stored records) return without these keys. The
    # /users/me/sessions surface reads them unconditionally, so they must
    # materialize as None instead of raising AttributeError.
    user_id = uuid4()
    session_id = uuid4()
    client = _RecordingAuthClient(
        [
            {
                "uuid": str(session_id),
                "user_id": str(user_id),
                "token_hash": "hash",
                "expires_at": datetime.now(UTC) + timedelta(minutes=5),
                "last_active_at": datetime.now(UTC).replace(tzinfo=None),
                "created_at": datetime.now(UTC).replace(tzinfo=None),
                "revoked_at": None,
            }
        ]
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    sessions = await surreal_auth_runtime.list_user_sessions(user_id=user_id)

    assert len(sessions) == 1
    session = sessions[0]
    assert session.user_agent is None
    assert session.ip_address is None
    assert session.device_name is None
    assert session.device_type is None
    assert session.browser is None
    assert session.os is None
    assert session.location is None
    assert session.is_current is False
    assert session.version == 0


@pytest.mark.asyncio
async def test_revoke_all_sessions_uses_batch_update() -> None:
    user_id = uuid4()
    revoked = [{"uuid": str(uuid4())}, {"uuid": str(uuid4())}]
    client = _RecordingAuthClient(revoked)
    repo = surreal_auth_runtime.SurrealSessionRepository(client)

    count = await repo.revoke_all_sessions(user_id, exclude_token_hash="keep-this-session")

    assert count == 2
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert query.startswith("UPDATE user_sessions SET revoked_at = $revoked_at")
    assert "SELECT * FROM user_sessions" not in query
    assert "UPSERT user_sessions" not in query
    assert params["user_id"] == str(user_id)
    assert params["exclude_token_hash"] == "keep-this-session"


@pytest.mark.asyncio
async def test_cleanup_expired_sessions_uses_batch_delete() -> None:
    deleted = [{"uuid": str(uuid4())}, {"uuid": str(uuid4())}]
    client = _RecordingAuthClient(deleted)
    repo = surreal_auth_runtime.SurrealSessionRepository(client)

    count = await repo.cleanup_expired(older_than_days=30)

    assert count == 2
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert query == "DELETE FROM user_sessions WHERE expires_at < $cutoff;"
    assert "cutoff" in params


@pytest.mark.asyncio
async def test_update_auth_user_changes_password_without_repository_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    password_state = hash_password("old-password")
    user_record = {
        "uuid": str(user_id),
        "email": "bliss@example.com",
        "name": "Bliss",
        "password_salt": password_state.salt_hex,
        "password_hash": password_state.hash_hex,
        "password_iterations": password_state.iterations,
    }
    client = _SequenceAuthClient([{"user": user_record, "email_owner": None}])
    written_record: dict[str, object] = {}

    async def replace_record(_self, table, *, uuid, record):
        written_record.update(record)
        return record

    select_one = AsyncMock(side_effect=AssertionError("unexpected user select"))
    audit = AsyncMock()

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealUserRepository,
        "from_client",
        lambda client: (_ for _ in ()).throw(AssertionError("unexpected user repository")),
    )
    monkeypatch.setattr(surreal_auth_runtime._SurrealRepository, "select_one", select_one)
    monkeypatch.setattr(
        surreal_auth_runtime._SurrealRepository,
        "replace_record",
        replace_record,
    )
    monkeypatch.setattr(surreal_auth_runtime, "_log_audit_event", audit)

    updated = await surreal_auth_runtime.update_auth_user(
        user_id=user_id,
        email=None,
        name=None,
        avatar_url=None,
        current_password="old-password",
        new_password="new-password",
        organization_id=None,
        request=None,
    )

    assert updated.id == user_id
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "RETURN" in query
    assert "FROM users" in query
    assert "email_owner: NONE" in query
    assert params == {"user_id": str(user_id)}
    select_one.assert_not_awaited()
    assert written_record["password_hash"] != password_state.hash_hex
    assert written_record["password_salt"] != password_state.salt_hex
    assert verify_password(
        "new-password",
        salt_hex=str(written_record["password_salt"]),
        hash_hex=str(written_record["password_hash"]),
        iterations=int(written_record["password_iterations"]),
    )
    assert not verify_password(
        "old-password",
        salt_hex=str(written_record["password_salt"]),
        hash_hex=str(written_record["password_hash"]),
        iterations=int(written_record["password_iterations"]),
    )
    audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_auth_user_rejects_invalid_current_password_before_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    password_state = hash_password("old-password")
    user_record = {
        "uuid": str(user_id),
        "email": "bliss@example.com",
        "name": "Bliss",
        "password_salt": password_state.salt_hex,
        "password_hash": password_state.hash_hex,
        "password_iterations": password_state.iterations,
    }
    client = _SequenceAuthClient([{"user": user_record, "email_owner": None}])
    replace_record = AsyncMock(side_effect=AssertionError("unexpected user write"))
    audit = AsyncMock(side_effect=AssertionError("unexpected audit log"))

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealUserRepository,
        "from_client",
        lambda client: (_ for _ in ()).throw(AssertionError("unexpected user repository")),
    )
    monkeypatch.setattr(
        surreal_auth_runtime._SurrealRepository,
        "select_one",
        AsyncMock(side_effect=AssertionError("unexpected user select")),
    )
    monkeypatch.setattr(
        surreal_auth_runtime._SurrealRepository,
        "replace_record",
        replace_record,
    )
    monkeypatch.setattr(surreal_auth_runtime, "_log_audit_event", audit)

    with pytest.raises(HTTPException) as exc_info:
        await surreal_auth_runtime.update_auth_user(
            user_id=user_id,
            email=None,
            name=None,
            avatar_url=None,
            current_password="wrong-password",
            new_password="new-password",
            organization_id=None,
            request=None,
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Invalid current password"
    assert len(client.calls) == 1
    replace_record.assert_not_awaited()
    audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_patch_auth_user_batches_user_and_email_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    owner_id = uuid4()
    client = _SequenceAuthClient(
        [
            {
                "user": {
                    "uuid": str(user_id),
                    "email": "bliss@example.com",
                    "name": "Bliss",
                },
                "email_owner": {
                    "uuid": str(owner_id),
                    "email": "taken@example.com",
                },
            }
        ]
    )
    replace_record = AsyncMock(side_effect=AssertionError("unexpected user write"))
    audit = AsyncMock(side_effect=AssertionError("unexpected audit log"))

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealUserRepository,
        "from_client",
        lambda client: (_ for _ in ()).throw(AssertionError("unexpected user repository")),
    )
    monkeypatch.setattr(
        surreal_auth_runtime._SurrealRepository,
        "select_one",
        AsyncMock(side_effect=AssertionError("unexpected user select")),
    )
    monkeypatch.setattr(
        surreal_auth_runtime._SurrealRepository,
        "replace_record",
        replace_record,
    )
    monkeypatch.setattr(surreal_auth_runtime, "_log_audit_event", audit)

    with pytest.raises(HTTPException) as exc_info:
        await surreal_auth_runtime.patch_auth_user(
            user_id=user_id,
            updates={"email": "Taken@Example.com"},
            organization_id=None,
            request=None,
        )

    assert exc_info.value.status_code == 400
    assert exc_info.value.detail == "Email is already in use"
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "RETURN" in query
    assert "FROM users" in query
    assert "email_owner" in query
    assert params == {"user_id": str(user_id), "email": "taken@example.com"}
    replace_record.assert_not_awaited()
    audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_patch_auth_user_returns_full_profile_when_write_returns_id_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    created_at = datetime.now(UTC).replace(tzinfo=None)
    user_record = {
        "uuid": str(user_id),
        "email": "bliss@example.com",
        "name": "Bliss",
        "bio": "existing bio",
        "timezone": "UTC",
        "email_verified_at": None,
        "created_at": created_at,
    }
    client = _SequenceAuthClient(
        [{"user": user_record, "email_owner": None}, [{"id": f"users:{user_id.hex}"}]]
    )
    audit = AsyncMock()

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(surreal_auth_runtime, "_log_audit_event", audit)

    updated = await surreal_auth_runtime.patch_auth_user(
        user_id=user_id,
        updates={"timezone": "America/Los_Angeles"},
        organization_id=None,
        request=None,
    )

    assert updated.id == user_id
    assert updated.email == "bliss@example.com"
    assert updated.bio == "existing bio"
    assert updated.avatar_url is None
    assert updated.timezone == "America/Los_Angeles"
    assert updated.created_at == created_at
    assert len(client.calls) == 2
    written_record = client.calls[1][1]["record"]
    assert isinstance(written_record, dict)
    assert written_record["timezone"] == "America/Los_Angeles"
    audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_request_password_reset_batches_user_and_token_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    now = datetime.now(UTC).replace(tzinfo=None)
    user_record = {
        "uuid": str(user_id),
        "email": "bliss@example.com",
        "name": "Bliss",
    }
    existing_tokens = [
        {
            "uuid": str(uuid4()),
            "user_id": str(user_id),
            "created_at": now - timedelta(minutes=10),
            "used_at": None,
            "revoked_at": None,
        },
        {
            "uuid": str(uuid4()),
            "user_id": str(user_id),
            "created_at": now - timedelta(minutes=20),
            "used_at": now - timedelta(minutes=19),
            "revoked_at": None,
        },
    ]
    client = _SequenceAuthClient([{"user": user_record, "tokens": existing_tokens}, [], []])
    replace_record = AsyncMock(side_effect=AssertionError("unexpected per-token write"))
    email_client = SimpleNamespace(send_template=AsyncMock())

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(
        surreal_auth_runtime._SurrealRepository,
        "select_one",
        AsyncMock(side_effect=AssertionError("unexpected split user lookup")),
    )
    monkeypatch.setattr(
        surreal_auth_runtime._SurrealRepository,
        "select_many",
        AsyncMock(side_effect=AssertionError("unexpected split token lookup")),
    )
    monkeypatch.setattr(
        surreal_auth_runtime._SurrealRepository,
        "replace_record",
        replace_record,
    )
    login_history = AsyncMock()
    monkeypatch.setattr(surreal_auth_runtime, "_log_login_history", login_history)
    monkeypatch.setattr(surreal_auth_runtime, "get_email_client", lambda: email_client)

    await surreal_auth_runtime.request_password_reset("Bliss@Example.com")

    queries = [query for query, _params in client.calls]
    read_query, read_params = client.calls[0]
    assert "RETURN" in read_query
    assert "FROM users" in read_query
    assert "FROM password_reset_tokens" in read_query
    assert read_params == {"email": "bliss@example.com"}
    assert any(
        "UPDATE password_reset_tokens SET revoked_at = $revoked_at" in query for query in queries
    )
    assert any("CREATE password_reset_tokens CONTENT $record" in query for query in queries)
    replace_record.assert_not_awaited()
    email_client.send_template.assert_awaited_once()
    login_history.assert_awaited_once()
    assert login_history.await_args.kwargs["success"] is True


@pytest.mark.asyncio
async def test_request_password_reset_marks_email_delivery_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    user_record = {
        "uuid": str(user_id),
        "email": "bliss@example.com",
        "name": "Bliss",
    }
    client = _SequenceAuthClient([{"user": user_record, "tokens": []}, [], []])
    email_client = SimpleNamespace(send_template=AsyncMock(return_value=None))
    login_history = AsyncMock()

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(surreal_auth_runtime, "_log_login_history", login_history)
    monkeypatch.setattr(surreal_auth_runtime, "get_email_client", lambda: email_client)

    await surreal_auth_runtime.request_password_reset("Bliss@Example.com")

    email_client.send_template.assert_awaited_once()
    login_history.assert_awaited_once()
    assert login_history.await_args.kwargs["success"] is False
    assert login_history.await_args.kwargs["failure_reason"] == "email_delivery_failed"


@pytest.mark.asyncio
async def test_delete_project_record_batches_dependent_deletes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    organization_id = uuid4()
    project_id = uuid4()
    client = _SequenceAuthClient(
        [
            [
                {
                    "uuid": str(project_id),
                    "organization_id": str(organization_id),
                    "graph_project_id": "project_alpha",
                }
            ],
            {
                "result": [
                    {"status": "OK", "result": []},
                    {"status": "OK", "result": []},
                    {"status": "OK", "result": []},
                    {"status": "OK", "result": []},
                ]
            },
        ]
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    delete_project_graph = AsyncMock()
    monkeypatch.setattr(graph_runtime, "delete_project_graph_data", delete_project_graph)

    deleted = await surreal_auth_runtime.delete_project_record(
        organization_id=organization_id,
        graph_project_id="project_alpha",
    )

    assert deleted is True
    assert len(client.calls) == 2
    delete_query, delete_params = client.calls[1]
    assert delete_query.count("DELETE FROM") == 3
    assert "BEGIN TRANSACTION;" in delete_query
    assert "COMMIT TRANSACTION;" in delete_query
    assert "DELETE FROM api_key_project_scopes" not in delete_query
    assert "DELETE FROM team_projects" in delete_query
    assert "DELETE FROM project_members" in delete_query
    assert "DELETE FROM projects" in delete_query
    assert delete_params == {
        "project_id": str(project_id),
        "uuid": str(project_id),
        "organization_id": str(organization_id),
    }
    delete_project_graph.assert_awaited_once_with(str(organization_id), "project_alpha")


@pytest.mark.asyncio
async def test_confirm_password_reset_batches_token_and_user_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    token_id = uuid4()
    now = datetime.now(UTC).replace(tzinfo=None)
    token_record = {
        "uuid": str(token_id),
        "user_id": str(user_id),
        "token_hash": surreal_auth_runtime._hash_reset_token("reset-token"),
        "expires_at": now + timedelta(minutes=5),
        "used_at": None,
        "revoked_at": None,
        "created_at": now - timedelta(minutes=1),
    }
    user_record = {
        "uuid": str(user_id),
        "email": "bliss@example.com",
        "name": "Bliss",
    }
    client = _SequenceAuthClient(
        [
            {"token": token_record, "user": user_record},
            {**user_record, "password_hash": "new-hash"},
            {**token_record, "used_at": now},
        ]
    )
    login_history = AsyncMock()

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(
        surreal_auth_runtime._SurrealRepository,
        "select_one",
        AsyncMock(side_effect=AssertionError("unexpected split reset lookup")),
    )
    monkeypatch.setattr(surreal_auth_runtime, "_log_login_history", login_history)

    await surreal_auth_runtime.confirm_password_reset("reset-token", "new-password")

    assert len(client.calls) == 3
    read_query, read_params = client.calls[0]
    assert "RETURN" in read_query
    assert "FROM password_reset_tokens" in read_query
    assert "FROM users" in read_query
    assert read_params == {"token_hash": surreal_auth_runtime._hash_reset_token("reset-token")}
    assert "UPSERT users CONTENT $record" in client.calls[1][0]
    reset_user = client.calls[1][1]["record"]
    assert isinstance(reset_user, dict)
    assert verify_password(
        "new-password",
        salt_hex=str(reset_user["password_salt"]),
        hash_hex=str(reset_user["password_hash"]),
        iterations=int(reset_user["password_iterations"]),
    )
    assert "UPSERT password_reset_tokens CONTENT $record" in client.calls[2][0]
    login_history.assert_awaited_once()


@pytest.mark.asyncio
async def test_list_user_org_records_batches_organization_reads() -> None:
    user_id = uuid4()
    personal_org_id = uuid4()
    team_org_id = uuid4()

    class FakeClient:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, object]]] = []

        async def execute_query(self, query: str, **kwargs: object) -> object:
            self.calls.append((query, kwargs))
            return [
                {
                    "uuid": str(team_org_id),
                    "name": "Team Org",
                    "slug": "team-org",
                    "is_personal": False,
                },
                {
                    "uuid": str(personal_org_id),
                    "name": "Personal Org",
                    "slug": "personal-org",
                    "is_personal": True,
                },
            ]

    client = FakeClient()

    records = await surreal_auth_runtime._list_user_org_records(client, user_id=user_id)

    assert [record["slug"] for record in records] == ["personal-org", "team-org"]
    assert len(client.calls) == 1
    assert "FROM organizations" in client.calls[0][0]
    assert "FROM organization_members" in client.calls[0][0]
    assert client.calls[0][1] == {"user_id": str(user_id)}


@pytest.mark.asyncio
async def test_oidc_organization_binding_resolves_exact_non_personal_slug() -> None:
    organization_id = uuid4()
    client = _SequenceAuthClient(
        [
            [
                {
                    "uuid": str(organization_id),
                    "name": "Acme",
                    "slug": "acme",
                    "is_personal": False,
                }
            ]
        ]
    )

    organization = await auth_login._resolve_oidc_organization_record(
        client,
        organization_slug="acme",
    )

    assert organization is not None
    assert organization["uuid"] == str(organization_id)
    query, params = client.calls[0]
    assert "slug = $slug AND is_personal = false" in query
    assert params == {"slug": "acme"}


@pytest.mark.asyncio
async def test_oidc_organization_binding_fails_closed_when_slug_is_missing() -> None:
    client = _SequenceAuthClient([[]])

    with pytest.raises(HTTPException) as exc_info:
        await auth_login._resolve_oidc_organization_record(
            client,
            organization_slug="missing",
        )

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail["code"] == "oidc_organization_unavailable"


@pytest.mark.asyncio
async def test_oidc_login_resolves_binding_before_persisting_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _SequenceAuthClient([[]])
    monkeypatch.setattr(
        auth_login,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    with pytest.raises(HTTPException) as exc_info:
        await auth_login.login_oidc_identity(
            provider_name="entra",
            issuer="https://login.microsoftonline.com/tenant/v2.0",
            organization_slug="missing",
            subject="subject",
            subject_key="entra:tenant:object",
            email="bliss@example.com",
            name="Bliss",
            avatar_url=None,
            role=OrganizationRole.MEMBER,
            claims={"roles": ["Sibyl.Member"]},
            request=SimpleNamespace(),
        )

    assert exc_info.value.detail["code"] == "oidc_organization_unavailable"
    assert len(client.calls) == 1
    assert "FROM organizations" in client.calls[0][0]


@pytest.mark.asyncio
async def test_oidc_organization_binding_creates_claim_role_membership() -> None:
    user_id = uuid4()
    organization_id = uuid4()
    organization = {
        "uuid": str(organization_id),
        "name": "Acme",
        "slug": "acme",
        "is_personal": False,
    }
    client = _SequenceAuthClient([[], [{"uuid": str(uuid4())}]])

    result = await auth_login._ensure_oidc_organization_membership_record(
        client,
        user_id=user_id,
        organization=organization,
        role=OrganizationRole.ADMIN,
    )

    assert result == organization
    query, params = client.calls[0]
    assert "organization_id = $organization_id AND user_id = $user_id" in query
    assert params == {
        "organization_id": str(organization_id),
        "user_id": str(user_id),
    }
    create_query, create_params = client.calls[1]
    assert "CREATE organization_members CONTENT $record" in create_query
    assert create_params["record"]["role"] == "admin"


@pytest.mark.asyncio
async def test_oidc_organization_binding_updates_claim_role_membership() -> None:
    user_id = uuid4()
    organization_id = uuid4()
    membership_id = uuid4()
    organization = {
        "uuid": str(organization_id),
        "name": "Acme",
        "slug": "acme",
        "is_personal": False,
    }
    client = _SequenceAuthClient(
        [
            [
                {
                    "uuid": str(membership_id),
                    "organization_id": str(organization_id),
                    "user_id": str(user_id),
                    "role": "owner",
                }
            ],
            [{"uuid": str(membership_id), "role": "member"}],
        ]
    )

    await auth_login._ensure_oidc_organization_membership_record(
        client,
        user_id=user_id,
        organization=organization,
        role=OrganizationRole.MEMBER,
    )

    update_query, update_params = client.calls[1]
    assert "UPDATE organization_members" in update_query
    assert update_params["uuid"] == str(membership_id)
    assert update_params["role"] == "member"


@pytest.mark.asyncio
async def test_surreal_repository_replace_record_rejects_unsupported_tables() -> None:
    repo = surreal_auth_runtime._SurrealRepository(_RecordingAuthClient([]))

    with pytest.raises(ValueError, match="Unsupported replace table: login_history"):
        await repo.replace_record("login_history", uuid=uuid4(), record={"uuid": "login-1"})


@pytest.mark.asyncio
async def test_list_accessible_project_graph_ids_batches_project_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    visible_project_id = uuid4()
    direct_project_id = uuid4()
    team_project_id = uuid4()
    hidden_project_id = uuid4()
    client = _RecordingAuthClient(
        {
            "projects": [
                {
                    "uuid": str(visible_project_id),
                    "graph_project_id": "project_visible",
                    "visibility": "org",
                },
                {
                    "uuid": str(direct_project_id),
                    "graph_project_id": "project_direct",
                    "visibility": "private",
                },
                {
                    "uuid": str(team_project_id),
                    "graph_project_id": "project_team",
                    "visibility": "private",
                },
                {
                    "uuid": str(hidden_project_id),
                    "graph_project_id": "project_hidden",
                    "visibility": "private",
                },
            ],
            "direct_memberships": [{"project_id": str(direct_project_id)}],
            "team_members": [{"team_id": "team_a"}],
            "team_projects": [{"team_id": "team_a", "project_id": str(team_project_id)}],
        }
    )
    ctx = SimpleNamespace(
        organization=SimpleNamespace(id=org_id),
        user=SimpleNamespace(id=user_id),
        org_role="member",
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    accessible = await surreal_auth_runtime.list_accessible_project_graph_ids(ctx)

    assert accessible == {"project_visible", "project_direct", "project_team"}
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "RETURN" in query
    assert "FROM projects" in query
    assert "FROM project_members" in query
    assert "FROM team_members" in query
    assert "FROM team_projects" in query
    assert params == {"organization_id": str(org_id), "user_id": str(user_id)}


@pytest.mark.asyncio
async def test_list_accessible_team_scope_keys_returns_user_team_ids_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    team_id = uuid4()
    client = _RecordingAuthClient(
        [
            {
                "uuid": str(team_id),
                "slug": "team-alpha",
            }
        ]
    )
    ctx = SimpleNamespace(
        organization=SimpleNamespace(id=org_id),
        user=SimpleNamespace(id=user_id),
        org_role="member",
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    accessible = await surreal_auth_runtime.list_accessible_team_scope_keys(ctx)

    assert accessible == {str(team_id)}
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "FROM teams" in query
    assert "FROM team_members" in query
    assert "slug" not in query
    assert params == {"organization_id": str(org_id), "user_id": str(user_id)}


@pytest.mark.asyncio
async def test_list_accessible_project_graph_ids_intersects_api_key_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    allowed_project_id = uuid4()
    hidden_project_id = uuid4()
    client = _RecordingAuthClient(
        {
            "projects": [
                {
                    "uuid": str(allowed_project_id),
                    "graph_project_id": "project_allowed",
                    "visibility": "org",
                },
                {
                    "uuid": str(hidden_project_id),
                    "graph_project_id": "project_hidden",
                    "visibility": "org",
                },
            ],
            "direct_memberships": [],
            "team_members": [],
            "team_projects": [],
        }
    )
    ctx = SimpleNamespace(
        organization=SimpleNamespace(id=org_id),
        user=SimpleNamespace(id=user_id),
        org_role="member",
        api_key_project_ids=["project_allowed"],
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    accessible = await surreal_auth_runtime.list_accessible_project_graph_ids(ctx)

    assert accessible == {"project_allowed"}


@pytest.mark.asyncio
async def test_list_accessible_project_graph_ids_admin_skips_grant_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    client = _RecordingAuthClient(
        [
            {"graph_project_id": "project_a"},
            {"graph_project_id": "project_b"},
        ]
    )
    ctx = SimpleNamespace(
        organization=SimpleNamespace(id=org_id),
        user=SimpleNamespace(id=user_id),
        org_role="owner",
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    accessible = await surreal_auth_runtime.list_accessible_project_graph_ids(ctx)

    assert accessible == {"project_a", "project_b"}
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "SELECT graph_project_id, created_at FROM projects" in query
    assert "project_members" not in query
    assert "team_members" not in query
    assert "team_projects" not in query
    assert params == {"organization_id": str(org_id)}


@pytest.mark.asyncio
async def test_list_accessible_project_graph_ids_fails_closed_without_project_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sibyl.persistence import graph_runtime

    org_id = uuid4()
    user_id = uuid4()
    client = _RecordingAuthClient([])

    class ProjectAdapter:
        async def list_entities_by_type(self, entity_type, **kwargs):
            raise AssertionError("graph fallback should not be used")

    get_adapter = AsyncMock(return_value=ProjectAdapter())
    ctx = SimpleNamespace(
        organization=SimpleNamespace(id=org_id),
        user=SimpleNamespace(id=user_id),
        org_role="owner",
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(graph_runtime, "get_graph_query_adapter", get_adapter)

    accessible = await surreal_auth_runtime.list_accessible_project_graph_ids(ctx)

    assert accessible == set()
    get_adapter.assert_not_awaited()


@pytest.mark.asyncio
async def test_verify_entity_project_access_batches_project_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    project_id = uuid4()
    client = _RecordingAuthClient(
        {
            "project": {
                "uuid": str(project_id),
                "graph_project_id": "project_team",
                "visibility": "private",
            },
            "direct_membership": {
                "project_id": str(project_id),
                "role": ProjectRole.VIEWER.value,
            },
            "team_projects": [
                {"project_id": str(project_id), "role": ProjectRole.MAINTAINER.value}
            ],
        }
    )
    ctx = SimpleNamespace(
        organization=SimpleNamespace(id=org_id),
        user=SimpleNamespace(id=user_id),
        org_role="member",
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    role = await surreal_auth_runtime.verify_entity_project_access(
        ctx=ctx,
        entity_project_id="project_team",
        required_role=ProjectRole.CONTRIBUTOR,
    )

    assert role is ProjectRole.MAINTAINER
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "RETURN" in query
    assert "FROM projects" in query
    assert "FROM project_members" in query
    assert "FROM team_members" in query
    assert "FROM team_projects" in query
    assert params == {
        "organization_id": str(org_id),
        "graph_project_id": "project_team",
        "user_id": str(user_id),
    }


@pytest.mark.asyncio
async def test_verify_entity_project_access_admin_skips_project_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx = SimpleNamespace(
        organization=SimpleNamespace(id=uuid4()),
        user=SimpleNamespace(id=uuid4()),
        org_role="admin",
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: (_ for _ in ()).throw(AssertionError("unexpected auth storage")),
    )

    role = await surreal_auth_runtime.verify_entity_project_access(
        ctx=ctx,
        entity_project_id="project_any",
        required_role=ProjectRole.VIEWER,
    )

    assert role is ProjectRole.OWNER


@pytest.mark.asyncio
async def test_verify_entity_project_access_can_require_existing_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    client = _RecordingAuthClient(
        {
            "project": None,
            "direct_membership": None,
            "team_projects": [],
        }
    )
    ctx = SimpleNamespace(
        organization=SimpleNamespace(id=org_id),
        user=SimpleNamespace(id=user_id),
        org_role="member",
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    with pytest.raises(HTTPException) as exc:
        await surreal_auth_runtime.verify_entity_project_access(
            ctx=ctx,
            entity_project_id="missing_project",
            required_role=ProjectRole.VIEWER,
            require_existing_project=True,
        )

    assert getattr(exc.value, "status_code", None) == 404
    assert "sibyl project link" in str(exc.value.detail)
    assert "leave the project out" in str(exc.value.detail)
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_create_memory_space_defaults_private_scope_to_actor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    written_records: list[dict[str, object]] = []

    async def execute_query(_query: str, **kwargs):
        if "record" in kwargs:
            written_records.append(kwargs["record"])
            return [kwargs["record"]]
        return []

    client = SimpleNamespace(execute_query=AsyncMock(side_effect=execute_query))
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    space = await surreal_auth_runtime.create_memory_space(
        organization_id=org_id,
        created_by_user_id=user_id,
        memory_scope="private",
        name="Private memory",
    )

    assert space.organization_id == org_id
    assert space.memory_scope == "private"
    assert space.scope_key == str(user_id)
    assert space.state == "active"
    assert space.disabled_reason is None
    assert written_records[0]["scope_key"] == str(user_id)


@pytest.mark.asyncio
async def test_create_private_memory_space_rejects_other_scope_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    other_user_id = uuid4()
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: (_ for _ in ()).throw(AssertionError("unexpected auth storage")),
    )

    with pytest.raises(HTTPException) as exc:
        await surreal_auth_runtime.create_memory_space(
            organization_id=org_id,
            created_by_user_id=user_id,
            memory_scope="private",
            scope_key=str(other_user_id),
            name="Shadow memory",
        )

    assert exc.value.status_code == 400
    assert exc.value.detail == "private_scope_key_mismatch"


@pytest.mark.asyncio
async def test_create_project_memory_space_requires_canonical_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    project_lookup = AsyncMock(return_value=SimpleNamespace(graph_project_id="project_alpha"))

    async def execute_query(_query: str, **kwargs):
        if "record" in kwargs:
            return [kwargs["record"]]
        return []

    client = SimpleNamespace(execute_query=AsyncMock(side_effect=execute_query))
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(surreal_auth_runtime, "get_project_record_by_graph_id", project_lookup)

    space = await surreal_auth_runtime.create_memory_space(
        organization_id=org_id,
        created_by_user_id=user_id,
        memory_scope="project",
        scope_key="project_alpha",
        name="Project memory",
    )

    project_lookup.assert_awaited_once_with(
        organization_id=org_id,
        graph_project_id="project_alpha",
    )
    assert space.memory_scope == "project"
    assert space.scope_key == "project_alpha"


@pytest.mark.asyncio
async def test_team_memory_scope_records_active_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()

    async def execute_query(_query: str, **kwargs):
        if "record" in kwargs:
            return [kwargs["record"]]
        return []

    client = SimpleNamespace(execute_query=AsyncMock(side_effect=execute_query))
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    space = await surreal_auth_runtime.create_memory_space(
        organization_id=org_id,
        created_by_user_id=user_id,
        memory_scope="team",
        scope_key="team_alpha",
        name="Team memory",
    )

    assert space.state == "active"
    assert space.disabled_reason is None


@pytest.mark.asyncio
async def test_create_team_record_wires_canonical_team_memory_space(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    written_records: list[dict[str, object]] = []

    async def execute_query(query: str, **kwargs):
        if "record" in kwargs:
            written_records.append(kwargs["record"])
            return [kwargs["record"]]
        if "FROM teams" in query and "slug" in kwargs:
            return []
        return []

    client = SimpleNamespace(execute_query=AsyncMock(side_effect=execute_query))
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    team = await surreal_auth_runtime.create_team_record(
        organization_id=org_id,
        created_by_user_id=user_id,
        name="Memory Guild",
        slug="memory-guild",
        description="Shared memory",
    )

    team_record = next(record for record in written_records if record.get("slug") == "memory-guild")
    space_record = next(
        record for record in written_records if record.get("memory_scope") == "team"
    )
    team_member_record = next(record for record in written_records if record.get("role") == "owner")
    space_member_record = next(
        record for record in written_records if record.get("principal_type") == "team"
    )
    assert team.id == UUID(str(team_record["uuid"]))
    assert team.memory_space_id == UUID(str(space_record["uuid"]))
    assert team.memory_scope_key == str(team.id)
    assert space_record["scope_key"] == str(team.id)
    assert space_record["metadata"] == {
        "team_id": str(team.id),
        "team_slug": "memory-guild",
    }
    assert team_member_record["team_id"] == str(team.id)
    assert team_member_record["user_id"] == str(user_id)
    assert space_member_record["space_id"] == space_record["uuid"]
    assert space_member_record["principal_id"] == str(team.id)


@pytest.mark.asyncio
async def test_link_team_project_record_reuses_project_role_semantics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    team_id = uuid4()
    project_id = uuid4()
    written_records: list[dict[str, object]] = []
    project_lookup = AsyncMock(
        return_value=SimpleNamespace(id=project_id, graph_project_id="project_alpha")
    )

    async def execute_query(query: str, **kwargs):
        if "record" in kwargs:
            written_records.append(kwargs["record"])
            return [kwargs["record"]]
        if "FROM teams" in query:
            return [
                {
                    "uuid": str(team_id),
                    "organization_id": str(org_id),
                    "name": "Memory Guild",
                    "slug": "memory-guild",
                    "created_at": datetime.now(UTC),
                    "updated_at": datetime.now(UTC),
                }
            ]
        if "FROM team_projects" in query:
            return []
        return []

    client = SimpleNamespace(execute_query=AsyncMock(side_effect=execute_query))
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(surreal_auth_runtime, "get_project_record_by_graph_id", project_lookup)

    link = await surreal_auth_runtime.link_team_project_record(
        organization_id=org_id,
        team_ref="memory-guild",
        project_ref="project_alpha",
        role=ProjectRole.MAINTAINER,
    )

    project_lookup.assert_awaited_once_with(
        organization_id=org_id,
        graph_project_id="project_alpha",
    )
    assert link.team_id == team_id
    assert link.project_id == project_id
    assert link.graph_project_id == "project_alpha"
    assert link.role == ProjectRole.MAINTAINER
    assert written_records[0]["role"] == ProjectRole.MAINTAINER.value
    assert written_records[0]["project_id"] == str(project_id)


@pytest.mark.asyncio
async def test_add_memory_space_member_rejects_disabled_space(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    space_id = uuid4()
    monkeypatch.setattr(
        surreal_auth_runtime,
        "get_memory_space",
        AsyncMock(
            return_value=SimpleNamespace(
                id=space_id,
                state="disabled",
                disabled_reason="scope_not_enabled",
            )
        ),
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: (_ for _ in ()).throw(AssertionError("unexpected auth write")),
    )

    with pytest.raises(HTTPException) as exc:
        await surreal_auth_runtime.add_memory_space_member(
            organization_id=org_id,
            space_id=space_id,
            created_by_user_id=user_id,
            principal_type="user",
            principal_id=str(user_id),
        )

    assert exc.value.status_code == 409
    assert exc.value.detail == "scope_not_enabled"


@pytest.mark.asyncio
async def test_add_memory_space_member_writes_control_plane_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    space_id = uuid4()
    written_records: list[dict[str, object]] = []

    monkeypatch.setattr(
        surreal_auth_runtime,
        "get_memory_space",
        AsyncMock(
            return_value=SimpleNamespace(
                id=space_id,
                state="active",
                disabled_reason=None,
            )
        ),
    )

    async def execute_query(_query: str, **kwargs):
        if "record" in kwargs:
            written_records.append(kwargs["record"])
            return [kwargs["record"]]
        return []

    client = SimpleNamespace(execute_query=AsyncMock(side_effect=execute_query))
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    member = await surreal_auth_runtime.add_memory_space_member(
        organization_id=org_id,
        space_id=space_id,
        created_by_user_id=user_id,
        principal_type="agent",
        principal_id="agent:nova",
        role="reader",
        permissions=["read"],
    )

    assert member.organization_id == org_id
    assert member.space_id == space_id
    assert member.principal_type == "agent"
    assert member.principal_id == "agent:nova"
    assert member.permissions == ["read"]
    assert written_records[0]["organization_id"] == str(org_id)
    assert written_records[0]["space_id"] == str(space_id)


@pytest.mark.asyncio
async def test_list_memory_space_members_scopes_by_org_and_space(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    space_id = uuid4()
    member_id = uuid4()
    now = datetime(2026, 5, 14, 12, 0, tzinfo=UTC)
    client = _RecordingAuthClient(
        [
            {
                "uuid": str(member_id),
                "organization_id": str(org_id),
                "space_id": str(space_id),
                "principal_type": "user",
                "principal_id": str(user_id),
                "role": "reader",
                "permissions": ["read"],
                "expires_at": None,
                "created_by_user_id": str(user_id),
                "created_at": now,
                "updated_at": now,
            }
        ]
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    members = await surreal_auth_runtime.list_memory_space_members(
        organization_id=org_id,
        space_id=space_id,
    )

    assert members[0].id == member_id
    assert members[0].principal_id == str(user_id)
    assert client.calls[0][1] == {
        "organization_id": str(org_id),
        "space_id": str(space_id),
    }


@pytest.mark.asyncio
async def test_update_memory_space_preserves_manual_disabled_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    space_id = uuid4()
    now = datetime(2026, 5, 14, 12, 0, tzinfo=UTC)
    existing = {
        "uuid": str(space_id),
        "organization_id": str(org_id),
        "memory_scope": "project",
        "scope_key": "project_alpha",
        "name": "Project memory",
        "description": None,
        "state": "disabled",
        "disabled_reason": "manually_disabled",
        "metadata": {},
        "created_by_user_id": str(user_id),
        "created_at": now,
        "updated_at": now,
    }
    written_records: list[dict[str, object]] = []

    async def execute_query(_query: str, **kwargs):
        if "record" in kwargs:
            written_records.append(kwargs["record"])
            return [kwargs["record"]]
        return [existing]

    client = SimpleNamespace(execute_query=AsyncMock(side_effect=execute_query))
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )

    space = await surreal_auth_runtime.update_memory_space(
        organization_id=org_id,
        space_id=space_id,
        metadata={"fresh": True},
    )

    assert space.state == "disabled"
    assert space.disabled_reason == "manually_disabled"
    assert written_records[0]["state"] == "disabled"
    assert written_records[0]["disabled_reason"] == "manually_disabled"


@pytest.mark.asyncio
async def test_start_device_authorization_uses_shared_device_code_primitives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 4, 23, 16, 0, tzinfo=UTC)
    fake_client = SimpleNamespace()
    select_one = AsyncMock(return_value=None)

    async def execute_query(_query: str, **kwargs):
        return [kwargs["record"]]

    fake_client.execute_query = AsyncMock(side_effect=execute_query)

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(fake_client),
    )
    monkeypatch.setattr(surreal_auth_runtime, "_utcnow", lambda: now)
    monkeypatch.setattr(surreal_auth_runtime, "generate_device_code", lambda: "device-secret")
    monkeypatch.setattr(surreal_auth_runtime, "generate_user_code", lambda: "ABCD-EFGH")
    monkeypatch.setattr(surreal_auth_runtime._SurrealRepository, "select_one", select_one)

    req, raw_device_code = await surreal_auth_runtime.start_device_authorization(
        client_name="sibyl-cli",
        scope="mcp",
        expires_in=timedelta(minutes=10),
        poll_interval_seconds=5,
    )

    assert raw_device_code == "device-secret"
    assert req.user_code == "ABCD-EFGH"
    assert req.device_code_hash == surreal_auth_runtime.hash_device_code("device-secret")
    select_one.assert_awaited_once_with(
        "SELECT * FROM device_authorization_requests "
        "WHERE device_code_hash = $device_code_hash OR user_code = $user_code LIMIT 1;",
        device_code_hash=surreal_auth_runtime.hash_device_code("device-secret"),
        user_code="ABCD-EFGH",
    )


@pytest.mark.asyncio
async def test_approve_device_authorization_batches_user_and_request_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 4, 23, 16, 0, tzinfo=UTC).replace(tzinfo=None)
    user_id = uuid4()
    organization_id = uuid4()
    device_request_id = uuid4()
    user_record = {
        "uuid": str(user_id),
        "email": "nova@example.com",
        "name": "Nova",
    }
    request_record = {
        "uuid": str(device_request_id),
        "device_code_hash": "hash",
        "user_code": "ABCD-EFGH",
        "client_name": "sibyl-cli",
        "scope": "mcp",
        "status": "pending",
        "expires_at": now + timedelta(minutes=5),
        "poll_interval_seconds": 5,
    }
    written_record = {
        **request_record,
        "status": "approved",
        "approved_at": now,
        "user_id": str(user_id),
        "organization_id": str(organization_id),
        "updated_at": now,
    }
    organization_record = {
        "uuid": str(organization_id),
        "name": "Nova",
        "slug": f"u-{user_id}",
        "is_personal": True,
        "settings": {},
    }
    membership_record = {
        "uuid": str(uuid4()),
        "organization_id": str(organization_id),
        "user_id": str(user_id),
        "role": "owner",
        "created_at": now,
        "updated_at": now,
    }
    client = _SequenceAuthClient(
        [
            {"user": user_record, "device_request": request_record},
            {"organization": organization_record, "membership": None},
            [membership_record],
            [written_record],
        ]
    )
    audit = AsyncMock()

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(surreal_auth_runtime, "_utcnow", lambda: now)
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealOrganizationRepository,
        "from_client",
        lambda _client: (_ for _ in ()).throw(AssertionError("unexpected org repository")),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealOrganizationMembershipRepository,
        "from_client",
        lambda _client: (_ for _ in ()).throw(AssertionError("unexpected membership repo")),
    )
    monkeypatch.setattr(surreal_auth_runtime, "_log_audit_event", audit)

    approved = await surreal_auth_runtime.approve_device_authorization(
        user_id=user_id,
        user_code="ABCD-EFGH",
        request=SimpleNamespace(),
    )

    assert approved is not None
    approved_org, approved_request = approved
    assert approved_org.id == organization_id
    assert approved_request.status == "approved"
    assert len(client.calls) == 4
    query, params = client.calls[0]
    assert "RETURN" in query
    assert "FROM users" in query
    assert "FROM device_authorization_requests" in query
    assert "SELECT * FROM users" in query
    assert params == {"user_id": str(user_id), "user_code": "ABCD-EFGH"}
    org_query, org_params = client.calls[1]
    assert "RETURN" in org_query
    assert "FROM organizations" in org_query
    assert "FROM organization_members" in org_query
    assert org_params == {"slug": f"u-{user_id}", "user_id": str(user_id)}
    member_query, member_params = client.calls[2]
    assert "CREATE organization_members CONTENT $record" in member_query
    assert member_params["record"]["organization_id"] == str(organization_id)
    assert member_params["record"]["user_id"] == str(user_id)
    assert member_params["record"]["role"] == "owner"
    audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_has_owner_membership_uses_direct_membership_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    user_id = uuid4()
    client = _RecordingAuthClient([{"role": "owner"}])

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(client),
    )
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealOrganizationMembershipRepository,
        "from_client",
        lambda _client: (_ for _ in ()).throw(AssertionError("unexpected membership repo")),
    )

    result = await surreal_auth_runtime.has_owner_membership(
        org_id=str(org_id),
        user_id=str(user_id),
    )

    assert result is True
    assert len(client.calls) == 1
    query, params = client.calls[0]
    assert "FROM organization_members" in query
    assert params == {"organization_id": str(org_id), "user_id": str(user_id)}


@pytest.mark.asyncio
async def test_exchange_device_code_accepts_aware_datetime_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device_request_id = uuid4()
    user_id = uuid4()
    organization_id = uuid4()
    fake_client = _RecordingAuthClient([{"uuid": str(device_request_id)}])
    create_session = AsyncMock()
    replace_record = AsyncMock()
    access_token_kwargs: dict[str, object] = {}
    refresh_token_kwargs: dict[str, object] = {}
    select_one = AsyncMock(
        return_value={
            "uuid": str(device_request_id),
            "device_code_hash": "hash",
            "user_code": "ABCD-EFGH",
            "client_name": "sibyl-cli",
            "scope": "mcp",
            "status": "approved",
            "poll_interval_seconds": 5,
            "last_polled_at": datetime.now(UTC) - timedelta(seconds=10),
            "expires_at": datetime.now(UTC) + timedelta(minutes=10),
            "approved_at": datetime.now(UTC) - timedelta(seconds=5),
            "denied_at": None,
            "consumed_at": None,
            "user_id": str(user_id),
            "organization_id": str(organization_id),
            "created_at": datetime.now(UTC) - timedelta(minutes=1),
            "updated_at": datetime.now(UTC) - timedelta(seconds=10),
        }
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(fake_client),
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "create_access_token",
        lambda **kwargs: access_token_kwargs.update(kwargs) or "access-token",
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "create_refresh_token",
        lambda **kwargs: (
            refresh_token_kwargs.update(kwargs)
            or ("refresh-token", datetime.now(UTC) + timedelta(days=30))
        ),
    )
    monkeypatch.setattr(surreal_auth_runtime._SurrealRepository, "select_one", select_one)
    monkeypatch.setattr(surreal_auth_runtime._SurrealRepository, "replace_record", replace_record)
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealSessionRepository,
        "from_client",
        lambda client: SimpleNamespace(create_session=create_session),
    )

    token = await surreal_auth_runtime.exchange_device_code(device_code="device-code")

    assert token["access_token"] == "access-token"
    assert token["refresh_token"] == "refresh-token"
    create_session.assert_awaited_once()
    session_kwargs = create_session.await_args.kwargs
    assert session_kwargs["session_id"] == access_token_kwargs["session_id"]
    assert session_kwargs["session_id"] == refresh_token_kwargs["session_id"]
    replace_record.assert_not_awaited()
    assert len(fake_client.calls) == 1
    query, params = fake_client.calls[0]
    assert query.lstrip().startswith("UPDATE device_authorization_requests")
    assert "UPSERT device_authorization_requests" not in query
    assert params["uuid"] == str(device_request_id)
    assert params["status"] == "consumed"
    assert "status = 'approved'" in query
    assert "RETURN BEFORE" in query


@pytest.mark.asyncio
async def test_exchange_device_code_mints_nothing_when_another_exchange_claimed_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The row read as approved, but the claim matched nothing: another won."""
    fake_client = _RecordingAuthClient([])
    create_session = AsyncMock()
    select_one = AsyncMock(
        return_value={
            "uuid": str(uuid4()),
            "device_code_hash": "hash",
            "user_code": "ABCD-EFGH",
            "client_name": "sibyl-cli",
            "scope": "mcp",
            "status": "approved",
            "poll_interval_seconds": 5,
            "expires_at": datetime.now(UTC) + timedelta(minutes=10),
            "user_id": str(uuid4()),
            "organization_id": str(uuid4()),
        }
    )
    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(fake_client),
    )
    monkeypatch.setattr(surreal_auth_runtime._SurrealRepository, "select_one", select_one)
    monkeypatch.setattr(
        surreal_auth_runtime.SurrealSessionRepository,
        "from_client",
        lambda client: SimpleNamespace(create_session=create_session),
    )

    with pytest.raises(DeviceTokenError) as exc_info:
        await surreal_auth_runtime.exchange_device_code(device_code="device-code")

    assert exc_info.value.error == "invalid_grant"
    create_session.assert_not_awaited()


@pytest.mark.asyncio
async def test_exchange_device_code_handles_missing_last_polled_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device_request_id = uuid4()
    fake_client = _RecordingAuthClient([{"uuid": str(device_request_id)}])
    replace_record = AsyncMock()
    select_one = AsyncMock(
        return_value={
            "uuid": str(device_request_id),
            "device_code_hash": "hash",
            "user_code": "ABCD-EFGH",
            "client_name": "sibyl-cli",
            "scope": "mcp",
            "status": "pending",
            "poll_interval_seconds": 5,
            "expires_at": datetime.now(UTC) + timedelta(minutes=10),
            "created_at": datetime.now(UTC) - timedelta(minutes=1),
            "updated_at": datetime.now(UTC) - timedelta(seconds=10),
        }
    )

    monkeypatch.setattr(
        surreal_auth_runtime,
        "_auth_client_scope",
        lambda: _StaticAuthClientScope(fake_client),
    )
    monkeypatch.setattr(surreal_auth_runtime._SurrealRepository, "select_one", select_one)
    monkeypatch.setattr(surreal_auth_runtime._SurrealRepository, "replace_record", replace_record)

    with pytest.raises(DeviceTokenError, match="Authorization pending") as exc_info:
        await surreal_auth_runtime.exchange_device_code(device_code="device-code")

    assert exc_info.value.error == "authorization_pending"
    replace_record.assert_not_awaited()
    assert len(fake_client.calls) == 1
    query, params = fake_client.calls[0]
    assert query.lstrip().startswith("UPDATE device_authorization_requests")
    assert "UPSERT device_authorization_requests" not in query
    assert params["uuid"] == str(device_request_id)
    assert params["last_polled_at"] == params["updated_at"]


def test_apply_password_change_rejects_oauth_only_account() -> None:
    record = {"uuid": str(uuid4()), "email": "oauth@example.com"}

    with pytest.raises(HTTPException) as exc:
        surreal_auth_runtime._apply_password_change(
            record,
            current_password=None,
            new_password="attacker-controlled-pw",
        )

    assert exc.value.status_code == 400
    assert exc.value.detail == "This account has no password to change"


def test_apply_password_change_requires_current_password() -> None:
    existing = hash_password("real-current-password")
    record = {
        "uuid": str(uuid4()),
        "password_salt": existing.salt_hex,
        "password_hash": existing.hash_hex,
        "password_iterations": existing.iterations,
    }

    with pytest.raises(HTTPException) as exc:
        surreal_auth_runtime._apply_password_change(
            record,
            current_password=None,
            new_password="new-password-123",
        )

    assert exc.value.status_code == 400
    assert exc.value.detail == "Current password is required"


def test_apply_password_change_rotates_credential_for_local_account() -> None:
    existing = hash_password("real-current-password")
    record = {
        "uuid": str(uuid4()),
        "password_salt": existing.salt_hex,
        "password_hash": existing.hash_hex,
        "password_iterations": existing.iterations,
    }

    updated = surreal_auth_runtime._apply_password_change(
        record,
        current_password="real-current-password",
        new_password="brand-new-password",
    )

    assert updated["password_hash"] != existing.hash_hex
    assert updated["password_salt"] != existing.salt_hex


@pytest.mark.asyncio
async def test_server_instance_id_reads_persisted_identity(monkeypatch) -> None:
    instance = str(uuid4())
    client = _RecordingAuthClient([{"instance_id": instance}])
    monkeypatch.setattr(auth_common, "_auth_client_scope", lambda: _StaticAuthClientScope(client))
    assert await auth_common.get_server_instance_id() == instance
    assert client.calls[0][0].startswith("SELECT")


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [[], [{"instance_id": None}], [{"instance_id": "invalid"}]])
async def test_server_instance_id_fails_closed_if_missing_or_invalid(monkeypatch, rows) -> None:
    client = _RecordingAuthClient(rows)
    monkeypatch.setattr(auth_common, "_auth_client_scope", lambda: _StaticAuthClientScope(client))
    with pytest.raises((RuntimeError, ValueError)):
        await auth_common.get_server_instance_id()


@pytest.mark.parametrize("binding", [None, {"direct-editor", "team-viewer"}, {"owned"}])
@pytest.mark.parametrize("required_role", ["viewer", "contributor"])
async def test_project_listing_uses_effective_roles_and_key_binding(
    monkeypatch, binding, required_role
):
    from sibyl_core.auth import ProjectRole

    owner_id = uuid4()
    projects = [
        {"uuid": name, "graph_project_id": name, "visibility": "private"}
        for name in ("direct-editor", "direct-viewer", "team-editor", "team-viewer", "owned")
    ]
    projects[-1]["owner_user_id"] = str(owner_id)
    projects.extend(
        [
            {
                "uuid": "org-editor",
                "graph_project_id": "org-editor",
                "visibility": "org",
                "default_role": ProjectRole.CONTRIBUTOR.value,
            },
            {
                "uuid": "org-viewer",
                "graph_project_id": "org-viewer",
                "visibility": "org",
                "default_role": ProjectRole.VIEWER.value,
            },
        ]
    )
    client = _RecordingAuthClient(
        {
            "projects": projects,
            "direct_memberships": [
                {"project_id": "direct-editor", "role": ProjectRole.CONTRIBUTOR.value},
                {"project_id": "direct-viewer", "role": ProjectRole.VIEWER.value},
            ],
            "team_projects": [
                {"project_id": "team-editor", "role": ProjectRole.MAINTAINER.value},
                {"project_id": "team-viewer", "role": ProjectRole.VIEWER.value},
            ],
        }
    )
    ctx = SimpleNamespace(
        organization=SimpleNamespace(id=uuid4()),
        user=SimpleNamespace(id=owner_id),
        org_role="member",
        api_key_project_ids=binding,
    )
    monkeypatch.setattr(
        surreal_auth_runtime, "_auth_client_scope", lambda: _StaticAuthClientScope(client)
    )
    actual = await surreal_auth_runtime.list_accessible_project_graph_ids(
        ctx, required_role=ProjectRole[required_role.upper()]
    )
    expected = {"direct-editor", "team-editor", "owned", "org-editor"}
    if required_role == "viewer":
        expected.update({"direct-viewer", "team-viewer", "org-viewer"})
    assert actual == (expected if binding is None else expected & binding)
    assert len(client.calls) == 1


@pytest.mark.parametrize("org_role", ["member", "admin"])
async def test_project_read_write_snapshot_resolves_auth_and_rows_once(monkeypatch, org_role):
    from sibyl.persistence.surreal.auth_runtime import projects as project_runtime
    from sibyl_core.auth import ProjectRole

    ctx = SimpleNamespace(
        organization=SimpleNamespace(id=uuid4()),
        user=SimpleNamespace(id=uuid4()),
        org_role=org_role,
        api_key_project_ids=None,
    )
    records = [
        {
            "uuid": "read",
            "graph_project_id": "read",
            "visibility": "org",
            "default_role": ProjectRole.VIEWER.value,
        },
        {
            "uuid": "write",
            "graph_project_id": "write",
            "visibility": "org",
            "default_role": ProjectRole.CONTRIBUTOR.value,
        },
        {
            "uuid": "outside",
            "graph_project_id": "outside",
            "visibility": "org",
            "default_role": ProjectRole.CONTRIBUTOR.value,
        },
    ]
    client = _RecordingAuthClient(records if org_role == "admin" else {"projects": records})
    resolve = AsyncMock(return_value=ctx)
    monkeypatch.setattr(project_runtime, "_resolve_auth_context_from_claims", resolve)
    monkeypatch.setattr(
        project_runtime, "_auth_client_scope", lambda: _StaticAuthClientScope(client)
    )
    readable, writable = await project_runtime.resolve_project_graph_grants(
        user_id=str(ctx.user.id),
        org_id=str(ctx.organization.id),
        api_key_project_ids=["read", "write"],
    )
    assert readable == {"read", "write"}
    assert writable == ({"read", "write"} if org_role == "admin" else {"write"})
    resolve.assert_awaited_once()
    assert len(client.calls) == 1


@pytest.mark.parametrize("grant_kind", ["visibility", "direct", "team"])
@pytest.mark.parametrize("missing_role", [None, ""])
def test_legacy_project_grant_without_role_remains_read_only(grant_kind, missing_role):
    from sibyl.persistence.surreal.auth_runtime import projects as project_runtime
    from sibyl_core.auth import ProjectRole

    ctx = SimpleNamespace(
        user=SimpleNamespace(id=uuid4()), org_role="member", api_key_project_ids=None
    )
    project = {
        "uuid": "legacy",
        "graph_project_id": "legacy",
        "visibility": "org" if grant_kind == "visibility" else "private",
        "default_role": missing_role,
    }
    membership = {"project_id": "legacy", "role": missing_role}
    payload = {
        "direct_memberships": [membership] if grant_kind == "direct" else [],
        "team_projects": [membership] if grant_kind == "team" else [],
    }
    for required_role in ProjectRole:
        granted = project_runtime._project_ids_for_role(ctx, [project], payload, required_role)
        assert granted == ({"legacy"} if required_role is ProjectRole.VIEWER else set())
