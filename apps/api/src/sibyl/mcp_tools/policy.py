"""Memory authorization and relationship validation for MCP tools."""

import re
from collections.abc import Iterable, Mapping
from dataclasses import replace
from functools import partial
from typing import Any

import structlog

import sibyl.mcp_tools.context as mcp_context
from sibyl.auth import authorization
from sibyl.auth.api_key_common import api_key_memory_scope_key
from sibyl.auth.context import AuthContext
from sibyl.auth.memory_targets import validate_relationship_targets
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
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.graph_read_availability import named_entries
from sibyl_core.services.graph_visibility import ReaderScope
from sibyl_core.services.surreal_content import MemoryScope

log = structlog.get_logger()

RAW_MEMORY_PREFIX = "raw_memory:"
_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)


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


def _bound(values: Iterable[str] | None) -> frozenset[str] | None:
    return None if values is None else frozenset(values)


def rest_context(ctx: mcp_context.McpContext) -> AuthContext | None:
    """The caller as the rules of REST know them, with what their key is bound to."""
    if ctx.authority is None:
        return None
    return replace(
        ctx.authority,
        api_key_id=ctx.api_key_id,
        api_key_project_ids=_bound(ctx.api_key_project_ids),
        api_key_memory_space_ids=_bound(ctx.api_key_memory_space_ids),
        api_key_memory_scope_keys=_bound(ctx.api_key_memory_scope_keys),
    )


async def may_change_row(ctx: mcp_context.McpContext, row: Entity) -> bool:
    """Whether the caller may save over a row, by the rule that REST applies."""
    caller = rest_context(ctx)
    return caller is not None and await authorization.may_change_row(caller, row)


async def authorize_save(
    ctx: mcp_context.McpContext,
    *,
    title: str,
    entity_type: str,
    category: str | None,
    metadata: Mapping[str, Any] | None,
    project: str | None,
    accessible_projects: set[str] | None,
    surface: str,
    memory_scope: str | None = None,
) -> tuple[DefaultWriteScope, MemoryPolicyDecision, Entity | None]:
    """Authorize a save, and say which scope it lands in and which entry it edits.

    A save that names no scope gets that of the entry it edits, or the default
    for a new one. A scope that the caller names is authorized as it is, and
    may not be narrower than that of the entry.

    Raises SharedEntryError when the title belongs to an entry that others
    read and the save would be private, whether named so or by default.
    """
    from sibyl_core.tools.add import refuse_narrower_scope, scope_of_save

    asked = await resolve_capture_scope(ctx, project=project, memory_scope=memory_scope)
    decision = await authorize_memory_request(
        ctx=ctx,
        write=True,
        memory_scope=asked.memory_scope.value,
        scope_key=asked.scope_key,
        surface=surface,
    )
    row = await _row_a_save_edits(
        ctx,
        title=title,
        entity_type=entity_type,
        category=category,
        metadata=metadata,
        project=project,
        accessible_projects=accessible_projects,
    )
    if memory_scope is None:
        return scope_of_save(row, asked, project=project), decision, row
    refuse_narrower_scope(
        row, memory_scope=memory_scope, scope_key=asked.scope_key, project=project
    )
    return asked, decision, row


async def _row_a_save_edits(
    ctx: mcp_context.McpContext,
    *,
    title: str,
    entity_type: str,
    category: str | None,
    metadata: Mapping[str, Any] | None,
    project: str | None,
    accessible_projects: set[str] | None,
) -> Entity | None:
    """The entry that the caller's save would edit under this title, if there is one."""
    from sibyl_core.services.graph import get_surreal_graph_runtime
    from sibyl_core.tools.add import row_a_save_edits
    from sibyl_core.tools.helpers import row_reader

    grants = ctx.api_key_memory_scope_keys
    return await row_a_save_edits(
        await get_surreal_graph_runtime(ctx.org_id),
        organization_id=ctx.org_id,
        title=title,
        entity_type=entity_type,
        category=category,
        metadata=metadata,
        project=project,
        principal_id=ctx.user_id,
        reader=row_reader(
            principal_id=ctx.user_id,
            accessible_projects=accessible_projects,
            allowed_memory_scope_keys=set(grants) if grants is not None else None,
            accessible_teams=set(ctx.accessible_teams),
            accessible_delegations=set(ctx.accessible_delegations),
            surface="add",
        ),
        may_change=partial(may_change_row, ctx),
    )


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


async def resolve_capture_scope(
    ctx: mcp_context.McpContext, *, project: str | None, memory_scope: str | None
) -> DefaultWriteScope:
    """The scope that a capture's caller names, or else its default."""
    if memory_scope is None:
        return await resolve_capture_default_scope(ctx, project=project)
    key = project if memory_scope == MemoryScope.PROJECT.value else None
    return DefaultWriteScope(MemoryScope(memory_scope), key, "named_by_caller")


async def resolve_capture_default_scope(
    ctx: mcp_context.McpContext, *, project: str | None
) -> DefaultWriteScope:
    """The scope an MCP capture lands in when its caller names none."""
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
    links = append_unique_ids(await entry_ids(ctx, related_to or []), task_ids)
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


def reader_of(ctx: mcp_context.McpContext, accessible_projects: set[str] | None) -> ReaderScope:
    """The caller as a reader of graph rows, with the projects that are open to them."""
    grants = ctx.api_key_memory_scope_keys
    return ReaderScope(
        user_id=ctx.user_id,
        accessible_projects=accessible_projects,
        memory_grants=frozenset(grants) if grants is not None else None,
        accessible_teams=frozenset(ctx.accessible_teams),
        accessible_delegations=frozenset(ctx.accessible_delegations),
    )


async def entries_for_caller(
    ctx: mcp_context.McpContext, entity_ids: Iterable[str]
) -> dict[str, Any]:
    """The entries that a call names, as far as its caller could open them.

    Every tool that takes the ID of an entry asks this about it, as every
    route does. One that is missing here gets the same refusal whether it
    exists or not.
    """
    from sibyl_core.services.graph import get_surreal_graph_runtime

    runtime = await get_surreal_graph_runtime(ctx.org_id)
    return await named_entries(
        ctx.org_id,
        entity_ids,
        reader_of(ctx, await mcp_context.get_accessible_projects(ctx)),
        entity_manager=runtime.entity_manager,
    )


def may_name_a_memory(named: str) -> bool:
    """Whether an ID has a form that memories have, which says nothing about one existing."""
    return named.startswith(RAW_MEMORY_PREFIX) or _UUID.fullmatch(named.strip()) is not None


def raw_memory_id(named: str) -> str:
    """A memory's own ID, from the form that `context` and `search` give it."""
    return named.strip().removeprefix(RAW_MEMORY_PREFIX)


async def entry_ids(ctx: mcp_context.McpContext, named: Iterable[str]) -> list[str]:
    """The IDs in `named`, with the entry's own ID in place of a memory's.

    `context` and `search` name a memory `raw_memory:<id>` when its saved text
    is what they found, `remember` returns the ID without the prefix, and the
    graph knows it by the ID of its entry. What stands in front, such as
    `supports:`, stays. An ID stays as it is when the caller could open no entry
    for it, so that it is refused under the name that the caller gave it, like
    one that names nothing.
    """
    from sibyl_core.services.graph import get_surreal_graph_runtime
    from sibyl_core.services.memory_lineage import entry_ids_of_memory

    resolved = []
    for value in named:
        head, prefix, memory_id = str(value).partition(RAW_MEMORY_PREFIX)
        if not prefix:
            relation, colon, memory_id = str(value).rpartition(":")
            head = relation + colon
        memory_id = memory_id.strip()
        # A task made over REST has a bare UUID too. No memory goes by that one,
        # so it stays as it is.
        if not memory_id or not (prefix or _UUID.fullmatch(memory_id)):
            resolved.append(value)
            continue
        candidates = await entry_ids_of_memory(
            await get_surreal_graph_runtime(ctx.org_id),
            organization_id=ctx.org_id,
            raw_memory_id=memory_id,
        )
        entries = list(await entries_for_caller(ctx, candidates))
        resolved.append(f"{head}{entries[0]}" if len(entries) == 1 else value)
    return resolved


async def validate_named_work(
    *,
    ctx: mcp_context.McpContext,
    metadata: Mapping[str, Any],
    depends_on: list[str] | None,
    project: str | None,
) -> None:
    """Refuse a task whose epic, parent or other tasks its caller couldn't open.

    An epic also has to be one that a row of the project can belong to. A parent
    can be an epic as well.
    """
    from sibyl.services.work_item_workflow import epic_refusal

    epic_id = str(metadata.get("epic_id") or "")
    parent_id = str(metadata.get("parent_task_id") or "")
    tasks = [(task_id, {EntityType.TASK}) for task_id in depends_on or ()]
    tasks.append((parent_id, {EntityType.TASK, EntityType.EPIC}))
    found = await entries_for_caller(ctx, filter(None, [epic_id, *(task[0] for task in tasks)]))
    if epic_id and epic_id not in found:
        raise ToolRefusedError(f"Epic not found: {epic_id}")
    if epic_id and (refusal := epic_refusal(found[epic_id], epic_id, project)):
        raise ToolRefusedError(refusal)
    for task_id, kinds in tasks:
        if task_id and (task_id not in found or found[task_id].entity_type not in kinds):
            raise ToolRefusedError(f"Task not found: {task_id}")


async def validate_relationship_targets_for_caller(
    *,
    ctx: mcp_context.McpContext,
    related_to: list[str] | None,
    accessible_projects: set[str] | None,
) -> None:
    if not related_to:
        return
    from sibyl_core.services.graph import get_surreal_graph_runtime

    async def correction_grants() -> tuple[set[str], set[str]]:
        return (
            await mcp_context.get_writable_projects(ctx),
            await mcp_context.get_maintained_projects(ctx),
        )

    runtime = await get_surreal_graph_runtime(ctx.org_id)
    await validate_relationship_targets(
        organization_id=ctx.org_id,
        entity_manager=runtime.entity_manager,
        related_to=related_to,
        reader=reader_of(ctx, accessible_projects),
        projects=correction_grants,
        ctx=rest_context(ctx),
    )
