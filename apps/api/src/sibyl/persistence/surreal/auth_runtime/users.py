"""Surreal-backed request-time auth adapters."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from fastapi import HTTPException
from starlette.requests import Request

from sibyl import config as config_module
from sibyl.auth.http import request_session_id
from sibyl.auth.passwords import (
    PasswordError,
    hash_password,
    verify_password,
    verify_password_timing_floor,
)
from sibyl.persistence.auth_common import UserNotFoundError
from sibyl.persistence.content_runtime import soft_delete_private_raw_captures_for_user
from sibyl.persistence.surreal.auth import (
    SurrealUserRepository,
)
from sibyl.persistence.surreal.auth_runtime._common import (
    SurrealRecord,
    SurrealSessionRepository,
    UserDeletionRequestResult,
    _auth_client_scope,
    _auth_org_namespace,
    _auth_user_namespace,
    _coerce_int,
    _ensure_personal_org_membership_record,
    _list_user_org_records,
    _log_audit_event,
    _SurrealRepository,
    is_service_record,
)
from sibyl.persistence.surreal.auth_runtime.audit import log_memory_audit_event
from sibyl.persistence.surreal.member_handles import (
    handle_owner,
    handle_retired,
    handles_of,
    member_handle,
    organization_handles,
)
from sibyl_core.backends.surreal.records import (
    coerce_datetime as _coerce_datetime,
    coerce_uuid as _coerce_uuid,
    utcnow as _utcnow,
)

logger = logging.getLogger(__name__)

ACCOUNT_PURGE_AFTER = timedelta(days=30)
_USER_BY_ID = "SELECT * FROM users WHERE uuid = $user_id LIMIT 1;"


def _apply_password_change(
    record: SurrealRecord,
    *,
    current_password: str | None,
    new_password: str,
) -> SurrealRecord:
    """The columns a new password is kept in, once ``current_password`` checks out."""
    has_local_password = bool(
        record.get("password_salt")
        and record.get("password_hash")
        and record.get("password_iterations")
    )
    if not has_local_password:
        # OAuth-only accounts have no credential to verify, so a change-password
        # request here would set a new local password unauthenticated, turning a
        # transient OAuth session into persistent takeover. Adding a first local
        # password must go through a dedicated, re-authenticated flow.
        raise HTTPException(
            status_code=400,
            detail="This account has no password to change",
        )
    if not current_password:
        raise HTTPException(status_code=400, detail="Current password is required")
    try:
        password_matches = verify_password(
            current_password,
            salt_hex=str(record["password_salt"]),
            hash_hex=str(record["password_hash"]),
            iterations=_coerce_int(
                record.get("password_iterations"),
                field_name="user.password_iterations",
            ),
        )
    except (TypeError, ValueError):
        password_matches = False
    if not password_matches:
        raise HTTPException(status_code=400, detail="Invalid current password")

    try:
        password_state = hash_password(new_password)
    except PasswordError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "password_salt": password_state.salt_hex,
        "password_hash": password_state.hash_hex,
        "password_iterations": password_state.iterations,
    }


def _bot_credentials_refused() -> HTTPException:
    # An email or a password is a way to sign in, and a bot signs in only
    # with API keys.
    return HTTPException(
        status_code=403,
        detail={
            "error": "bot_credentials_forbidden",
            "message": "A bot has no email or password.",
            "remediation": "Bots authenticate only with API keys their sponsor issues.",
        },
    )


async def authenticate_local_user(*, email: str, password: str):
    if not password:
        verify_password_timing_floor(
            password,
            iterations=config_module.settings.password_iterations,
        )
        return None
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        record = await repo.select_one(
            "SELECT * FROM users WHERE email = $email AND deleted_at = NONE LIMIT 1;",
            email=email.strip().lower(),
        )
        if record is None or is_service_record(record):
            verify_password_timing_floor(
                password,
                iterations=config_module.settings.password_iterations,
            )
            return None
        if not record.get("password_salt") or not record.get("password_hash"):
            verify_password_timing_floor(
                password,
                iterations=config_module.settings.password_iterations,
            )
            return None
        ok = verify_password(
            password,
            salt_hex=str(record["password_salt"]),
            hash_hex=str(record["password_hash"]),
            iterations=_coerce_int(
                record.get("password_iterations") or config_module.settings.password_iterations,
                field_name="user.password_iterations",
            ),
        )
        if not ok:
            return None
        return _auth_user_namespace(record)


async def get_user_by_id(user_id: UUID):
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        record = await repo.select_one(
            "SELECT * FROM users WHERE uuid = $uuid AND deleted_at = NONE LIMIT 1;",
            uuid=str(user_id),
        )
        return _auth_user_namespace(record)


# SurrealDB 3.x index-unions an IN list only up to 32 values; a longer list
# plans as a scan of every user.
_USER_LOOKUP_BATCH = 32


async def get_users_by_ids(user_ids: Iterable[str]) -> dict[str, SimpleNamespace]:
    """Live users by id, ``{id: (uuid, name, email)}``, read through the uuid index.

    Unknown and deleted users are left out, so a caller can fall back to the
    bare id.
    """
    unique = list(dict.fromkeys(str(user_id) for user_id in user_ids if user_id))
    users: dict[str, SimpleNamespace] = {}
    if not unique:
        return users
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        for start in range(0, len(unique), _USER_LOOKUP_BATCH):
            for record in await repo.select_many(
                "SELECT uuid, name, email FROM users WHERE uuid IN $ids AND deleted_at = NONE;",
                ids=unique[start : start + _USER_LOOKUP_BATCH],
            ):
                user_id = str(record.get("uuid") or "")
                if user_id:
                    users[user_id] = SimpleNamespace(
                        uuid=user_id, name=record.get("name"), email=record.get("email")
                    )
    return users


async def get_member_handle(*, organization_id: str, user_id: str) -> str | None:
    """The handle a member holds in an organization, or None when they are not a member."""
    async with _auth_client_scope() as client:
        return await member_handle(client, organization_id=organization_id, user_id=user_id)


async def get_member_handles(*, organization_id: str, user_ids: Iterable[str]) -> dict[str, str]:
    """The handles these users hold in the organization, ``{user id: handle}``."""
    async with _auth_client_scope() as client:
        return await handles_of(client, organization_id=organization_id, user_ids=user_ids)


async def find_handle_owner(*, organization_id: str, handle: str) -> str | None:
    """The user whose handle ``handle`` is in the organization, or None."""
    async with _auth_client_scope() as client:
        return await handle_owner(client, organization_id=organization_id, handle=handle)


async def is_handle_retired(*, organization_id: str, handle: str) -> bool:
    """Whether ``handle`` belonged to a member who has since left the organization."""
    async with _auth_client_scope() as client:
        return await handle_retired(client, organization_id=organization_id, handle=handle)


async def list_member_handles(*, organization_id: str) -> dict[str, str]:
    """Every member handle in the organization, with the user holding it."""
    async with _auth_client_scope() as client:
        return await organization_handles(client, organization_id=organization_id)


async def list_user_organizations(*, user_id: UUID) -> list[SimpleNamespace]:
    async with _auth_client_scope() as client:
        records = await _list_user_org_records(client, user_id=user_id)
        return [org for record in records if (org := _auth_org_namespace(record)) is not None]


async def ensure_personal_organization(*, user_id: UUID):
    async with _auth_client_scope() as client:
        users = SurrealUserRepository.from_client(client)
        user = await users.get_by_id(user_id)
        if user is None:
            return None
        return _auth_org_namespace(await _ensure_personal_org_membership_record(client, user))


async def request_user_deletion(
    *,
    user_id: UUID,
    organization_id: UUID | None,
    request: Request | None,
) -> UserDeletionRequestResult:
    now = _utcnow()
    purge_after = now + ACCOUNT_PURGE_AFTER
    async with _auth_client_scope() as client:
        deletion = await SurrealSessionRepository.from_client(client).change_account(
            user_id,
            {"deleted_at": now, "updated_at": now},
            alongside=(
                "UPDATE api_keys SET revoked_at = $now, updated_at = $now "
                "WHERE user_id = $user_id AND revoked_at = NONE"
            ),
        )
        if deletion is None:
            msg = f"User not found: {user_id}"
            raise UserNotFoundError(msg)
        private_memories_scheduled = await schedule_private_memory_purge(
            user_id=user_id, purge_after=purge_after
        )
        await _log_audit_event(
            client,
            action="auth.user.delete_requested",
            user_id=user_id,
            organization_id=organization_id,
            request=request,
            details={
                "purge_after": purge_after.isoformat(),
                "private_memories_scheduled": private_memories_scheduled,
                "api_keys_revoked": deletion.rows_alongside,
                "sessions_revoked": deletion.sessions_ended,
            },
        )

    if private_memories_scheduled is not None:
        await log_memory_audit_event(
            action="memory.delete.personal_scheduled",
            user_id=user_id,
            organization_id=organization_id,
            request=request,
            memory_scope="private",
            scope_key=str(user_id),
            policy_allowed=True,
            policy_reason="user_deletion_requested",
            details={
                "purge_after": purge_after.isoformat(),
                "private_memories_scheduled": private_memories_scheduled,
            },
        )
    return UserDeletionRequestResult(
        user_id=user_id,
        purge_after=purge_after,
        private_memories_scheduled=private_memories_scheduled,
        api_keys_revoked=deletion.rows_alongside,
        sessions_revoked=deletion.sessions_ended,
    )


async def schedule_private_memory_purge(*, user_id: UUID, purge_after: datetime) -> int | None:
    """Hide a deleted account's private memories until they are purged.

    Only once the account is deleted: whoever hears that it was not must still
    have them. Nobody can sign in to ask again by then, so ``purge_after`` on the
    account says that this is done, and the hourly purge finishes an account that
    has none. Returns how many it scheduled, or None if it failed.
    """
    try:
        scheduled = await soft_delete_private_raw_captures_for_user(
            user_id=user_id, purge_after=purge_after
        )
        async with _auth_client_scope() as client:
            await client.execute_query(
                "UPDATE users SET purge_after = $purge_after "
                "WHERE uuid = $user_id AND deleted_at != NONE;",
                user_id=str(user_id),
                purge_after=purge_after,
            )
    except Exception as exc:
        logger.warning(
            "Private memories of deleted account %s wait for the next purge: %s", user_id, exc
        )
        return None
    return scheduled


async def list_unfinished_deletions() -> list[tuple[UUID, datetime]]:
    """Deleted accounts whose private memories are not scheduled yet, with their purge date."""
    async with _auth_client_scope() as client:
        records = await _SurrealRepository(client).select_many(
            "SELECT uuid, deleted_at FROM users WHERE deleted_at != NONE AND purge_after = NONE;"
        )
    return [
        (_coerce_uuid(record["uuid"], field_name="users.uuid"), deleted_at + ACCOUNT_PURGE_AFTER)
        for record in records
        if (deleted_at := _coerce_datetime(record["deleted_at"])) is not None
    ]


async def list_due_deletions() -> set[str]:
    """Deleted accounts, people and bots, whose private memories have to be gone by now."""
    async with _auth_client_scope() as client:
        records = await _SurrealRepository(client).select_many(
            "SELECT uuid FROM users WHERE deleted_at != NONE AND purge_after != NONE "
            "AND purge_after <= $now;",
            now=_utcnow(),
        )
    return {str(record["uuid"]) for record in records}


async def update_auth_user(
    *,
    user_id: UUID,
    name: str | None,
    avatar_url: str | None,
    current_password: str | None,
    new_password: str | None,
    organization_id: UUID | None,
    request: Request | None,
):
    """Write the given account fields.

    The email is not one of them: password resets go to it, so a borrowed
    session that could change it could keep the account. A new password ends
    every session but the one ``request`` came from: whoever else knew the old
    one stays signed in otherwise.
    """
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        user = await repo.select_one(_USER_BY_ID, user_id=str(user_id))
        if user is None:
            raise HTTPException(status_code=404, detail="User not found")
        if is_service_record(user) and new_password is not None:
            raise _bot_credentials_refused()
        changes: SurrealRecord = {}
        if name is not None:
            normalized_name = name.strip()
            if not normalized_name:
                raise HTTPException(status_code=400, detail="Name is required")
            changes["name"] = normalized_name
        if avatar_url is not None:
            changes["avatar_url"] = avatar_url.strip() or None
        profile_fields = list(changes)
        if new_password is not None:
            changes |= _apply_password_change(
                user,
                current_password=current_password,
                new_password=new_password,
            )
        if not changes:
            raise HTTPException(status_code=400, detail="No fields to update")
        changes["updated_at"] = _utcnow()
        if new_password is None:
            written = await SurrealUserRepository.from_client(client).update(user_id, changes)
            if written is None:
                raise HTTPException(status_code=404, detail="User not found")
        else:
            changed = await SurrealSessionRepository.from_client(client).change_account(
                user_id,
                changes,
                only_if="password_hash = $checked_hash",
                checked_hash=user["password_hash"],
                exclude_session_id=request_session_id(request) if request else None,
            )
            if changed is None:
                raise HTTPException(status_code=400, detail="Invalid current password")
            written = changed.account
        if profile_fields:
            await _log_audit_event(
                client,
                action="user.update_profile",
                user_id=user_id,
                organization_id=organization_id,
                request=request,
                details={"fields": profile_fields},
            )
        if new_password is not None:
            await _log_audit_event(
                client,
                action="user.change_password",
                user_id=user_id,
                organization_id=organization_id,
                request=request,
                details={},
            )
        return _auth_user_namespace(written)


async def merge_user_preferences(
    *,
    user_id: UUID,
    preferences: SurrealRecord,
    organization_id: UUID | None,
) -> SurrealRecord:
    """Merge the given keys into the stored preferences, and return all of them.

    The database does the merge, and no other column is written: pages save
    preferences in the background, so a save often overlaps another one.
    """
    async with _auth_client_scope() as client:
        written = await _SurrealRepository(client).select_one(
            "UPDATE users MERGE { preferences: $preferences, updated_at: time::now() } "
            "WHERE uuid = $user_id RETURN preferences;",
            user_id=str(user_id),
            preferences=preferences,
        )
        if written is None:
            raise HTTPException(status_code=404, detail="User not found")
        await _log_audit_event(
            client,
            action="user.update_profile",
            user_id=user_id,
            organization_id=organization_id,
            request=None,
            details={"fields": ["preferences"]},
        )
        merged = written.get("preferences")
        return dict(merged) if isinstance(merged, dict) else {}


async def patch_auth_user(
    *,
    user_id: UUID,
    updates: SurrealRecord,
    organization_id: UUID | None,
    request,
):
    async with _auth_client_scope() as client:
        changes: SurrealRecord = {}

        if "name" in updates:
            name = str(updates["name"] or "").strip()
            if not name:
                raise HTTPException(status_code=400, detail="Name is required")
            changes["name"] = name
        if "avatar_url" in updates:
            avatar_url = updates["avatar_url"]
            changes["avatar_url"] = (
                str(avatar_url).strip() or None if avatar_url is not None else None
            )
        if "bio" in updates:
            bio = updates["bio"]
            changes["bio"] = str(bio).strip() or None if bio is not None else None
        if "timezone" in updates:
            timezone = updates["timezone"]
            changes["timezone"] = str(timezone).strip() or "UTC" if timezone is not None else "UTC"
        if not changes:
            raise HTTPException(status_code=400, detail="No fields to update")

        fields = list(changes)
        written = await SurrealUserRepository.from_client(client).update(
            user_id, {**changes, "updated_at": _utcnow()}
        )
        if written is None:
            raise HTTPException(status_code=404, detail="User not found")
        await _log_audit_event(
            client,
            action="user.update_profile",
            user_id=user_id,
            organization_id=organization_id,
            request=request,
            details={"fields": fields},
        )
        return _auth_user_namespace(written)
