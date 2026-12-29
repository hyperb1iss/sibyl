"""Resolve short graph ID prefixes."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from sibyl.api.routes import memory_auth, memory_serialization as serialization
from sibyl.api.routes.entity_policy import entity_read_project_id, reader_scope
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import (
    get_auth_context,
    get_current_organization,
    require_org_role,
)
from sibyl.persistence.graph_runtime import execute_surreal_graph_query
from sibyl_core.auth import AuthOrganization, OrganizationRole
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.graph_read_availability import rows_for_reader
from sibyl_core.services.graph_records import (
    ENTITY_ROW_FIELDS_WITHOUT_VECTORS,
    entities_from_rows,
)
from sibyl_core.services.surreal_content import RawMemory, resolve_raw_memory_prefix

log = structlog.get_logger()
_RAW_MEMORY_TYPE = "raw_memory"
_READ_ROLES = (
    OrganizationRole.OWNER,
    OrganizationRole.ADMIN,
    OrganizationRole.MEMBER,
    OrganizationRole.VIEWER,
)

router = APIRouter(
    prefix="/resolve",
    tags=["resolve"],
    dependencies=[Depends(require_org_role(*_READ_ROLES))],
)


class ResolveCandidate(BaseModel):
    id: str
    entity_type: str
    name: str
    project_id: str | None = None


class ResolveResponse(BaseModel):
    prefix: str
    matches: list[ResolveCandidate]
    count: int


def _prefix_candidates(prefix: str, entity_type: str | None) -> list[str]:
    normalized = prefix.strip()
    candidates = [normalized]
    if entity_type and not normalized.startswith(f"{entity_type}_"):
        candidates.append(f"{entity_type}_{normalized}")
    return list(dict.fromkeys(candidate for candidate in candidates if candidate))


def _candidate_from_entity(entity: Entity) -> ResolveCandidate:
    return ResolveCandidate(
        id=entity.id,
        entity_type=entity.entity_type.value,
        name=entity.name,
        project_id=entity_read_project_id(entity),
    )


def _candidate_from_raw_memory(memory: RawMemory) -> ResolveCandidate:
    return ResolveCandidate(
        id=memory.id,
        entity_type=_RAW_MEMORY_TYPE,
        name=memory.title or memory.source_id or memory.id,
        project_id=memory.project_id,
    )


async def _first_readable[T: (Entity, RawMemory)](
    read: Callable[[int, int], Awaitable[Sequence[T]]],
    readable: Callable[[Sequence[T]], Awaitable[Sequence[T]]],
    limit: int,
) -> list[T]:
    """The first matches that the caller may read, however many others lie between them.

    The first look is as small as the answer. Each further one reads ten times
    as many matches, so that a name that thousands share takes only a few.
    """
    # A row that is saved between two looks moves the others on by one place.
    found: dict[str, T] = {}
    start, count = 0, limit
    while True:
        matches = await read(start, count)
        found |= {match.id: match for match in await readable(matches)}
        if len(found) >= limit or len(matches) < count:
            return list(found.values())[:limit]
        start, count = start + count, count * 10


async def _resolve_via_surreal(
    group_id: str,
    *,
    prefixes: list[str],
    entity_type: str | None,
    start: int,
    limit: int,
) -> list[Entity]:
    clauses = []
    params: dict[str, object] = {"limit": limit, "start": start}
    for index, prefix in enumerate(prefixes):
        params[f"prefix_{index}"] = prefix
        params[f"prefix_upper_{index}"] = f"{prefix}\uffff"
        clauses.append(f"(uuid >= $prefix_{index} AND uuid < $prefix_upper_{index})")

    params["entity_type"] = entity_type
    entity_type_clause = "AND entity_type = $entity_type" if entity_type else ""
    prefix_clause = " OR ".join(clauses)
    query = (
        # The whole row, because a shared copy is shown only if it is as it was shared.
        f"SELECT {ENTITY_ROW_FIELDS_WITHOUT_VECTORS} FROM entity "  # noqa: S608
        "WHERE group_id = $group_id "
        f"AND ({prefix_clause}) "
        f"{entity_type_clause} "
        "ORDER BY uuid ASC "
        "LIMIT $limit START $start;"
    )
    return entities_from_rows(await execute_surreal_graph_query(group_id, query, **params))


async def _resolve_raw_memory_candidates(
    group_id: str,
    *,
    prefix: str,
    ctx: AuthContext,
    limit: int,
) -> list[ResolveCandidate]:
    decided: dict[tuple[object, ...], bool] = {}

    async def may_read(memory: RawMemory) -> bool:
        # All that the policy looks at, so memories that share it are decided together.
        audience = (
            memory.memory_scope,
            memory.scope_key,
            memory.principal_id,
            memory.agent_id,
            serialization.memory_project_id(memory),
        )
        if audience not in decided:
            decision = await memory_auth.inspect_content_policy(ctx=ctx, memory=memory)
            decided[audience] = decision.allowed
        return decided[audience]

    async def read(start: int, count: int) -> list[RawMemory]:
        return await resolve_raw_memory_prefix(
            organization_id=group_id, prefix=prefix, limit=count, start=start
        )

    async def readable(memories: Sequence[RawMemory]) -> list[RawMemory]:
        return [memory for memory in memories if await may_read(memory)]

    found = await _first_readable(read, readable, limit)
    return [_candidate_from_raw_memory(memory) for memory in found]


@router.get("/{prefix}", response_model=ResolveResponse)
async def resolve_id_prefix(
    prefix: str,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
    entity_type: str | None = Query(default=None, description="Narrow to an entity type"),
    limit: int = Query(default=20, ge=1, le=50, description="Maximum candidates"),
) -> ResolveResponse:
    normalized = prefix.strip()
    if not normalized:
        raise HTTPException(status_code=400, detail="Prefix cannot be empty")

    type_value = entity_type.strip() if entity_type else None
    if type_value == _RAW_MEMORY_TYPE:
        matches = await _resolve_raw_memory_candidates(
            str(org.id),
            prefix=normalized,
            ctx=ctx,
            limit=limit,
        )
        return ResolveResponse(prefix=normalized, matches=matches, count=len(matches))

    if type_value is not None:
        try:
            type_value = EntityType(type_value).value
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid entity type: {type_value}",
            ) from exc

    prefixes = _prefix_candidates(normalized, type_value)
    group_id = str(org.id)

    try:
        reader = await reader_scope(ctx)

        async def read(start: int, count: int) -> list[Entity]:
            return await _resolve_via_surreal(
                group_id, prefixes=prefixes, entity_type=type_value, start=start, limit=count
            )

        async def readable(entities: Sequence[Entity]) -> list[Entity]:
            # A candidate carries the entity's name.
            return await rows_for_reader(group_id, entities, reader)

        found = await _first_readable(read, readable, limit)
        visible = [_candidate_from_entity(entity) for entity in found]
        return ResolveResponse(prefix=normalized, matches=visible, count=len(visible))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid entity type: {type_value}") from exc
    except HTTPException:
        raise
    except Exception as exc:
        log.exception("resolve_id_prefix_failed", prefix=normalized, entity_type=type_value)
        raise HTTPException(status_code=500, detail="Failed to resolve ID prefix") from exc
