"""Unified work-item state-transition service.

A work item is a task; a task with children is an epic (W14). This module is
the single place where a transition acquires the entity lock, performs the
domain transition through the core ``TaskWorkflowEngine``, refreshes the parent
project's activity timestamp, and broadcasts the WebSocket event. REST handlers
and the MCP ``manage()`` dispatcher both route through here, so neither surface
can drift from the other or silently skip locking and broadcasting (audit H8).

The domain change itself lives in ``sibyl_core``; the lock, broadcast, and
project-activity side effects are apps/api concerns and stay here. Core never
imports this module.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

import structlog
from pydantic import TypeAdapter

from sibyl.api.event_types import WSEvent
from sibyl.api.idempotency import idempotent_progress, note_saved_progress
from sibyl.api.websocket import broadcast_event
from sibyl.locks import entity_lock
from sibyl.persistence.auth_runtime import get_member_handle
from sibyl.persistence.graph_runtime import (
    get_task_graph_runtime,
    touch_graph_entity_bookkeeping,
    update_graph_entity,
)
from sibyl_core.errors import EntityNotFoundError
from sibyl_core.models.entities import EntityType
from sibyl_core.tasks.completion import status_edit_completion_updates
from sibyl_core.tasks.workflow import TaskWorkflowEngine
from sibyl_core.tools.helpers import _project_id_for_policy

log = structlog.get_logger()


class WorkItemAction(StrEnum):
    """Lifecycle transitions shared by tasks and epics."""

    START_TASK = "start_task"
    BLOCK_TASK = "block_task"
    UNBLOCK_TASK = "unblock_task"
    SUBMIT_REVIEW = "submit_review"
    COMPLETE_TASK = "complete_task"
    ARCHIVE_TASK = "archive_task"
    START_EPIC = "start_epic"
    COMPLETE_EPIC = "complete_epic"
    ARCHIVE_EPIC = "archive_epic"


TASK_TRANSITIONS: frozenset[WorkItemAction] = frozenset(
    {
        WorkItemAction.START_TASK,
        WorkItemAction.BLOCK_TASK,
        WorkItemAction.UNBLOCK_TASK,
        WorkItemAction.SUBMIT_REVIEW,
        WorkItemAction.COMPLETE_TASK,
        WorkItemAction.ARCHIVE_TASK,
    }
)
EPIC_TRANSITIONS: frozenset[WorkItemAction] = frozenset(
    {
        WorkItemAction.START_EPIC,
        WorkItemAction.COMPLETE_EPIC,
        WorkItemAction.ARCHIVE_EPIC,
    }
)


@dataclass(frozen=True, slots=True)
class WorkItemTransition:
    """Canonical result of a work-item transition.

    ``status`` is the entity's status after the transition. ``fields`` carries
    the transition-specific values a caller surfaces in its response (branch
    name, pr url, learnings).
    """

    action: WorkItemAction
    item_id: str
    entity_type: EntityType
    status: str
    name: str
    revision: int | None = None
    fields: dict[str, Any] = field(default_factory=dict)
    task_data: dict[str, Any] = field(default_factory=dict)
    """JSON dump of the transitioned task; empty for epic transitions. Used by
    callers that enqueue follow-up jobs (learning capture)."""

    @property
    def response_data(self) -> dict[str, Any]:
        """Status plus transition fields, the shape route responses expose."""
        revision = {"revision": self.revision} if self.revision is not None else {}
        return {"status": self.status, **revision, **self.fields}


_TRANSITION = TypeAdapter(WorkItemTransition)


def epic_refusal(epic: Any, epic_id: str, project_id: str | None) -> str | None:
    """Why a task of ``project_id`` cannot belong to ``epic``, or None when it can.

    Progress counts, project filters and access all follow the project, so a
    task whose epic lives elsewhere would be missing from one of two boards.
    """
    if not epic or epic.entity_type != EntityType.EPIC:
        return f"Entity {epic_id} is not an epic"
    epic_project = _project_id_for_policy(epic)
    if epic_project and project_id and epic_project != project_id:
        return f"Epic {epic_id} belongs to another project"
    return None


def _broadcast_entity_type(entity_type: EntityType) -> str:
    return "epic" if entity_type == EntityType.EPIC else "task"


async def _broadcast(
    item_id: str,
    action: WorkItemAction,
    entity_type: EntityType,
    status: str,
    *,
    group_id: str,
) -> None:
    await broadcast_event(
        WSEvent.ENTITY_UPDATED,
        {
            "id": item_id,
            "entity_type": _broadcast_entity_type(entity_type),
            "action": action.value,
            "status": status,
        },
        org_id=group_id,
    )


@dataclass(frozen=True, slots=True)
class _TransitionOutcome:
    """Internal per-action result before the wrapper assembles the response."""

    status: str
    name: str
    response_fields: dict[str, Any]
    task: Any | None = None

    @property
    def revision(self) -> int | None:
        revision = getattr(self.task, "revision", None)
        return revision if isinstance(revision, int) else None


async def _run_task_transition(
    workflow: TaskWorkflowEngine,
    action: WorkItemAction,
    item_id: str,
    payload: dict[str, Any],
    expected_revision: int | None,
    actor_id: str | None = None,
) -> _TransitionOutcome:
    """Apply a task-style transition via the core engine.

    Project-activity is updated inside the engine for these transitions, so the
    wrapper does not touch it again.
    """
    revision_kwargs = (
        {"expected_revision": expected_revision} if expected_revision is not None else {}
    )
    if action == WorkItemAction.START_TASK:
        task = await workflow.start_task(
            item_id,
            payload.get("assignee"),
            **revision_kwargs,
        )
        fields = {"branch_name": task.branch_name}
        return _TransitionOutcome(task.status.value, task.name, fields, task)

    if action == WorkItemAction.BLOCK_TASK:
        reason = payload.get("reason", "No reason provided")
        task = await workflow.block_task(
            item_id,
            reason,
            **revision_kwargs,
        )
        return _TransitionOutcome(task.status.value, task.name, {"reason": reason}, task)

    if action == WorkItemAction.UNBLOCK_TASK:
        task = await workflow.unblock_task(item_id, **revision_kwargs)
        return _TransitionOutcome(task.status.value, task.name, {}, task)

    if action == WorkItemAction.SUBMIT_REVIEW:
        commit_shas = payload.get("commit_shas") or []
        pr_url = payload.get("pr_url")
        task = await workflow.submit_for_review(
            item_id,
            commit_shas,
            pr_url,
            **revision_kwargs,
        )
        fields = {"pr_url": task.pr_url}
        return _TransitionOutcome(task.status.value, task.name, fields, task)

    if action == WorkItemAction.COMPLETE_TASK:
        # create_episode stays False: learning artifacts are enqueued as
        # background jobs by the calling surface, not built inline here.
        task = await workflow.complete_task(
            item_id,
            payload.get("actual_hours"),
            payload.get("learnings") or "",
            create_episode=False,
            completed_by=actor_id,
            **revision_kwargs,
        )
        fields = {"learnings": payload.get("learnings")}
        return _TransitionOutcome(task.status.value, task.name, fields, task)

    # ARCHIVE_TASK
    task = await workflow.archive_task(
        item_id,
        payload.get("reason") or "",
        **revision_kwargs,
    )
    return _TransitionOutcome(task.status.value, task.name, {}, task)


async def _run_epic_transition(
    group_id: str,
    action: WorkItemAction,
    item_id: str,
    payload: dict[str, Any],
    entity: Any | None,
) -> _TransitionOutcome:
    """Apply an epic-style transition as a direct status write.

    Epics persist a stored status (not yet derived); these mirror the existing
    REST epic write exactly. Project-activity is refreshed by the wrapper.
    """
    name = getattr(entity, "name", "") if entity is not None else ""

    if action == WorkItemAction.START_EPIC:
        await update_graph_entity(group_id, item_id, {"status": "in_progress"})
        return _TransitionOutcome("in_progress", name, {})

    if action == WorkItemAction.COMPLETE_EPIC:
        learnings = payload.get("learnings")
        updates: dict[str, Any] = {
            "status": "completed",
            "completed_date": datetime.now(UTC).isoformat(),
        }
        if learnings:
            updates["learnings"] = learnings
        await update_graph_entity(group_id, item_id, updates)
        fields = {"learnings": learnings or ""}
        return _TransitionOutcome("completed", name, fields)

    # ARCHIVE_EPIC
    reason = {"archive_reason": payload["reason"]} if payload.get("reason") else {}
    await update_graph_entity(group_id, item_id, {"status": "archived", **reason})
    return _TransitionOutcome("archived", name, {})


async def status_edit_completion(
    entity_manager: Any,
    task_id: str,
    next_status: object,
    *,
    actor_id: str | None,
    mirrors_source: bool = False,
) -> dict[str, Any]:
    """The completion record a plain status edit writes, read inside the caller's lock.

    Callers hold the task's entity lock, so the status read here is the one
    the write replaces. ``mirrors_source`` is the migration's mark on its own
    status write (see ``status_edit_completion_updates``).
    """
    try:
        current = await entity_manager.get(task_id)
    except (EntityNotFoundError, KeyError):
        # Gone since the caller's check: the write that follows reports it.
        return {}
    metadata = getattr(current, "metadata", None) or {}
    return status_edit_completion_updates(
        metadata,
        metadata.get("status") or getattr(current, "status", None),
        next_status,
        actor_id=actor_id,
        mirrors_source=mirrors_source,
    )


async def _touch_project_activity(group_id: str, entity: Any) -> None:
    """Refresh the parent project's last_activity_at after an epic transition.

    Task transitions already do this inside the engine; epics write status
    directly, so the activity bump lives here to match REST behavior. It is
    bookkeeping on the project, not an edit, so it leaves the project's
    revision alone. Failure here must not fail the transition.
    """
    metadata = getattr(entity, "metadata", None) or {}
    project_id = metadata.get("project_id")
    if not project_id:
        return
    try:
        await touch_graph_entity_bookkeeping(
            group_id,
            project_id,
            {"last_activity_at": datetime.now(UTC).isoformat()},
        )
    except Exception as exc:
        log.warning(
            "work_item_project_activity_failed",
            project_id=project_id,
            entity_id=getattr(entity, "id", None),
            error=str(exc),
        )


async def transition_once(
    request: object, run: Callable[..., Awaitable[WorkItemTransition]], *args: Any, **kwargs: Any
) -> WorkItemTransition:
    """Run a transition, or return the one an interrupted run of ``request`` made.

    Running it again would meet the revision the first run made, and refuse
    the caller's own write as somebody else's.
    """
    if made := idempotent_progress(request).get("transition"):
        return _TRANSITION.validate_python(made)
    result = await run(*args, **kwargs)
    await note_saved_progress(request, {"transition": _TRANSITION.dump_python(result, mode="json")})
    return result


async def transition_work_item(
    group_id: str,
    item_id: str,
    action: WorkItemAction,
    *,
    payload: dict[str, Any] | None = None,
    entity: Any | None = None,
    broadcast: bool = True,
    expected_revision: int | None = None,
    actor_id: str | None = None,
) -> WorkItemTransition:
    """Perform a locked, broadcasting work-item transition.

    Acquires the entity lock, runs the domain transition through the core
    workflow engine (tasks) or a direct status write (epics), refreshes project
    activity, and broadcasts the change. The single wrapper REST and MCP share.

    Args:
        group_id: Organization scope (graph namespace).
        item_id: Task or epic UUID.
        action: The transition to apply.
        payload: Transition-specific inputs (assignee, reason, learnings, ...).
        entity: Pre-loaded entity from the caller's access check; reused to
            avoid a redundant read and to source the epic's project_id.
        broadcast: Whether to emit the WebSocket event (default True).
        actor_id: Authenticated user performing the transition. A completion
            records it, so the row says who finished the task, and a start
            without an assignee assigns the user's handle. It comes from the
            caller's credentials, never from ``payload``.

    Returns:
        The canonical transition result.

    Raises:
        LockAcquisitionError: If the entity lock cannot be acquired.
        InvalidTransitionError: If the task transition is disallowed.
        EntityNotFoundError: If a task transition targets a missing entity.
    """
    payload = payload or {}
    if action == WorkItemAction.START_TASK and actor_id and not payload.get("assignee"):
        handle = await get_member_handle(organization_id=group_id, user_id=actor_id)
        payload = {**payload, "assignee": handle}

    async with entity_lock(group_id, item_id, blocking=True) as lock_token:
        if not lock_token:
            from sibyl.locks import LockAcquisitionError

            raise LockAcquisitionError(item_id, group_id, "locked")

        if action in TASK_TRANSITIONS:
            runtime = await get_task_graph_runtime(group_id)
            workflow = TaskWorkflowEngine(
                runtime.entity_manager,
                runtime.relationship_manager,
                runtime.client,
                group_id,
            )
            outcome = await _run_task_transition(
                workflow,
                action,
                item_id,
                payload,
                expected_revision,
                actor_id,
            )
            entity_type = EntityType.TASK
        else:
            outcome = await _run_epic_transition(group_id, action, item_id, payload, entity)
            entity_type = EntityType.EPIC
            await _touch_project_activity(group_id, entity)

    if broadcast:
        await _broadcast(item_id, action, entity_type, outcome.status, group_id=group_id)

    log.info(
        "work_item_transition",
        action=action.value,
        item_id=item_id,
        status=outcome.status,
        entity_type=entity_type.value,
    )

    task_data: dict[str, Any] = {}
    if outcome.task is not None and hasattr(outcome.task, "model_dump"):
        task_data = outcome.task.model_dump(mode="json")

    return WorkItemTransition(
        action=action,
        item_id=item_id,
        entity_type=entity_type,
        status=outcome.status,
        name=outcome.name,
        revision=outcome.revision,
        fields=outcome.response_fields,
        task_data=task_data,
    )
