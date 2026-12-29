"""Canonical policy ownership for entity routes."""

import asyncio
import types
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

import structlog
from fastapi import HTTPException, Request

from sibyl.api.routes import memory_auth
from sibyl.api.routes.entity_serialization import written_memory_scope
from sibyl.auth.api_key_common import api_key_memory_scope_key
from sibyl.auth.authorization import verify_entity_project_access
from sibyl.auth.context import AuthContext
from sibyl.auth.memory_targets import (
    ProjectGrants,
    RelatedTargetNotFoundError,
    ReplacementRefusedError,
    validate_relationship_targets,
)
from sibyl.persistence.auth_runtime import (
    list_accessible_project_graph_ids,
)
from sibyl.persistence.content_common import RawCaptureRecord
from sibyl.services.work_item_workflow import epic_refusal
from sibyl_core.auth import MemoryPolicyContext, ProjectRole
from sibyl_core.auth.memory_policy import (
    MemoryPolicyAction,
    MemoryPolicyDecision,
    MemoryScope,
    authorize_memory_correction,
    authorize_memory_read,
    private_scope_granted_for,
    stated_project_id,
)
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_recallable
from sibyl_core.models.entities import EntityType, Relationship
from sibyl_core.models.relations import parse_relation_declarations
from sibyl_core.services.graph_read_availability import named_entries, rows_for_reader
from sibyl_core.services.graph_visibility import ReaderScope, graph_row_only_reader

log = structlog.get_logger()


async def get_entity_graph_runtime(group_id: str):
    from sibyl.persistence.graph_runtime import get_entity_graph_runtime as service

    return await service(group_id)


def entity_is_archived(entity: Any) -> bool:
    metadata = getattr(entity, "metadata", None) or {}
    return bool(metadata.get("archived")) or str(metadata.get("status", "")).lower() == "archived"


def _capture_policy_value(value: object | None) -> str | None:
    normalized = str(value or "").strip()
    return normalized or None


def _capture_memory_scope(capture: RawCaptureRecord) -> str:
    metadata = capture.metadata or {}
    return _capture_policy_value(capture.memory_scope or metadata.get("memory_scope")) or "private"


def _capture_author_id(capture: RawCaptureRecord) -> str | None:
    metadata = capture.metadata or {}
    return _capture_policy_value(
        capture.principal_id
        or metadata.get("principal_id")
        or (str(capture.created_by_user_id) if capture.created_by_user_id else "")
    )


def _capture_scope_key(capture: RawCaptureRecord, memory_scope: str) -> str | None:
    metadata = capture.metadata or {}
    if memory_scope == "private":
        return _capture_author_id(capture)
    if memory_scope == "project":
        return _capture_policy_value(
            capture.scope_key
            or capture.project_id
            or metadata.get("scope_key")
            or metadata.get("project_id")
        )
    return _capture_policy_value(capture.scope_key or metadata.get("scope_key"))


def _raw_capture_api_key_scope_allowed(
    *,
    ctx: AuthContext,
    memory_scope: str,
    scope_key: str | None,
) -> bool:
    allowed_scope_keys = ctx.api_key_memory_scope_keys
    if allowed_scope_keys is None:
        return True
    if not isinstance(allowed_scope_keys, list | tuple | set | frozenset):
        return True
    return api_key_memory_scope_key(memory_scope, scope_key) in {
        str(scope_key) for scope_key in allowed_scope_keys
    }


def raw_capture_visible_to_reader(
    capture: RawCaptureRecord,
    *,
    ctx: AuthContext,
    accessible_projects: set[str],
) -> bool:
    reader_user_id = getattr(ctx, "user_id", None)
    memory_scope = _capture_memory_scope(capture)
    scope_key = _capture_scope_key(capture, memory_scope)

    if memory_scope == "private" and scope_key != reader_user_id:
        return False

    if not _raw_capture_api_key_scope_allowed(
        ctx=ctx,
        memory_scope=memory_scope,
        scope_key=scope_key,
    ):
        return False

    policy_context = MemoryPolicyContext(
        actor_user_id=reader_user_id,
        organization_id=getattr(ctx, "organization_id", None),
        organization_role=getattr(ctx, "org_role", None),
        memory_space=memory_scope,
        scope_key=scope_key,
        project_id=scope_key if memory_scope == "project" else capture.project_id,
        agent_id=capture.agent_id,
        accessible_projects=accessible_projects,
        accessible_teams=ctx.accessible_teams,
        accessible_delegations=ctx.accessible_delegations,
        source_surface="entities_raw_capture",
    )
    return authorize_memory_read(policy_context=policy_context).allowed


async def authorize_raw_capture_review(
    capture: RawCaptureRecord,
    *,
    ctx: AuthContext,
) -> MemoryPolicyDecision:
    """Whether the reader may move this capture through the review queue.

    A review state decides what recall serves (a reflection candidate joins
    the lexical corpus only once promoted), so it takes the correction rule
    rather than read access.
    """
    writable_projects, maintained_projects = await asyncio.gather(
        list_accessible_project_graph_ids(ctx, required_role=ProjectRole.CONTRIBUTOR),
        list_accessible_project_graph_ids(ctx, required_role=ProjectRole.MAINTAINER),
    )
    memory_scope = _capture_memory_scope(capture)
    return authorize_memory_correction(
        principal_id=getattr(ctx, "user_id", None),
        author_id=_capture_author_id(capture),
        memory_scope=memory_scope,
        scope_key=_capture_scope_key(capture, memory_scope),
        accessible_projects=writable_projects,
        maintained_projects=maintained_projects,
        accessible_teams=ctx.accessible_teams,
        accessible_delegations=ctx.accessible_delegations,
    )


def _entity_project_id(entity: Any) -> str | None:
    return getattr(entity, "project_id", None) or stated_project_id(
        getattr(entity, "metadata", None)
    )


def _entity_type_value(entity: Any) -> str:
    entity_type = getattr(entity, "entity_type", None)
    value = getattr(entity_type, "value", entity_type)
    return str(value or "")


def lightweight_entity_list_kwargs(entity_manager: Any) -> dict[str, bool]:
    if getattr(entity_manager, "supports_lightweight_entity_list", False) is True:
        return {"include_content": False}
    return {}


def entity_read_project_id(entity: Any) -> str | None:
    if _entity_type_value(entity) == EntityType.PROJECT.value:
        entity_id = getattr(entity, "id", None)
        return str(entity_id) if entity_id else None
    return _entity_project_id(entity)


def private_row_narrowing(reader: ReaderScope) -> dict[str, Any]:
    """Which private rows a listing statement can leave out for this reader."""
    if reader.user_id is not None and private_scope_granted_for(
        reader.memory_grants, principal_id=reader.user_id
    ):
        return {"private_memory_owner": reader.user_id}
    return {"exclude_private_memory": True}


def reader_row_narrowing(reader: ReaderScope) -> dict[str, Any]:
    """Which rows a listing statement can leave out for this reader.

    The shared audiences come from the read rule itself, asked about a row that
    carries nothing but that audience, so a statement never leaves out a row
    the rule would have let through.
    """
    memberships = {
        MemoryScope.PROJECT: reader.accessible_projects,
        MemoryScope.TEAM: reader.accessible_teams,
        MemoryScope.DELEGATED: reader.accessible_delegations,
    }
    return {
        **private_row_narrowing(reader),
        "shared_audiences": [
            (scope.value, scope_key)
            for scope, scope_keys in memberships.items()
            for scope_key in sorted(scope_keys or ())
            if reader.can_read(
                types.SimpleNamespace(
                    metadata={"memory_scope": scope.value, "scope_key": scope_key}
                )
            )
        ],
    }


def reader_memory_grants(ctx: AuthContext) -> set[str] | None:
    grants = ctx.api_key_memory_scope_keys
    return set(grants) if grants is not None else None


def reader_user_id(ctx: AuthContext) -> str | None:
    return str(getattr(getattr(ctx, "user", None), "id", None) or "") or None


async def accessible_project_ids_for_read(ctx: AuthContext) -> set[str]:
    accessible_projects = await list_accessible_project_graph_ids(ctx)
    return {str(project_id) for project_id in accessible_projects or set()}


async def resolve_entity_list_project_filter(
    *,
    ctx: AuthContext,
    project_ids: list[str] | None,
) -> tuple[list[str], list[str], bool]:
    unassigned_marker = "__unassigned__"
    requested_project_ids = list(project_ids or [])

    if requested_project_ids:
        real_project_ids = [
            project_id for project_id in requested_project_ids if project_id != unassigned_marker
        ]
        for project_id in real_project_ids:
            await verify_entity_project_access(
                None,
                ctx,
                project_id,
                required_role=ProjectRole.VIEWER,
            )
        return (
            requested_project_ids,
            list(dict.fromkeys(real_project_ids)),
            unassigned_marker in requested_project_ids,
        )

    accessible_projects = await accessible_project_ids_for_read(ctx)
    effective_project_ids = [*sorted(accessible_projects), unassigned_marker]
    return effective_project_ids, sorted(accessible_projects), True


def reader_of(ctx: AuthContext, accessible_projects: set[str]) -> ReaderScope:
    """The caller as a reader of graph rows, with the projects that are open to them."""
    return ReaderScope(
        user_id=reader_user_id(ctx),
        accessible_projects=accessible_projects,
        memory_grants=reader_memory_grants(ctx),
        accessible_teams=frozenset(ctx.accessible_teams),
        accessible_delegations=frozenset(ctx.accessible_delegations),
    )


async def reader_scope(ctx: AuthContext) -> ReaderScope:
    return reader_of(ctx, await accessible_project_ids_for_read(ctx))


def reader_filter(ctx: AuthContext, accessible_projects: set[str]) -> Callable[[Any], bool]:
    """The read rule for graph rows, bound to one caller."""
    scope = reader_of(ctx, accessible_projects)
    return lambda entity: (
        graph_metadata_recallable(getattr(entity, "metadata", None)) and scope.can_read(entity)
    )


async def verify_epic(
    ctx: AuthContext, entity_manager: Any, epic_id: str, project_id: str | None
) -> None:
    """Confirm that a row of ``project_id`` may be filed under an epic.

    An epic the caller couldn't open gets the 404 of a missing one: naming the
    project it lives in would say that it exists. A 400 is for a row the
    caller can open, but that such a row cannot belong to.
    """
    found = await named_entries(
        str(ctx.organization_id), [epic_id], await reader_scope(ctx), entity_manager=entity_manager
    )
    if epic_id not in found:
        raise HTTPException(status_code=404, detail=f"Epic not found: {epic_id}")
    if refusal := epic_refusal(found[epic_id], epic_id, project_id):
        raise HTTPException(status_code=400, detail=refusal)


async def _require_scope_visible[T](
    ctx: AuthContext, entity: T, *, project_id: str | None, missing: HTTPException
) -> tuple[T, set[str]]:
    """The entry, and the projects open to a caller who could open it, its own one among them.

    A shared copy that somebody edited since it was read comes back as it is now.
    """
    organization_id = str(ctx.organization_id)
    accessible_projects = await accessible_project_ids_for_read(ctx)
    if project_id is not None:
        accessible_projects.add(project_id)
    reader = reader_of(ctx, accessible_projects)
    if await rows_for_reader(organization_id, [entity], reader):
        return entity, accessible_projects
    if getattr(entity, "derivation_required", False) is True:
        manager = (await get_entity_graph_runtime(organization_id)).entity_manager
        now = await named_entries(organization_id, [entity.id], reader, entity_manager=manager)
        if now:
            return now[entity.id], accessible_projects
    raise missing


async def require_entity_read_access(
    ctx: AuthContext, entity: Any, *, missing: HTTPException | None = None
) -> tuple[Any, set[str]]:
    """Let only those through who may open a stored entry, and return it with their projects.

    A project that is closed to the caller refuses with 403. Whatever else
    keeps them from the entry answers ``missing``, as an ID that names nothing.
    """
    project_id = entity_read_project_id(entity)
    if project_id is not None:
        await verify_entity_project_access(
            None,
            ctx,
            project_id,
            required_role=ProjectRole.VIEWER,
        )
    return await _require_scope_visible(
        ctx,
        entity,
        project_id=project_id,
        missing=missing or HTTPException(status_code=404, detail=f"Entity not found: {entity.id}"),
    )


async def require_entity_access[T](
    ctx: AuthContext,
    entity: T | None,
    *,
    required_role: ProjectRole,
    missing: HTTPException,
    project_id: str | None = None,
) -> T:
    """The entry that the ID in a request found, once the caller may act on it.

    Every route that changes an entry, puts something on it or makes another
    one wait for it asks this about the ID. An entry that the caller couldn't
    open is ``missing``, like an ID that names nothing. This is asked before
    the role in its project, because a refusal for want of a role would say
    that the entry is there. An entry they could open, but for its project,
    is refused with 403.

    ``project_id`` is for an entry that names no project of its own but
    belongs to one that does, as a note to its task.
    """
    if entity is None:
        raise missing
    entity, _ = await _require_scope_visible(
        ctx, entity, project_id=entity_read_project_id(entity) or project_id, missing=missing
    )
    await verify_entity_project_access(
        None,
        ctx,
        entity_read_project_id(entity) or project_id,
        required_role=required_role,
        # An entry whose project has no record can be opened, but not changed.
        require_existing_project=required_role is not ProjectRole.VIEWER,
        only_reader=graph_row_only_reader(entity),
    )
    return entity


def declared_bulk_relationships(
    source_id: str, related_to: list[str] | None, *, now: datetime
) -> list[Relationship]:
    """Build an entry's edges with the predicates it declared.

    For routes that mint their own edges rather than going through `add()`,
    once `validate_related_to_targets_for_write` has let every target through.
    """
    return [
        Relationship(
            id=(
                f"rel_{source_id}_{declaration.relationship_type.value.lower()}"
                f"_{declaration.target_id}"
            ),
            source_id=source_id,
            target_id=declaration.target_id,
            relationship_type=declaration.relationship_type,
            metadata={
                "created_at": now.isoformat(),
                **({"agent_declared": True} if declaration.declared else {}),
            },
        )
        for declaration in parse_relation_declarations(related_to)
    ]


# Declared scopes a graph write keys to the project the request verified. A
# private row drops the key when it is stamped, and an unscoped row has none.
_PROJECT_KEYED_SCOPES = frozenset({"private", "project"})


async def authorized_graph_scope_key(
    ctx: AuthContext,
    *,
    entity_type: EntityType,
    metadata: Mapping[str, Any] | None,
    verified_project_id: str | None,
    surface: str,
    request: Request | None = None,
) -> str | None:
    """The scope key a graph write is stamped with, once its audience passes.

    What a row gets for a scope is settled first, so a write that names no
    audience is held to the same rule as one that says private.

    Unscoped, private and project writes key to the project the request
    already verified, so a payload never addresses a row at a project its
    writer has not proved access to. A project write that names another project
    as its key is refused, because keying it to the verified one would show the
    row to readers its writer did not choose. An API key bound to memory spaces
    proves the space too, because the project check knows nothing of those.
    Every other scope names its own audience: it is authorized exactly as
    ``POST /memory/raw`` authorizes it, and the key it names is stamped only
    after that passes. A refused scope raises before anything is written.
    """
    fields = metadata or {}
    scope = written_memory_scope(fields, entity_type=entity_type)
    scope_key = fields.get("scope_key")
    project_keyed = isinstance(scope, str) and scope in _PROJECT_KEYED_SCOPES
    if scope is None or project_keyed:
        memory_auth.refuse_project_scope_key_mismatch(
            memory_scope=scope, scope_key=scope_key, project_id=verified_project_id
        )
        if scope is None or ctx.api_key_memory_scope_keys is None:
            return verified_project_id
        scope_key = verified_project_id if scope == "project" else None
    decision = await memory_auth.authorize_memory_policy(
        ctx=ctx,
        action=MemoryPolicyAction.WRITE,
        memory_scope=str(scope),
        scope_key=str(scope_key) if scope_key not in (None, "") else None,
        surface=surface,
        request=request,
        project_id=verified_project_id,
    )
    return verified_project_id if project_keyed else decision.scope_key


def correction_grants(ctx: AuthContext) -> ProjectGrants:
    """How to load the projects that decide what the caller may correct."""

    async def load() -> tuple[set[str], set[str]]:
        return (
            await memory_auth.writable_projects_for_memory(ctx=ctx),
            await memory_auth.maintained_projects_for_memory(ctx=ctx),
        )

    return load


async def validate_related_to_targets_for_write(
    *,
    ctx: AuthContext,
    organization_id: str,
    entity_manager: Any,
    related_to: list[str] | None,
    scope: ReaderScope,
) -> None:
    """Resolve every link target and refuse the ones this caller couldn't open.

    A target the caller couldn't open answers exactly like a target that does
    not exist: same status, same message. Distinguishing them turns the link
    parameter into an existence oracle over other principals' private
    memories, since ids are guessable and a 404 would confirm absence.

    Opening a row is the whole requirement for a link, because naming an entity
    as an edge target does not change it. Replacing one takes it out of recall,
    so that needs the right to correct it.
    """
    try:
        await validate_relationship_targets(
            organization_id=organization_id,
            entity_manager=entity_manager,
            related_to=related_to,
            reader=scope,
            projects=correction_grants(ctx),
            ctx=ctx,
        )
    except RelatedTargetNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ReplacementRefusedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


def _entity_matches_project_filter(
    entity: Any,
    *,
    project_ids: list[str] | None,
    real_project_ids: list[str],
    has_unassigned: bool,
) -> bool:
    if not project_ids:
        return True

    entity_project = entity_read_project_id(entity)
    if entity_project:
        if real_project_ids and entity_project not in real_project_ids:
            return False
        return not (has_unassigned and not real_project_ids)
    return bool(has_unassigned)


def entity_matches_list_filters(
    entity: Any,
    *,
    project_ids: list[str] | None,
    real_project_ids: list[str],
    has_unassigned: bool,
    reader: ReaderScope,
    language: str | None,
    category: str | None,
    search: str | None,
) -> bool:
    if entity_is_archived(entity):
        return False

    if not _entity_matches_project_filter(
        entity,
        project_ids=project_ids,
        real_project_ids=real_project_ids,
        has_unassigned=has_unassigned,
    ):
        return False

    if not reader.may_open(entity):
        return False

    if language:
        entity_langs = getattr(entity, "languages", []) or []
        if language.lower() not in [lang.lower() for lang in entity_langs]:
            return False

    if category:
        metadata = getattr(entity, "metadata", {}) or {}
        entity_cat = getattr(entity, "category", None) or metadata.get("category") or ""
        if category.lower() not in entity_cat.lower():
            return False

    if search:
        search_lower = search.lower()
        name = (getattr(entity, "name", "") or "").lower()
        description = (getattr(entity, "description", "") or "").lower()
        if search_lower not in name and search_lower not in description:
            return False

    return True
