"""Surreal-backed request-time auth adapters."""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from datetime import datetime
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi import HTTPException

from sibyl.locks import entity_lock
from sibyl.persistence.auth_common import project_not_found_detail
from sibyl.persistence.surreal.auth_runtime._common import (
    _ENABLED_MEMORY_SPACE_SCOPES,
    _MEMORY_SPACE_SCOPES,
    _ORG_ADMIN_ROLE_VALUES,
    _PROJECT_ROLE_LEVELS,
    SurrealRecord,
    _auth_client_scope,
    _coerce_optional_uuid,
    _execute_raw_statement_records,
    _optional_str,
    _record_payload,
    _resolve_auth_context_from_claims,
    _role_value,
    _SurrealRepository,
    is_service_record,
    only_while,
)
from sibyl_core.auth import (
    AuthContext,
    PrincipalKind,
    ProjectRole,
    ProjectVisibility,
)
from sibyl_core.backends.surreal.records import (
    coerce_datetime as _coerce_datetime,
    coerce_uuid as _coerce_uuid,
    normalize_record as _normalize_record,
    normalize_records as _normalize_records,
    query_error as _query_error,
    utcnow as _utcnow,
)
from sibyl_core.models.memory_scope import PROJECT_DEFAULT_MEMORY_SCOPES, MemoryScope


async def _generate_unique_project_slug(
    repo: _SurrealRepository,
    *,
    organization_id: UUID,
    name: str,
    exclude_uuid: UUID | None = None,
) -> str:
    import re

    base_slug = re.sub(r"[^a-z0-9\\s-]", "", name.lower())
    base_slug = re.sub(r"[\s_]+", "-", base_slug)
    base_slug = re.sub(r"-+", "-", base_slug).strip("-")[:64] or "project"
    slug = base_slug
    suffix = 1

    while suffix <= 100:
        existing = await repo.select_one(
            "SELECT * FROM projects WHERE organization_id = $organization_id AND slug = $slug LIMIT 1;",
            organization_id=str(organization_id),
            slug=slug,
        )
        existing_uuid = _coerce_optional_uuid(existing.get("uuid")) if existing else None
        if existing is None or existing_uuid == exclude_uuid:
            return slug
        suffix += 1
        slug = f"{base_slug}-{suffix}"

    return f"{base_slug[:55]}-{secrets.token_hex(4)}"


async def _generate_unique_team_slug(
    repo: _SurrealRepository,
    *,
    organization_id: UUID,
    name: str,
    exclude_uuid: UUID | None = None,
) -> str:
    import re

    base_slug = re.sub(r"[^a-z0-9\\s-]", "", name.lower())
    base_slug = re.sub(r"[\s_]+", "-", base_slug)
    base_slug = re.sub(r"-+", "-", base_slug).strip("-")[:64] or "team"
    slug = base_slug
    suffix = 1

    while suffix <= 100:
        existing = await repo.select_one(
            "SELECT * FROM teams WHERE organization_id = $organization_id AND slug = $slug "
            "LIMIT 1;",
            organization_id=str(organization_id),
            slug=slug,
        )
        existing_uuid = _coerce_optional_uuid(existing.get("uuid")) if existing else None
        if existing is None or existing_uuid == exclude_uuid:
            return slug
        suffix += 1
        slug = f"{base_slug}-{suffix}"

    return f"{base_slug[:55]}-{secrets.token_hex(4)}"


async def _normalize_team_slug(
    repo: _SurrealRepository,
    *,
    organization_id: UUID,
    name: str,
    requested_slug: str | None = None,
    exclude_uuid: UUID | None = None,
) -> str:
    import re

    if not requested_slug:
        return await _generate_unique_team_slug(
            repo,
            organization_id=organization_id,
            name=name,
            exclude_uuid=exclude_uuid,
        )
    slug = re.sub(r"[^a-z0-9-]", "-", requested_slug.strip().lower())
    slug = re.sub(r"-+", "-", slug).strip("-")[:64]
    if not slug:
        raise HTTPException(status_code=400, detail="invalid_team_slug")
    existing = await repo.select_one(
        "SELECT * FROM teams WHERE organization_id = $organization_id AND slug = $slug LIMIT 1;",
        organization_id=str(organization_id),
        slug=slug,
    )
    existing_uuid = _coerce_optional_uuid(existing.get("uuid")) if existing else None
    if existing is not None and existing_uuid != exclude_uuid:
        raise HTTPException(status_code=409, detail="team_slug_exists")
    return slug


def _project_record_namespace(record: SurrealRecord) -> SimpleNamespace:
    owner_user_id = _coerce_optional_uuid(record.get("owner_user_id"))
    return SimpleNamespace(
        id=_coerce_uuid(record.get("uuid"), field_name="projects.uuid"),
        organization_id=_coerce_uuid(
            record.get("organization_id"), field_name="projects.organization_id"
        ),
        graph_project_id=str(record.get("graph_project_id") or ""),
        name=record.get("name"),
        description=record.get("description"),
        visibility=ProjectVisibility(str(record.get("visibility") or ProjectVisibility.ORG.value)),
        default_role=ProjectRole(str(record.get("default_role") or ProjectRole.VIEWER.value)),
        owner_user_id=owner_user_id,
    )


def _assignments(changes: SurrealRecord, param: str = "changes") -> str:
    """``SET`` for these columns and no others. The names are fixed, the values bound."""
    return ", ".join(f"{column} = ${param}.{column}" for column in changes)


def _memory_space_state(memory_scope: str, state: str | None = None) -> tuple[str, str | None]:
    if memory_scope not in _MEMORY_SPACE_SCOPES:
        raise HTTPException(status_code=400, detail="invalid_memory_scope")
    if state is not None and state not in {"active", "disabled"}:
        raise HTTPException(status_code=400, detail="invalid_memory_space_state")
    if memory_scope not in _ENABLED_MEMORY_SPACE_SCOPES:
        return "disabled", "scope_not_enabled"
    if state == "disabled":
        return "disabled", "manually_disabled"
    return "active", None


def _memory_space_scope_key(
    *,
    memory_scope: str,
    scope_key: str | None,
    created_by_user_id: UUID,
) -> str | None:
    if memory_scope == "private":
        actor_scope_key = str(created_by_user_id)
        if scope_key and scope_key != actor_scope_key:
            raise HTTPException(status_code=400, detail="private_scope_key_mismatch")
        return actor_scope_key
    if memory_scope in {"delegated", "project", "team", "shared"} and not scope_key:
        raise HTTPException(status_code=400, detail="missing_scope_key")
    return scope_key


def _memory_space_namespace(record: SurrealRecord) -> SimpleNamespace:
    return SimpleNamespace(
        id=_coerce_uuid(record.get("uuid"), field_name="memory_spaces.uuid"),
        organization_id=_coerce_uuid(
            record.get("organization_id"), field_name="memory_spaces.organization_id"
        ),
        memory_scope=str(record.get("memory_scope") or "private"),
        scope_key=_optional_str(record.get("scope_key")),
        name=str(record.get("name") or ""),
        description=_optional_str(record.get("description")),
        state=str(record.get("state") or "active"),
        disabled_reason=_optional_str(record.get("disabled_reason")),
        metadata=_record_payload(record.get("metadata")),
        created_by_user_id=_coerce_uuid(
            record.get("created_by_user_id"),
            field_name="memory_spaces.created_by_user_id",
        ),
        created_at=_coerce_datetime(record.get("created_at")),
        updated_at=_coerce_datetime(record.get("updated_at")),
    )


def _team_record_namespace(
    record: SurrealRecord,
    *,
    memory_space: SurrealRecord | None = None,
    members: list[SimpleNamespace] | None = None,
    projects: list[SimpleNamespace] | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=_coerce_uuid(record.get("uuid"), field_name="teams.uuid"),
        organization_id=_coerce_uuid(
            record.get("organization_id"), field_name="teams.organization_id"
        ),
        name=str(record.get("name") or ""),
        slug=str(record.get("slug") or ""),
        description=_optional_str(record.get("description")),
        is_default=bool(record.get("is_default")),
        graph_entity_id=_optional_str(record.get("graph_entity_id")),
        memory_space_id=(
            _coerce_uuid(memory_space.get("uuid"), field_name="memory_spaces.uuid")
            if memory_space is not None and memory_space.get("uuid")
            else None
        ),
        memory_scope_key=(
            str(memory_space.get("scope_key"))
            if memory_space is not None and str(memory_space.get("scope_key") or "").strip()
            else str(record.get("uuid") or "")
        ),
        created_at=_coerce_datetime(record.get("created_at")),
        updated_at=_coerce_datetime(record.get("updated_at")),
        members=members or [],
        projects=projects or [],
    )


def _team_member_namespace(record: SurrealRecord) -> SimpleNamespace:
    return SimpleNamespace(
        id=_coerce_uuid(record.get("uuid"), field_name="team_members.uuid"),
        team_id=_coerce_uuid(record.get("team_id"), field_name="team_members.team_id"),
        user_id=_coerce_uuid(record.get("user_id"), field_name="team_members.user_id"),
        role=str(record.get("role") or "member"),
        joined_at=_coerce_datetime(record.get("joined_at")),
        created_at=_coerce_datetime(record.get("created_at")),
        updated_at=_coerce_datetime(record.get("updated_at")),
    )


def _team_project_namespace(record: SurrealRecord) -> SimpleNamespace:
    return SimpleNamespace(
        id=_coerce_uuid(record.get("uuid"), field_name="team_projects.uuid"),
        organization_id=_coerce_uuid(
            record.get("organization_id"), field_name="team_projects.organization_id"
        ),
        team_id=_coerce_uuid(record.get("team_id"), field_name="team_projects.team_id"),
        project_id=_coerce_uuid(record.get("project_id"), field_name="team_projects.project_id"),
        graph_project_id=_optional_str(record.get("graph_project_id")),
        role=ProjectRole(str(record.get("role") or ProjectRole.CONTRIBUTOR.value)),
        created_at=_coerce_datetime(record.get("created_at")),
        updated_at=_coerce_datetime(record.get("updated_at")),
    )


def _memory_space_member_namespace(record: SurrealRecord) -> SimpleNamespace:
    permissions_value = record.get("permissions", [])
    permissions = (
        [str(item) for item in permissions_value if str(item)]
        if isinstance(permissions_value, list)
        else []
    )
    return SimpleNamespace(
        id=_coerce_uuid(record.get("uuid"), field_name="memory_space_members.uuid"),
        organization_id=_coerce_uuid(
            record.get("organization_id"),
            field_name="memory_space_members.organization_id",
        ),
        space_id=_coerce_uuid(record.get("space_id"), field_name="memory_space_members.space_id"),
        principal_type=str(record.get("principal_type") or "user"),
        principal_id=str(record.get("principal_id") or ""),
        role=str(record.get("role") or "reader"),
        permissions=permissions,
        expires_at=_coerce_datetime(record.get("expires_at")),
        created_by_user_id=_coerce_uuid(
            record.get("created_by_user_id"),
            field_name="memory_space_members.created_by_user_id",
        ),
        created_at=_coerce_datetime(record.get("created_at")),
        updated_at=_coerce_datetime(record.get("updated_at")),
    )


async def _assert_project_space_target(
    *,
    organization_id: UUID,
    memory_scope: str,
    scope_key: str | None,
) -> None:
    if memory_scope != "project" or not scope_key:
        return
    await get_project_record_by_graph_id(
        organization_id=organization_id,
        graph_project_id=scope_key,
    )


async def create_project_record(
    *,
    organization_id: UUID,
    owner_user_id: UUID,
    graph_project_id: str,
    name: str,
    description: str | None = None,
) -> SurrealRecord:
    # A project is deleted under this lock, row first and record last. One that is
    # saved again in between waits here, or it would lose its record to that delete.
    async with (
        entity_lock(str(organization_id), graph_project_id),
        _auth_client_scope() as client,
    ):
        repo = _SurrealRepository(client)
        existing = await repo.select_one(
            "SELECT * FROM projects "
            "WHERE organization_id = $organization_id AND graph_project_id = $graph_project_id "
            "LIMIT 1;",
            organization_id=str(organization_id),
            graph_project_id=graph_project_id,
        )
        if existing is not None:
            return existing

        now = _utcnow()
        record: SurrealRecord = {
            "uuid": str(uuid4()),
            "organization_id": str(organization_id),
            "owner_user_id": str(owner_user_id),
            "name": name,
            "slug": await _generate_unique_project_slug(
                repo,
                organization_id=organization_id,
                name=name,
            ),
            "description": description[:2000] if description else None,
            "graph_project_id": graph_project_id,
            "visibility": ProjectVisibility.ORG.value,
            "default_role": ProjectRole.VIEWER.value,
            "default_memory_scope": MemoryScope.PRIVATE.value,
            "settings": {},
            "created_at": now,
            "updated_at": now,
        }
        return await repo.replace_record(
            "projects",
            uuid=_coerce_uuid(record["uuid"], field_name="projects.uuid"),
            record=record,
        )


async def get_project_default_memory_scope(
    *,
    organization_id: UUID | str,
    graph_project_id: str,
) -> MemoryScope:
    """Where a capture in this project lands when the writer names no scope.

    Anything but a recognized project default reads as private, including a
    project with no auth record, so a lookup miss never widens a write.
    """
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        record = await repo.select_one(
            "SELECT default_memory_scope FROM projects "
            "WHERE organization_id = $organization_id AND graph_project_id = $graph_project_id "
            "LIMIT 1;",
            organization_id=str(organization_id),
            graph_project_id=graph_project_id,
        )
    raw = record.get("default_memory_scope") if record else None
    try:
        scope = MemoryScope(str(raw)) if raw else MemoryScope.PRIVATE
    except ValueError:
        return MemoryScope.PRIVATE
    return scope if scope in PROJECT_DEFAULT_MEMORY_SCOPES else MemoryScope.PRIVATE


async def update_project_record(
    *,
    organization_id: UUID,
    graph_project_id: str,
    name: str | None = None,
    description: str | None = None,
) -> bool:
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        existing = await repo.select_one(
            "SELECT * FROM projects "
            "WHERE organization_id = $organization_id AND graph_project_id = $graph_project_id "
            "LIMIT 1;",
            organization_id=str(organization_id),
            graph_project_id=graph_project_id,
        )
        if existing is None:
            return False

        project_uuid = _coerce_uuid(existing.get("uuid"), field_name="projects.uuid")
        # Only the fields this call owns are written. Replacing the whole row
        # from the read above would put back any setting another request
        # changed in between, such as the default write scope.
        changes: dict[str, object] = {"updated_at": _utcnow()}
        if name is not None and name != existing.get("name"):
            changes["name"] = name
            changes["slug"] = await _generate_unique_project_slug(
                repo,
                organization_id=organization_id,
                name=name,
                exclude_uuid=project_uuid,
            )
        if description is not None:
            changes["description"] = description[:2000] if description else None
        assignments = ", ".join(f"{field} = ${field}" for field in changes)
        # Field names come from the fixed keys above; values are bound.
        result = await client.execute_query(
            f"UPDATE projects SET {assignments} "  # noqa: S608
            "WHERE organization_id = $organization_id AND uuid = $uuid;",
            organization_id=str(organization_id),
            uuid=str(project_uuid),
            **changes,
        )
        if (error := _query_error(result)) is not None:
            raise RuntimeError(error)
        return True


async def delete_project_record(
    *,
    organization_id: UUID,
    graph_project_id: str,
) -> bool:
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        existing = await repo.select_one(
            "SELECT * FROM projects "
            "WHERE organization_id = $organization_id AND graph_project_id = $graph_project_id "
            "LIMIT 1;",
            organization_id=str(organization_id),
            graph_project_id=graph_project_id,
        )
        if existing is None:
            return False

        project_uuid = str(existing["uuid"])
        from sibyl.persistence.graph_runtime import delete_project_graph_data

        await delete_project_graph_data(str(organization_id), graph_project_id)
        await _execute_raw_statement_records(
            client,
            """
                BEGIN TRANSACTION;
                DELETE FROM team_projects WHERE project_id = $project_id;
                DELETE FROM project_members WHERE project_id = $project_id;
                DELETE FROM projects WHERE uuid = $uuid AND organization_id = $organization_id;
                COMMIT TRANSACTION;
            """,
            project_id=project_uuid,
            uuid=project_uuid,
            organization_id=str(organization_id),
        )
        return True


async def get_project_record_by_graph_id(
    *,
    organization_id: UUID,
    graph_project_id: str,
):
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        record = await repo.select_one(
            "SELECT * FROM projects "
            "WHERE organization_id = $organization_id AND graph_project_id = $graph_project_id "
            "LIMIT 1;",
            organization_id=str(organization_id),
            graph_project_id=graph_project_id,
        )
        if record is None:
            raise HTTPException(
                status_code=404,
                detail=project_not_found_detail(graph_project_id),
            )
        return _project_record_namespace(record)


async def get_project_record_by_id(
    *,
    organization_id: UUID,
    project_id: UUID,
):
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        record = await repo.select_one(
            "SELECT * FROM projects "
            "WHERE organization_id = $organization_id AND uuid = $project_id "
            "LIMIT 1;",
            organization_id=str(organization_id),
            project_id=str(project_id),
        )
        if record is None:
            raise HTTPException(
                status_code=404,
                detail=project_not_found_detail(project_id),
            )
        return _project_record_namespace(record)


async def list_memory_spaces(*, organization_id: UUID):
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        records = await repo.select_many(
            "SELECT * FROM memory_spaces "
            "WHERE organization_id = $organization_id "
            "ORDER BY created_at ASC;",
            organization_id=str(organization_id),
        )
        return [_memory_space_namespace(record) for record in records]


async def create_memory_space(
    *,
    organization_id: UUID,
    created_by_user_id: UUID,
    memory_scope: str,
    scope_key: str | None = None,
    name: str,
    description: str | None = None,
    metadata: Mapping[str, object] | None = None,
):
    normalized_scope = str(memory_scope)
    normalized_scope_key = _memory_space_scope_key(
        memory_scope=normalized_scope,
        scope_key=scope_key,
        created_by_user_id=created_by_user_id,
    )
    state, disabled_reason = _memory_space_state(normalized_scope)
    await _assert_project_space_target(
        organization_id=organization_id,
        memory_scope=normalized_scope,
        scope_key=normalized_scope_key,
    )
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        existing = await repo.select_one(
            "SELECT * FROM memory_spaces "
            "WHERE organization_id = $organization_id "
            "AND memory_scope = $memory_scope "
            "AND scope_key = $scope_key "
            "LIMIT 1;",
            organization_id=str(organization_id),
            memory_scope=normalized_scope,
            scope_key=normalized_scope_key,
        )
        if existing is not None:
            return _memory_space_namespace(existing)

        now = _utcnow()
        record: SurrealRecord = {
            "uuid": str(uuid4()),
            "organization_id": str(organization_id),
            "memory_scope": normalized_scope,
            "scope_key": normalized_scope_key,
            "name": name[:200],
            "description": description[:2000] if description else None,
            "state": state,
            "disabled_reason": disabled_reason,
            "metadata": dict(metadata or {}),
            "created_by_user_id": str(created_by_user_id),
            "created_at": now,
            "updated_at": now,
        }
        created = await repo.replace_record(
            "memory_spaces",
            uuid=_coerce_uuid(record["uuid"], field_name="memory_spaces.uuid"),
            record=record,
        )
        return _memory_space_namespace(created)


async def get_memory_space(*, organization_id: UUID, space_id: UUID):
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        record = await repo.select_one(
            "SELECT * FROM memory_spaces "
            "WHERE organization_id = $organization_id AND uuid = $space_id "
            "LIMIT 1;",
            organization_id=str(organization_id),
            space_id=str(space_id),
        )
        if record is None:
            raise HTTPException(status_code=404, detail="memory_space_not_found")
        return _memory_space_namespace(record)


async def list_memory_space_members(*, organization_id: UUID, space_id: UUID):
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        records = await repo.select_many(
            "SELECT * FROM memory_space_members "
            "WHERE organization_id = $organization_id AND space_id = $space_id "
            "ORDER BY created_at ASC;",
            organization_id=str(organization_id),
            space_id=str(space_id),
        )
        return [_memory_space_member_namespace(record) for record in records]


async def update_memory_space(
    *,
    organization_id: UUID,
    space_id: UUID,
    name: str | None = None,
    description: str | None = None,
    state: str | None = None,
    metadata: Mapping[str, object] | None = None,
):
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        existing = await repo.select_one(
            "SELECT * FROM memory_spaces "
            "WHERE organization_id = $organization_id AND uuid = $space_id "
            "LIMIT 1;",
            organization_id=str(organization_id),
            space_id=str(space_id),
        )
        if existing is None:
            raise HTTPException(status_code=404, detail="memory_space_not_found")

        # Only what the request names. Writing back the state read above could
        # switch on a space that was disabled in the meantime.
        changes: SurrealRecord = {"updated_at": _utcnow()}
        if name is not None:
            changes["name"] = name[:200]
        if description is not None:
            changes["description"] = description[:2000] if description else None
        if metadata is not None:
            changes["metadata"] = dict(metadata)
        memory_scope = str(existing.get("memory_scope") or "private")
        if state is not None or memory_scope not in _ENABLED_MEMORY_SPACE_SCOPES:
            changes["state"], changes["disabled_reason"] = _memory_space_state(memory_scope, state)
        saved = _normalize_records(
            await client.execute_query(
                f"UPDATE memory_spaces SET {_assignments(changes)} "  # noqa: S608
                "WHERE organization_id = $organization_id AND uuid = $space_id;",
                organization_id=str(organization_id),
                space_id=str(space_id),
                changes=changes,
            )
        )
        if not saved:
            raise HTTPException(status_code=404, detail="memory_space_not_found")
        return _memory_space_namespace(saved[0])


async def add_memory_space_member(
    *,
    organization_id: UUID,
    space_id: UUID,
    created_by_user_id: UUID,
    principal_type: str,
    principal_id: str,
    role: str = "reader",
    permissions: list[str] | None = None,
    expires_at: datetime | None = None,
):
    space = await get_memory_space(organization_id=organization_id, space_id=space_id)
    if space.state == "disabled":
        raise HTTPException(status_code=409, detail=space.disabled_reason or "scope_not_enabled")
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        if principal_type == "user" and is_service_record(
            await repo.select_one(
                "SELECT kind FROM users WHERE uuid = $user_id LIMIT 1;", user_id=principal_id
            )
        ):
            # A memory space grants recall no sponsor caps, so bots stay out,
            # as they stay off teams.
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "bot_memory_space_membership",
                    "message": "Bots cannot be members of memory spaces.",
                    "remediation": "Grant the bot project access with `sibyl bot grant`.",
                },
            )
        existing = await repo.select_one(
            "SELECT * FROM memory_space_members "
            "WHERE organization_id = $organization_id "
            "AND space_id = $space_id "
            "AND principal_type = $principal_type "
            "AND principal_id = $principal_id "
            "LIMIT 1;",
            organization_id=str(organization_id),
            space_id=str(space_id),
            principal_type=principal_type,
            principal_id=principal_id,
        )
        now = _utcnow()
        record: SurrealRecord = dict(existing or {})
        record.update(
            {
                "uuid": str(record.get("uuid") or uuid4()),
                "organization_id": str(organization_id),
                "space_id": str(space_id),
                "principal_type": principal_type,
                "principal_id": principal_id,
                "role": role,
                "permissions": list(permissions or []),
                "expires_at": expires_at,
                "created_by_user_id": str(record.get("created_by_user_id") or created_by_user_id),
                "updated_at": now,
            }
        )
        record.setdefault("created_at", now)
        saved = await repo.replace_record(
            "memory_space_members",
            uuid=_coerce_uuid(record["uuid"], field_name="memory_space_members.uuid"),
            record=record,
        )
        return _memory_space_member_namespace(saved)


async def _get_team_record(
    repo: _SurrealRepository,
    *,
    organization_id: UUID,
    team_ref: str,
) -> SurrealRecord:
    record = await repo.select_one(
        "SELECT * FROM teams "
        "WHERE organization_id = $organization_id AND (uuid = $team_ref OR slug = $team_ref) "
        "LIMIT 1;",
        organization_id=str(organization_id),
        team_ref=team_ref,
    )
    if record is None:
        raise HTTPException(status_code=404, detail="team_not_found")
    return record


async def _get_team_memory_space(
    repo: _SurrealRepository,
    *,
    organization_id: UUID,
    team_id: UUID,
) -> SurrealRecord | None:
    return await repo.select_one(
        "SELECT * FROM memory_spaces "
        "WHERE organization_id = $organization_id "
        "AND memory_scope = 'team' "
        "AND scope_key = $scope_key "
        "LIMIT 1;",
        organization_id=str(organization_id),
        scope_key=str(team_id),
    )


def _team_role_value(role: str) -> str:
    normalized = role.strip().lower()
    if normalized not in {"owner", "admin", "member", "viewer"}:
        raise HTTPException(status_code=400, detail="invalid_team_role")
    return normalized


def _project_link_role_value(role: ProjectRole | str) -> str:
    raw = _role_value(role) or str(role)
    try:
        return ProjectRole(raw).value
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="invalid_project_role") from exc


async def list_team_records(*, organization_id: UUID):
    async with _auth_client_scope() as client:
        raw_payload = await client.execute_query(
            """
                RETURN {
                    teams: (
                        SELECT * FROM teams
                        WHERE organization_id = $organization_id
                        ORDER BY created_at ASC
                    ),
                    spaces: (
                        SELECT uuid, scope_key, created_at FROM memory_spaces
                        WHERE organization_id = $organization_id
                        AND memory_scope = 'team'
                        ORDER BY created_at ASC
                    ),
                };
            """,
            organization_id=str(organization_id),
        )
        payload = _record_payload(raw_payload)
        spaces_by_scope_key = {
            str(record.get("scope_key")): record
            for record in _normalize_records(payload.get("spaces"))
            if str(record.get("scope_key") or "").strip()
        }
        return [
            _team_record_namespace(
                record,
                memory_space=spaces_by_scope_key.get(str(record.get("uuid"))),
            )
            for record in _normalize_records(payload.get("teams"))
        ]


async def get_team_record(*, organization_id: UUID, team_ref: str):
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        team = await _get_team_record(repo, organization_id=organization_id, team_ref=team_ref)
        team_id = _coerce_uuid(team.get("uuid"), field_name="teams.uuid")
        memory_space = await _get_team_memory_space(
            repo,
            organization_id=organization_id,
            team_id=team_id,
        )
        members = [
            _team_member_namespace(record)
            for record in await repo.select_many(
                "SELECT * FROM team_members WHERE team_id = $team_id ORDER BY created_at ASC;",
                team_id=str(team_id),
            )
        ]
        project_rows = await repo.select_many(
            "SELECT * FROM team_projects "
            "WHERE organization_id = $organization_id AND team_id = $team_id "
            "ORDER BY created_at ASC;",
            organization_id=str(organization_id),
            team_id=str(team_id),
        )
        project_ids = [
            str(record.get("project_id"))
            for record in project_rows
            if str(record.get("project_id") or "").strip()
        ]
        project_records = (
            await repo.select_many(
                "SELECT uuid, graph_project_id FROM projects "
                "WHERE organization_id = $organization_id AND uuid IN $project_ids;",
                organization_id=str(organization_id),
                project_ids=project_ids,
            )
            if project_ids
            else []
        )
        graph_ids_by_project = {
            str(record.get("uuid")): str(record.get("graph_project_id") or "")
            for record in project_records
        }
        for project_row in project_rows:
            project_row["graph_project_id"] = graph_ids_by_project.get(
                str(project_row.get("project_id")),
            )
        projects = [_team_project_namespace(record) for record in project_rows]
        return _team_record_namespace(
            team,
            memory_space=memory_space,
            members=members,
            projects=projects,
        )


async def create_team_record(
    *,
    organization_id: UUID,
    created_by_user_id: UUID,
    name: str,
    slug: str | None = None,
    description: str | None = None,
):
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        now = _utcnow()
        team_id = uuid4()
        team_slug = await _normalize_team_slug(
            repo,
            organization_id=organization_id,
            name=name,
            requested_slug=slug,
        )
        team_record: SurrealRecord = {
            "uuid": str(team_id),
            "organization_id": str(organization_id),
            "name": name[:200],
            "slug": team_slug,
            "description": description[:2000] if description else None,
            "settings": {},
            "is_default": False,
            "graph_entity_id": None,
            "last_synced_at": None,
            "created_at": now,
            "updated_at": now,
        }
        created_team = await repo.replace_record("teams", uuid=team_id, record=team_record)
        state, disabled_reason = _memory_space_state("team")
        space_id = uuid4()
        space_record: SurrealRecord = {
            "uuid": str(space_id),
            "organization_id": str(organization_id),
            "memory_scope": "team",
            "scope_key": str(team_id),
            "name": f"{name[:180]} memory",
            "description": description[:2000] if description else None,
            "state": state,
            "disabled_reason": disabled_reason,
            "metadata": {"team_id": str(team_id), "team_slug": team_slug},
            "created_by_user_id": str(created_by_user_id),
            "created_at": now,
            "updated_at": now,
        }
        memory_space = await repo.replace_record(
            "memory_spaces",
            uuid=space_id,
            record=space_record,
        )
        member_record: SurrealRecord = {
            "uuid": str(uuid4()),
            "team_id": str(team_id),
            "user_id": str(created_by_user_id),
            "role": "owner",
            "joined_at": now,
            "created_at": now,
            "updated_at": now,
        }
        created_member = await repo.replace_record(
            "team_members",
            uuid=_coerce_uuid(member_record["uuid"], field_name="team_members.uuid"),
            record=member_record,
        )
        space_member_record: SurrealRecord = {
            "uuid": str(uuid4()),
            "organization_id": str(organization_id),
            "space_id": str(space_id),
            "principal_type": "team",
            "principal_id": str(team_id),
            "role": "owner",
            "permissions": ["read", "write", "reflect"],
            "expires_at": None,
            "created_by_user_id": str(created_by_user_id),
            "created_at": now,
            "updated_at": now,
        }
        await repo.replace_record(
            "memory_space_members",
            uuid=_coerce_uuid(
                space_member_record["uuid"],
                field_name="memory_space_members.uuid",
            ),
            record=space_member_record,
        )
        return _team_record_namespace(
            created_team,
            memory_space=memory_space,
            members=[_team_member_namespace(created_member)],
        )


async def update_team_record(
    *,
    organization_id: UUID,
    team_ref: str,
    name: str | None = None,
    slug: str | None = None,
    description: str | None = None,
):
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        existing = await _get_team_record(repo, organization_id=organization_id, team_ref=team_ref)
        team_id = _coerce_uuid(existing.get("uuid"), field_name="teams.uuid")
        # The team and its memory space change together, only where the request
        # says so, and only while the team exists.
        now = _utcnow()
        team: SurrealRecord = {"updated_at": now}
        space: SurrealRecord = {"updated_at": now}
        if name is not None:
            team["name"] = name[:200]
            space["name"] = f"{name[:180]} memory"
        if slug is not None or name is not None:
            team["slug"] = await _normalize_team_slug(
                repo,
                organization_id=organization_id,
                name=str(team.get("name") or existing.get("name") or "team"),
                requested_slug=slug,
                exclude_uuid=team_id,
            )
        if description is not None:
            team["description"] = space["description"] = description[:2000] or None
        saved = _record_payload(
            await client.execute_query(
                only_while(
                    f"UPDATE teams SET {_assignments(team, 'team')} "  # noqa: S608
                    "WHERE organization_id = $organization_id AND uuid = $team_id",
                    "{ team: $holds[0], space: (UPDATE memory_spaces "  # noqa: S608
                    f"SET {_assignments(space, 'space')}, "
                    "metadata.team_id = $team_id, metadata.team_slug = $holds[0].slug "
                    "WHERE organization_id = $organization_id "
                    "AND memory_scope = 'team' AND scope_key = $team_id)[0] }",
                ),
                organization_id=str(organization_id),
                team_id=str(team_id),
                team=team,
                space=space,
            )
        )
        saved_team = _normalize_record(saved.get("team"))
        if saved_team is None:
            raise HTTPException(status_code=404, detail="team_not_found")
        return _team_record_namespace(
            saved_team, memory_space=_normalize_record(saved.get("space"))
        )


async def delete_team_record(*, organization_id: UUID, team_ref: str) -> bool:
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        team = await _get_team_record(repo, organization_id=organization_id, team_ref=team_ref)
        team_id = _coerce_uuid(team.get("uuid"), field_name="teams.uuid")
        await _execute_raw_statement_records(
            client,
            """
                BEGIN TRANSACTION;
                DELETE FROM memory_space_members
                WHERE organization_id = $organization_id
                AND space_id IN (
                    SELECT VALUE uuid FROM memory_spaces
                    WHERE organization_id = $organization_id
                    AND memory_scope = 'team'
                    AND scope_key = $team_id
                );
                DELETE FROM memory_spaces
                WHERE organization_id = $organization_id
                AND memory_scope = 'team'
                AND scope_key = $team_id;
                DELETE FROM team_projects WHERE organization_id = $organization_id
                AND team_id = $team_id;
                DELETE FROM team_members WHERE team_id = $team_id;
                DELETE FROM teams WHERE organization_id = $organization_id AND uuid = $team_id;
                COMMIT TRANSACTION;
            """,
            organization_id=str(organization_id),
            team_id=str(team_id),
        )
        return True


async def add_team_member_record(
    *,
    organization_id: UUID,
    team_ref: str,
    user_id: UUID,
    role: str = "member",
):
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        team = await _get_team_record(repo, organization_id=organization_id, team_ref=team_ref)
        team_id = _coerce_uuid(team.get("uuid"), field_name="teams.uuid")
        if is_service_record(
            await repo.select_one(
                "SELECT kind FROM users WHERE uuid = $user_id LIMIT 1;", user_id=str(user_id)
            )
        ):
            # A team reaches team memory, which no sponsor caps, and bots stay off teams.
            raise HTTPException(
                status_code=400,
                detail={
                    "error": "bot_team_membership",
                    "message": "Bots cannot join teams.",
                    "remediation": "Grant the bot project access with `sibyl bot grant`.",
                },
            )
        existing = await repo.select_one(
            "SELECT * FROM team_members WHERE team_id = $team_id AND user_id = $user_id LIMIT 1;",
            team_id=str(team_id),
            user_id=str(user_id),
        )
        now = _utcnow()
        record: SurrealRecord = dict(existing or {})
        record.update(
            {
                "uuid": str(record.get("uuid") or uuid4()),
                "team_id": str(team_id),
                "user_id": str(user_id),
                "role": _team_role_value(role),
                "updated_at": now,
            }
        )
        record.setdefault("joined_at", now)
        record.setdefault("created_at", now)
        saved = await repo.replace_record(
            "team_members",
            uuid=_coerce_uuid(record["uuid"], field_name="team_members.uuid"),
            record=record,
        )
        return _team_member_namespace(saved)


async def remove_team_member_record(
    *,
    organization_id: UUID,
    team_ref: str,
    user_id: UUID,
) -> bool:
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        team = await _get_team_record(repo, organization_id=organization_id, team_ref=team_ref)
        team_id = _coerce_uuid(team.get("uuid"), field_name="teams.uuid")
        await _execute_raw_statement_records(
            client,
            "DELETE FROM team_members WHERE team_id = $team_id AND user_id = $user_id;",
            team_id=str(team_id),
            user_id=str(user_id),
        )
        return True


async def _resolve_project_for_team_link(*, organization_id: UUID, project_ref: str):
    try:
        return await get_project_record_by_id(
            organization_id=organization_id,
            project_id=UUID(project_ref),
        )
    except ValueError:
        return await get_project_record_by_graph_id(
            organization_id=organization_id,
            graph_project_id=project_ref,
        )
    except HTTPException:
        return await get_project_record_by_graph_id(
            organization_id=organization_id,
            graph_project_id=project_ref,
        )


async def link_team_project_record(
    *,
    organization_id: UUID,
    team_ref: str,
    project_ref: str,
    role: ProjectRole | str = ProjectRole.CONTRIBUTOR,
):
    project = await _resolve_project_for_team_link(
        organization_id=organization_id,
        project_ref=project_ref,
    )
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        team = await _get_team_record(repo, organization_id=organization_id, team_ref=team_ref)
        team_id = _coerce_uuid(team.get("uuid"), field_name="teams.uuid")
        existing = await repo.select_one(
            "SELECT * FROM team_projects "
            "WHERE organization_id = $organization_id AND team_id = $team_id "
            "AND project_id = $project_id LIMIT 1;",
            organization_id=str(organization_id),
            team_id=str(team_id),
            project_id=str(project.id),
        )
        now = _utcnow()
        record: SurrealRecord = dict(existing or {})
        record.update(
            {
                "uuid": str(record.get("uuid") or uuid4()),
                "organization_id": str(organization_id),
                "team_id": str(team_id),
                "project_id": str(project.id),
                "role": _project_link_role_value(role),
                "updated_at": now,
            }
        )
        record.setdefault("created_at", now)
        saved = await repo.replace_record(
            "team_projects",
            uuid=_coerce_uuid(record["uuid"], field_name="team_projects.uuid"),
            record=record,
        )
        # The project owns its graph ID. A link has no column for it.
        return _team_project_namespace({**saved, "graph_project_id": str(project.graph_project_id)})


async def unlink_team_project_record(
    *,
    organization_id: UUID,
    team_ref: str,
    project_ref: str,
) -> bool:
    project = await _resolve_project_for_team_link(
        organization_id=organization_id,
        project_ref=project_ref,
    )
    async with _auth_client_scope() as client:
        repo = _SurrealRepository(client)
        team = await _get_team_record(repo, organization_id=organization_id, team_ref=team_ref)
        team_id = _coerce_uuid(team.get("uuid"), field_name="teams.uuid")
        await _execute_raw_statement_records(
            client,
            "DELETE FROM team_projects "
            "WHERE organization_id = $organization_id AND team_id = $team_id "
            "AND project_id = $project_id;",
            organization_id=str(organization_id),
            team_id=str(team_id),
            project_id=str(project.id),
        )
        return True


async def resolve_org_role(*, org_id: str, user_id: str | None) -> str | None:
    """Resolve a user's current org role from live membership.

    Mirrors the membership-validated source REST uses so authorization never
    trusts a role baked into a stale token; a downgraded or revoked member
    resolves to ``None`` even if their claim still carries an elevated role.
    """
    if user_id is None:
        return None
    async with _auth_client_scope() as client:
        records = _normalize_records(
            await client.execute_query(
                """
                    SELECT role FROM organization_members
                    WHERE organization_id = $organization_id AND user_id = $user_id
                    LIMIT 1;
                """,
                organization_id=str(UUID(org_id)),
                user_id=str(UUID(user_id)),
            )
        )
        return _role_value(records[0].get("role")) if records else None


_PRINCIPAL_GRANT_QUERIES = """
        projects: (
            SELECT * FROM projects
            WHERE organization_id = $organization_id
            ORDER BY created_at ASC
        ),
        direct_memberships: (
            SELECT * FROM project_members
            WHERE organization_id = $organization_id AND user_id = $user_id
            ORDER BY created_at ASC
        ),
        team_members: (
            SELECT * FROM team_members
            WHERE user_id = $user_id
            ORDER BY created_at ASC
        ),
        team_projects: (
            SELECT * FROM team_projects
            WHERE team_id IN (
                SELECT VALUE team_id FROM team_members WHERE user_id = $user_id
            )
            ORDER BY created_at ASC
        ),"""

# A bot reads its sponsor's grants beside its own, in the same round trip, so
# the cap compares two snapshots taken at one moment.
_SPONSOR_GRANT_QUERIES = """
        sponsor_direct_memberships: (
            SELECT * FROM project_members
            WHERE organization_id = $organization_id AND user_id = $sponsor_id
            ORDER BY created_at ASC
        ),
        sponsor_team_projects: (
            SELECT * FROM team_projects
            WHERE team_id IN (
                SELECT VALUE team_id FROM team_members WHERE user_id = $sponsor_id
            )
            ORDER BY created_at ASC
        ),"""

_PROJECT_ACCESS_QUERY = "RETURN {" + _PRINCIPAL_GRANT_QUERIES + "\n};"
_BOT_PROJECT_ACCESS_QUERY = "RETURN {" + _PRINCIPAL_GRANT_QUERIES + _SPONSOR_GRANT_QUERIES + "\n};"


# A bot does work on a project; it never manages one.
BOT_PROJECT_ROLE_CEILING = ProjectRole.CONTRIBUTOR


def _is_service_principal(ctx) -> bool:
    return getattr(getattr(ctx, "user", None), "kind", None) == PrincipalKind.SERVICE


def _is_org_viewer(ctx) -> bool:
    """Whether the caller writes nowhere: a viewer, or a bot whose sponsor is one."""
    return "viewer" in {
        _role_value(ctx.org_role),
        _role_value(getattr(ctx, "sponsor_org_role", None)),
    }


def _sponsor_reads_grants(ctx) -> bool:
    """Whether a bot's cap needs its sponsor's project grants read.

    A sponsor who is an org owner or admin already holds owner on every
    project, so only a bot whose sponsor is a member or viewer needs them.
    """
    return (
        _is_service_principal(ctx)
        and _role_value(getattr(ctx, "sponsor_org_role", None)) not in _ORG_ADMIN_ROLE_VALUES
        and getattr(ctx.user, "sponsor_user_id", None) is not None
    )


async def _load_project_access_records(ctx) -> tuple[list[SurrealRecord], SurrealRecord]:
    async with _auth_client_scope() as client:
        org_id = str(ctx.organization.id)
        org_role = _role_value(ctx.org_role)
        user_id = str(ctx.user.id)
        payload: SurrealRecord = {}
        if org_role in _ORG_ADMIN_ROLE_VALUES:
            project_records = _normalize_records(
                await client.execute_query(
                    """
                        SELECT graph_project_id, created_at FROM projects
                        WHERE organization_id = $organization_id
                        ORDER BY created_at ASC;
                    """,
                    organization_id=org_id,
                )
            )
        elif _sponsor_reads_grants(ctx):
            payload = _record_payload(
                await client.execute_query(
                    _BOT_PROJECT_ACCESS_QUERY,
                    organization_id=org_id,
                    user_id=user_id,
                    sponsor_id=str(ctx.user.sponsor_user_id),
                )
            )
            project_records = _normalize_records(payload.get("projects"))
        else:
            payload = _record_payload(
                await client.execute_query(
                    _PROJECT_ACCESS_QUERY,
                    organization_id=org_id,
                    user_id=user_id,
                )
            )
            project_records = _normalize_records(payload.get("projects"))
        return project_records, payload


def _records_by_project(value: object) -> dict[str, SurrealRecord]:
    return {str(record.get("project_id")): record for record in _normalize_records(value)}


def _record_lists_by_project(value: object) -> dict[str, list[SurrealRecord]]:
    grouped: dict[str, list[SurrealRecord]] = {}
    for record in _normalize_records(value):
        grouped.setdefault(str(record.get("project_id")), []).append(record)
    return grouped


def _project_ids_for_role(
    ctx,
    project_records: list[SurrealRecord],
    payload: SurrealRecord,
    required_role: ProjectRole,
) -> set[str]:
    org_role = _role_value(ctx.org_role)
    if not project_records:
        return set()
    if org_role in _ORG_ADMIN_ROLE_VALUES:
        accessible = {
            str(record["graph_project_id"])
            for record in project_records
            if str(record.get("graph_project_id") or "").strip()
        }
        api_key_allowed = getattr(ctx, "api_key_project_ids", None)
        if api_key_allowed is not None:
            return accessible & {str(project_id) for project_id in api_key_allowed}
        return accessible
    direct_by_project = _records_by_project(payload.get("direct_memberships"))
    teams_by_project = _record_lists_by_project(payload.get("team_projects"))
    sponsor_direct_by_project = _records_by_project(payload.get("sponsor_direct_memberships"))
    sponsor_teams_by_project = _record_lists_by_project(payload.get("sponsor_team_projects"))
    accessible: set[str] = set()
    for project in project_records:
        project_id = str(project.get("uuid"))
        graph_id = str(project.get("graph_project_id") or "").strip()
        role = _effective_project_role_from_records(
            ctx=ctx,
            project=project,
            direct_record=direct_by_project.get(project_id),
            team_project_records=teams_by_project.get(project_id, []),
            sponsor_direct_record=sponsor_direct_by_project.get(project_id),
            sponsor_team_project_records=sponsor_teams_by_project.get(project_id, []),
        )
        if (
            graph_id
            and role is not None
            and (_PROJECT_ROLE_LEVELS[role] >= _PROJECT_ROLE_LEVELS[required_role])
        ):
            accessible.add(graph_id)
    api_key_allowed = getattr(ctx, "api_key_project_ids", None)
    if api_key_allowed is not None:
        return accessible & {str(project_id) for project_id in api_key_allowed}
    return accessible


async def list_accessible_project_graph_ids(
    ctx, *, required_role: ProjectRole = ProjectRole.VIEWER
) -> set[str]:
    if ctx.organization is None:
        return set()
    records, payload = await _load_project_access_records(ctx)
    return _project_ids_for_role(ctx, records, payload, required_role)


async def resolve_project_graph_grants(
    *,
    user_id: str,
    org_id: str,
    scopes=None,
    api_key_project_ids=None,
    authority: AuthContext | None = None,
) -> tuple[frozenset[str], frozenset[str]]:
    """Resolve read and write grants from one request-time authorization snapshot.

    ``authority`` is the principal's already-resolved AuthContext, when the
    caller holds one for this same principal; it saves re-running the
    resolver query. Any other principal's context is ignored.
    """
    ctx = authority
    if ctx is not None and (ctx.user_id != user_id or ctx.organization_id != org_id):
        ctx = None
    if ctx is None:
        try:
            ctx = await _resolve_auth_context_from_claims(
                {"sub": user_id, "org": org_id, "scopes": list(scopes or [])}
            )
        except Exception:
            return frozenset(), frozenset()
    if ctx.organization is None:
        return frozenset(), frozenset()
    records, payload = await _load_project_access_records(ctx)
    readable = _project_ids_for_role(ctx, records, payload, ProjectRole.VIEWER)
    writable = _project_ids_for_role(ctx, records, payload, ProjectRole.CONTRIBUTOR)
    if api_key_project_ids is not None:
        allowed = {str(project_id) for project_id in api_key_project_ids}
        readable &= allowed
        writable &= allowed
    return frozenset(readable), frozenset(writable)


async def list_accessible_delegated_scope_keys(ctx) -> set[str]:
    """Return delegated memory scope keys the current principal may read."""
    if ctx.organization is None:
        return set()
    async with _auth_client_scope() as client:
        org_id = str(ctx.organization.id)
        user_id = str(ctx.user.id)
        raw_payload = await client.execute_query(
            """
                RETURN {
                    spaces: (
                        SELECT uuid, scope_key, created_at FROM memory_spaces
                        WHERE organization_id = $organization_id
                        AND memory_scope = 'delegated'
                        AND state = 'active'
                        ORDER BY created_at ASC
                    ),
                    memberships: (
                        SELECT space_id, created_at FROM memory_space_members
                        WHERE organization_id = $organization_id
                        AND principal_type = 'user'
                        AND principal_id = $user_id
                        AND (expires_at = NONE OR expires_at > time::now())
                        ORDER BY created_at ASC
                    ),
                };
            """,
            organization_id=org_id,
            user_id=user_id,
        )
        payload = _record_payload(raw_payload)
        spaces = _normalize_records(payload.get("spaces"))
        memberships = _normalize_records(payload.get("memberships"))
        member_space_ids = {
            str(record.get("space_id"))
            for record in memberships
            if str(record.get("space_id") or "").strip()
        }
        return {
            str(record.get("scope_key"))
            for record in spaces
            if str(record.get("uuid")) in member_space_ids
            and str(record.get("scope_key") or "").strip()
        }


async def list_accessible_team_scope_keys(ctx) -> set[str]:
    """Return canonical team memory scope keys the current principal may read."""
    if ctx.organization is None:
        return set()
    async with _auth_client_scope() as client:
        org_id = str(ctx.organization.id)
        org_role = _role_value(ctx.org_role)
        user_id = str(ctx.user.id)
        if org_role in _ORG_ADMIN_ROLE_VALUES:
            records = _normalize_records(
                await client.execute_query(
                    """
                        SELECT uuid, created_at FROM teams
                        WHERE organization_id = $organization_id
                        ORDER BY created_at ASC;
                    """,
                    organization_id=org_id,
                )
            )
        else:
            records = _normalize_records(
                await client.execute_query(
                    """
                        SELECT uuid, created_at FROM teams
                        WHERE organization_id = $organization_id
                        AND uuid IN (
                            SELECT VALUE team_id FROM team_members WHERE user_id = $user_id
                        )
                        ORDER BY created_at ASC;
                    """,
                    organization_id=org_id,
                    user_id=user_id,
                )
            )
        keys: set[str] = set()
        for record in records:
            if str(record.get("uuid") or "").strip():
                keys.add(str(record["uuid"]))
        return keys


async def resolve_accessible_team_scope_keys(
    *,
    user_id: str,
    org_id: str,
    scopes=None,
) -> set[str]:
    try:
        auth_ctx = await _resolve_auth_context_from_claims(
            {"sub": user_id, "org": org_id, "scopes": list(scopes or [])}
        )
    except Exception:
        return set()
    if auth_ctx.organization is None:
        return set()
    return await list_accessible_team_scope_keys(auth_ctx)


async def resolve_accessible_project_graph_ids(
    *,
    user_id: str,
    org_id: str,
    scopes=None,
    api_key_project_ids=None,
    required_role: ProjectRole = ProjectRole.VIEWER,
) -> set[str] | None:
    try:
        auth_ctx = await _resolve_auth_context_from_claims(
            {"sub": user_id, "org": org_id, "scopes": list(scopes or [])}
        )
    except Exception:
        return set()
    if auth_ctx.organization is None:
        return set()
    user_accessible = await list_accessible_project_graph_ids(auth_ctx, required_role=required_role)
    if api_key_project_ids is not None:
        api_key_allowed = {str(project_id) for project_id in api_key_project_ids}
        if user_accessible is None:
            return api_key_allowed
        return user_accessible & api_key_allowed
    return user_accessible


_ENTITY_PROJECT_GRANT_QUERIES = """
        project: (
            SELECT * FROM projects
            WHERE organization_id = $organization_id
                AND graph_project_id = $graph_project_id
            LIMIT 1
        )[0],
        direct_membership: (
            SELECT * FROM project_members
            WHERE user_id = $user_id
                AND project_id IN (
                    SELECT VALUE uuid FROM projects
                    WHERE organization_id = $organization_id
                        AND graph_project_id = $graph_project_id
                    LIMIT 1
                )
            LIMIT 1
        )[0],
        team_projects: (
            SELECT * FROM team_projects
            WHERE project_id IN (
                    SELECT VALUE uuid FROM projects
                    WHERE organization_id = $organization_id
                        AND graph_project_id = $graph_project_id
                    LIMIT 1
                )
                AND team_id IN (
                    SELECT VALUE team_id FROM team_members WHERE user_id = $user_id
                )
            LIMIT 10
        ),"""

_SPONSOR_ENTITY_PROJECT_GRANT_QUERIES = """
        sponsor_direct_membership: (
            SELECT * FROM project_members
            WHERE user_id = $sponsor_id
                AND project_id IN (
                    SELECT VALUE uuid FROM projects
                    WHERE organization_id = $organization_id
                        AND graph_project_id = $graph_project_id
                    LIMIT 1
                )
            LIMIT 1
        )[0],
        sponsor_team_projects: (
            SELECT * FROM team_projects
            WHERE project_id IN (
                    SELECT VALUE uuid FROM projects
                    WHERE organization_id = $organization_id
                        AND graph_project_id = $graph_project_id
                    LIMIT 1
                )
                AND team_id IN (
                    SELECT VALUE team_id FROM team_members WHERE user_id = $sponsor_id
                )
            LIMIT 10
        ),"""

_ENTITY_PROJECT_ACCESS_QUERY = "RETURN {" + _ENTITY_PROJECT_GRANT_QUERIES + "\n};"
_BOT_ENTITY_PROJECT_ACCESS_QUERY = (
    "RETURN {" + _ENTITY_PROJECT_GRANT_QUERIES + _SPONSOR_ENTITY_PROJECT_GRANT_QUERIES + "\n};"
)


async def verify_entity_project_access(
    *,
    ctx,
    entity_project_id: str | None,
    required_role: ProjectRole,
    require_existing_project: bool = False,
    only_reader: str | None = None,
):
    """Hold a caller to the role that an entity's project, or its having none, asks for.

    ``only_reader`` is the one person who may read the entity, when there is
    one. What nobody else can see is that person's to change and delete, so
    they need no more than they do to read it, and no role helps anyone else.
    An organization's viewer still writes nothing, and a bound key still
    writes only inside its projects.
    """
    if ctx.organization is None:
        from sibyl.auth.authorization import ProjectAuthorizationError

        raise ProjectAuthorizationError(
            project_id=entity_project_id or "unknown",
            required_role=required_role,
            actual_role=None,
        )
    if _is_service_principal(ctx) and getattr(ctx, "sponsor_org_role", None) is None:
        # A bot whose sponsor left holds nothing until an admin transfers it.
        from sibyl.auth.authorization import ProjectAuthorizationError

        raise ProjectAuthorizationError(
            project_id=entity_project_id or "unassigned",
            required_role=required_role,
            actual_role=None,
        )
    key_projects = ctx.api_key_project_ids
    if key_projects is not None and (
        entity_project_id not in key_projects
        if entity_project_id is not None
        else required_role != ProjectRole.VIEWER
    ):
        # Work without a project stays readable, but a bound key changes
        # nothing outside its projects, not even its owner's private rows.
        from sibyl.auth.authorization import ApiKeyProjectScopeError

        raise ApiKeyProjectScopeError
    if only_reader is not None:
        if only_reader != str(ctx.user.id):
            from sibyl.auth.authorization import ProjectAuthorizationError

            raise ProjectAuthorizationError(
                project_id=entity_project_id or "unassigned",
                required_role=required_role,
                actual_role=None,
            )
        if not _is_org_viewer(ctx):
            required_role, require_existing_project = ProjectRole.VIEWER, False
    if entity_project_id is None:
        if _role_value(ctx.org_role) in _ORG_ADMIN_ROLE_VALUES:
            return ProjectRole.OWNER
        if ctx.org_role is not None and required_role == ProjectRole.VIEWER:
            return ProjectRole.VIEWER
        from sibyl.auth.authorization import ProjectAuthorizationError

        raise ProjectAuthorizationError(
            project_id="unassigned",
            required_role=required_role,
            actual_role=ProjectRole.VIEWER if ctx.org_role else None,
        )
    if _role_value(ctx.org_role) in _ORG_ADMIN_ROLE_VALUES and not require_existing_project:
        return ProjectRole.OWNER
    sponsor_grants = _sponsor_reads_grants(ctx)
    async with _auth_client_scope() as client:
        payload = await client.execute_query(
            _BOT_ENTITY_PROJECT_ACCESS_QUERY if sponsor_grants else _ENTITY_PROJECT_ACCESS_QUERY,
            organization_id=str(ctx.organization.id),
            graph_project_id=entity_project_id,
            user_id=str(ctx.user.id),
            **({"sponsor_id": str(ctx.user.sponsor_user_id)} if sponsor_grants else {}),
        )
        payload = _record_payload(payload)
        record = _normalize_record(payload.get("project"))
        if record is None:
            if require_existing_project:
                raise HTTPException(
                    status_code=404,
                    detail=project_not_found_detail(entity_project_id),
                )
            if _role_value(ctx.org_role) in _ORG_ADMIN_ROLE_VALUES:
                return ProjectRole.OWNER
            if ctx.org_role is not None and required_role == ProjectRole.VIEWER:
                return ProjectRole.VIEWER
            from sibyl.auth.authorization import ProjectAuthorizationError

            raise ProjectAuthorizationError(
                project_id=entity_project_id,
                required_role=required_role,
                actual_role=ProjectRole.VIEWER if ctx.org_role else None,
            )
        effective_role = _effective_project_role_from_records(
            ctx=ctx,
            project=record,
            direct_record=_normalize_record(payload.get("direct_membership")),
            team_project_records=_normalize_records(payload.get("team_projects")),
            sponsor_direct_record=_normalize_record(payload.get("sponsor_direct_membership")),
            sponsor_team_project_records=_normalize_records(payload.get("sponsor_team_projects")),
        )
        if effective_role is None:
            from sibyl.auth.authorization import ProjectAuthorizationError

            raise ProjectAuthorizationError(
                project_id=entity_project_id,
                required_role=required_role,
                actual_role=None,
            )
        if _PROJECT_ROLE_LEVELS[effective_role] < _PROJECT_ROLE_LEVELS[required_role]:
            from sibyl.auth.authorization import ProjectAuthorizationError

            raise ProjectAuthorizationError(
                project_id=entity_project_id,
                required_role=required_role,
                actual_role=effective_role,
            )
        return effective_role


def _effective_project_role_from_records(
    *,
    ctx,
    project: SurrealRecord,
    direct_record: SurrealRecord | None,
    team_project_records: list[SurrealRecord],
    sponsor_direct_record: SurrealRecord | None = None,
    sponsor_team_project_records: list[SurrealRecord] | None = None,
) -> ProjectRole | None:
    """The one place a principal's role on a project is decided.

    A bot's role is capped on every call: never above contributor (viewer
    when it or its sponsor is an org viewer), and never above what its
    sponsor holds on the project right now. A bot whose sponsor is no longer
    an active member holds nothing.
    """
    role = _principal_project_role(
        org_role=ctx.org_role,
        user_id=ctx.user.id,
        project=project,
        direct_record=direct_record,
        team_project_records=team_project_records,
    )
    if not _is_service_principal(ctx):
        return role
    sponsor_org_role = getattr(ctx, "sponsor_org_role", None)
    if role is None or sponsor_org_role is None:
        return None
    sponsor_role = _principal_project_role(
        org_role=sponsor_org_role,
        user_id=ctx.user.sponsor_user_id,
        project=project,
        direct_record=sponsor_direct_record,
        team_project_records=sponsor_team_project_records or [],
    )
    if sponsor_role is None:
        return None
    ceiling = ProjectRole.VIEWER if _is_org_viewer(ctx) else BOT_PROJECT_ROLE_CEILING
    return min(role, sponsor_role, ceiling, key=_PROJECT_ROLE_LEVELS.__getitem__)


def _principal_project_role(
    *,
    org_role,
    user_id,
    project: SurrealRecord,
    direct_record: SurrealRecord | None,
    team_project_records: list[SurrealRecord],
) -> ProjectRole | None:
    if _role_value(org_role) in _ORG_ADMIN_ROLE_VALUES:
        return ProjectRole.OWNER
    if user_id is not None and _coerce_optional_uuid(project.get("owner_user_id")) == user_id:
        return ProjectRole.OWNER
    roles: list[ProjectRole] = []
    # A legacy grant without a role confers read access, never write access.
    direct_role = (
        _coerce_project_role(direct_record.get("role") or ProjectRole.VIEWER.value)
        if direct_record
        else None
    )
    if direct_role is not None:
        roles.append(direct_role)
    for team_project in team_project_records:
        team_role = _coerce_project_role(team_project.get("role") or ProjectRole.VIEWER.value)
        if team_role is not None:
            roles.append(team_role)
    if project.get("visibility") == ProjectVisibility.ORG.value:
        visibility_role = _coerce_project_role(
            project.get("default_role") or ProjectRole.VIEWER.value
        )
        if visibility_role is not None:
            roles.append(visibility_role)
    if not roles:
        return None
    return max(roles, key=lambda role: _PROJECT_ROLE_LEVELS[role])


def _coerce_project_role(value: object | None) -> ProjectRole | None:
    if value is None:
        return None
    raw = _role_value(value)
    if raw is None:
        return None
    return ProjectRole(raw)
