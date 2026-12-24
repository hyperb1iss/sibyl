"""Memory authorization and relationship validation for MCP tools."""

from dataclasses import replace
from functools import partial

import structlog

import sibyl.mcp_tools.context as mcp_context
from sibyl.auth import authorization
from sibyl.auth.api_key_common import api_key_memory_scope_key
from sibyl.auth.memory_targets import (
    RelationshipReaderScope,
    relationship_target_visible,
    validate_relationship_targets,
)
from sibyl.mcp_tools.contracts import ToolRefusedError
from sibyl.persistence.auth_runtime import get_project_default_memory_scope
from sibyl_core.auth.memory_policy import (
    DefaultWriteScope,
    MemoryPolicyAction,
    MemoryPolicyDecision,
    authorize_memory_read,
    authorize_memory_write,
    resolve_default_write_scope,
)
from sibyl_core.errors import EntityNotFoundError
from sibyl_core.models.entities import Entity
from sibyl_core.services.surreal_content import MemoryScope

log = structlog.get_logger()


def log_policy_decision(
    *,
    ctx: mcp_context.McpContext,
    decision: MemoryPolicyDecision,
    surface: str,
) -> None:
    log.info(
        "mcp_memory_policy_decision",
        action=decision.action.value,
        allowed=decision.allowed,
        memory_scope=decision.memory_scope.value,
        organization_id=ctx.org_id,
        policy_reason=decision.reason,
        principal_id=ctx.user_id,
        scope_key=decision.scope_key,
        surface=surface,
    )


def memory_scope_allowed(
    ctx: mcp_context.McpContext, *, memory_scope: str, scope_key: str | None
) -> bool:
    allowed = ctx.api_key_memory_scope_keys
    if allowed is None:
        return True
    effective_scope_key = ctx.user_id if memory_scope == MemoryScope.PRIVATE.value else scope_key
    return api_key_memory_scope_key(memory_scope, effective_scope_key) in set(allowed)


async def may_change_row(ctx: mcp_context.McpContext, row: Entity) -> bool:
    """Whether the caller may save over a row, by the rule that REST applies."""
    if ctx.authority is None:
        return False
    bound = ctx.api_key_project_ids
    key_projects = frozenset(bound) if bound is not None else None
    return await authorization.may_change_row(
        replace(ctx.authority, api_key_project_ids=key_projects), row
    )


async def authorize_save(
    ctx: mcp_context.McpContext,
    *,
    title: str,
    entity_type: str,
    category: str | None,
    project: str | None,
    accessible_projects: set[str] | None,
    surface: str,
) -> tuple[DefaultWriteScope, MemoryPolicyDecision]:
    """Authorize a save that names no scope, and say which one it lands in.

    Raises SharedEntryError when it was to be private and its title belongs to
    a shared entry, since nobody chose to show its text to others.
    """
    default = await resolve_capture_default_scope(ctx, project=project)
    decision = await authorize_memory_request(
        ctx=ctx,
        write=True,
        memory_scope=default.memory_scope.value,
        scope_key=default.scope_key,
        surface=surface,
    )
    landed = await _scope_of_save(
        ctx,
        default,
        title=title,
        entity_type=entity_type,
        category=category,
        project=project,
        accessible_projects=accessible_projects,
    )
    return landed, decision


async def _scope_of_save(
    ctx: mcp_context.McpContext,
    default: DefaultWriteScope,
    *,
    title: str,
    entity_type: str,
    category: str | None,
    project: str | None,
    accessible_projects: set[str] | None,
) -> DefaultWriteScope:
    """The scope a save lands in: that of the entry it edits, or the default for a new one.

    MCP tools take no scope argument, so none of their saves changes who reads
    an entry.
    """
    from sibyl_core.services.graph import get_surreal_graph_runtime
    from sibyl_core.tools.add import refuse_narrower_scope, row_a_save_edits, stored_scope
    from sibyl_core.tools.helpers import memory_scope_guard

    grants = ctx.api_key_memory_scope_keys
    row = await row_a_save_edits(
        (await get_surreal_graph_runtime(ctx.org_id)).entity_manager,
        title=title,
        entity_type=entity_type,
        category=category,
        project=project,
        principal_id=ctx.user_id,
        can_read=memory_scope_guard(
            principal_id=ctx.user_id,
            accessible_projects=accessible_projects,
            allowed_memory_scope_keys=set(grants) if grants is not None else None,
            accessible_teams=set(ctx.accessible_teams),
            accessible_delegations=set(ctx.accessible_delegations),
            surface="add",
        ),
        may_change=partial(may_change_row, ctx),
    )
    if row is None:
        return default
    if default.memory_scope is MemoryScope.PRIVATE:
        refuse_narrower_scope(row, memory_scope="private", scope_key=None, project=project)
    scope, scope_key = stored_scope(row)
    if scope is None:  # The project is its audience, or the writer outside of one.
        scope, scope_key = ("project", project) if project else ("private", None)
    return DefaultWriteScope(MemoryScope(scope), scope_key, "stored_entry_keeps_scope")


def context_pack_scope_allowed(
    ctx: mcp_context.McpContext,
    *,
    project: str | None,
    accessible_projects: set[str] | None,
) -> bool:
    if project:
        return memory_scope_allowed(ctx, memory_scope=MemoryScope.PROJECT.value, scope_key=project)
    allowed = ctx.api_key_memory_scope_keys
    if allowed is None:
        return True
    allowed_keys = set(allowed)
    if memory_scope_allowed(ctx, memory_scope=MemoryScope.PRIVATE.value, scope_key=None):
        return True
    if any(
        memory_scope_allowed(ctx, memory_scope=scope.value, scope_key=key)
        for scope, keys in (
            (MemoryScope.TEAM, ctx.accessible_teams),
            (MemoryScope.DELEGATED, ctx.accessible_delegations),
        )
        for key in keys
    ):
        return True
    if accessible_projects is None:
        return False
    return any(
        api_key_memory_scope_key(MemoryScope.PROJECT.value, project_id) in allowed_keys
        for project_id in accessible_projects
    )


def deny_api_key_memory_scope(
    *,
    ctx: mcp_context.McpContext,
    action: MemoryPolicyAction,
    memory_scope: str,
    scope_key: str | None,
    surface: str,
) -> None:
    try:
        normalized_scope = MemoryScope(memory_scope)
    except ValueError:
        normalized_scope = MemoryScope.PRIVATE
    decision = MemoryPolicyDecision(
        action=action,
        allowed=False,
        reason="api_key_memory_space_denied",
        memory_scope=normalized_scope,
        scope_key=scope_key,
    )
    log_policy_decision(ctx=ctx, decision=decision, surface=surface)
    raise ToolRefusedError(decision.reason)


async def resolve_capture_default_scope(
    ctx: mcp_context.McpContext, *, project: str | None
) -> DefaultWriteScope:
    """The scope an MCP capture lands in; MCP tools take no scope argument."""
    if not project:
        return resolve_default_write_scope(
            project_id=None,
            project_default=None,
            writable_projects=None,
            project_scope_granted=False,
        )
    project_default = await get_project_default_memory_scope(
        organization_id=ctx.org_id,
        graph_project_id=project,
    )
    private_granted = memory_scope_allowed(
        ctx, memory_scope=MemoryScope.PRIVATE.value, scope_key=None
    )
    writable = (
        await mcp_context.get_writable_projects(ctx)
        if project_default is MemoryScope.PROJECT or not private_granted
        else None
    )
    return resolve_default_write_scope(
        project_id=project,
        project_default=project_default,
        writable_projects=writable,
        project_scope_granted=memory_scope_allowed(
            ctx, memory_scope=MemoryScope.PROJECT.value, scope_key=project
        ),
        private_scope_granted=private_granted,
    )


async def authorize_memory_request(
    *,
    ctx: mcp_context.McpContext,
    memory_scope: str,
    scope_key: str | None,
    surface: str,
    write: bool,
    accessible_teams: set[str] | None = None,
) -> MemoryPolicyDecision:
    action = MemoryPolicyAction.WRITE if write else MemoryPolicyAction.READ
    projects = None
    if memory_scope == "project":
        projects = (
            await mcp_context.get_writable_projects(ctx)
            if write
            else await mcp_context.get_accessible_projects(ctx)
        )
    policy_context = ctx.to_memory_policy_context(
        memory_space=memory_scope,
        scope_key=scope_key,
        project_id=scope_key,
        accessible_projects=projects,
        accessible_teams=accessible_teams,
        source_surface=surface,
    )
    authorize = authorize_memory_write if write else authorize_memory_read
    decision = authorize(policy_context=policy_context)
    log_policy_decision(ctx=ctx, decision=decision, surface=surface)
    if not decision.allowed:
        if write and memory_scope == "project" and decision.reason == "unverified_membership":
            raise ToolRefusedError(
                "unverified_membership: project writes require contributor access; "
                "ask a project owner or organization admin to grant it. "
                "API-key project restrictions also apply."
            )
        raise ToolRefusedError(decision.reason)
    if not memory_scope_allowed(ctx, memory_scope=memory_scope, scope_key=scope_key):
        deny_api_key_memory_scope(
            ctx=ctx,
            action=action,
            memory_scope=memory_scope,
            scope_key=scope_key,
            surface=surface,
        )
    return decision


def append_unique_ids(existing: list[str] | None, additions: list[str] | None) -> list[str] | None:
    links = list(existing or [])
    seen = set(links)
    for item in additions or []:
        if item not in seen:
            links.append(item)
            seen.add(item)
    return links or None


async def resolve_capture_links(
    *,
    ctx: mcp_context.McpContext,
    project: str | None,
    related_to: list[str] | None,
    task_ids: list[str] | None,
    active_task: bool,
    accessible_projects: set[str] | None,
) -> list[str] | None:
    links = append_unique_ids(related_to, task_ids)
    if not active_task or not project:
        return links

    from sibyl_core.tools.core import explore

    try:
        response = await explore(
            mode="list",
            types=["task"],
            project=project,
            status="doing",
            limit=2,
            organization_id=ctx.org_id,
            principal_id=ctx.user_id,
            accessible_projects=accessible_projects,
            allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
        )
    except Exception as exc:
        log.warning("mcp_active_task_lookup_failed", project=project, error=str(exc))
        return links

    # Rows this caller can't open shorten the answer, so one task is the only
    # one in progress when nothing follows it.
    entities = getattr(response, "entities", [])
    if len(entities) != 1 or getattr(response, "has_more", False):
        return links

    task_id = getattr(entities[0], "id", None)
    if not task_id:
        return links

    return append_unique_ids(links, [str(task_id)])


async def validate_task_epic(
    *, ctx: mcp_context.McpContext, epic_id: str, project: str | None
) -> None:
    """Refuse a task whose epic is missing or belongs to another project.

    An epic the caller may not read is answered as a missing one.
    """
    from sibyl.services.work_item_workflow import epic_refusal
    from sibyl_core.services.graph import get_surreal_graph_runtime

    runtime = await get_surreal_graph_runtime(ctx.org_id)
    try:
        epic = await runtime.entity_manager.get(epic_id)
    except (EntityNotFoundError, KeyError):
        epic = None
    scope = RelationshipReaderScope.from_values(
        user_id=ctx.user_id,
        accessible_projects=await mcp_context.get_accessible_projects(ctx),
        memory_grants=ctx.api_key_memory_scope_keys,
        accessible_teams=ctx.accessible_teams,
        accessible_delegations=ctx.accessible_delegations,
    )
    if epic is None or not relationship_target_visible(epic, scope=scope):
        raise ToolRefusedError(f"Epic not found: {epic_id}")
    if refusal := epic_refusal(epic, epic_id, project):
        raise ToolRefusedError(refusal)


async def validate_relationship_targets_for_caller(
    *,
    ctx: mcp_context.McpContext,
    related_to: list[str] | None,
    accessible_projects: set[str] | None,
) -> None:
    if not related_to:
        return
    from sibyl_core.services.graph import get_surreal_graph_runtime

    runtime = await get_surreal_graph_runtime(ctx.org_id)
    await validate_relationship_targets(
        entity_manager=runtime.entity_manager,
        related_to=related_to,
        scope=RelationshipReaderScope.from_values(
            user_id=ctx.user_id,
            accessible_projects=accessible_projects,
            memory_grants=ctx.api_key_memory_scope_keys,
            accessible_teams=ctx.accessible_teams,
            accessible_delegations=ctx.accessible_delegations,
        ),
    )
