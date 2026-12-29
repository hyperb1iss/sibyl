"""Knowledge graph management MCP tools."""

from copy import deepcopy
from types import SimpleNamespace
from typing import Annotated, Any, cast
from uuid import UUID

import structlog
from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

import sibyl.mcp_tools.context as mcp_context
import sibyl.mcp_tools.idempotency as mcp_idempotency
import sibyl.mcp_tools.messages as mcp_messages
import sibyl.mcp_tools.policy as mcp_policy
from sibyl.api.idempotency import (
    complete_idempotency_record,
    idempotency_record_pending,
    idempotency_request_hash,
    reserve_idempotency_record,
    store_request_claim,
)
from sibyl.api.routes.task_notices import assigned_channels, assignment_warnings
from sibyl.auth.authorization import ProjectAuthorizationError
from sibyl.mcp_tools import serialization
from sibyl.mcp_tools.completion import uninterruptible
from sibyl.mcp_tools.contracts import ToolRefusedError
from sibyl.persistence.auth_runtime import (
    log_memory_audit_event,
    resolve_accessible_team_scope_keys,
    resolve_auth_context,
    verify_entity_project_access,
)
from sibyl.persistence.content_common import ApiIdempotencyRecord
from sibyl.services.memory_correction_disclosure import filter_correction_disclosure
from sibyl.services.work_item_workflow import WorkItemAction
from sibyl_core.auth import ProjectRole
from sibyl_core.auth.memory_policy import MemoryPolicyDecision
from sibyl_core.errors import EntityNotFoundError
from sibyl_core.models.entities import EntityType
from sibyl_core.services.graph_visibility import graph_row_only_reader
from sibyl_core.services.memory_correction import NOTHING_TO_RESTORE_REASON
from sibyl_core.services.memory_policy import _authorize_share_source_read
from sibyl_core.services.surreal_content import (
    MemoryScope,
    get_raw_memory,
    get_raw_memory_by_source_id,
)

log = structlog.get_logger()

MCP_ENTITY_PROJECT_POLICY_ACTIONS = {
    "add_note",
    "archive_epic",
    "archive_task",
    "assign_task",
    "block_task",
    "complete_epic",
    "complete_task",
    "estimate",
    "start_epic",
    "start_task",
    "submit_review",
    "suggest",
    "unassign_task",
    "unblock_task",
    "update_epic",
    "update_task",
}
MCP_PROJECT_ID_POLICY_ACTIONS = {"detect_cycles", "prioritize"}
# A crawl source belongs to the organization, and every project reads its pages.
MCP_SOURCE_CHANGE_ACTIONS = {"crawl", "link_graph", "refresh", "sync"}


def _target_not_found(entity_id: str) -> ToolRefusedError:
    """The one answer for an entry that is missing and for one the caller may not read.

    Any other refusal would tell the caller that the entry exists.
    """
    return ToolRefusedError(f"Entity not found: {entity_id}")


async def _readable_target(ctx: mcp_context.McpContext, entity_id: str) -> Any:
    """The row a manage action names, once the caller is known to be able to open it.

    The rule is the one every read tool applies, and it runs before any write
    check, whose refusal would tell the caller about a row it cannot see.
    """
    found = await mcp_policy.entries_for_caller(ctx, [entity_id])
    if entity_id not in found:
        raise _target_not_found(entity_id)
    return found[entity_id]


def _write_scope(entity: Any) -> tuple[str, str | None]:
    """The scope a manage action needs to write: the row's project, or its own scope.

    A row with one reader answers to that person wherever it lives. Any other
    row in a project is changed by that project's contributors, as it is over
    REST.
    """
    from sibyl_core.tools.helpers import _project_id_for_policy

    if graph_row_only_reader(entity) is not None:
        return MemoryScope.PRIVATE.value, None
    memory_scope = str(entity.metadata.get("memory_scope") or "")
    project_id = _project_id_for_policy(entity)
    if memory_scope and not project_id:
        return memory_scope, entity.metadata.get("scope_key")
    return MemoryScope.PROJECT.value, project_id


async def _require_project_write(
    ctx: mcp_context.McpContext, project_id: str | None, *, only_reader: str | None = None
) -> None:
    """Hold the caller to the rule REST applies, before treating visibility as write authority."""
    if ctx.api_key_project_ids is not None and project_id not in ctx.api_key_project_ids:
        raise ToolRefusedError("project_write_not_allowed")
    auth_ctx = await resolve_auth_context(
        claims={"sub": ctx.user_id, "org": ctx.org_id, "scopes": list(ctx.scopes or [])}
    )
    try:
        await verify_entity_project_access(
            ctx=auth_ctx,
            entity_project_id=project_id,
            required_role=ProjectRole.CONTRIBUTOR,
            require_existing_project=True,
            only_reader=only_reader,
        )
    except ProjectAuthorizationError as exc:
        raise ToolRefusedError("project_write_not_allowed") from exc


async def _authorize_mcp_manage_action(
    *,
    ctx: mcp_context.McpContext,
    action: str,
    entity_id: str | None,
) -> MemoryPolicyDecision | None:
    from sibyl_core.tools.helpers import _project_id_for_policy
    from sibyl_core.tools.manage import ANALYSIS_ACTIONS

    normalized_action = action.lower().strip()
    write = normalized_action not in ANALYSIS_ACTIONS
    if normalized_action == "correct_memory":
        if not entity_id:
            return None
        memory = await get_raw_memory(
            organization_id=ctx.org_id,
            memory_id=entity_id,
        )
        if memory is None:
            memory = await get_raw_memory_by_source_id(
                organization_id=ctx.org_id,
                source_id=entity_id,
            )
        if memory is None:
            raise _target_not_found(entity_id)
        accessible_teams = (
            await resolve_accessible_team_scope_keys(
                user_id=ctx.user_id,
                org_id=ctx.org_id,
                scopes=ctx.scopes,
            )
            if memory.memory_scope is MemoryScope.TEAM and ctx.user_id
            else None
        )
        if not _authorize_share_source_read(
            memory=memory,
            principal_id=ctx.user_id,
            accessible_projects=await mcp_context.get_accessible_projects(ctx),
            accessible_teams=accessible_teams,
            accessible_delegations=ctx.accessible_delegations,
            allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
        ).allowed:
            raise _target_not_found(entity_id)
        if memory.memory_scope is MemoryScope.PROJECT and memory.scope_key:
            await _require_project_write(ctx, memory.scope_key)
        return await mcp_policy.authorize_memory_request(
            ctx=ctx,
            write=write,
            memory_scope=memory.memory_scope.value,
            scope_key=memory.scope_key,
            surface="mcp_manage_correct_memory",
            accessible_teams=accessible_teams,
        )
    if normalized_action in MCP_SOURCE_CHANGE_ACTIONS:
        mcp_context.refuse_bound_key(ctx, "Changing documentation sources")
    if normalized_action in MCP_PROJECT_ID_POLICY_ACTIONS:
        memory_scope, scope_key = MemoryScope.PROJECT.value, entity_id
    elif normalized_action in MCP_ENTITY_PROJECT_POLICY_ACTIONS:
        if not entity_id:
            return None
        target = await _readable_target(ctx, entity_id)
        # Any contributor may change a task, but not a memory that somebody else
        # wrote. Epic actions look at the kind themselves, and epics have notes.
        kinds = {EntityType.TASK}
        if normalized_action == "add_note":
            kinds.add(EntityType.EPIC)
        if not normalized_action.endswith("_epic") and target.entity_type not in kinds:
            raise ToolRefusedError(f"Entity is not a task: {entity_id}")
        memory_scope, scope_key = _write_scope(target)
        only_reader = graph_row_only_reader(target)
        if write and only_reader is not None:
            await _require_project_write(
                ctx, _project_id_for_policy(target), only_reader=only_reader
            )
    else:
        return None

    return await mcp_policy.authorize_memory_request(
        ctx=ctx,
        write=write,
        memory_scope=memory_scope,
        scope_key=scope_key,
        surface="mcp_manage",
    )


# MCP transition action -> the unified work-item action. Routing these through
# the shared apps/api workflow service is what gives the MCP path the entity
# lock, WebSocket broadcast, and project-activity bump that REST already had and
# the old core manage() body silently skipped (audit H8).
_MCP_WORKFLOW_TRANSITIONS: dict[str, WorkItemAction] = {
    "start_task": WorkItemAction.START_TASK,
    "block_task": WorkItemAction.BLOCK_TASK,
    "unblock_task": WorkItemAction.UNBLOCK_TASK,
    "submit_review": WorkItemAction.SUBMIT_REVIEW,
    "complete_task": WorkItemAction.COMPLETE_TASK,
    "archive_task": WorkItemAction.ARCHIVE_TASK,
    "start_epic": WorkItemAction.START_EPIC,
    "complete_epic": WorkItemAction.COMPLETE_EPIC,
    "archive_epic": WorkItemAction.ARCHIVE_EPIC,
}


def _mcp_transition_message(action: str, *, learnings: str | None, reason: str | None) -> str:
    """Mirror core manage()'s per-action success message for MCP clients."""
    if action == "start_task":
        return "Task started"
    if action == "block_task":
        return f"Task blocked: {reason or 'No reason provided'}"
    if action == "unblock_task":
        return "Task unblocked, resuming work"
    if action == "submit_review":
        return "Task submitted for review"
    if action == "complete_task":
        return "Task completed" + (" with learnings captured" if learnings else "")
    if action == "archive_task":
        return "Task archived"
    if action == "start_epic":
        return "Epic started"
    if action == "complete_epic":
        return "Epic completed" + (" with learnings captured" if learnings else "")
    # archive_epic
    return "Epic archived" + (f": {reason}" if reason else "")


async def _manage_workflow_transition(
    *,
    ctx: mcp_context.McpContext,
    action: str,
    work_item_action: WorkItemAction,
    entity_id: str | None,
    data: dict[str, Any],
    policy_decision: MemoryPolicyDecision | None,
    request: object = None,
) -> dict[str, Any]:
    """Run an MCP task/epic transition through the shared workflow service.

    The lock, broadcast, and project-activity bump come from the service by
    construction. The response is shaped like core manage()'s ManageResponse so
    MCP clients see no change.
    """
    from sibyl.locks import LockAcquisitionError
    from sibyl.services.work_item_workflow import (
        EPIC_TRANSITIONS,
        transition_once,
        transition_work_item,
    )
    from sibyl_core.errors import InvalidTransitionError, RevisionConflictError

    def _response(
        *,
        success: bool,
        message: str,
        action_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "success": success,
            "action": action,
            "entity_id": entity_id,
            "message": message,
            "data": action_data or {},
        }
        if policy_decision is not None:
            payload["policy_reason"] = policy_decision.reason
        return payload

    if not entity_id:
        suffix = "epic actions" if work_item_action in EPIC_TRANSITIONS else "task actions"
        return _response(success=False, message=f"entity_id required for {suffix}")

    entity: Any | None = None
    if work_item_action in EPIC_TRANSITIONS:
        from sibyl_core.services.graph import get_surreal_graph_runtime

        runtime = await get_surreal_graph_runtime(ctx.org_id)
        try:
            entity = await runtime.entity_manager.get(entity_id)
        except (EntityNotFoundError, KeyError):
            entity = None
        if not entity:
            return _response(success=False, message=f"Epic not found: {entity_id}")
        if entity.entity_type != EntityType.EPIC:
            return _response(success=False, message=f"Entity is not an epic: {entity_id}")

    learnings = data.get("learnings") if action in {"complete_task", "complete_epic"} else None
    reason = data.get("reason") if action in {"block_task", "archive_epic"} else None
    expected_revision = data.get("expected_revision")
    if expected_revision is not None and (
        isinstance(expected_revision, bool)
        or not isinstance(expected_revision, int)
        or expected_revision < 1
    ):
        return _response(
            success=False,
            message="expected_revision must be an integer greater than zero",
        )

    try:
        transition_kwargs: dict[str, Any] = {
            "payload": data,
            "entity": entity,
            "actor_id": ctx.user_id,
        }
        if expected_revision is not None:
            transition_kwargs["expected_revision"] = expected_revision
        result = await transition_once(
            request,
            transition_work_item,
            ctx.org_id,
            entity_id,
            work_item_action,
            **transition_kwargs,
        )
    except InvalidTransitionError as exc:
        return _response(success=False, message=str(exc), action_data=exc.details)
    except LockAcquisitionError:
        return _response(
            success=False,
            message=f"{entity_id} is locked by another writer; retry shortly",
        )
    except (EntityNotFoundError, KeyError):
        return _response(success=False, message=f"Work item not found: {entity_id}")
    except RevisionConflictError as exc:
        return _response(success=False, message=str(exc), action_data=exc.details)

    # complete_task with learnings enqueues the same background learning jobs the
    # REST surface does, using the policy context the authz step resolved.
    response_data = dict(result.response_data)
    response_data["mutation_receipt"] = mcp_idempotency.mutation_receipt(
        data,
        applied=True,
        revision=result.revision,
        affected_records=[f"entity:{entity_id}"],
    )
    cited_ids = data.get("cited_ids") if action == "complete_task" else None
    if cited_ids:
        from sibyl_core.tools.usage_citation import record_cited_item_usages

        policy_context = policy_decision.policy_context if policy_decision else None
        policy_project_id = None
        if policy_context is not None:
            policy_project_id = policy_context.project_id or (
                policy_context.scope_key if policy_context.memory_space == "project" else None
            )
        try:
            response_data["citation_usage"] = await record_cited_item_usages(
                cited_ids,
                organization_id=ctx.org_id,
                principal_id=ctx.user_id,
                project_id=result.task_data.get("project_id") or policy_project_id,
                source_surface="mcp_manage_complete_task",
                accessible_projects=await mcp_context.get_accessible_projects(ctx),
                accessible_teams=ctx.accessible_teams,
                accessible_delegations=ctx.accessible_delegations,
                allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
                request_metadata={
                    "action": action,
                    "has_learnings": bool(learnings),
                    "task_id": entity_id,
                },
            )
        except Exception as exc:
            log.warning(
                "mcp_complete_task_citation_usage_failed",
                task_id=entity_id,
                error_type=type(exc).__name__,
                exc_info=True,
            )
    if (
        action == "complete_task"
        and learnings
        and policy_decision is not None
        and policy_decision.policy_context is not None
    ):
        from sibyl.jobs.queue import (
            enqueue_create_learning_episode,
            enqueue_create_learning_procedure,
        )

        policy_payload = policy_decision.policy_context.to_payload()
        episode_job_id = await enqueue_create_learning_episode(
            result.task_data, ctx.org_id, policy_context=policy_payload
        )
        procedure_job_id = await enqueue_create_learning_procedure(
            result.task_data, ctx.org_id, policy_context=policy_payload
        )
        response_data["learning_episode_job_id"] = episode_job_id
        response_data["learning_procedure_job_id"] = procedure_job_id

    return _response(
        success=True,
        message=_mcp_transition_message(action, learnings=learnings, reason=reason),
        action_data=response_data,
    )


async def _manage_memory_correction(
    *,
    ctx: mcp_context.McpContext,
    entity_id: str | None,
    data: dict[str, Any],
    accessible_projects: set[str] | None,
    policy_decision: MemoryPolicyDecision | None,
) -> dict[str, Any]:
    from sibyl_core.services.memory import apply_memory_correction

    if not entity_id:
        return {
            "success": False,
            "action": "correct_memory",
            "entity_id": None,
            "message": "entity_id (raw memory ID) required for correct_memory action",
            "data": {},
        }
    correction_action = data.get("action")
    if not isinstance(correction_action, str) or not correction_action.strip():
        return {
            "success": False,
            "action": "correct_memory",
            "entity_id": entity_id,
            "message": "data.action required for correct_memory action",
            "data": {},
        }
    reason = data.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        return {
            "success": False,
            "action": "correct_memory",
            "entity_id": entity_id,
            "message": "data.reason required for correct_memory action",
            "data": {},
        }
    expected_revision = data.get("expected_revision")
    if expected_revision is not None and (
        isinstance(expected_revision, bool)
        or not isinstance(expected_revision, int)
        or expected_revision < 1
    ):
        return {
            "success": False,
            "action": "correct_memory",
            "entity_id": entity_id,
            "message": "expected_revision must be an integer greater than zero",
            "data": {},
        }
    memory = await get_raw_memory(organization_id=ctx.org_id, memory_id=entity_id)
    if memory is None:
        memory = await get_raw_memory_by_source_id(
            organization_id=ctx.org_id,
            source_id=entity_id,
        )
    if memory is None:
        return {
            "success": False,
            "action": "correct_memory",
            "entity_id": entity_id,
            "message": f"Memory source not found: {entity_id}",
            "data": {},
        }
    result = await apply_memory_correction(
        organization_id=ctx.org_id,
        source_id=memory.id,
        principal_id=ctx.user_id,
        action=correction_action,
        reason=reason.strip(),
        accessible_projects=(
            {memory.scope_key}
            if accessible_projects is None
            and memory.memory_scope is MemoryScope.PROJECT
            and memory.scope_key
            else accessible_projects
        ),
        accessible_teams=(
            policy_decision.policy_context.accessible_teams
            if policy_decision is not None and policy_decision.policy_context is not None
            else None
        ),
        writable_projects=await mcp_context.get_writable_projects(ctx),
        maintained_projects=await mcp_context.get_maintained_projects(ctx),
        replacement_source_id=(
            mcp_policy.raw_memory_id(str(data["replacement_source_id"]))
            if data.get("replacement_source_id")
            else None
        ),
        duplicate_of_source_id=(
            mcp_policy.raw_memory_id(str(data["duplicate_of_source_id"]))
            if data.get("duplicate_of_source_id")
            else None
        ),
        revised_content=(
            str(data["revised_content"]) if data.get("revised_content") is not None else None
        ),
        expected_revision=expected_revision,
        allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
    )
    revision = result.updated_memory.revision if result.updated_memory else None
    affected_records = (
        [f"raw_captures:{source_id}" for source_id in result.preview.affected_source_ids]
        if result.applied
        else []
    )
    response_data = {
        "allowed": result.preview.allowed,
        "applied": result.applied,
        "partially_applied": result.partially_applied,
        "outdated_entity_ids": list(result.outdated_entity_ids),
        "correction_action": result.preview.action,
        "reason": result.preview.reason,
        "revision": revision,
        "affected_source_ids": list(result.preview.affected_source_ids),
        "affected_derived_ids": list(result.preview.affected_derived_ids),
        "mutation_receipt": mcp_idempotency.mutation_receipt(
            data,
            applied=result.applied,
            revision=revision,
            affected_records=affected_records,
        ),
    }
    await log_memory_audit_event(
        action=result.preview.audit_action,
        user_id=ctx.user_id,
        organization_id=ctx.org_id,
        request=None,
        memory_scope=memory.memory_scope.value,
        scope_key=memory.scope_key,
        project_id=memory.project_id or memory.scope_key,
        source_surface="mcp_manage_correct_memory",
        source_ids=result.preview.affected_source_ids or [memory.id],
        derived_ids=result.preview.affected_derived_ids,
        policy_allowed=result.preview.allowed and result.applied,
        policy_reason=result.preview.refusal,
        details={
            "applied": result.applied,
            "target_lifecycle_state": result.preview.target_lifecycle_state,
            "target_lifecycle_flags": result.preview.target_lifecycle_flags,
        },
    )
    message = result.summary
    if not result.applied and result.preview.reason == NOTHING_TO_RESTORE_REASON:
        message = (
            "No correction hides this memory, so there is nothing to restore. If `search` leaves "
            "it out, a newer entry may have replaced it. To undo a revise, revise again with the "
            "old text."
        )
    elif result.applied and result.preview.action == "restore":
        # Whoever wants to undo a revise tries this first, and has to learn
        # from the answer that the text is still the revised one.
        message = f"{result.outcome}. Its text is the same as before."
        if result.note:
            message = f"{message} {result.note}."
    payload = {
        "success": result.applied and not result.partially_applied,
        "action": "correct_memory",
        "entity_id": entity_id,
        "message": message,
        "data": response_data,
    }
    if policy_decision is not None:
        payload["policy_reason"] = policy_decision.reason
    return payload


def _with_arguments_beside_it(data: dict[str, Any] | None, **beside: Any) -> dict[str, Any]:
    """Put what came beside `data` into it, where callers can still send it themselves."""
    merged = dict(data or {})
    for name, value in beside.items():
        if value is None:
            continue
        if merged.get(name) not in (None, value):
            raise ToolRefusedError(f"`{name}` and the one in `data` differ. Send it once.")
        merged[name] = value
    return merged


async def _unheard_assignees(
    ctx: mcp_context.McpContext, task_id: str, data: dict[str, Any]
) -> dict[str, list[str]]:
    assigned = [
        *assigned_channels(data.get("assignees")),
        *assigned_channels([data.get("assignee")]),
    ]
    warnings = await assignment_warnings(ctx.org_id, task_id, assigned)
    return {"warnings": warnings} if warnings else {}


@mcp_idempotency.serialize_request("mcp/manage", action_scoped=True)
async def _manage_mcp_action(
    *,
    action: str,
    entity_id: str | None,
    data: dict[str, Any] | None,
) -> dict[str, Any]:
    from sibyl_core.tools.manage import ANALYSIS_ACTIONS, manage

    ctx = await mcp_context.require_context(write=action.lower().strip() not in ANALYSIS_ACTIONS)
    accessible_projects = await mcp_context.get_accessible_projects(ctx)
    policy_decision = await _authorize_mcp_manage_action(
        ctx=ctx,
        action=action,
        entity_id=entity_id,
    )
    # A denied decision has to stop the call, not annotate it. This ran before
    # the idempotency reservation deliberately: a refused action must not
    # strand a reservation row that a later legitimate retry would replay.
    if policy_decision is not None and not policy_decision.allowed:
        raise ToolRefusedError(policy_decision.reason)

    normalized_action = action.lower().strip()
    request_data = dict(data or {})
    idempotency_key = request_data.get("idempotency_key")
    if idempotency_key is not None and (
        not isinstance(idempotency_key, str)
        or not idempotency_key.strip()
        or len(idempotency_key.strip()) > 255
    ):
        return {
            "success": False,
            "action": normalized_action,
            "entity_id": entity_id,
            "message": "idempotency_key must be a non-empty string up to 255 characters",
            "data": {},
        }
    idempotency_key = idempotency_key.strip() if isinstance(idempotency_key, str) else None
    if idempotency_key is not None:
        request_data["idempotency_key"] = idempotency_key
    idempotency_path = f"mcp/manage/{normalized_action}"
    idempotency_payload = {"entity_id": entity_id, "data": dict(request_data)}
    principal_id = ctx.user_id or "unknown"
    idempotency_claim: ApiIdempotencyRecord | None = None
    if idempotency_key is not None:
        record, claimed = await reserve_idempotency_record(
            organization_id=UUID(ctx.org_id),
            principal_id=principal_id,
            idempotency_key=idempotency_key,
            method="MCP",
            path=idempotency_path,
            payload=idempotency_payload,
            content_session=None,
        )
        if not claimed:
            if record.request_hash != idempotency_request_hash(idempotency_payload):
                return {
                    "success": False,
                    "action": normalized_action,
                    "entity_id": entity_id,
                    "message": "idempotency_key was already used for a different request",
                    "data": {},
                }
            if idempotency_record_pending(record):
                # This branch runs under _serialize_mcp_idempotency's lock, so
                # no executor is live on this key: the reservation was
                # interrupted before its receipt completed. Adopt it and
                # re-execute; completion overwrites the same record id.
                log.warning(
                    "mcp_idempotency_interrupted_takeover",
                    path=idempotency_path,
                    organization_id=ctx.org_id,
                )
                idempotency_claim = record
            else:
                replayed = cast("dict[str, Any]", deepcopy(record.response_body))
                raw_response_data = replayed.get("data")
                if isinstance(raw_response_data, dict):
                    response_data = cast("dict[str, Any]", raw_response_data)
                    receipt = response_data.get("mutation_receipt")
                    if isinstance(receipt, dict):
                        response_data["mutation_receipt"] = {**receipt, "replayed": True}
                if normalized_action == "correct_memory" and isinstance(raw_response_data, dict):
                    replayed["data"] = await filter_correction_disclosure(
                        raw_response_data,
                        organization_id=ctx.org_id,
                        principal_id=ctx.user_id,
                        accessible_projects=accessible_projects,
                        accessible_teams=(
                            set(policy_decision.policy_context.accessible_teams or ())
                            if policy_decision is not None
                            and policy_decision.policy_context is not None
                            else None
                        ),
                        allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
                    )
                return replayed
        else:
            idempotency_claim = record

    # `manage` keeps the receipt of its own key, so a route that gets this finds none.
    request = SimpleNamespace(headers={})
    if idempotency_claim is not None:
        store_request_claim(request, idempotency_claim)
    full_data = request_data
    full_data["organization_id"] = ctx.org_id
    if ctx.user_id:
        full_data["user_id"] = ctx.user_id

    # Task/epic transitions route through the shared workflow service so the MCP
    # path gains locking, broadcasting, and project-activity by construction.
    # Everything else (update_task, add_note, crawl, analysis, ...) stays on the
    # core manage() dispatcher unchanged.
    work_item_action = _MCP_WORKFLOW_TRANSITIONS.get(normalized_action)
    if work_item_action is not None:
        payload = await _manage_workflow_transition(
            ctx=ctx,
            action=normalized_action,
            work_item_action=work_item_action,
            entity_id=entity_id,
            data=full_data,
            policy_decision=policy_decision,
            request=request,
        )
    elif normalized_action == "correct_memory":
        payload = await _manage_memory_correction(
            ctx=ctx,
            entity_id=entity_id,
            data=full_data,
            accessible_projects=accessible_projects,
            policy_decision=policy_decision,
        )
    elif normalized_action in {"assign_task", "unassign_task"}:
        payload = await mcp_messages.hand_over(
            ctx, normalized_action, entity_id, request_data, request
        )
    else:
        result = await manage(
            action=action,
            entity_id=entity_id,
            data=full_data,
            organization_id=ctx.org_id,
            principal_id=ctx.user_id,
            accessible_projects=accessible_projects,
            accessible_teams=set(ctx.accessible_teams),
            accessible_delegations=set(ctx.accessible_delegations),
            allowed_memory_scope_keys=(
                set(ctx.api_key_memory_scope_keys)
                if ctx.api_key_memory_scope_keys is not None
                else None
            ),
        )
        payload = serialization.to_dict(result)
        if policy_decision is not None:
            payload["policy_reason"] = policy_decision.reason

    if payload["success"] and entity_id and normalized_action in {"start_task", "update_task"}:
        payload |= await _unheard_assignees(ctx, entity_id, request_data)

    # Only what was done is replayed. A refusal saved nothing, and the reason for
    # it, such as another writer's lock, may be gone when the caller asks again.
    # A correction that left copies behind has no success, but it was done. So was
    # a restore that found nothing hidden: carried out later, the same call would
    # bring back what somebody has hidden since.
    if idempotency_claim is not None and (
        payload["success"]
        or payload["data"].get("partially_applied")
        or (
            payload["data"].get("applied") is False
            and payload["data"].get("reason") == NOTHING_TO_RESTORE_REASON
        )
    ):
        await complete_idempotency_record(
            idempotency_claim,
            response_status_code=200,
            response_body=payload,
            content_session=None,
        )
    return payload


def register_management_tools(mcp: MCPServer) -> None:
    """Register the unified state-management tool."""

    # One tool reads, changes, deletes and visits websites, so it carries the hints of
    # the strongest thing that it can do.
    @mcp.tool(
        title="Change tasks, memories and sources",
        annotations=ToolAnnotations(
            read_only_hint=False,
            destructive_hint=True,
            idempotent_hint=False,
            open_world_hint=True,
        ),
    )
    @uninterruptible
    async def manage(
        action: Annotated[str, Field(description="An action from the description.")],
        entity_id: Annotated[
            str | None,
            Field(description="ID of the task, epic, project, source or memory that it is about."),
        ] = None,
        data: Annotated[
            dict[str, Any] | None,
            Field(description="What the action needs, by the names in the description."),
        ] = None,
        idempotency_key: Annotated[
            str | None,
            Field(description="Send the same one when you retry, and the change happens once."),
        ] = None,
        expected_revision: Annotated[
            int | None,
            Field(
                description=(
                    "The revision that you read. If the task or memory has a newer one, the "
                    "change is refused. Notes, epics and assignments ignore it."
                )
            ),
        ] = None,
    ) -> dict[str, Any]:
        """Change what is already there: tasks, epics, memories and crawled documentation.

        Tasks, with what goes in `data`:
        - start_task when somebody begins, archive_task for work that is dropped, unblock_task
        - block_task: `reason`
        - submit_review: `pr_url`, `commit_shas`
        - complete_task: `learnings`, `cited_ids` (memories that helped). The learnings become
          memories for everybody who can read the task, and correct_memory can't change those.
        - assign_task: `to` (an inbox from `list_inboxes`, such as "@ada"), `note` (what whoever
          takes it should know). Their agents get a message with it. unassign_task: `assignee`
        - add_note: `content`, `author_type` ("agent" for a note of yours)
        - update_task: the fields to change, such as `title`, `description`, `status`, `priority`,
          `assignees` or `due_date`

        Epics: start_epic, complete_epic (`learnings`), archive_epic (`reason`), update_epic (the
        fields to change).

        correct_memory: `entity_id` is the memory's `raw_memory_id`. `data` needs a `reason`, and an
        `action`:
        - revise: something changed or was missing. `revised_content` is the whole new text. The
          title stays, so if it no longer fits, say so in the first sentence.
        - superseded, with `replacement_source_id`, or duplicate, with `duplicate_of_source_id`: the
          `raw_memory_id` of the other one. Refused if somebody who can read this memory can't
          read that one.
        - stale: outdated. wrong: it was never true.
        - delete: hides it from all its readers. The server keeps the text, so if that was a
          password or a code, tell the person to change it.
        - restore: brings back a memory that a correction hid. To undo a `revise`, `revise` again
          with the old text.
        Only the account that saved a memory, a maintainer of its project or an admin can correct it.
        A correction counts for everybody who can read the memory. If others can, ask the person
        first, unless they just asked for it.

        Documentation: crawl (`url`, `depth`, `max_pages`), sync (one source), refresh (all
        sources), link_graph, link_graph_status.

        These only read: estimate and suggest (a task), prioritize and detect_cycles (a project).

        `success: false` means that it was refused or did not finish, and `message` says why.
        """
        if entity_id and action.lower().strip() == "correct_memory":
            entity_id = mcp_policy.raw_memory_id(entity_id)
        return await _manage_mcp_action(
            action=action,
            entity_id=entity_id,
            data=_with_arguments_beside_it(
                data, idempotency_key=idempotency_key, expected_revision=expected_revision
            ),
        )
