"""Shared primitives for the Surreal auth runtime submodules.

Holds the constants, dataclasses, record-namespace coercers, the repository
base, the session repository, and the cross-cutting orchestration helpers
(audit logging, session issuance, personal-org provisioning) that the domain
submodules build on. Domain submodules import from here; this module never
imports from its siblings, which keeps the package import graph acyclic.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Protocol, Self, cast
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from starlette.requests import Request

from sibyl import config as config_module
from sibyl.auth.api_key_common import ApiKeyMemorySpaceAuth
from sibyl.auth.jwt import (
    create_access_token,
    create_refresh_token,
    decode_token_unverified,
)
from sibyl.auth.session_cache import access_session_cache
from sibyl.cache_invalidation import announce_sessions_invalidated
from sibyl.persistence.surreal.auth import (
    SurrealAuthContextResolver,
    account_write,
    surreal_auth_client_scope,
)
from sibyl.persistence.surreal.member_handles import create_membership
from sibyl_core.auth import (
    AuthContext,
    AuthSession,
    AuthUser,
    OrganizationRole,
    PrincipalKind,
    ProjectRole,
)
from sibyl_core.auth.models import coerce_principal_kind
from sibyl_core.backends.surreal import SurrealAuthClient
from sibyl_core.backends.surreal.connection import _is_transient_connection_error
from sibyl_core.backends.surreal.dedicated_client import is_retryable_transaction_conflict
from sibyl_core.backends.surreal.records import (
    coerce_datetime as _coerce_datetime,
    coerce_uuid as _coerce_uuid,
    normalize_record as _normalize_record,
    normalize_records as _normalize_records,
    query_error as _query_error,
    utcnow as _utcnow,
)

logger = logging.getLogger(__name__)

_ORG_ADMIN_ROLE_VALUES = {"owner", "admin"}
_PROJECT_ROLE_LEVELS: dict[ProjectRole, int] = {
    ProjectRole.VIEWER: 10,
    ProjectRole.CONTRIBUTOR: 20,
    ProjectRole.MAINTAINER: 30,
    ProjectRole.OWNER: 40,
}
_USER_UUID_FIELDS = {"id", "github_id", "created_by_user_id", "accepted_by_user_id"}
_USER_DATETIME_FIELDS = {
    "created_at",
    "updated_at",
    "email_verified_at",
    "last_login_at",
    "deleted_at",
    "purge_after",
}


_ORG_DATETIME_FIELDS = {"created_at", "updated_at"}
_SESSION_DATETIME_FIELDS = {
    "created_at",
    "updated_at",
    "expires_at",
    "refresh_token_expires_at",
    "revoked_at",
    "revocation_announced_at",
    "last_active_at",
}
# Revoking a session again re-announces it, which heals a replica that missed
# the first announcement; at most once per this window per session, so
# repeated logouts with one token cannot become a stream of announcements.
REANNOUNCE_REVOCATION_AFTER = timedelta(seconds=30)
_API_KEY_DATETIME_FIELDS = {
    "created_at",
    "updated_at",
    "expires_at",
    "revoked_at",
    "last_used_at",
}
_DEVICE_DATETIME_FIELDS = {
    "created_at",
    "updated_at",
    "expires_at",
    "approved_at",
    "denied_at",
    "consumed_at",
    "last_polled_at",
}
_PASSWORD_RESET_DATETIME_FIELDS = {"created_at", "expires_at", "used_at", "revoked_at"}
_LOGIN_HISTORY_DATETIME_FIELDS = {"created_at"}
_UPSERT_QUERY_BY_TABLE = {
    "device_authorization_requests": (
        "UPSERT device_authorization_requests CONTENT $record WHERE uuid = $uuid;"
    ),
    "identity_provider": "UPSERT identity_provider CONTENT $record WHERE uuid = $uuid;",
    "oauth_client_registrations": (
        "UPSERT oauth_client_registrations CONTENT $record WHERE uuid = $uuid;"
    ),
    "memory_spaces": "UPSERT memory_spaces CONTENT $record WHERE uuid = $uuid;",
    "memory_space_members": ("UPSERT memory_space_members CONTENT $record WHERE uuid = $uuid;"),
    "projects": "UPSERT projects CONTENT $record WHERE uuid = $uuid;",
    "teams": "UPSERT teams CONTENT $record WHERE uuid = $uuid;",
    "team_members": "UPSERT team_members CONTENT $record WHERE uuid = $uuid;",
    "team_projects": "UPSERT team_projects CONTENT $record WHERE uuid = $uuid;",
    "user_identity": "UPSERT user_identity CONTENT $record WHERE uuid = $uuid;",
    "user_sessions": "UPSERT user_sessions CONTENT $record WHERE uuid = $uuid;",
}
_ENABLED_MEMORY_SPACE_SCOPES = {"private", "delegated", "project", "team"}
_MEMORY_SPACE_SCOPES = {
    "private",
    "delegated",
    "project",
    "team",
    "organization",
    "shared",
    "public",
}
type SurrealRecord = dict[str, object]


class QueryClient(Protocol):
    async def execute_query(self, query: str, **params: object) -> object: ...


class RawQueryFunc(Protocol):
    def __call__(self, query: str, **params: object) -> Awaitable[object]: ...


@dataclass(frozen=True, slots=True)
class IssuedAuthSession:
    user: SimpleNamespace
    organization: SimpleNamespace
    session_id: UUID
    access_token: str
    refresh_token: str
    refresh_expires: datetime


@dataclass(frozen=True, slots=True)
class IssuedOidcSession:
    user: SimpleNamespace
    organization: SimpleNamespace
    session_id: UUID
    access_token: str
    access_expires: datetime


@dataclass(frozen=True, slots=True)
class DeviceBrowserLogin:
    user: SimpleNamespace
    organization: SimpleNamespace
    access_token: str
    refresh_token: str
    refresh_expires: datetime


@dataclass(frozen=True, slots=True)
class RefreshRotation:
    session_id: UUID
    access_token: str
    refresh_token: str
    refresh_expires: datetime
    user_id: UUID
    organization_id: UUID | None


@dataclass(frozen=True, slots=True)
class UserDeletionRequestResult:
    user_id: UUID
    purge_after: datetime
    # None when the hourly purge still has to schedule them.
    private_memories_scheduled: int | None
    api_keys_revoked: int
    sessions_revoked: int


def _normalize_raw_statement_records(
    result: object, *, statement_index: int
) -> list[SurrealRecord]:
    if isinstance(result, dict):
        payload = {str(key): value for key, value in result.items()}
        statements = payload.get("result")
        if (
            "status" not in payload
            and isinstance(statements, list)
            and statements
            and all(isinstance(statement, dict) for statement in statements)
        ):
            raw_statement = cast("Mapping[object, object]", statements[statement_index])
            statement = {str(key): value for key, value in raw_statement.items()}
            if "result" in statement:
                return _normalize_records(statement.get("result"))
            return _normalize_records(statement)
    return _normalize_records(result)


def _record_payload(value: object) -> SurrealRecord:
    if not isinstance(value, dict):
        return {}
    return {str(key): item for key, item in value.items()}


def _coerce_optional_uuid(value: object | None) -> UUID | None:
    if value is None or value == "":
        return None
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        return UUID(value)
    return None


def _uuid_str(value: UUID | None) -> str | None:
    return str(value) if value is not None else None


def _role_value(role: object | None) -> str | None:
    if role is None:
        return None
    value = getattr(role, "value", None)
    if isinstance(value, str):
        return value
    if isinstance(role, str):
        return role
    return None


def _optional_str(value: object | None) -> str | None:
    return value if isinstance(value, str) else None


def _coerce_int(value: object | None, *, field_name: str) -> int:
    if isinstance(value, bool):
        msg = f"{field_name} must be an integer"
        raise TypeError(msg)
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return int(value)
    msg = f"{field_name} is required"
    raise TypeError(msg)


def _optional_int(value: object | None) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return None
    return None


def _ns(
    record: SurrealRecord | None,
    *,
    uuid_fields: set[str],
    datetime_fields: set[str],
    id_field: str = "uuid",
) -> SimpleNamespace | None:
    if record is None:
        return None
    values: SurrealRecord = dict.fromkeys(uuid_fields | datetime_fields, None)
    for key, value in record.items():
        if key in uuid_fields:
            values[key] = _coerce_optional_uuid(value)
        elif key in datetime_fields:
            values[key] = _coerce_datetime(value)
        else:
            values[key] = value
    if id_field in values and values.get(id_field) is not None:
        values["id"] = values[id_field]
    return SimpleNamespace(**values)


def _require_namespace(value: SimpleNamespace | None, *, label: str) -> SimpleNamespace:
    if value is None:
        msg = f"{label} namespace could not be materialized"
        raise RuntimeError(msg)
    return value


def _auth_user_namespace(record: SurrealRecord | None) -> SimpleNamespace | None:
    user = _ns(
        record,
        uuid_fields={"uuid", "sponsor_user_id"},
        datetime_fields=_USER_DATETIME_FIELDS,
    )
    if user is None:
        return None
    user.kind = coerce_principal_kind(getattr(user, "kind", None))

    user.email = getattr(user, "email", None)
    user.name = str(getattr(user, "name", None) or "")
    user.avatar_url = getattr(user, "avatar_url", None)
    user.github_id = getattr(user, "github_id", None)
    # A bot is never a deployment admin, whatever its row says.
    user.is_admin = (
        bool(getattr(user, "is_admin", False)) and user.kind is not PrincipalKind.SERVICE
    )
    user.bio = getattr(user, "bio", None)
    user.timezone = str(getattr(user, "timezone", None) or "UTC")
    user.preferences = dict(getattr(user, "preferences", None) or {})
    user.email_verified_at = getattr(user, "email_verified_at", None)
    user.last_login_at = getattr(user, "last_login_at", None)
    user.created_at = getattr(user, "created_at", None) or _utcnow()
    user.updated_at = getattr(user, "updated_at", None)
    return user


def _auth_user_model(record: SurrealRecord | None) -> AuthUser | None:
    user = _auth_user_namespace(record)
    if user is None:
        return None
    return AuthUser(
        id=user.id,
        email=getattr(user, "email", None),
        name=str(getattr(user, "name", None) or ""),
        avatar_url=getattr(user, "avatar_url", None),
        github_id=getattr(user, "github_id", None),
        is_admin=bool(getattr(user, "is_admin", False)),
        bio=getattr(user, "bio", None),
        timezone=getattr(user, "timezone", None),
        preferences=dict(getattr(user, "preferences", None) or {}),
        email_verified_at=getattr(user, "email_verified_at", None),
        last_login_at=getattr(user, "last_login_at", None),
        created_at=getattr(user, "created_at", None) or _utcnow(),
        updated_at=getattr(user, "updated_at", None),
        kind=user.kind,
        sponsor_user_id=getattr(user, "sponsor_user_id", None),
    )


def is_service_record(record: Mapping[str, object] | None) -> bool:
    """True when a users row is a bot."""
    return record is not None and coerce_principal_kind(record.get("kind")) is PrincipalKind.SERVICE


def refuse_bot_sign_in() -> HTTPException:
    """The refusal every session path gives a bot, which signs in only with API keys."""
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "error": "bot_cannot_sign_in",
            "message": "Bots authenticate only with API keys.",
            "remediation": "Ask the bot's sponsor or an organization admin to issue it a key.",
        },
    )


# Roles a bot never holds: it does work in an organization and on a project,
# it never administers or owns either.
BOT_FORBIDDEN_ORG_ROLES = frozenset({OrganizationRole.OWNER, OrganizationRole.ADMIN})
BOT_FORBIDDEN_PROJECT_ROLES = frozenset({ProjectRole.OWNER, ProjectRole.MAINTAINER})


def bot_role_ceiling_error(requested: str) -> HTTPException:
    """The refusal for any role above what a bot may hold."""
    return HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={
            "error": "bot_role_ceiling",
            "message": f"A bot cannot hold the {requested} role.",
            "remediation": "Bots hold at most member in an organization and contributor "
            "on a project.",
        },
    )


def _auth_org_namespace(record: SurrealRecord | None) -> SimpleNamespace | None:
    return _ns(
        record,
        uuid_fields={"uuid"},
        datetime_fields=_ORG_DATETIME_FIELDS,
    )


def _session_namespace(record: SurrealRecord | None) -> SimpleNamespace | None:
    session = _ns(
        record,
        uuid_fields={"uuid", "user_id", "organization_id"},
        datetime_fields=_SESSION_DATETIME_FIELDS,
    )
    if session is None:
        return None

    # SurrealDB omits unset/NONE columns from stored records, and sessions
    # created before device metadata was captured have no such keys at all.
    # Seed the full shape so consumers can read these attributes unconditionally.
    session.token_hash = getattr(session, "token_hash", None)
    session.refresh_token_hash = getattr(session, "refresh_token_hash", None)
    session.device_name = getattr(session, "device_name", None)
    session.device_type = getattr(session, "device_type", None)
    session.browser = getattr(session, "browser", None)
    session.os = getattr(session, "os", None)
    session.ip_address = getattr(session, "ip_address", None)
    session.user_agent = getattr(session, "user_agent", None)
    session.location = getattr(session, "location", None)
    session.is_current = bool(getattr(session, "is_current", False))
    session.version = getattr(session, "version", 0) or 0
    return session


def _auth_session_namespace(session: AuthSession | None) -> SimpleNamespace | None:
    if session is None:
        return None
    return SimpleNamespace(
        id=session.id,
        uuid=session.id,
        user_id=session.user_id,
        organization_id=session.organization_id,
        expires_at=session.expires_at,
        refresh_token_expires_at=session.refresh_token_expires_at,
        revoked_at=session.revoked_at,
        last_active_at=session.last_active_at,
        is_current=session.is_current,
        device_name=session.device_name,
        device_type=session.device_type,
        browser=session.browser,
        os=session.os,
        ip_address=session.ip_address,
        user_agent=session.user_agent,
        location=session.location,
    )


def _api_key_namespace(record: SurrealRecord | None) -> SimpleNamespace | None:
    return _ns(
        record,
        uuid_fields={"uuid", "organization_id", "user_id"},
        datetime_fields=_API_KEY_DATETIME_FIELDS,
    )


def _unique_strings(values: list[str] | tuple[str, ...] | None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values or []:
        normalized = str(value).strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        out.append(normalized)
    return out


def _unique_uuids(values: list[UUID] | tuple[UUID, ...] | None) -> list[UUID]:
    seen: set[UUID] = set()
    out: list[UUID] = []
    for value in values or []:
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _api_key_memory_space_scope(record: SurrealRecord) -> ApiKeyMemorySpaceAuth:
    return ApiKeyMemorySpaceAuth(
        memory_space_id=_coerce_uuid(record.get("uuid"), field_name="memory_spaces.uuid"),
        memory_scope=str(record.get("memory_scope") or "private"),
        scope_key=_optional_str(record.get("scope_key")),
    )


def _device_request_namespace(record: SurrealRecord | None) -> SimpleNamespace | None:
    request_row = _ns(
        record,
        uuid_fields={"uuid", "user_id", "organization_id"},
        datetime_fields=_DEVICE_DATETIME_FIELDS,
    )
    if request_row is None:
        return None

    # client_name is option<string>; scope/status carry schema defaults that
    # rows predating those fields never received. SurrealDB omits unset columns,
    # so seed the consumer surface to keep approval and token exchange safe.
    request_row.client_name = getattr(request_row, "client_name", None)
    request_row.scope = getattr(request_row, "scope", None)
    request_row.status = getattr(request_row, "status", None)
    return request_row


def _password_reset_namespace(record: SurrealRecord | None) -> SimpleNamespace | None:
    return _ns(
        record,
        uuid_fields={"uuid", "user_id"},
        datetime_fields=_PASSWORD_RESET_DATETIME_FIELDS,
    )


@asynccontextmanager
async def _auth_client_scope() -> AsyncGenerator[SurrealAuthClient]:
    async with surreal_auth_client_scope() as client:
        yield client


_server_identity_cache: dict[str, str] = {}


async def get_server_instance_id() -> str:
    """Read the data-instance identity created by the auth schema migration.

    The identity only changes when a full archive restore replaces the data
    instance, so it is cached per process. The restoring process resets
    this cache itself; a serving process learns of the change on the first
    replay whose stamp no longer matches, which resets and re-reads once
    (see ``_validate_replay_server_instance``).
    """
    cached = _server_identity_cache.get("instance_id")
    if cached is not None:
        return cached
    async with _auth_client_scope() as client:
        rows = _normalize_records(
            await client.execute_query("SELECT instance_id FROM server_identity:singleton;")
        )
    if not rows or not isinstance(rows[0].get("instance_id"), str):
        raise RuntimeError("Server replay identity is missing; auth schema migration is required")
    instance_id = str(UUID(str(rows[0]["instance_id"])))
    _server_identity_cache["instance_id"] = instance_id
    return instance_id


def reset_server_instance_id_cache() -> None:
    """Forget the cached identity so the next read goes to the store."""
    _server_identity_cache.clear()


class _SurrealRepository:
    def __init__(self, client: QueryClient) -> None:
        self._client = client

    async def select_one(self, query: str, **params: object) -> SurrealRecord | None:
        records = _normalize_records(await self._client.execute_query(query, **params))
        return records[0] if records else None

    async def select_many(self, query: str, **params: object) -> list[SurrealRecord]:
        return _normalize_records(await self._client.execute_query(query, **params))

    async def replace_record(
        self, table: str, *, uuid: UUID, record: SurrealRecord
    ) -> SurrealRecord:
        query = _UPSERT_QUERY_BY_TABLE.get(table)
        if query is None:
            msg = f"Unsupported replace table: {table}"
            raise ValueError(msg)
        created = _normalize_records(
            await self._client.execute_query(query, uuid=str(uuid), record=record)
        )
        if not created:
            msg = f"Failed to write {table} record {uuid}"
            raise RuntimeError(msg)
        return {**record, **created[0]}


async def _execute_raw_statement_records(
    client: QueryClient,
    query: str,
    *,
    statement_index: int = -1,
    **params: object,
) -> list[SurrealRecord]:
    raw_candidate = getattr(client, "execute_query_raw", None)
    if callable(raw_candidate):
        execute_query_raw = cast("RawQueryFunc", raw_candidate)
        result = await execute_query_raw(query, **params)
    else:
        result = await client.execute_query(query, **params)
    error = _query_error(result)
    if error is not None:
        raise RuntimeError(error)
    return _normalize_raw_statement_records(result, statement_index=statement_index)


# The web app stops waiting for an answer after 30 seconds. A change that goes
# through later than that has already been reported as failed.
_CONFLICT_PATIENCE_SECONDS = 15.0


async def _until_committed(
    client: QueryClient,
    query: str,
    params: SurrealRecord,
    *,
    after_refusal: Callable[[], Awaitable[None]] | None = None,
) -> object:
    """Run one transaction until it commits, whoever else writes the same rows.

    When transactions overlap on a row, SurrealDB refuses all but one of them.
    A refused one wrote nothing, so it can run again. The client tries a few
    times itself, but someone who writes the row without pause outlasts that.
    """
    give_up_at = time.monotonic() + _CONFLICT_PATIENCE_SECONDS
    while True:
        try:
            return await client.execute_query(query, **params)
        except Exception as exc:
            if not is_retryable_transaction_conflict(exc) or time.monotonic() >= give_up_at:
                raise
        if after_refusal is not None:
            await after_refusal()


def only_while(condition: str, action: str) -> str:
    """One transaction that runs ``action`` only if ``condition`` still writes a row.

    ``condition`` writes the row ``action`` rests on: the account whose password
    was checked, the code being exchanged, the session that approves. Whatever
    ends that writes the same row, so the two cannot overlap. Either this commits
    first, and what it made is there to be ended, or it makes nothing.
    """
    return (
        f"RETURN {{ LET $holds = ({condition}); "
        f"RETURN IF array::is_empty($holds) {{ [] }} ELSE {{ ({action}) }}; }};"
    )


# The session a person approves someone else's sign-in from.
APPROVING_SESSION = (
    "UPDATE user_sessions SET last_active_at = $now "
    "WHERE uuid = $session_id AND user_id = $user_id AND revoked_at = NONE"
)


@dataclass(frozen=True, slots=True)
class SessionGrant:
    """What a new session rests on, as the ``only_while`` condition that must hold."""

    condition: str
    params: SurrealRecord


class SessionGrantEndedError(Exception):
    """What a session was about to rest on was spent, changed or taken back."""


@dataclass(frozen=True, slots=True)
class AccountChange:
    """An account as a change left it, and how much ended with the change."""

    account: SurrealRecord
    sessions_ended: int
    rows_alongside: int


# In one transaction, because either could turn into the other between two: an
# approved sign-in into a session, a session into one more approval.
_END_ALL_SESSIONS = """
    UPDATE device_authorization_requests
        SET status = 'denied', denied_at = $now, updated_at = $now
        WHERE user_id = $user_id AND status = 'approved';
    DELETE oauth_authorization_requests
        WHERE user_id = $user_id AND status = 'code_issued';
    LET $ended = (
        UPDATE user_sessions
        SET revoked_at = $now, updated_at = $now, revocation_announced_at = $now
        WHERE user_id = $user_id AND revoked_at = NONE
            AND uuid != $exclude_session_id
    );
"""


class SurrealSessionRepository(_SurrealRepository):
    @classmethod
    def from_client(cls, client: QueryClient) -> Self:
        return cls(client)

    @staticmethod
    def hash_token(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()

    async def create_session(
        self,
        *,
        user_id: UUID,
        token: str,
        expires_at: datetime,
        session_id: UUID | None = None,
        organization_id: UUID | None = None,
        refresh_token: str | None = None,
        refresh_token_expires_at: datetime | None = None,
        device_name: str | None = None,
        device_type: str | None = None,
        browser: str | None = None,
        os: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
        location: str | None = None,
        grant: SessionGrant | None = None,
    ) -> AuthSession:
        # Every session in the system is minted here, so a bot that reached a
        # sign-in path by any route stops here rather than holding a session.
        principal = await self.select_one(
            "SELECT kind FROM users WHERE uuid = $user_id LIMIT 1;",
            user_id=str(user_id),
        )
        if is_service_record(principal):
            raise refuse_bot_sign_in()
        now = _utcnow()
        record: SurrealRecord = {
            "uuid": str(session_id or uuid4()),
            "user_id": str(user_id),
            "organization_id": _uuid_str(organization_id),
            "token_hash": self.hash_token(token),
            "refresh_token_hash": self.hash_token(refresh_token) if refresh_token else None,
            "refresh_token_expires_at": _coerce_datetime(refresh_token_expires_at),
            "device_name": device_name,
            "device_type": device_type,
            "browser": browser,
            "os": os,
            "ip_address": ip_address,
            "user_agent": user_agent,
            "location": location,
            "is_current": False,
            "version": 0,
            "last_active_at": now,
            "expires_at": _coerce_datetime(expires_at) or expires_at,
            "revoked_at": None,
            "created_at": now,
            "updated_at": now,
        }
        create = "CREATE user_sessions CONTENT $record"
        # Read first, so a session ended before we hear it was created is not
        # cached as valid.
        generation = access_session_cache.generation
        created = _normalize_records(
            await _until_committed(
                self._client,
                only_while(grant.condition, create) if grant else f"{create};",
                {"record": record, **(grant.params if grant else {})},
            )
        )
        if not created:
            if grant is not None:
                raise SessionGrantEndedError
            msg = "Failed to create session"
            raise RuntimeError(msg)
        session = self._auth_session_from_record(created[0])
        access_session_cache.store_session(session, generation=generation)
        return session

    async def get_session_by_token(self, token: str) -> AuthSession | None:
        record = await self.select_one(
            "SELECT * FROM user_sessions WHERE token_hash = $token_hash LIMIT 1;",
            token_hash=self.hash_token(token),
        )
        if not self._is_session_active(record):
            return None
        if record is None:
            return None
        return self._auth_session_from_record(record)

    async def get_session_by_id(
        self, session_id: UUID, *, include_inactive: bool = False
    ) -> AuthSession | None:
        record = await self.select_one(
            "SELECT * FROM user_sessions WHERE uuid = $uuid LIMIT 1;",
            uuid=str(session_id),
        )
        if record is None:
            return None
        if not include_inactive and not self._is_session_active(record):
            return None
        return self._auth_session_from_record(record)

    async def get_session_by_refresh_token(self, refresh_token: str) -> AuthSession | None:
        record = await self.select_one(
            "SELECT * FROM user_sessions WHERE refresh_token_hash = $refresh_token_hash LIMIT 1;",
            refresh_token_hash=self.hash_token(refresh_token),
        )
        if not self._has_refresh_session(record):
            return None
        if record is None:
            return None
        return self._auth_session_from_record(record)

    async def rotate_tokens(
        self,
        session: AuthSession,
        *,
        new_access_token: str,
        new_access_expires_at: datetime,
        new_refresh_token: str,
        new_refresh_expires_at: datetime,
    ) -> AuthSession:
        now = _utcnow()
        generation = access_session_cache.generation
        result = await self._client.execute_query(
            """
                UPDATE user_sessions
                SET token_hash = $token_hash,
                    expires_at = $expires_at,
                    refresh_token_hash = $refresh_token_hash,
                    refresh_token_expires_at = $refresh_token_expires_at,
                    last_active_at = $last_active_at,
                    version = $next_version,
                    updated_at = $updated_at
                WHERE uuid = $uuid
                    AND (
                        version = $expected_version
                        OR (version = NONE AND $expected_version = 0)
                    );
            """,
            uuid=str(session.id),
            expected_version=session.version,
            next_version=session.version + 1,
            token_hash=self.hash_token(new_access_token),
            expires_at=_coerce_datetime(new_access_expires_at) or new_access_expires_at,
            refresh_token_hash=self.hash_token(new_refresh_token),
            refresh_token_expires_at=_coerce_datetime(new_refresh_expires_at)
            or new_refresh_expires_at,
            last_active_at=now,
            updated_at=now,
        )
        error = _query_error(result)
        if error is not None:
            raise RuntimeError(error)
        updated_records = _normalize_records(result)
        if not updated_records:
            msg = f"Session not found: {session.id}"
            raise LookupError(msg)
        updated = self._auth_session_from_record(updated_records[0])
        access_session_cache.store_session(updated, generation=generation)
        return updated

    async def list_user_sessions(
        self, user_id: UUID, *, include_expired: bool = False
    ) -> list[AuthSession]:
        params: SurrealRecord = {"user_id": str(user_id)}
        query = "SELECT * FROM user_sessions WHERE user_id = $user_id AND revoked_at = NONE"
        if not include_expired:
            params["now"] = _utcnow()
            query += " AND expires_at > $now"
        query += " ORDER BY last_active_at DESC;"
        records = await self.select_many(query, **params)
        return [self._auth_session_from_record(record) for record in records]

    async def update_activity(self, token: str) -> bool:
        now = _utcnow()
        result = await self._client.execute_query(
            "UPDATE user_sessions SET last_active_at = $last_active_at, updated_at = $updated_at "
            "WHERE token_hash = $token_hash AND revoked_at = NONE AND expires_at > $now;",
            token_hash=self.hash_token(token),
            last_active_at=now,
            updated_at=now,
            now=now,
        )
        error = _query_error(result)
        if error is not None:
            raise RuntimeError(error)
        return bool(_normalize_records(result))

    async def mark_current(self, token: str) -> bool:
        record = await self.select_one(
            "SELECT * FROM user_sessions WHERE token_hash = $token_hash LIMIT 1;",
            token_hash=self.hash_token(token),
        )
        if not self._is_session_active(record):
            return False
        if record is None:
            return False
        user_id = str(record["user_id"])
        session_id = str(record["uuid"])
        now = _utcnow()
        await _execute_raw_statement_records(
            self._client,
            """
                UPDATE user_sessions
                SET is_current = false, updated_at = $updated_at
                WHERE user_id = $user_id AND is_current = true AND uuid != $uuid;
                UPDATE user_sessions
                SET is_current = true, updated_at = $updated_at
                WHERE uuid = $uuid AND user_id = $user_id;
            """,
            user_id=user_id,
            uuid=session_id,
            updated_at=now,
        )
        return True

    async def revoke_session(self, session_id: UUID, user_id: UUID) -> bool:
        now = _utcnow()
        result = await self._client.execute_query(
            "UPDATE user_sessions SET revoked_at = $revoked_at, updated_at = $updated_at, "
            "revocation_announced_at = $revoked_at "
            "WHERE uuid = $uuid AND user_id = $user_id AND revoked_at = NONE;",
            uuid=str(session_id),
            user_id=str(user_id),
            revoked_at=now,
            updated_at=now,
        )
        error = _query_error(result)
        if error is not None:
            raise RuntimeError(error)
        revoked = bool(_normalize_records(result))
        if revoked or await self._claim_reannouncement(session_id, user_id=user_id):
            access_session_cache.mark_revoked(session_id, user_id=user_id)
            await announce_sessions_invalidated(session_ids=[session_id])
        return revoked

    async def revoke_loaded_session(self, session: AuthSession) -> bool:
        if session.revoked_at is not None:
            if await self._claim_reannouncement(session.id):
                access_session_cache.mark_revoked(
                    session.id,
                    user_id=session.user_id,
                    organization_id=session.organization_id,
                    expires_at=session.refresh_token_expires_at or session.expires_at,
                )
                await announce_sessions_invalidated(session_ids=[session.id])
            return False
        now = _utcnow()
        result = await self._client.execute_query(
            "UPDATE user_sessions SET revoked_at = $revoked_at, updated_at = $updated_at, "
            "revocation_announced_at = $revoked_at "
            "WHERE uuid = $uuid;",
            uuid=str(session.id),
            revoked_at=now,
            updated_at=now,
        )
        error = _query_error(result)
        if error is not None:
            raise RuntimeError(error)
        access_session_cache.mark_revoked(
            session.id,
            user_id=session.user_id,
            organization_id=session.organization_id,
            expires_at=session.refresh_token_expires_at or session.expires_at,
        )
        await announce_sessions_invalidated(session_ids=[session.id])
        return True

    async def _claim_reannouncement(self, session_id: UUID, *, user_id: UUID | None = None) -> bool:
        """Claim the right to re-announce an already-revoked session.

        One conditional UPDATE decides, so however many replicas see repeated
        logouts at once, one of them re-announces per window.
        """
        now = _utcnow()
        params: SurrealRecord = {
            "uuid": str(session_id),
            "now": now,
            "cutoff": now - REANNOUNCE_REVOCATION_AFTER,
        }
        query = (
            "UPDATE user_sessions SET revocation_announced_at = $now "
            "WHERE uuid = $uuid AND revoked_at != NONE "
            "AND (revocation_announced_at = NONE OR revocation_announced_at <= $cutoff)"
        )
        if user_id is not None:
            query += " AND user_id = $user_id"
            params["user_id"] = str(user_id)
        result = await self._client.execute_query(query + ";", **params)
        error = _query_error(result)
        if error is not None:
            raise RuntimeError(error)
        return bool(_normalize_records(result))

    async def revoke_all_sessions(
        self, user_id: UUID, *, exclude_session_id: UUID | None = None
    ) -> int:
        """End a person's sessions, and the sign-ins that would still become one."""
        ended = await self._end_all_sessions(
            f"RETURN {{ {_END_ALL_SESSIONS} RETURN $ended; }};",
            user_id,
            exclude_session_id=exclude_session_id,
        )
        return len(ended)

    async def change_account(
        self,
        user_id: UUID,
        changes: SurrealRecord,
        *,
        only_if: str = "true",
        alongside: str = "[]",
        exclude_session_id: UUID | None = None,
        **params: object,
    ) -> AccountChange | None:
        """Write ``changes`` to an account, never without ending its sessions.

        ``only_if`` is what must still be true of the account, such as the password
        a person just proved. ``alongside`` is one more statement of the same
        transaction, such as spending the link that allowed the change. None means
        the account is gone or ``only_if`` is no longer true, and it was not written.
        """
        changed = await self._end_all_sessions(
            only_while(
                f"{account_write(changes)} AND ({only_if})",
                f"{{ LET $alongside = ({alongside}); {_END_ALL_SESSIONS} RETURN [{{"
                " account: $holds[0], sessions_ended: array::len($ended),"
                " rows_alongside: array::len($alongside) }]; }",
            ),
            user_id,
            changes=changes,
            exclude_session_id=exclude_session_id,
            **params,
        )
        if not changed:
            return None
        return AccountChange(
            account=_record_payload(changed[0].get("account")),
            sessions_ended=_coerce_int(changed[0]["sessions_ended"], field_name="sessions_ended"),
            rows_alongside=_coerce_int(changed[0]["rows_alongside"], field_name="rows_alongside"),
        )

    async def _end_all_sessions(
        self, query: str, user_id: UUID, *, exclude_session_id: UUID | None, **params: object
    ) -> list[SurrealRecord]:
        async def end_each() -> None:
            # A stolen session that saves its profile in a loop writes faster than
            # this transaction runs, and so wins every time. Ending one session is
            # a write short enough to win, and the loop stops with its session.
            for session in await self.select_many(
                "SELECT uuid FROM user_sessions WHERE user_id = $user_id "
                "AND revoked_at = NONE AND uuid != $exclude_session_id;",
                user_id=str(user_id),
                exclude_session_id=_uuid_str(exclude_session_id),
            ):
                await self.revoke_session(
                    _coerce_uuid(session["uuid"], field_name="session.uuid"), user_id
                )

        try:
            ended = await _until_committed(
                self._client,
                query,
                {
                    "user_id": str(user_id),
                    "exclude_session_id": _uuid_str(exclude_session_id),
                    "now": _utcnow(),
                    **params,
                },
                after_refusal=end_each,
            )
        except Exception as exc:
            if not is_retryable_transaction_conflict(exc):
                raise
            # The person may find themselves signed out by a change that never
            # happened, so the answer says both. The API withholds any message
            # with the word "password" in it.
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail={
                    "error": "account_busy",
                    "message": (
                        "Your account did not change, because something else kept changing it "
                        "at the same moment. Some sessions may be signed out already. Try again."
                    ),
                },
            ) from exc
        access_session_cache.invalidate_user(user_id)
        await announce_sessions_invalidated(user_ids=[user_id])
        return _normalize_records(ended)

    def _is_session_active(
        self,
        record: SurrealRecord | None,
        *,
        include_expired: bool = False,
    ) -> bool:
        if record is None or record.get("revoked_at") is not None:
            return False
        if include_expired:
            return True
        expires_at = _coerce_datetime(record.get("expires_at"))
        return expires_at is not None and expires_at > _utcnow()

    def _has_refresh_session(self, record: SurrealRecord | None) -> bool:
        if not self._is_session_active(record, include_expired=True):
            return False
        if record is None:
            return False
        refresh_expires_at = _coerce_datetime(record.get("refresh_token_expires_at"))
        return refresh_expires_at is not None and refresh_expires_at > _utcnow()

    def _auth_session_from_record(self, record: SurrealRecord) -> AuthSession:
        return AuthSession(
            id=_coerce_uuid(record.get("uuid"), field_name="session.uuid"),
            user_id=_coerce_uuid(record.get("user_id"), field_name="session.user_id"),
            organization_id=_coerce_optional_uuid(record.get("organization_id")),
            expires_at=_coerce_datetime(record.get("expires_at")) or _utcnow(),
            refresh_token_expires_at=_coerce_datetime(record.get("refresh_token_expires_at")),
            revoked_at=_coerce_datetime(record.get("revoked_at")),
            last_active_at=_coerce_datetime(record.get("last_active_at")),
            is_current=bool(record.get("is_current", False)),
            version=_optional_int(record.get("version")) or 0,
            device_name=_optional_str(record.get("device_name")),
            device_type=_optional_str(record.get("device_type")),
            browser=_optional_str(record.get("browser")),
            os=_optional_str(record.get("os")),
            ip_address=_optional_str(record.get("ip_address")),
            user_agent=_optional_str(record.get("user_agent")),
            location=_optional_str(record.get("location")),
        )


def _scopes_list(value: object | None) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


async def _resolve_auth_context_from_claims(claims: Mapping[str, object]) -> AuthContext:
    async with _auth_client_scope() as client:
        resolver = SurrealAuthContextResolver.from_client(client)
        return await resolver.resolve(claims)


async def _log_audit_event(
    client: QueryClient,
    *,
    action: str,
    user_id: UUID | None,
    organization_id: UUID | None,
    request: Request | None,
    details: SurrealRecord,
    audit_id: str | None = None,
) -> str | None:
    """Write one audit event and return its id, or None when a transient fault skipped it.

    A caller-chosen ``audit_id`` names a single receipt: a retry that finds it
    already written returns the id without writing a second one.
    """
    now = _utcnow()
    explicit_id = audit_id is not None
    audit_id = audit_id or str(uuid4())
    record = {
        "uuid": audit_id,
        "user_id": _uuid_str(user_id),
        "organization_id": _uuid_str(organization_id),
        "action": action,
        "ip_address": request.client.host if request and request.client else None,
        "user_agent": request.headers.get("user-agent") if request else None,
        "details": details,
        "created_at": now,
        "updated_at": now,
    }
    try:
        if explicit_id and _normalize_records(
            await client.execute_query(
                "SELECT uuid FROM audit_logs WHERE uuid = $uuid LIMIT 1;", uuid=audit_id
            )
        ):
            return audit_id
        await client.execute_query("CREATE audit_logs CONTENT $record;", record=record)
    except Exception as exc:
        if _is_transient_connection_error(exc):
            logger.warning(
                "Skipped transient auth audit log write action=%s error=%s",
                action,
                exc,
            )
            return None
        raise
    return audit_id


async def _list_user_org_records(client: QueryClient, *, user_id: UUID) -> list[SurrealRecord]:
    repo = _SurrealRepository(client)
    organizations = await repo.select_many(
        """
            SELECT * FROM organizations
            WHERE uuid IN (
                SELECT VALUE organization_id FROM organization_members
                WHERE user_id = $user_id
            );
        """,
        user_id=str(user_id),
    )
    organizations.sort(
        key=lambda record: (
            not bool(record.get("is_personal", False)),
            str(record.get("name") or "").lower(),
        )
    )
    return organizations


def _hash_reset_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _generate_reset_token() -> str:
    return secrets.token_urlsafe(32)


async def _log_login_history(
    client: QueryClient,
    *,
    user_id: UUID | None,
    event_type: str,
    success: bool,
    failure_reason: str | None = None,
    email_attempted: str | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> None:
    record = {
        "uuid": str(uuid4()),
        "user_id": _uuid_str(user_id),
        "event_type": event_type,
        "auth_method": "password_reset",
        "success": success,
        "failure_reason": failure_reason,
        "ip_address": ip_address,
        "user_agent": user_agent,
        "device_info": None,
        "email_attempted": email_attempted,
        "session_id": None,
        "created_at": _utcnow(),
    }
    await client.execute_query("CREATE login_history CONTENT $record;", record=record)


async def _issue_auth_session(
    client: QueryClient,
    *,
    user: SimpleNamespace,
    organization: SimpleNamespace,
    request: Request | None,
    action: str,
    details: SurrealRecord,
    grant: SessionGrant | None = None,
) -> IssuedAuthSession:
    session_id = uuid4()
    access_token = create_access_token(
        user_id=user.id,
        organization_id=organization.id,
        session_id=session_id,
    )
    refresh_token, refresh_expires = create_refresh_token(
        user_id=user.id,
        organization_id=organization.id,
        session_id=session_id,
    )
    access_expires = _utcnow() + timedelta(
        minutes=config_module.settings.access_token_expire_minutes
    )
    sessions = SurrealSessionRepository.from_client(client)
    await sessions.create_session(
        user_id=user.id,
        organization_id=organization.id,
        token=access_token,
        expires_at=access_expires,
        session_id=session_id,
        refresh_token=refresh_token,
        refresh_token_expires_at=refresh_expires,
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
        grant=grant,
    )
    await _log_audit_event(
        client,
        action=action,
        user_id=user.id,
        organization_id=organization.id,
        request=request,
        details=details,
    )
    return IssuedAuthSession(
        user=user,
        organization=organization,
        session_id=session_id,
        access_token=access_token,
        refresh_token=refresh_token,
        refresh_expires=refresh_expires,
    )


async def _issue_oidc_session(
    client: QueryClient,
    *,
    user: SimpleNamespace,
    organization: SimpleNamespace,
    request: Request | None,
    action: str,
    details: SurrealRecord,
) -> IssuedOidcSession:
    session_id = uuid4()
    expires_in = timedelta(minutes=config_module.settings.oidc.session_minutes)
    access_token = create_access_token(
        user_id=user.id,
        organization_id=organization.id,
        session_id=session_id,
        expires_in=expires_in,
        extra_claims={"amr": ["oidc"], "idp": details.get("provider_name")},
    )
    access_expires = _utcnow() + expires_in
    sessions = SurrealSessionRepository.from_client(client)
    await sessions.create_session(
        user_id=user.id,
        organization_id=organization.id,
        token=access_token,
        expires_at=access_expires,
        session_id=session_id,
        refresh_token=None,
        refresh_token_expires_at=None,
        ip_address=request.client.host if request and request.client else None,
        user_agent=request.headers.get("user-agent") if request else None,
    )
    await _log_audit_event(
        client,
        action=action,
        user_id=user.id,
        organization_id=organization.id,
        request=request,
        details=details,
    )
    return IssuedOidcSession(
        user=user,
        organization=organization,
        session_id=session_id,
        access_token=access_token,
        access_expires=access_expires,
    )


async def _ensure_personal_org_membership_record(
    client: QueryClient, user: AuthUser
) -> SurrealRecord:
    suffix = str(user.github_id) if user.github_id is not None else str(user.id)
    slug = f"u-{suffix}"
    now = _utcnow()
    payload = await client.execute_query(
        """
            RETURN {
                organization: (SELECT * FROM organizations WHERE slug = $slug LIMIT 1)[0],
                membership: (
                    SELECT * FROM organization_members
                    WHERE organization_id IN (
                        SELECT VALUE uuid FROM organizations WHERE slug = $slug LIMIT 1
                    )
                        AND user_id = $user_id
                    LIMIT 1
                )[0],
                principal: (SELECT kind FROM users WHERE uuid = $user_id LIMIT 1)[0],
            };
        """,
        slug=slug,
        user_id=str(user.id),
    )
    payload = _record_payload(payload)
    if is_service_record(_normalize_record(payload.get("principal"))):
        # Every personal organization is minted here with its user as owner,
        # and a bot owns no organization.
        raise refuse_bot_sign_in()
    organization = _normalize_record(payload.get("organization"))
    membership = _normalize_record(payload.get("membership"))

    if organization is None:
        create_result = await client.execute_query(
            "CREATE organizations CONTENT $record;",
            record={
                "uuid": str(uuid4()),
                "name": user.name or f"User {suffix}",
                "slug": slug,
                "is_personal": True,
                "settings": {},
                "created_at": now,
                "updated_at": now,
            },
        )
        error = _query_error(create_result)
        if error is not None:
            raise RuntimeError(error)
        records = _normalize_records(create_result)
        if not records:
            msg = "Failed to create personal organization"
            raise RuntimeError(msg)
        organization = records[0]

    organization_id = _coerce_uuid(organization.get("uuid"), field_name="organization.uuid")
    if membership is None:
        membership_result = await create_membership(
            client,
            {
                "uuid": str(uuid4()),
                "organization_id": str(organization_id),
                "user_id": str(user.id),
                "role": OrganizationRole.OWNER.value,
                "created_at": now,
                "updated_at": now,
            },
        )
    elif str(membership.get("role") or "") != OrganizationRole.OWNER.value:
        membership_result = await client.execute_query(
            """
                UPDATE organization_members
                SET role = $role,
                    updated_at = $updated_at
                WHERE uuid = $uuid;
            """,
            uuid=str(_coerce_uuid(membership.get("uuid"), field_name="membership.uuid")),
            role=OrganizationRole.OWNER.value,
            updated_at=now,
        )
    else:
        membership_result = None
    if membership_result is not None:
        error = _query_error(membership_result)
        if error is not None:
            raise RuntimeError(error)
        if not _normalize_records(membership_result):
            msg = "Failed to write personal organization membership"
            raise RuntimeError(msg)

    return organization


def _session_id_from_access_token(token: str) -> UUID | None:
    """The sid claim, unverified: only for tokens already verified upstream."""
    return _session_id_from_claims(decode_token_unverified(token))


def _session_id_from_claims(claims: Mapping[str, object]) -> UUID | None:
    sid = claims.get("sid")
    if not isinstance(sid, str) or not sid:
        return None
    try:
        return UUID(sid)
    except ValueError:
        return None
