"""What the server's MCP tools run in the graph: edits and notes, and planning.

Moving a task or an epic to another status and correcting a memory are not here.
Those are shared with REST: `work_item_workflow` in the server, and
`services.memory`.
"""

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, cast, get_args
from uuid import NAMESPACE_OID, uuid4, uuid5

import structlog

from sibyl_core.errors import (
    EntityNotFoundError,
    InvalidTransitionError,
    RevisionConflictError,
    ValidationError,
    WriteRefusedError,
)
from sibyl_core.models.entities import EntityType
from sibyl_core.services.graph_read_availability import rows_for_reader
from sibyl_core.services.graph_visibility import ReaderScope
from sibyl_core.services.memory_embedding import enqueue_owed_embedding
from sibyl_core.tasks.completion import status_edit_completion_updates
from sibyl_core.tasks.dependencies import detect_dependency_cycles
from sibyl_core.tasks.notes import write_task_note
from sibyl_core.tools.helpers import MAX_TITLE_LENGTH

log = structlog.get_logger()


@dataclass(frozen=True, slots=True)
class ManageGraphRuntime:
    client: Any
    entity_manager: Any
    relationship_manager: Any


type _GraphManagerFactory = Callable[..., Any]
_entity_manager_factory: _GraphManagerFactory | None = None
_relationship_manager_factory: _GraphManagerFactory | None = None


class _MissingGraphManager:
    def __init__(self, manager_name: str) -> None:
        self._manager_name = manager_name

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(f"{self._manager_name} factory should be patched in tests")


async def _default_get_graph_client(group_id: str | None = None) -> Any:
    from sibyl_core.services.graph_client import (
        get_surreal_graph_client,
        prepare_graph_schema,
    )

    client = await get_surreal_graph_client(str(group_id or "default"))
    await prepare_graph_schema(client)
    return client


async def get_graph_client(group_id: str | None = None) -> Any:
    return await _default_get_graph_client(group_id)


async def get_graph_runtime(group_id: str) -> ManageGraphRuntime:
    if _entity_manager_factory is None and _relationship_manager_factory is None:
        from sibyl_core.services import graph_runtime

        runtime = await graph_runtime.get_graph_runtime(str(group_id))
        return ManageGraphRuntime(
            client=runtime.client,
            entity_manager=runtime.entity_manager,
            relationship_manager=runtime.relationship_manager,
        )

    client = await get_graph_client(str(group_id))

    entity_manager = (
        _entity_manager_factory(client, group_id=str(group_id))
        if _entity_manager_factory is not None
        else _MissingGraphManager("entity_manager")
    )
    relationship_manager = (
        _relationship_manager_factory(client, group_id=str(group_id))
        if _relationship_manager_factory is not None
        else _MissingGraphManager("relationship_manager")
    )

    return ManageGraphRuntime(
        client=client,
        entity_manager=entity_manager,
        relationship_manager=relationship_manager,
    )


# =============================================================================
# Response Models
# =============================================================================


@dataclass
class ManageResponse:
    """Response from manage operation."""

    success: bool
    action: str
    entity_id: str | None = None
    message: str = ""
    data: dict[str, Any] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))


def _manage_mutation_receipt(
    data: dict[str, Any],
    *,
    applied: bool,
    revision: int | None,
    affected_records: list[str],
) -> dict[str, Any]:
    key = data.get("idempotency_key")
    idempotency_key = key.strip() if isinstance(key, str) and key.strip() else None
    return {
        "operation_id": idempotency_key or str(uuid4()),
        "applied": applied,
        "revision": revision,
        "affected_records": affected_records,
        "idempotency_key": idempotency_key,
        "replayed": False,
    }


# =============================================================================
# Action Types
# =============================================================================

# Each action category is a Literal so an invalid action is a type error at
# static call sites; the runtime frozensets below are derived from these so the
# type and the validation surface can never drift apart.

# Tasks
type TaskAction = Literal[
    "update_task",  # Update task fields
    "add_note",  # Add a note to a task
]

# Epics
type EpicAction = Literal["update_epic"]  # Update epic fields

# Analysis (no REST equivalent)
type AnalysisAction = Literal[
    "estimate",  # Estimate task effort
    "prioritize",  # Smart task ordering
    "detect_cycles",  # Find circular dependencies
    "suggest",  # Suggest knowledge for task
]

type ManageAction = TaskAction | EpicAction | AnalysisAction

TASK_ACTIONS: frozenset[str] = frozenset(get_args(TaskAction.__value__))
EPIC_ACTIONS: frozenset[str] = frozenset(get_args(EpicAction.__value__))
ANALYSIS_ACTIONS: frozenset[str] = frozenset(get_args(AnalysisAction.__value__))

ALL_ACTIONS: frozenset[str] = TASK_ACTIONS | EPIC_ACTIONS | ANALYSIS_ACTIONS

# What update_task and update_epic change. A status set here skips the workflow, for
# work that is entered after the fact.
TASK_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "description",
        "status",
        "priority",
        "complexity",
        "feature",
        "sprint",
        "assignees",
        "due_date",
        "estimated_hours",
        "actual_hours",
        "domain",
        "technologies",
        "branch_name",
        "pr_url",
        "task_order",
    }
)
EPIC_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "description",
        "status",
        "priority",
        "start_date",
        "target_date",
        "assignees",
        "tags",
        "learnings",
    }
)


# =============================================================================
# Main manage() function
# =============================================================================


async def manage(
    action: ManageAction | str,
    entity_id: str | None = None,
    data: dict[str, Any] | None = None,
    *,
    organization_id: str | None = None,
    principal_id: str | None = None,
    accessible_projects: set[str] | None = None,
    accessible_teams: set[str] | None = None,
    accessible_delegations: set[str] | None = None,
    allowed_memory_scope_keys: set[str] | None = None,
) -> ManageResponse:
    """Manage operations that modify state in the knowledge graph.

    Actions by category:

    Tasks:
        - update_task: Update task fields (data contains field updates)
        - add_note: Add a note to a task (data.content, data.author_type, data.author_name)

    Epics:
        - update_epic: Update epic fields (data contains field updates)

    Analysis:
        - estimate: Estimate task effort (entity_id = task ID)
        - prioritize: Get smart task ordering (entity_id = project ID)
        - detect_cycles: Find circular dependencies (entity_id = project ID)
        - suggest: Suggest relevant knowledge (entity_id = task ID)

    Args:
        action: The action to perform (see categories above). Static callers get
            a type error for anything outside the valid set; the MCP boundary
            still accepts a raw string and rejects unknown actions at runtime.
        entity_id: Target entity ID (required for most actions).
        data: Action-specific data dict.
        organization_id: Organization ID for graph operations (required).

    Returns:
        ManageResponse with success status, message, and action-specific data.
    """
    normalized = action.lower().strip()
    data = data or {}

    log.info("manage", action=normalized, entity_id=entity_id, data_keys=list(data.keys()))

    if normalized not in ALL_ACTIONS:
        return ManageResponse(
            success=False,
            action=normalized,
            message=f"Unknown action: {normalized}. Valid actions: {sorted(ALL_ACTIONS)}",
        )

    # Narrowed: the membership guard above proves this is a valid action.
    valid_action = cast("ManageAction", normalized)

    if not organization_id:
        return ManageResponse(
            success=False,
            action=valid_action,
            message="organization_id required for this action",
        )

    try:
        response = await _dispatch(
            valid_action,
            entity_id,
            data,
            organization_id=organization_id,
            principal_id=principal_id,
            accessible_projects=accessible_projects,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
        )
    except (
        EntityNotFoundError,
        InvalidTransitionError,
        RevisionConflictError,
        ValidationError,
        WriteRefusedError,
    ) as e:
        return ManageResponse(
            success=False,
            action=valid_action,
            entity_id=entity_id,
            message=f"Action failed: {e}",
        )
    except Exception as e:
        log.exception("manage_failed", action=valid_action, error=str(e))
        return ManageResponse(
            success=False,
            action=valid_action,
            entity_id=entity_id,
            message="The action did not finish. It may already have changed something, so look "
            "before you repeat it.",
        )

    return response


async def _dispatch(
    action: ManageAction,
    entity_id: str | None,
    data: dict[str, Any],
    *,
    organization_id: str,
    principal_id: str | None = None,
    accessible_projects: set[str] | None = None,
    accessible_teams: set[str] | None = None,
    accessible_delegations: set[str] | None = None,
    allowed_memory_scope_keys: set[str] | None = None,
) -> ManageResponse:
    """Route a validated action to its category handler (exhaustive)."""
    if action in TASK_ACTIONS:
        return await _handle_task_action(
            cast("TaskAction", action),
            entity_id,
            data,
            organization_id=organization_id,
            principal_id=principal_id,
        )
    if action in EPIC_ACTIONS:
        return await _handle_epic_action(
            cast("EpicAction", action), entity_id, data, organization_id=organization_id
        )
    return await _handle_analysis_action(
        cast("AnalysisAction", action),
        entity_id,
        data,
        organization_id=organization_id,
        reader=ReaderScope(
            user_id=principal_id,
            accessible_projects=accessible_projects,
            memory_grants=allowed_memory_scope_keys,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
        ),
    )


# =============================================================================
# Task Workflow Handlers
# =============================================================================


async def _handle_task_action(
    action: TaskAction,
    entity_id: str | None,
    data: dict[str, Any],
    *,
    organization_id: str | None,
    principal_id: str | None = None,
) -> ManageResponse:
    """Edit a task's fields, or add a note to it."""
    if not entity_id:
        return ManageResponse(
            success=False,
            action=action,
            message=f"entity_id required for {action}",
        )

    if not organization_id:
        return ManageResponse(
            success=False,
            action=action,
            message="organization_id required for task actions",
        )

    runtime = await get_graph_runtime(organization_id)
    entity_manager = runtime.entity_manager
    relationship_manager = runtime.relationship_manager

    try:
        if action == "update_task":
            return await _update_task(
                entity_manager,
                entity_id,
                data,
                organization_id=organization_id,
                principal_id=principal_id,
            )

        if action == "add_note":
            return await _add_note(
                entity_manager, relationship_manager, entity_id, data, created_by=principal_id
            )

    except InvalidTransitionError as e:
        return ManageResponse(
            success=False,
            action=action,
            entity_id=entity_id,
            message=str(e),
            data=e.details,
        )
    except RevisionConflictError as e:
        return ManageResponse(
            success=False,
            action=action,
            entity_id=entity_id,
            message=str(e),
            data=e.details,
        )

    return ManageResponse(success=False, action=action, message="Unknown task action")


async def _task_for_status_edit(
    entity_manager: Any, entity_id: str, updates: Mapping[str, Any]
) -> Any | None:
    """The task a status edit replaces, or None when there is no status or no task.

    A missing task is left for the update to report, so it still answers
    "Failed to update task" rather than raising past the handler.
    """
    if "status" not in updates:
        return None
    try:
        return await entity_manager.get(entity_id)
    except (EntityNotFoundError, KeyError):
        return None


def _title_too_long(updates: Mapping[str, Any]) -> bool:
    """Whether to refuse now. A queued update is refused by the store, where nobody sees it."""
    return len(str(updates.get("title") or "")) > MAX_TITLE_LENGTH


async def _update_task(
    entity_manager: Any,
    entity_id: str | None,
    data: dict[str, Any],
    *,
    organization_id: str | None = None,
    principal_id: str | None = None,
) -> ManageResponse:
    """Update task fields.

    Args:
        entity_manager: task entity manager
        entity_id: Task ID to update
        data: Dict containing fields to update plus optional control flags:
            - expected_revision: Refuse the update if the task is at another
            - All other fields are update values. The update is stored before
              this returns, also with the sync=False that older clients send
        organization_id: Organization ID
    """
    if not entity_id:
        return ManageResponse(
            success=False,
            action="update_task",
            message="entity_id required for update_task",
        )

    expected_revision = data.get("expected_revision")
    if expected_revision is not None and (
        isinstance(expected_revision, bool)
        or not isinstance(expected_revision, int)
        or expected_revision < 1
    ):
        return ManageResponse(
            success=False,
            action="update_task",
            entity_id=entity_id,
            message="expected_revision must be an integer greater than zero",
        )

    updates = {k: v for k, v in data.items() if k in TASK_FIELDS}

    if not updates:
        return ManageResponse(
            success=False,
            action="update_task",
            entity_id=entity_id,
            message=f"No valid fields to update. Allowed: {sorted(TASK_FIELDS)}",
        )
    if _title_too_long(updates):
        return ManageResponse(
            success=False,
            action="update_task",
            entity_id=entity_id,
            message=f"Title exceeds {MAX_TITLE_LENGTH} characters",
        )

    # The caller is the editor. The completion record a status change keeps
    # (completed_at, completed_by) is decided against the status read below, and
    # the write lands only on the revision that was read with it.
    requested_fields = list(updates)
    if principal_id:
        updates["modified_by"] = principal_id

    try:
        current = await _task_for_status_edit(entity_manager, entity_id, updates)
        if current is not None:
            current_metadata = getattr(current, "metadata", None) or {}
            updates.update(
                status_edit_completion_updates(
                    current_metadata,
                    current_metadata.get("status") or getattr(current, "status", None),
                    updates["status"],
                    actor_id=principal_id,
                )
            )
            if expected_revision is None:
                # The completion was decided from this read, so the write
                # lands only on the revision it read.
                read_revision = getattr(current, "observed_revision", None) or getattr(
                    current, "revision", None
                )
                expected_revision = read_revision if isinstance(read_revision, int) else None
        if expected_revision is None:
            result = await entity_manager.update(entity_id, updates)
        else:
            result = await entity_manager.update(
                entity_id,
                updates,
                expected_revision=expected_revision,
            )
    except RevisionConflictError as e:
        return ManageResponse(
            success=False,
            action="update_task",
            entity_id=entity_id,
            message=str(e),
            data=e.details,
        )
    if result:
        if organization_id:
            await enqueue_owed_embedding(result, organization_id)
        revision = getattr(result, "revision", None)
        revision = revision if isinstance(revision, int) else None
        return ManageResponse(
            success=True,
            action="update_task",
            entity_id=entity_id,
            message=f"Task updated: {', '.join(requested_fields)}",
            data={
                "updated_fields": requested_fields,
                "revision": revision,
                "mutation_receipt": _manage_mutation_receipt(
                    data,
                    applied=True,
                    revision=revision,
                    affected_records=[f"entity:{entity_id}"],
                ),
            },
        )

    return ManageResponse(
        success=False,
        action="update_task",
        entity_id=entity_id,
        message="Failed to update task",
    )


def _note_id(task_id: str, data: Mapping[str, Any]) -> str:
    """A new note's ID; the same one each time a keyed request is sent again."""
    key = data.get("idempotency_key")
    if not key:
        return f"note_{uuid4()}"
    request = [data.get("user_id"), task_id, key, data.get("content")]
    return f"note_{uuid5(NAMESPACE_OID, json.dumps(request, default=str))}"


async def _add_note(
    entity_manager: Any,
    relationship_manager: Any,
    task_id: str | None,
    data: dict[str, Any],
    *,
    created_by: str | None,
) -> ManageResponse:
    """Add a note to a task.

    Args:
        entity_manager: task entity manager
        relationship_manager: task relationship manager
        task_id: Task ID to add note to
        data: Dict containing note fields:
            - content: Note content (required)
            - author_type: "agent" (assistant-authored) or "user" (default: "user")
            - author_name: Author identifier (optional)
        created_by: The account that the note is saved with
    """
    from sibyl_core.models.tasks import AuthorType

    if not task_id:
        return ManageResponse(
            success=False,
            action="add_note",
            message="entity_id (task_id) required for add_note",
        )

    content = data.get("content")
    if not content:
        return ManageResponse(
            success=False,
            action="add_note",
            entity_id=task_id,
            message="data.content required for add_note",
        )

    # Parse author_type
    author_type_str = data.get("author_type", "user")
    try:
        author_type = AuthorType(author_type_str)
    except ValueError:
        author_type = AuthorType.USER

    author_name = data.get("author_name", "")

    note_id = _note_id(task_id, data)
    try:
        # The task can also go between the read and the write.
        stored = await write_task_note(
            await entity_manager.get(task_id),
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
            note_id=note_id,
            content=content,
            author_type=author_type,
            author_name=author_name,
            created_at=datetime.now(UTC),
            created_by=created_by,
        )
    except KeyError:
        return ManageResponse(
            success=False,
            action="add_note",
            entity_id=task_id,
            message=f"Task not found: {task_id}",
        )

    log.info(
        "add_note_success",
        note_id=note_id,
        task_id=task_id,
        author_type=author_type.value,
    )

    return ManageResponse(
        success=True,
        action="add_note",
        entity_id=note_id,
        message="Note added to task",
        data={
            "note_id": note_id,
            "task_id": task_id,
            "author_type": author_type.value,
            "author_name": author_name,
            "created_at": stored.created_at.isoformat(),
            "revision": stored.revision,
            "mutation_receipt": _manage_mutation_receipt(
                data,
                applied=True,
                revision=stored.revision,
                affected_records=[f"entity:{note_id}"],
            ),
        },
    )


# =============================================================================
# Epic Workflow Handlers
# =============================================================================


async def _handle_epic_action(
    action: EpicAction,
    entity_id: str | None,
    data: dict[str, Any],
    *,
    organization_id: str | None,
) -> ManageResponse:
    """Edit an epic's fields."""
    if not entity_id:
        return ManageResponse(
            success=False,
            action=action,
            message=f"entity_id required for {action}",
        )

    if not organization_id:
        return ManageResponse(
            success=False,
            action=action,
            message="organization_id required for epic actions",
        )

    runtime = await get_graph_runtime(organization_id)
    entity_manager = runtime.entity_manager

    # Get the epic
    try:
        epic = await entity_manager.get(entity_id)
        if not epic:
            return ManageResponse(
                success=False,
                action=action,
                entity_id=entity_id,
                message=f"Epic not found: {entity_id}",
            )
        if epic.entity_type != EntityType.EPIC:
            return ManageResponse(
                success=False,
                action=action,
                entity_id=entity_id,
                message=f"Entity is not an epic: {entity_id}",
            )
    except (KeyError, EntityNotFoundError):
        return ManageResponse(
            success=False,
            action=action,
            entity_id=entity_id,
            message=f"Epic not found: {entity_id}",
        )

    return await _update_epic(entity_manager, entity_id, data)


async def _update_epic(
    entity_manager: Any,
    entity_id: str,
    data: dict[str, Any],
) -> ManageResponse:
    """Update epic fields."""
    updates = {k: v for k, v in data.items() if k in EPIC_FIELDS}

    if not updates:
        return ManageResponse(
            success=False,
            action="update_epic",
            entity_id=entity_id,
            message=f"No valid fields to update. Allowed: {sorted(EPIC_FIELDS)}",
        )

    result = await entity_manager.update(entity_id, updates)
    if result:
        return ManageResponse(
            success=True,
            action="update_epic",
            entity_id=entity_id,
            message=f"Epic updated: {', '.join(updates.keys())}",
            data={"updated_fields": list(updates.keys())},
        )

    return ManageResponse(
        success=False,
        action="update_epic",
        entity_id=entity_id,
        message="Failed to update epic",
    )


# =============================================================================
# Analysis Action Handlers
# =============================================================================


async def _handle_analysis_action(
    action: AnalysisAction,
    entity_id: str | None,
    _data: dict[str, Any],
    *,
    organization_id: str | None,
    reader: ReaderScope,
) -> ManageResponse:
    """Handle analysis actions."""
    if not entity_id:
        return ManageResponse(
            success=False,
            action=action,
            message=f"entity_id required for {action} action",
        )

    if not organization_id:
        return ManageResponse(
            success=False,
            action=action,
            message="organization_id required for analysis actions",
        )

    runtime = await get_graph_runtime(organization_id)
    client = runtime.client
    entity_manager = runtime.entity_manager
    relationship_manager = runtime.relationship_manager

    if action == "estimate":
        return await _estimate_effort(
            entity_manager,
            relationship_manager,
            entity_id,
            reader=reader,
        )

    if action == "prioritize":
        return await _prioritize_tasks(
            client,
            organization_id,
            entity_manager,
            entity_id,
            reader=reader,
        )

    if action == "detect_cycles":
        return await _detect_cycles(
            client,
            organization_id,
            entity_id,
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
            reader=reader,
        )

    if action == "suggest":
        return await _suggest_knowledge(
            entity_manager,
            relationship_manager,
            entity_id,
            reader=reader,
        )

    return ManageResponse(success=False, action=action, message="Unknown analysis action")


async def _task_to_search_with(
    entity_manager: Any, task_manager: Any, task_id: str, reader: ReaderScope
) -> Any | None:
    """The task whose text becomes a search query, or None when the reader couldn't open it.

    The query goes to the embedding provider, so a row that nobody is served
    any more is not found here either.
    """
    try:
        entity = await entity_manager.get(task_id)
    except (KeyError, EntityNotFoundError):
        return None
    if not await task_manager.readable([(entity, 0.0)], reader):
        return None
    return task_manager._entity_to_task(entity)


async def _estimate_effort(
    entity_manager: Any,
    relationship_manager: Any,
    task_id: str,
    *,
    reader: ReaderScope,
) -> ManageResponse:
    """Estimate task effort based on similar completed tasks."""
    from sibyl_core.tasks.manager import TaskManager

    task_manager = TaskManager(entity_manager, relationship_manager)

    task = await _task_to_search_with(entity_manager, task_manager, task_id, reader)
    if task is None:
        return ManageResponse(
            success=False,
            action="estimate",
            entity_id=task_id,
            message=f"Task not found: {task_id}",
        )

    # Get estimate
    estimate = await task_manager.estimate_task_effort(
        task,
        reader=reader,
    )

    return ManageResponse(
        success=True,
        action="estimate",
        entity_id=task_id,
        message=f"Estimated {estimate.estimated_hours or 'unknown'} hours",
        data={
            "estimated_hours": estimate.estimated_hours,
            "confidence": estimate.confidence,
            "based_on_tasks": estimate.based_on_tasks,
            "similar_tasks": estimate.similar_tasks,
            "reason": estimate.reason,
        },
    )


async def _prioritize_tasks(
    client: Any,
    organization_id: str,
    entity_manager: Any,
    project_id: str,
    *,
    reader: ReaderScope,
) -> ManageResponse:
    """Get smart task ordering for a project."""
    batch_size = 500
    project_tasks: list[Any] = []
    offset = 0

    while True:
        batch = await entity_manager.list_by_type(
            EntityType.TASK,
            limit=batch_size,
            offset=offset,
            project_id=project_id,
        )
        if not batch:
            break

        # Membership in the project authorizes the question, not every row
        # inside it: each still answers to its own audience.
        project_tasks.extend(
            await rows_for_reader(organization_id, batch, reader, graph_client=client)
        )
        if len(batch) < batch_size:
            break

        offset += batch_size

    if not project_tasks:
        return ManageResponse(
            success=True,
            action="prioritize",
            entity_id=project_id,
            message="No tasks found for project",
            data={"tasks": []},
        )

    # Simple priority ordering: by priority, then by task_order
    priority_order = {
        "critical": 0,
        "high": 1,
        "medium": 2,
        "low": 3,
        "someday": 4,
    }

    sorted_tasks = sorted(
        project_tasks,
        key=lambda t: (
            priority_order.get(t.metadata.get("priority", "medium"), 2),
            -t.metadata.get("task_order", 0),
        ),
    )

    # Return ordered task IDs with priorities
    task_list = [
        {
            "id": t.id,
            "name": t.name,
            "priority": t.metadata.get("priority", "medium"),
            "status": t.metadata.get("status", "todo"),
        }
        for t in sorted_tasks
    ]

    return ManageResponse(
        success=True,
        action="prioritize",
        entity_id=project_id,
        message=f"Prioritized {len(task_list)} tasks",
        data={"tasks": task_list},
    )


async def _detect_cycles(
    client: Any,
    organization_id: str,
    project_id: str,
    *,
    reader: ReaderScope,
    entity_manager: Any | None = None,
    relationship_manager: Any | None = None,
) -> ManageResponse:
    """Detect circular dependencies in a project's task graph."""
    cycle_result = await detect_dependency_cycles(
        client,
        organization_id,
        project_id=project_id,
        entity_manager=entity_manager,
        relationship_manager=relationship_manager,
        reader=reader,
    )
    return ManageResponse(
        success=True,
        action="detect_cycles",
        entity_id=project_id,
        message=cycle_result.message,
        data={
            "cycles": cycle_result.cycles,
            "has_cycles": cycle_result.has_cycles,
            "cycle_count": len(cycle_result.cycles),
        },
    )


async def _suggest_knowledge(
    entity_manager: Any,
    relationship_manager: Any,
    task_id: str,
    *,
    reader: ReaderScope,
) -> ManageResponse:
    """Suggest relevant knowledge for a task."""
    from sibyl_core.tasks.manager import TaskManager

    task_manager = TaskManager(entity_manager, relationship_manager)

    task = await _task_to_search_with(entity_manager, task_manager, task_id, reader)
    if task is None:
        return ManageResponse(
            success=False,
            action="suggest",
            entity_id=task_id,
            message=f"Task not found: {task_id}",
        )

    # Get knowledge suggestions
    suggestions = await task_manager.suggest_task_knowledge(
        task_title=task.title,
        task_description=task.description,
        technologies=task.technologies,
        limit=5,
        reader=reader,
    )

    return ManageResponse(
        success=True,
        action="suggest",
        entity_id=task_id,
        message="Knowledge suggestions retrieved",
        data={
            "patterns": suggestions.patterns,
            "rules": suggestions.rules,
            "templates": suggestions.templates,
            "procedures": suggestions.procedures,
            "past_learnings": suggestions.past_learnings,
            "error_patterns": suggestions.error_patterns,
        },
    )
