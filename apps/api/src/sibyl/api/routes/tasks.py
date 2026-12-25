"""Task workflow endpoints.

Dedicated endpoints for task lifecycle operations with proper event broadcasting.
"""

import asyncio
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager, suppress
from typing import Any, cast

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator

from sibyl.api.decorators import handle_workflow_errors
from sibyl.api.errors import entity_locked, revision_conflict
from sibyl.api.event_types import WSEvent
from sibyl.api.idempotency import (
    idempotent_progress,
    mutation_receipt,
    note_saved_progress,
    record_idempotent_progress,
    replay_idempotent_response,
    save_idempotent_response,
    serialize_idempotent_request,
)
from sibyl.api.routes import entity_policy as policy, memory_auth
from sibyl.api.routes.net import (
    authorize_project_naming,
    caller_author,
    deliver_net_message,
    net_message,
    refuse_unknown_inbox,
    resolve_inbox,
    thread_task,
)
from sibyl.api.routes.task_notices import (
    TASK_THREAD_PREFIX,
    assigned_channels,
    assignment_body,
    assignment_warnings,
    cannot_open,
    channel_can_open,
    unassignment_body,
)
from sibyl.api.schemas import EntityCreate, EntityResponse, MutationReceipt
from sibyl.api.schemas.net import NetAgentLabels, NetMessage
from sibyl.api.stored_text import readable_body
from sibyl.api.websocket import broadcast_event
from sibyl.auth.authorization import verify_entity_project_access
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import (
    get_auth_context,
    get_current_organization,
    get_current_user,
    require_org_role,
)
from sibyl.locks import entity_lock
from sibyl.persistence.auth_runtime import list_accessible_project_graph_ids
from sibyl.services.work_item_workflow import (
    WorkItemAction,
    WorkItemTransition,
    status_edit_completion,
    transition_once,
    transition_work_item,
)
from sibyl_core.auth import AuthOrganization, AuthUser, OrganizationRole, ProjectRole
from sibyl_core.auth.memory_policy import MEMORY_OWNER_METADATA_KEYS
from sibyl_core.errors import EntityNotFoundError, RevisionConflictError, WriteRefusedError
from sibyl_core.models.entities import EntityType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.models.tasks import AuthorType, TaskComplexity, TaskPriority, TaskStatus
from sibyl_core.services.memory_embedding import enqueue_owed_embedding
from sibyl_core.services.net import (
    MAX_BODY_CHARS,
    new_message_id,
    normalize_body,
    normalize_channel,
)
from sibyl_core.tasks.notes import readable_task_notes, task_note_audience, write_task_note
from sibyl_core.tasks.workflow import start_planned_epic
from sibyl_core.tools.add import stored_scope
from sibyl_core.tools.helpers import MAX_TITLE_LENGTH, _project_id_for_policy

log = structlog.get_logger()
_REQUEST_AUTO_INJECT_SENTINEL: Request = cast("Request", None)
_WRITE_ROLES = (
    OrganizationRole.OWNER,
    OrganizationRole.ADMIN,
    OrganizationRole.MEMBER,
)


async def get_knowledge_read_adapter(group_id: str):
    from sibyl.persistence.graph_runtime import get_knowledge_read_adapter as service

    return await service(group_id)


async def get_task_graph_runtime(group_id: str):
    from sibyl.persistence.graph_runtime import get_task_graph_runtime as service

    return await service(group_id)


async def _write_task_relationships(relationship_manager: Any, relationships: list[Any]) -> None:
    """Write a task's edges as one bulk relationship write.

    One endpoint lookup, one transaction and one batched embedding call for
    the whole set, instead of two reads, a transaction and an embedding call
    per edge. An edge the bulk write skipped has an endpoint that does not
    exist, which the per-edge path used to surface as a bare ValueError.
    """
    if not relationships:
        return
    written = set(
        await relationship_manager.create_direct_bulk(relationships, generate_embeddings=True)
    )
    missing = sorted(
        {relationship.target_id for relationship in relationships if relationship.id not in written}
    )
    if missing:
        raise EntityNotFoundError("relationship target", ", ".join(missing))


# An epic has notes and can be the parent of a task, as a task can.
_TASK_OR_EPIC = frozenset({EntityType.TASK, EntityType.EPIC})


async def _verify_task_access(
    task_id: str,
    org: AuthOrganization,
    ctx: AuthContext,
    required_role: ProjectRole = ProjectRole.CONTRIBUTOR,
    *,
    kinds: frozenset[EntityType] = frozenset({EntityType.TASK}),
) -> Any:
    """Fetch a task that the caller could open, and hold them to a role in its project.

    Any contributor may change a task, but not a memory that somebody else
    wrote, so a row of another kind isn't found here.

    Raises ProjectAuthorizationError if user lacks required access.
    """
    service = await get_knowledge_read_adapter(str(org.id))
    entity = await service.get_entity(task_id)
    return await policy.require_entity_access(
        ctx,
        entity if entity and entity.entity_type in kinds else None,
        required_role=required_role,
        missing=HTTPException(status_code=404, detail=f"Task not found: {task_id}"),
    )


async def _authorize_learnings(task: Any, *, ctx: AuthContext, request: Request) -> None:
    """Hold an API key to its memory spaces for what finishing a task teaches.

    A task is work of its project, and any key that may change it may finish it.
    Its learnings are stored as memories for the people who read the task.
    """
    if ctx.api_key_memory_scope_keys is None:
        return
    project_id = _project_id_for_policy(task)
    memory_scope, scope_key = stored_scope(task)
    if memory_scope is None:
        memory_scope = "project" if project_id else "private"
    if memory_scope == "project":
        scope_key = scope_key or project_id
    await memory_auth.authorize_memory_capture(
        ctx=ctx,
        memory_scope=memory_scope,
        scope_key=scope_key,
        surface="task_learning",
        request=request,
        project_id=project_id,
    )


async def address_task_note(
    entity: EntityCreate, *, org: AuthOrganization, ctx: AuthContext
) -> EntityCreate:
    """Put a note that names a task in the task's project, with its readers.

    Whoever may read the task finds the note on it, so writing one takes the
    access any other write to the task does. A request that names readers other
    than a project's keeps them, and its route checks them as for any entity.
    """
    task_id = str(entity.metadata.get("task_id") or "").strip()
    if entity.entity_type != EntityType.NOTE or not task_id:
        return entity
    task = await _verify_task_access(task_id, org, ctx, kinds=_TASK_OR_EPIC)
    if entity.metadata.get("memory_scope") == MemoryScope.PROJECT and entity.metadata.get(
        "scope_key"
    ) not in (None, "", _project_id_for_policy(task)):
        # The task's own readers are not the ones this writer chose.
        raise HTTPException(status_code=400, detail="project_scope_key_mismatch")
    from_task = {"project_id"}
    if entity.metadata.get("memory_scope") in (None, MemoryScope.PROJECT):
        from_task |= MEMORY_OWNER_METADATA_KEYS
    metadata = {key: value for key, value in entity.metadata.items() if key not in from_task}
    metadata |= {key: value for key, value in task_note_audience(task).items() if key in from_task}
    return entity.model_copy(update={"metadata": {**metadata, "task_id": task_id}})


async def verify_named_tasks(
    waits_for: Iterable[str], parent_id: str | None, org: AuthOrganization, ctx: AuthContext
) -> None:
    """Refuse a write that names a task which the caller couldn't open.

    A task names the ones it waits for and its parent, which can be an epic.
    Runs before the write, because the edges are written after the task and a
    refusal at that point would leave the task behind.
    """
    viewer = ProjectRole.VIEWER
    for task_id in dict.fromkeys(filter(None, waits_for)):
        await _verify_task_access(task_id, org, ctx, required_role=viewer)
    if parent_id:
        await _verify_task_access(parent_id, org, ctx, required_role=viewer, kinds=_TASK_OR_EPIC)


router = APIRouter(
    prefix="/tasks",
    tags=["tasks"],
    dependencies=[Depends(require_org_role(*_WRITE_ROLES)), Depends(readable_body)],
)


# =============================================================================
# Request/Response Models
# =============================================================================


class TaskActionResponse(BaseModel):
    """Response from task workflow action."""

    success: bool
    action: str
    task_id: str
    message: str
    data: dict[str, Any] = {}
    warnings: list[str] = Field(
        default_factory=list,
        description="Each `@inbox` or `#room` just assigned that can't open the task, and what to do",
    )
    mutation_receipt: MutationReceipt | None = None


class StartTaskRequest(BaseModel):
    """Request to start a task."""

    assignee: str | None = None
    expected_revision: int | None = Field(default=None, ge=1)


class BlockTaskRequest(BaseModel):
    """Request to block a task."""

    reason: str
    expected_revision: int | None = Field(default=None, ge=1)


class ReviewTaskRequest(BaseModel):
    """Request to submit task for review."""

    pr_url: str | None = None
    commit_shas: list[str] = []
    expected_revision: int | None = Field(default=None, ge=1)


class CompleteTaskRequest(BaseModel):
    """Request to complete a task."""

    actual_hours: float | None = None
    learnings: str | None = None
    cited_ids: list[str] = []
    expected_revision: int | None = Field(default=None, ge=1)


class ArchiveTaskRequest(BaseModel):
    """Request to archive a task."""

    reason: str | None = None
    expected_revision: int | None = Field(default=None, ge=1)


class UnblockTaskRequest(BaseModel):
    expected_revision: int | None = Field(default=None, ge=1)


class UpdateTaskRequest(BaseModel):
    """Request to update task fields."""

    status: TaskStatus | None = None
    priority: TaskPriority | None = None
    complexity: TaskComplexity | None = None
    title: str | None = Field(default=None, max_length=MAX_TITLE_LENGTH)
    description: str | None = None
    assignees: list[str] | None = None
    epic_id: str | None = None
    parent_task_id: str | None = None
    feature: str | None = None
    tags: list[str] | None = None
    technologies: list[str] | None = None
    add_depends_on: list[str] = []
    remove_depends_on: list[str] = []
    expected_revision: int | None = Field(default=None, ge=1)
    mirrors_source_status: bool = Field(
        default=False,
        description=(
            "Set by `sibyl migrate to-team` alone: this status write mirrors the "
            "source task's status, so it records no completion. Honoured only on a "
            "task the migration carried, and only with sync=true."
        ),
    )


class CreateTaskRequest(BaseModel):
    """Request to create a new task."""

    title: str = Field(max_length=MAX_TITLE_LENGTH)
    description: str | None = None
    project_id: str
    priority: TaskPriority = TaskPriority.MEDIUM
    complexity: TaskComplexity = TaskComplexity.MEDIUM
    status: TaskStatus = TaskStatus.TODO
    assignees: list[str] = []
    epic_id: str | None = None
    parent_task_id: str | None = None
    feature: str | None = None
    tags: list[str] = []
    technologies: list[str] = []
    depends_on: list[str] = []


# =============================================================================
# Task CRUD
# =============================================================================


@router.post("", response_model=TaskActionResponse)
@handle_workflow_errors("create_task")
@serialize_idempotent_request
async def create_task(
    http_request: Request,
    request: CreateTaskRequest,
    org: AuthOrganization = Depends(get_current_organization),
    user: AuthUser = Depends(get_current_user),
    auth: AuthContext = Depends(get_auth_context),
) -> TaskActionResponse:
    """Create a new task."""
    await verify_entity_project_access(
        None,
        auth,
        request.project_id,
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
    )

    idempotency_payload = {"body": request.model_dump(mode="json")}
    replayed = await replay_idempotent_response(
        http_request,
        organization_id=org.id,
        principal_id=str(user.id),
        method="POST",
        path="/tasks",
        payload=idempotency_payload,
        response_model=TaskActionResponse,
        content_session=None,
    )
    if replayed is not None:
        return replayed

    await verify_named_tasks(request.depends_on, request.parent_task_id, org, auth)
    runtime = await get_task_graph_runtime(str(org.id))
    plan, interrupted = await _planned_write(http_request, {"task_id": str(uuid.uuid4())})
    task_id = plan["task_id"]
    task = await _create_task_under_epic(
        runtime, request, user, auth, task_id=task_id, interrupted=interrupted
    )

    log.info(
        "create_task_success",
        task_id=task_id,
        project_id=request.project_id,
    )

    await broadcast_event(
        WSEvent.ENTITY_CREATED,
        {"id": task_id, "entity_type": "task"},
        org_id=str(org.id),
    )

    response = TaskActionResponse(
        success=True,
        action="create",
        task_id=task_id,
        message="Task created successfully",
        data={"project_id": request.project_id, "revision": task.revision},
        warnings=await assignment_warnings(str(org.id), task, request.assignees),
        mutation_receipt=mutation_receipt(
            http_request,
            applied=True,
            revision=task.revision,
            affected_records=[f"entity:{task_id}"],
        ),
    )
    await save_idempotent_response(
        http_request,
        organization_id=org.id,
        principal_id=str(user.id),
        method="POST",
        path="/tasks",
        payload=idempotency_payload,
        response=response,
        status_code=200,
        content_session=None,
    )
    return response


# =============================================================================
# Workflow Endpoints
# =============================================================================


async def _broadcast_task_update(
    task_id: str, action: str, data: dict[str, Any], *, org_id: str
) -> None:
    """Broadcast task update event (scoped to org)."""
    await broadcast_event(
        WSEvent.ENTITY_UPDATED,
        {"id": task_id, "entity_type": "task", "action": action, "fields": list(data)},
        org_id=org_id,
    )


async def _planned_write(
    http_request: Request, plan: dict[str, str]
) -> tuple[dict[str, str], bool]:
    """The IDs this request writes under, and whether an earlier run may have used them.

    They are kept with the ``Idempotency-Key`` claim before anything is
    written, so a retry finishes the row an interrupted run left behind
    instead of adding a second one.
    """
    earlier = idempotent_progress(http_request)
    if earlier:
        return {key: str(value) for key, value in earlier.items()}, True
    await record_idempotent_progress(http_request, dict(plan))
    return plan, False


async def _create_or_resume(entity_manager: Any, entity: Any, *, interrupted: bool) -> Any:
    """Write a new row, unless the interrupted run before this one already did.

    A row found here is returned as it stands: somebody may have changed it
    since.
    """
    if interrupted:
        with suppress(EntityNotFoundError):
            return await entity_manager.get(entity.id)
    await entity_manager.create_direct(entity)
    return entity


async def _create_task_under_epic(
    runtime: Any,
    request: Any,
    user: AuthUser,
    auth: AuthContext,
    *,
    task_id: str,
    interrupted: bool,
) -> Any:
    """Write a task and its edges, under an epic that exists right now."""
    from sibyl_core.models.entities import Relationship, RelationshipType
    from sibyl_core.models.tasks import Task, TaskComplexity, TaskPriority, TaskStatus

    if request.epic_id:
        await policy.verify_epic(auth, runtime.entity_manager, request.epic_id, request.project_id)

    # Create task entity with actor attribution
    task = Task(
        id=task_id,
        name=request.title,
        title=request.title,
        description=request.description or "",
        status=TaskStatus(request.status),
        priority=TaskPriority(request.priority),
        complexity=TaskComplexity(request.complexity),
        project_id=request.project_id,
        epic_id=request.epic_id,
        parent_task_id=request.parent_task_id,
        assignees=request.assignees,
        feature=request.feature,
        tags=request.tags,
        technologies=request.technologies,
        created_by=str(user.id),
    )

    # Create in graph
    stored = await _create_or_resume(runtime.entity_manager, task, interrupted=interrupted)

    relationships = [
        Relationship(
            id=f"rel_{task_id}_belongs_to_{request.project_id}",
            source_id=task_id,
            target_id=request.project_id,
            relationship_type=RelationshipType.BELONGS_TO,
        )
    ]

    if request.epic_id:
        relationships.append(
            Relationship(
                id=f"rel_{task_id}_belongs_to_{request.epic_id}",
                source_id=task_id,
                target_id=request.epic_id,
                relationship_type=RelationshipType.BELONGS_TO,
            )
        )

    relationships.extend(
        Relationship(
            id=f"rel_{task_id}_depends_on_{dep_id}",
            source_id=task_id,
            target_id=dep_id,
            relationship_type=RelationshipType.DEPENDS_ON,
        )
        for dep_id in request.depends_on
    )

    await _write_task_relationships(runtime.relationship_manager, relationships)
    return stored


async def _write_task_row(
    runtime: Any,
    task_id: str,
    request: Any,
    update_data: dict[str, Any],
) -> Any:
    """Write a task's changed fields."""
    if "status" in update_data:
        update_data.update(
            await status_edit_completion(
                runtime.entity_manager,
                task_id,
                update_data["status"],
                actor_id=update_data.get("modified_by"),
                mirrors_source=request.mirrors_source_status,
            )
        )
    if request.expected_revision is None:
        updated = await runtime.entity_manager.update(task_id, update_data)
    else:
        updated = await runtime.entity_manager.update(
            task_id,
            update_data,
            expected_revision=request.expected_revision,
        )
    if not updated:
        raise HTTPException(status_code=500, detail="Update failed")
    return updated


async def _link_updated_task(
    runtime: Any, task_id: str, request: Any, updated: Any
) -> dict[str, Any] | None:
    """Write the edges an update asked for, and start its epic if the work began.

    Doing it twice changes nothing, so a retry can always run it again.
    """
    from sibyl_core.models.entities import Relationship, RelationshipType

    # Create relationship manager if any relationship changes needed
    needs_rel_mgr = (
        request.epic_id is not None or request.add_depends_on or request.remove_depends_on
    )
    relationship_manager = runtime.relationship_manager if needs_rel_mgr else None

    new_links: list[Relationship] = []
    if request.epic_id is not None:
        new_links.append(
            Relationship(
                id=f"rel_{task_id}_belongs_to_{request.epic_id}",
                source_id=task_id,
                target_id=request.epic_id,
                relationship_type=RelationshipType.BELONGS_TO,
            )
        )

    # Handle dependency mutations: every new edge in one bulk write
    new_links.extend(
        Relationship(
            id=f"rel_{task_id}_depends_on_{dep_id}",
            source_id=task_id,
            target_id=dep_id,
            relationship_type=RelationshipType.DEPENDS_ON,
        )
        for dep_id in request.add_depends_on
    )
    if new_links:
        await _write_task_relationships(relationship_manager, new_links)
    for dep_id in request.remove_depends_on:
        await relationship_manager.delete_between(task_id, dep_id, RelationshipType.DEPENDS_ON)

    epic_started: dict[str, Any] | None = None
    if request.status:
        started = await start_planned_epic(runtime.entity_manager, updated, request.status)
        if started is not None and type(started.revision) is int:
            # The epic moved because of this write; a client that
            # tracks its own writes needs that revision too.
            epic_started = {"epic_id": started.id, "revision": started.revision}
    return epic_started


def _task_principal_id(auth: AuthContext) -> str:
    return str(
        getattr(auth, "user_id", None) or getattr(getattr(auth, "user", None), "id", "unknown")
    )


async def _task_transition_response(
    *,
    task_id: str,
    http_request: Request,
    org: AuthOrganization,
    auth: AuthContext,
    before: Any,
    route_action: str,
    workflow_action: WorkItemAction,
    message: str,
    request_body: object,
    transition_payload: dict[str, Any] | None = None,
    expected_revision: int | None = None,
) -> TaskActionResponse:
    path = f"/tasks/{task_id}/{route_action}"
    idempotency_payload = {"body": request_body}
    principal_id = _task_principal_id(auth)
    replayed = await replay_idempotent_response(
        http_request,
        organization_id=org.id,
        principal_id=principal_id,
        method="POST",
        path=path,
        payload=idempotency_payload,
        response_model=TaskActionResponse,
        content_session=None,
    )
    if replayed is not None:
        return replayed

    result = await transition_once(
        http_request,
        transition_work_item,
        str(org.id),
        task_id,
        workflow_action,
        payload=transition_payload,
        expected_revision=expected_revision,
        actor_id=auth.user_id,
    )
    details = transition_payload or {}
    notices = await announce_transition(
        group_id=str(org.id),
        task_id=task_id,
        transition=result,
        previous_status=_status_of(before),
        detail=details.get("reason") or details.get("pr_url"),
        auth=auth,
    )
    response = TaskActionResponse(
        success=True,
        action=workflow_action.value,
        task_id=task_id,
        message=message,
        data=result.response_data,
        warnings=await assignment_warnings(str(org.id), before, [details.get("assignee")]),
        mutation_receipt=mutation_receipt(
            http_request,
            applied=True,
            revision=result.revision,
            affected_records=[f"entity:{task_id}", *notices],
        ),
    )
    await save_idempotent_response(
        http_request,
        organization_id=org.id,
        principal_id=principal_id,
        method="POST",
        path=path,
        payload=idempotency_payload,
        response=response,
        status_code=200,
        content_session=None,
    )
    return response


@router.post("/{task_id}/start", response_model=TaskActionResponse)
@handle_workflow_errors("start_task")
@serialize_idempotent_request
async def start_task(
    task_id: str,
    http_request: Request = _REQUEST_AUTO_INJECT_SENTINEL,
    org: AuthOrganization = Depends(get_current_organization),
    auth: AuthContext = Depends(get_auth_context),
    request: StartTaskRequest | None = None,
) -> TaskActionResponse:
    """Start working on a task (moves to 'doing' status)."""
    task = await _verify_task_access(task_id, org, auth)

    assignee = request.assignee if request else None
    return await _task_transition_response(
        task_id=task_id,
        http_request=http_request,
        org=org,
        auth=auth,
        before=task,
        route_action="start",
        workflow_action=WorkItemAction.START_TASK,
        message="Task started",
        request_body=request.model_dump(mode="json") if request else None,
        transition_payload={"assignee": assignee},
        expected_revision=request.expected_revision if request else None,
    )


@router.post("/{task_id}/block", response_model=TaskActionResponse)
@handle_workflow_errors("block_task")
@serialize_idempotent_request
async def block_task(
    task_id: str,
    request: BlockTaskRequest,
    http_request: Request = _REQUEST_AUTO_INJECT_SENTINEL,
    org: AuthOrganization = Depends(get_current_organization),
    auth: AuthContext = Depends(get_auth_context),
) -> TaskActionResponse:
    """Mark a task as blocked with a reason."""
    task = await _verify_task_access(task_id, org, auth)

    return await _task_transition_response(
        task_id=task_id,
        http_request=http_request,
        org=org,
        auth=auth,
        before=task,
        route_action="block",
        workflow_action=WorkItemAction.BLOCK_TASK,
        message=f"Task blocked: {request.reason}",
        request_body=request.model_dump(mode="json"),
        transition_payload={"reason": request.reason},
        expected_revision=request.expected_revision,
    )


@router.post("/{task_id}/unblock", response_model=TaskActionResponse)
@handle_workflow_errors("unblock_task")
@serialize_idempotent_request
async def unblock_task(
    task_id: str,
    http_request: Request = _REQUEST_AUTO_INJECT_SENTINEL,
    org: AuthOrganization = Depends(get_current_organization),
    auth: AuthContext = Depends(get_auth_context),
    request: UnblockTaskRequest | None = None,
) -> TaskActionResponse:
    """Resume a blocked task (moves back to 'doing')."""
    task = await _verify_task_access(task_id, org, auth)

    return await _task_transition_response(
        task_id=task_id,
        http_request=http_request,
        org=org,
        auth=auth,
        before=task,
        route_action="unblock",
        workflow_action=WorkItemAction.UNBLOCK_TASK,
        message="Task unblocked, resuming work",
        request_body=request.model_dump(mode="json") if request else None,
        expected_revision=request.expected_revision if request else None,
    )


@router.post("/{task_id}/review", response_model=TaskActionResponse)
@handle_workflow_errors("submit_review")
@serialize_idempotent_request
async def submit_review(
    task_id: str,
    http_request: Request = _REQUEST_AUTO_INJECT_SENTINEL,
    org: AuthOrganization = Depends(get_current_organization),
    auth: AuthContext = Depends(get_auth_context),
    request: ReviewTaskRequest | None = None,
) -> TaskActionResponse:
    """Submit a task for review."""
    task = await _verify_task_access(task_id, org, auth)

    pr_url = request.pr_url if request else None
    commit_shas = request.commit_shas if request else []
    return await _task_transition_response(
        task_id=task_id,
        http_request=http_request,
        org=org,
        auth=auth,
        before=task,
        route_action="review",
        workflow_action=WorkItemAction.SUBMIT_REVIEW,
        message="Task submitted for review",
        request_body=request.model_dump(mode="json") if request else None,
        transition_payload={"pr_url": pr_url, "commit_shas": commit_shas},
        expected_revision=request.expected_revision if request else None,
    )


@router.post("/{task_id}/complete", response_model=TaskActionResponse)
@handle_workflow_errors("complete_task")
@serialize_idempotent_request
async def complete_task(
    task_id: str,
    http_request: Request,
    org: AuthOrganization = Depends(get_current_organization),
    auth: AuthContext = Depends(get_auth_context),
    request: CompleteTaskRequest | None = None,
) -> TaskActionResponse:
    """Complete a task and optionally capture learnings."""
    from sibyl.jobs.queue import (
        enqueue_create_learning_episode,
        enqueue_create_learning_procedure,
    )

    verified_task = await _verify_task_access(task_id, org, auth)
    if request and request.learnings:
        await _authorize_learnings(verified_task, ctx=auth, request=http_request)
    idempotency_path = f"/tasks/{task_id}/complete"
    idempotency_payload = {"body": request.model_dump(mode="json") if request else None}
    principal_id = _task_principal_id(auth)
    replayed = await replay_idempotent_response(
        http_request,
        organization_id=org.id,
        principal_id=principal_id,
        method="POST",
        path=idempotency_path,
        payload=idempotency_payload,
        response_model=TaskActionResponse,
        content_session=None,
    )
    if replayed is not None:
        return replayed

    project_id = _project_id_for_policy(verified_task)
    accessible_projects = None
    if project_id:
        accessible_projects = {
            str(accessible_project_id)
            for accessible_project_id in (await list_accessible_project_graph_ids(auth) or set())
        }
    memory_policy_context = auth.to_memory_policy_context(
        memory_space="project" if project_id else "private",
        scope_key=project_id,
        project_id=project_id,
        accessible_projects=accessible_projects,
        source_surface="task_learning_job",
    )
    policy_payload = memory_policy_context.to_payload()

    group_id = str(org.id)

    actual_hours = request.actual_hours if request else None
    learnings = request.learnings if request else None

    transition_kwargs: dict[str, Any] = {
        "payload": {"actual_hours": actual_hours, "learnings": learnings},
        "actor_id": auth.user_id,
    }
    if request and request.expected_revision is not None:
        transition_kwargs["expected_revision"] = request.expected_revision
    result = await transition_once(
        http_request,
        transition_work_item,
        group_id,
        task_id,
        WorkItemAction.COMPLETE_TASK,
        **transition_kwargs,
    )
    response_data = result.response_data
    if request and request.cited_ids:
        from sibyl_core.tools.usage_citation import record_cited_item_usages

        citation_usage = await record_cited_item_usages(
            request.cited_ids,
            organization_id=group_id,
            principal_id=principal_id,
            project_id=project_id,
            source_surface="task_complete",
            accessible_projects=await list_accessible_project_graph_ids(auth),
            accessible_teams=auth.accessible_teams,
            accessible_delegations=auth.accessible_delegations,
            allowed_memory_scope_keys=auth.api_key_memory_scope_keys,
            request_metadata={
                "task_id": task_id,
                "has_learnings": bool(learnings),
                "actual_hours": actual_hours,
            },
        )
        response_data["citation_usage"] = citation_usage

    # Enqueue learning episode creation as background job (fast response)
    if learnings:
        task_data = result.task_data
        await asyncio.gather(
            enqueue_create_learning_episode(
                task_data,
                group_id,
                policy_context=policy_payload,
            ),
            enqueue_create_learning_procedure(
                task_data,
                group_id,
                policy_context=policy_payload,
            ),
        )

    notices = await announce_transition(
        group_id=group_id,
        task_id=task_id,
        transition=result,
        previous_status=_status_of(verified_task),
        detail=None,
        auth=auth,
    )
    response = TaskActionResponse(
        success=True,
        action="complete_task",
        task_id=task_id,
        message="Task completed" + (" with learnings captured" if learnings else ""),
        data=response_data,
        mutation_receipt=mutation_receipt(
            http_request,
            applied=True,
            revision=result.revision,
            affected_records=[f"entity:{task_id}", *notices],
        ),
    )
    await save_idempotent_response(
        http_request,
        organization_id=org.id,
        principal_id=principal_id,
        method="POST",
        path=idempotency_path,
        payload=idempotency_payload,
        response=response,
        status_code=200,
        content_session=None,
    )
    return response


@router.post("/{task_id}/archive", response_model=TaskActionResponse)
@handle_workflow_errors("archive_task")
@serialize_idempotent_request
async def archive_task(
    task_id: str,
    http_request: Request = _REQUEST_AUTO_INJECT_SENTINEL,
    org: AuthOrganization = Depends(get_current_organization),
    auth: AuthContext = Depends(get_auth_context),
    request: ArchiveTaskRequest | None = None,
) -> TaskActionResponse:
    """Archive a task (terminal state)."""
    task = await _verify_task_access(task_id, org, auth)

    reason = request.reason if request else ""
    return await _task_transition_response(
        task_id=task_id,
        http_request=http_request,
        org=org,
        auth=auth,
        before=task,
        route_action="archive",
        workflow_action=WorkItemAction.ARCHIVE_TASK,
        message="Task archived",
        request_body=request.model_dump(mode="json") if request else None,
        transition_payload={"reason": reason},
        expected_revision=request.expected_revision if request else None,
    )


def _build_update_data(request: UpdateTaskRequest, user_id: str) -> dict[str, Any]:
    """Build the update dict from request fields with actor attribution."""
    update_data: dict[str, Any] = {"modified_by": user_id}
    # Map request fields to entity fields (title → name for graph storage)
    field_map: dict[str, str] = {
        "status": "status",
        "priority": "priority",
        "title": "name",
        "description": "description",
        "assignees": "assignees",
        "epic_id": "epic_id",
        "parent_task_id": "parent_task_id",
        "feature": "feature",
        "complexity": "complexity",
        "tags": "tags",
        "technologies": "technologies",
    }
    for req_field, data_key in field_map.items():
        value = getattr(request, req_field)
        if value is not None:
            update_data[data_key] = value
    return update_data


@router.patch("/{task_id}", response_model=TaskActionResponse)
@serialize_idempotent_request
async def update_task(
    task_id: str,
    request: UpdateTaskRequest,
    http_request: Request = _REQUEST_AUTO_INJECT_SENTINEL,
    sync: bool = Query(False, description="Wait for update to complete synchronously"),
    replay_interrupted: bool = Query(
        default=True, description="Allow re-execution when an earlier receipt is incomplete"
    ),
    org: AuthOrganization = Depends(get_current_organization),
    user: AuthUser = Depends(get_current_user),
    auth: AuthContext = Depends(get_auth_context),
) -> TaskActionResponse:
    """Update task fields.

    By default, enqueues the update to the background worker and returns
    immediately (async fast path). Pass ``?sync=true`` to wait for the
    update to complete inline — useful when the caller needs confirmation.
    An update that names ``expected_revision`` always runs inline: the caller
    asked to hear about a conflict, and a queued write has nobody to tell.
    """
    from sibyl.jobs.queue import enqueue_update_task as enqueue_update_task_async

    task = await _verify_task_access(task_id, org, auth)
    project_id = _project_id_for_policy(task)

    group_id = str(org.id)
    # A status change's completion record is decided under the entity lock,
    # from the status read there: in _write_task_row for a sync write and in
    # the update_task job for a queued one.
    update_data = _build_update_data(request, str(user.id))
    idempotency_path = f"/tasks/{task_id}"
    # The mirror flag joins the replay hash only when it is set, so a status
    # write whose receipt was stored before the flag existed still replays.
    body = request.model_dump(mode="json")
    if not request.mirrors_source_status:
        body.pop("mirrors_source_status", None)
    idempotency_payload = {
        "body": body,
        "sync": sync,
        **({"replay_interrupted": False} if replay_interrupted is False else {}),
    }
    replayed = await replay_idempotent_response(
        http_request,
        organization_id=org.id,
        principal_id=str(user.id),
        method="PATCH",
        path=idempotency_path,
        payload=idempotency_payload,
        response_model=TaskActionResponse,
        content_session=None,
        replay_interrupted=replay_interrupted is not False,
    )
    if replayed is not None:
        return replayed

    if request.mirrors_source_status and not sync:
        # The mirror marks one write, decided under the lock that write holds;
        # a queued update would decide it later, against another status.
        raise HTTPException(status_code=422, detail="mirrors_source_status requires sync=true")

    has_dep_changes = bool(request.add_depends_on or request.remove_depends_on)
    if len(update_data) <= 1 and not has_dep_changes:  # only modified_by
        raise HTTPException(status_code=400, detail="No fields to update")

    # What the task no longer waits for can be gone, or closed to the caller. It
    # isn't looked at, so the answer is the same for any ID.
    await verify_named_tasks(request.add_depends_on, request.parent_task_id, org, auth)
    if request.epic_id:
        runtime = await get_task_graph_runtime(group_id)
        await policy.verify_epic(auth, runtime.entity_manager, request.epic_id, project_id)

    # --- Async fast path (default) ---
    if not sync and request.expected_revision is None:
        job_id = await enqueue_update_task_async(
            task_id,
            update_data,
            group_id,
            epic_id=request.epic_id,
            new_status=request.status.value if request.status else None,
            add_depends_on=request.add_depends_on,
            remove_depends_on=request.remove_depends_on,
        )
        response = TaskActionResponse(
            success=True,
            action="update_task",
            task_id=task_id,
            message="Update queued",
            data={"job_id": job_id, **update_data},
            warnings=await assignment_warnings(group_id, task, request.assignees),
            mutation_receipt=mutation_receipt(
                http_request,
                applied=False,
                revision=None,
                affected_records=[f"entity:{task_id}"],
            ),
        )
        await save_idempotent_response(
            http_request,
            organization_id=org.id,
            principal_id=str(user.id),
            method="PATCH",
            path=idempotency_path,
            payload=idempotency_payload,
            response=response,
            status_code=200,
            content_session=None,
        )
        return response

    # --- Inline path (?sync=true, or a guarded update) ---
    async with _locked_task_write(group_id, task_id) as runtime:
        updated_revision = idempotent_progress(http_request).get("revision")
        if updated_revision is None:
            if request.epic_id:
                # Again under the lock: the epic has to exist as the task joins it.
                await policy.verify_epic(auth, runtime.entity_manager, request.epic_id, project_id)
            updated = await _write_task_row(runtime, task_id, request, update_data)
            updated_revision = getattr(updated, "revision", 1)
            await note_saved_progress(http_request, {"revision": updated_revision})
        else:
            # An interrupted run of this request saved the row. The revision it
            # made would refuse the same write now.
            updated = await runtime.entity_manager.get(task_id)
        epic_started = await _link_updated_task(runtime, task_id, request, updated)
        await enqueue_owed_embedding(updated, group_id)

        await _broadcast_task_update(task_id, "update_task", update_data, org_id=group_id)

        response = TaskActionResponse(
            success=True,
            action="update_task",
            task_id=task_id,
            message=f"Task updated: {', '.join(update_data.keys())}",
            data={
                **update_data,
                "revision": updated_revision,
                **({"epic_started": epic_started} if epic_started else {}),
            },
            warnings=await assignment_warnings(group_id, updated, request.assignees),
            mutation_receipt=mutation_receipt(
                http_request,
                applied=True,
                revision=updated_revision,
                affected_records=[f"entity:{task_id}"],
            ),
        )
        await save_idempotent_response(
            http_request,
            organization_id=org.id,
            principal_id=str(user.id),
            method="PATCH",
            path=idempotency_path,
            payload=idempotency_payload,
            response=response,
            status_code=200,
            content_session=None,
        )
        return response


@asynccontextmanager
async def _locked_task_write(group_id: str, task_id: str) -> AsyncGenerator[Any]:
    """The task's entity lock and graph runtime that every synchronous task write runs under.

    A held lock answers with the retryable locked error, a stale
    ``expected_revision`` with 409, and anything unexpected with a 500 that
    leaks no internals.
    """
    from sibyl.locks import LockAcquisitionError

    try:
        async with entity_lock(group_id, task_id, blocking=True) as lock_token:
            if not lock_token:
                raise entity_locked()
            yield await get_task_graph_runtime(group_id)
    except LockAcquisitionError as e:
        raise entity_locked() from e
    except (HTTPException, WriteRefusedError):
        raise
    except RevisionConflictError as e:
        raise revision_conflict(e) from e
    except Exception as e:
        log.exception("update_task_failed", task_id=task_id, error=str(e))
        raise HTTPException(
            status_code=500, detail="Failed to update task. Please try again."
        ) from e


# =============================================================================
# Handing a task to another agent
# =============================================================================

# A task title on the first line of a handoff is cut to this many characters.
HANDOFF_TITLE_CHARS = 200


class AssignTaskRequest(NetAgentLabels):
    """Hand a task to a sibylnet channel, normally a person's ``@name`` agent inbox."""

    to: str = Field(description="Channel to hand the task to, such as `@ada`")
    note: str | None = Field(
        default=None,
        max_length=MAX_BODY_CHARS,
        description="Context for whoever picks the task up, posted under the first line",
    )

    @field_validator("to")
    @classmethod
    def _to(cls, value: str) -> str:
        return normalize_channel(value)

    @field_validator("note")
    @classmethod
    def _note(cls, value: str | None) -> str | None:
        return (value.strip() or None) if value is not None else None


class UnassignTaskRequest(NetAgentLabels):
    """Take a sibylnet channel off a task's assignees."""

    assignee: str = Field(description="Channel to take off the task, such as `@ada`")

    @field_validator("assignee")
    @classmethod
    def _assignee(cls, value: str) -> str:
        return normalize_channel(value)


class TaskAssignResponse(BaseModel):
    """The task as it stands after the change, and the notice posted about it.

    Absent values default to null, so a response saved for idempotent replay
    reads back as it was sent.
    """

    task: EntityResponse
    changed: bool = Field(description="Whether the task's assignees changed")
    message: NetMessage | None = Field(
        default=None,
        description=(
            "The notice posted to the channel on thread `task:<task_id>`; null when an "
            "unassign found nothing to remove, or when the channel can't open the task"
        ),
    )
    warnings: list[str] = Field(
        default_factory=list,
        description="Why the channel was not told about the task, and what to do about it",
    )
    mutation_receipt: MutationReceipt | None = None


def _same_channel(assignee: object, channel: str) -> bool:
    return str(assignee).strip().lower() == channel


def _title_line(name: object) -> str:
    title = " ".join(str(name or "").split()) or "(untitled task)"
    return title[:HANDOFF_TITLE_CHARS]


def _handoff_title(entity: Any) -> str:
    return _title_line(getattr(entity, "name", ""))


def _task_entity_response(entity: Any) -> EntityResponse:
    """The task the way ``GET /entities/{id}`` returns it, without related entities."""
    metadata = dict(getattr(entity, "metadata", {}) or {})
    return EntityResponse(
        id=entity.id,
        revision=getattr(entity, "revision", None),
        entity_type=entity.entity_type,
        name=entity.name,
        description=entity.description or "",
        content=(entity.content or "")[:50000],
        category=getattr(entity, "category", None) or metadata.get("category"),
        languages=getattr(entity, "languages", None) or metadata.get("languages", []) or [],
        tags=getattr(entity, "tags", None) or metadata.get("tags", []) or [],
        metadata=metadata,
        source_file=getattr(entity, "source_file", None),
        created_at=getattr(entity, "created_at", None),
        updated_at=getattr(entity, "updated_at", None),
    )


# How often a change is decided when somebody else keeps changing the task.
_LOOKS = 5


async def _change_assignees(
    task_id: str,
    org: AuthOrganization,
    auth: AuthContext,
    *,
    change: Callable[[list[str]], list[str]],
    before_write: Callable[[], Awaitable[None]],
) -> tuple[Any, bool]:
    """Apply ``change`` to the task's assignees through the synchronous update path.

    The assignees are read under the task's lock, so concurrent assigns all
    land. A change that leaves the list as it was writes and broadcasts
    nothing, and the task comes back as it stands. ``before_write`` runs
    under the lock once a write is decided and before it is made.

    The caller sees the task that comes back, so access is checked on the row
    read here, and a row that changes before the write is checked again.
    """
    group_id = str(org.id)
    async with _locked_task_write(group_id, task_id) as runtime:
        for _ in range(_LOOKS):
            current = await _verify_task_access(task_id, org, auth)
            assignees = [str(entry) for entry in (current.metadata.get("assignees") or [])]
            wanted = change(assignees)
            if wanted == assignees:
                return current, False
            await before_write()
            request = UpdateTaskRequest(
                assignees=wanted, expected_revision=current.observed_revision
            )
            update_data = _build_update_data(request, _task_principal_id(auth))
            with suppress(RevisionConflictError):
                updated = await _write_task_row(runtime, task_id, request, update_data)
                await _broadcast_task_update(task_id, "update_task", update_data, org_id=group_id)
                return updated, True
        raise entity_locked()


async def _hand_off(
    *,
    task_id: str,
    route_action: str,
    channel: str,
    request: NetAgentLabels,
    http_request: Request,
    org: AuthOrganization,
    auth: AuthContext,
    change: Callable[[list[str], str], list[str]],
    notice: Callable[[str], str],
    post_unchanged: bool,
    require_inbox: bool,
) -> TaskAssignResponse:
    """Change a task's assignees, then post the notice on its ``task:<id>`` thread.

    The caller needs the write access a task update needs, inside the API
    key's project grants, because the notice names the task's project, which
    is the pin of every ``task:<id>`` thread, and so lands its distillation in
    that project's memory.

    A channel whose readers can't open the task is not told about it. The
    change is made all the same, and the answer says why nothing was posted.

    The task is written first. Under its lock, once a write is decided and
    before it is made, the run notes on its ``Idempotency-Key`` claim that a
    notice is owed. A retry that takes over an interrupted run finds the
    assignees already changed, reads that note, and posts the notice the
    first run never did.
    """
    await _verify_task_access(task_id, org, auth)
    group_id = str(org.id)
    channel = await resolve_inbox(group_id, auth, channel)
    if require_inbox:
        await refuse_unknown_inbox(group_id, channel)
    principal_id = _task_principal_id(auth)
    path = f"/tasks/{task_id}/{route_action}"
    idempotency_payload = {"body": request.model_dump(mode="json")}
    replayed = await replay_idempotent_response(
        http_request,
        organization_id=org.id,
        principal_id=principal_id,
        method="POST",
        path=path,
        payload=idempotency_payload,
        response_model=TaskAssignResponse,
        content_session=None,
    )
    if replayed is not None:
        return replayed

    earlier = idempotent_progress(http_request)

    async def owe_notice() -> None:
        await record_idempotent_progress(http_request, {"notice_owed": True, "changed": True})

    task, changed = await _change_assignees(
        task_id,
        org,
        auth,
        change=lambda assignees: change(assignees, channel),
        before_write=owe_notice,
    )
    changed = changed or earlier.get("changed") is True
    owed = changed or post_unchanged or earlier.get("notice_owed") is True
    # Taking off an assignee written before handles existed, an @name nobody
    # holds, still works; only its notice, which nobody would read, is skipped.
    told = owed and await channel_can_open(group_id, channel, task)
    message: NetMessage | None = None
    if told:
        project_id = _project_id_for_policy(task)
        record = await deliver_net_message(
            organization_id=group_id,
            ctx=auth,
            message_id=new_message_id(),
            channel=channel,
            thread=f"{TASK_THREAD_PREFIX}{task_id}",
            kind="message",
            body=notice(_handoff_title(task)),
            project_id=project_id,
            agent=request.agent,
            session=request.session,
            thread_pin=project_id,
        )
        message = net_message(record, await caller_author(group_id, auth))

    revision = getattr(task, "revision", None)
    response = TaskAssignResponse(
        task=_task_entity_response(task),
        changed=changed,
        message=message,
        warnings=[cannot_open(channel, task)] if require_inbox and not told else [],
        mutation_receipt=mutation_receipt(
            http_request,
            applied=changed or message is not None,
            revision=revision if type(revision) is int else None,
            affected_records=[
                *([f"entity:{task_id}"] if changed else []),
                *([f"net_message:{message.id}"] if message is not None else []),
            ],
        ),
    )
    await save_idempotent_response(
        http_request,
        organization_id=org.id,
        principal_id=principal_id,
        method="POST",
        path=path,
        payload=idempotency_payload,
        response=response,
        status_code=200,
        content_session=None,
    )
    return response


@router.post("/{task_id}/assign", response_model=TaskAssignResponse)
@handle_workflow_errors("assign_task")
@serialize_idempotent_request
async def assign_task(
    task_id: str,
    request: AssignTaskRequest,
    http_request: Request = _REQUEST_AUTO_INJECT_SENTINEL,
    org: AuthOrganization = Depends(get_current_organization),
    auth: AuthContext = Depends(get_auth_context),
) -> TaskAssignResponse:
    """Hand a task to a channel: add it to the assignees and post the handoff there.

    The channel joins the assignees once; assigning it again leaves the task
    alone but posts the handoff again, so a fresh note reaches the receiver.
    The handoff lands on thread ``task:<task_id>`` in the channel, pinned to
    the task's project: first line ``Assigned: <title>``, then the note, then
    the task id. ``Idempotency-Key`` makes a retried assign post once.

    A channel that can't open the task joins the assignees and hears nothing:
    ``message`` is null, and ``warnings`` says what to do about it.
    """
    return await _hand_off(
        task_id=task_id,
        route_action="assign",
        channel=request.to,
        request=request,
        http_request=http_request,
        org=org,
        auth=auth,
        change=lambda assignees, inbox: (
            assignees
            if any(_same_channel(entry, inbox) for entry in assignees)
            else [*assignees, inbox]
        ),
        notice=lambda title: assignment_body(title, task_id, request.note),
        post_unchanged=True,
        require_inbox=True,
    )


@router.post("/{task_id}/unassign", response_model=TaskAssignResponse)
@handle_workflow_errors("unassign_task")
@serialize_idempotent_request
async def unassign_task(
    task_id: str,
    request: UnassignTaskRequest,
    http_request: Request = _REQUEST_AUTO_INJECT_SENTINEL,
    org: AuthOrganization = Depends(get_current_organization),
    auth: AuthContext = Depends(get_auth_context),
) -> TaskAssignResponse:
    """Take a channel off a task's assignees and post a one-line notice on its thread.

    A channel that was not assigned leaves the task alone and posts nothing.
    An ``@name`` no member holds, left over from before handles, is still
    taken off; its notice is skipped, since nobody would read it.
    """
    return await _hand_off(
        task_id=task_id,
        route_action="unassign",
        channel=request.assignee,
        request=request,
        http_request=http_request,
        org=org,
        auth=auth,
        change=lambda assignees, inbox: [
            entry for entry in assignees if not _same_channel(entry, inbox)
        ],
        notice=lambda title: unassignment_body(title, task_id),
        post_unchanged=False,
        require_inbox=False,
    )


# =============================================================================
# Telling a task's channels when it changes state
# =============================================================================

# How a transition reads on the task's thread, by the action that made it.
_TRANSITION_LABELS: dict[WorkItemAction, str] = {
    WorkItemAction.START_TASK: "Started",
    WorkItemAction.BLOCK_TASK: "Blocked",
    WorkItemAction.UNBLOCK_TASK: "Unblocked",
    WorkItemAction.SUBMIT_REVIEW: "In review",
    WorkItemAction.COMPLETE_TASK: "Completed",
    WorkItemAction.ARCHIVE_TASK: "Archived",
}
# A block reason or a pull request link under the first line is cut to this.
TRANSITION_DETAIL_CHARS = 1000


def transition_body(label: str, title: str, task_id: str, detail: str | None) -> str:
    """``<Label>: <title> (task <task_id>)``, then the detail when there is one."""
    first = f"{label}: {title} (task {task_id})"
    detail = (detail or "").strip()[:TRANSITION_DETAIL_CHARS]
    return normalize_body(f"{first}\n{detail}" if detail else first)


def _status_of(entity: Any) -> str | None:
    """A task's status as the access check read it, before the transition ran."""
    metadata = getattr(entity, "metadata", None)
    status = (metadata.get("status") if isinstance(metadata, dict) else None) or getattr(
        entity, "status", None
    )
    return str(getattr(status, "value", status)) if status else None


async def announce_transition(
    *,
    group_id: str,
    task_id: str,
    transition: WorkItemTransition,
    previous_status: str | None,
    detail: str | None,
    auth: AuthContext,
) -> list[str]:
    """Post a task's transition as an event on its thread in each channel it is assigned to.

    Whoever handed the task off, and anyone watching ``task:<id>``, hears that
    it started, blocked or finished without polling the task. The event is
    posted as the caller, pinned to the task's project like the handoff, and
    it never asks for distillation: the task already holds the fact.

    A transition that leaves the status where it was posts nothing, so an
    agent that starts its task again each session wakes nobody.
    ``previous_status`` is the status the access check read, ahead of the
    task's lock: two callers racing the same transition can both post it.

    The task is the state and is written by the time this runs, so a notice
    that cannot be posted is logged and never fails the transition. A key
    held to other projects posts nothing, and a channel that can't open the
    task hears nothing. Returns the records posted, as a mutation receipt names
    them.
    """
    label = _TRANSITION_LABELS.get(transition.action)
    channels = assigned_channels(transition.task_data.get("assignees"))
    if label is None or not channels or previous_status == transition.status:
        return []
    thread = f"{TASK_THREAD_PREFIX}{task_id}"
    posted: list[str] = []
    try:
        task = await thread_task(group_id, thread)
        if task is None:
            return []
        project_id = _project_id_for_policy(task)
        if project_id is not None:
            await authorize_project_naming(auth, project_id)
        elif auth.api_key_project_ids is not None:
            return []
        body = transition_body(label, _title_line(transition.name), task_id, detail)
        for channel in channels:
            if not await channel_can_open(group_id, channel, task):
                continue
            record = await deliver_net_message(
                organization_id=group_id,
                ctx=auth,
                message_id=new_message_id(),
                channel=channel,
                thread=thread,
                kind="event",
                body=body,
                project_id=project_id,
                agent=None,
                session=None,
                thread_pin=project_id,
            )
            posted.append(f"net_message:{record.id}")
    except Exception as exc:
        log.warning(
            "task_transition_notice_failed",
            task_id=task_id,
            action=transition.action.value,
            posted=len(posted),
            error=str(exc),
        )
    return posted


# =============================================================================
# Task Notes
# =============================================================================


class CreateNoteRequest(BaseModel):
    """Request to create a note on a task."""

    content: str
    author_type: AuthorType = AuthorType.USER
    author_name: str = ""


class NoteResponse(BaseModel):
    """Response for a single note."""

    id: str
    task_id: str
    content: str
    author_type: str
    author_name: str
    created_at: str
    status: str | None = None  # None = created, "pending" = queued for async creation
    mutation_receipt: MutationReceipt | None = None


class NotesListResponse(BaseModel):
    """Response for listing notes."""

    notes: list[NoteResponse]
    count: int


@router.post("/{task_id}/notes", response_model=NoteResponse)
@handle_workflow_errors("create_note")
@serialize_idempotent_request
async def create_note(
    task_id: str,
    http_request: Request,
    request: CreateNoteRequest,
    org: AuthOrganization = Depends(get_current_organization),
    user: AuthUser = Depends(get_current_user),
    auth: AuthContext = Depends(get_auth_context),
) -> NoteResponse:
    """Create a note on a task.

    If the task is still being created asynchronously, the note will be queued
    and processed when the task materializes. The response will have status="pending".
    """
    from datetime import UTC, datetime

    from sibyl.jobs.pending import is_pending, queue_pending_operation

    await _verify_task_access(task_id, org, auth, kinds=_TASK_OR_EPIC)

    group_id = str(org.id)
    idempotency_path = f"/tasks/{task_id}/notes"
    idempotency_payload = {"body": request.model_dump(mode="json")}
    replayed = await replay_idempotent_response(
        http_request,
        organization_id=org.id,
        principal_id=str(user.id),
        method="POST",
        path=idempotency_path,
        payload=idempotency_payload,
        response_model=NoteResponse,
        content_session=None,
    )
    if replayed is not None:
        return replayed

    plan, _ = await _planned_write(
        http_request,
        {"note_id": f"note_{uuid.uuid4()}", "created_at": datetime.now(UTC).isoformat()},
    )
    note_id = plan["note_id"]
    created_at = datetime.fromisoformat(plan["created_at"])

    # Check if task is still being created asynchronously
    pending = await is_pending(task_id)
    if pending:
        # Queue the note operation to run when task materializes
        op_id = await queue_pending_operation(
            entity_id=task_id,
            operation="add_note",
            payload={
                "note_id": note_id,
                "content": request.content,
                "author_type": request.author_type.value,
                "author_name": request.author_name,
                "created_at": created_at.isoformat(),
                "user_id": str(user.id),
            },
            user_id=str(user.id),
        )

        log.info(
            "create_note_queued",
            note_id=note_id,
            task_id=task_id,
            op_id=op_id,
        )

        await broadcast_event(
            WSEvent.NOTE_PENDING,
            {"id": note_id, "task_id": task_id, "op_id": op_id},
            org_id=group_id,
        )

        response = NoteResponse(
            id=note_id,
            task_id=task_id,
            content=request.content,
            author_type=request.author_type.value,
            author_name=request.author_name,
            created_at=created_at.isoformat(),
            status="pending",
            mutation_receipt=mutation_receipt(
                http_request,
                applied=False,
                revision=None,
                affected_records=[f"entity:{note_id}"],
            ),
        )
        await save_idempotent_response(
            http_request,
            organization_id=org.id,
            principal_id=str(user.id),
            method="POST",
            path=idempotency_path,
            payload=idempotency_payload,
            response=response,
            status_code=200,
            content_session=None,
        )
        return response

    # Task exists - create note synchronously
    runtime = await get_task_graph_runtime(group_id)

    # Verify task exists in graph
    task = await runtime.entity_manager.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail=f"Task not found: {task_id}")

    stored = await write_task_note(
        task,
        entity_manager=runtime.entity_manager,
        relationship_manager=runtime.relationship_manager,
        note_id=note_id,
        content=request.content,
        author_type=request.author_type,
        author_name=request.author_name,
        created_at=created_at,
        created_by=str(user.id),
    )

    log.info(
        "create_note_success",
        note_id=note_id,
        task_id=task_id,
        author_type=request.author_type,
    )

    await broadcast_event(
        WSEvent.NOTE_CREATED,
        {"id": note_id, "task_id": task_id, "author_type": request.author_type.value},
        org_id=group_id,
    )

    response = NoteResponse(
        id=note_id,
        task_id=task_id,
        content=request.content,
        author_type=request.author_type.value,
        author_name=request.author_name,
        created_at=created_at.isoformat(),
        mutation_receipt=mutation_receipt(
            http_request,
            applied=True,
            revision=stored.revision,
            affected_records=[f"entity:{note_id}"],
        ),
    )
    await save_idempotent_response(
        http_request,
        organization_id=org.id,
        principal_id=str(user.id),
        method="POST",
        path=idempotency_path,
        payload=idempotency_payload,
        response=response,
        status_code=200,
        content_session=None,
    )
    return response


@router.get("/{task_id}/notes", response_model=NotesListResponse)
@handle_workflow_errors("list_notes")
async def list_notes(
    task_id: str,
    limit: int = 50,
    org: AuthOrganization = Depends(get_current_organization),
    auth: AuthContext = Depends(get_auth_context),
) -> NotesListResponse:
    """List the notes on a task that the caller may read, newest first."""
    # Read access is sufficient for listing notes
    task = await _verify_task_access(
        task_id, org, auth, required_role=ProjectRole.VIEWER, kinds=_TASK_OR_EPIC
    )
    projects = await policy.accessible_project_ids_for_read(auth)
    if project_id := _project_id_for_policy(task):
        projects.add(project_id)

    group_id = str(org.id)
    runtime = await get_task_graph_runtime(group_id)
    notes_entities = await readable_task_notes(
        task_id,
        entity_manager=runtime.entity_manager,
        group_id=group_id,
        reader=policy.reader_of(auth, projects),
        limit=limit,
    )

    notes = []
    for entity in notes_entities:
        metadata = entity.metadata or {}
        notes.append(
            NoteResponse(
                id=entity.id,
                task_id=metadata.get("task_id", task_id),
                content=entity.content,
                author_type=metadata.get("author_type", "user"),
                author_name=metadata.get("author_name", ""),
                created_at=entity.created_at.isoformat() if entity.created_at else "",
            )
        )

    return NotesListResponse(notes=notes, count=len(notes))
