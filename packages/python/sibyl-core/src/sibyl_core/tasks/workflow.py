"""Task workflow engine for status transitions and automations."""

import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import wraps
from typing import Any

import structlog

from sibyl_core.errors import EntityNotFoundError, InvalidTransitionError
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.models.tasks import EpicStatus, Task, TaskStatus
from sibyl_core.tasks.completion import completion_updates
from sibyl_core.tasks.distillation import build_learning_episode, build_learning_procedure

log = structlog.get_logger()


def _metadata_mapping(value: object) -> dict[str, Any] | None:
    if isinstance(value, dict):
        return {str(key): nested for key, nested in value.items()}
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, dict):
            return {str(key): nested for key, nested in parsed.items()}
    return None


def _task_metadata(value: object) -> dict[str, Any]:
    metadata = _metadata_mapping(value) or {}
    nested_metadata = _metadata_mapping(metadata.get("metadata"))
    if nested_metadata is not None:
        metadata.pop("metadata", None)
        metadata = nested_metadata | metadata
    return metadata


def _after_save[**ArgsT, ResultT](
    follow_up: Callable[ArgsT, Awaitable[ResultT]],
) -> Callable[ArgsT, Awaitable[ResultT | None]]:
    """Log a failed follow-up instead of raising it.

    The task is already saved when these run, so an error would tell the
    caller to repeat a write that landed.
    """

    @wraps(follow_up)
    async def best_effort(*args: ArgsT.args, **kwargs: ArgsT.kwargs) -> ResultT | None:
        try:
            return await follow_up(*args, **kwargs)
        except Exception as exc:
            log.warning(
                "task_follow_up_failed", step=getattr(follow_up, "__name__", None), error=str(exc)
            )
            return None

    return best_effort


@_after_save
async def start_planned_epic(
    entity_manager: Any, task_id: str, epic_id: str | None, task_status: str
) -> Entity | None:
    """Start an epic that is still in planning, once one of its tasks moves forward.

    Returns:
        The started epic, or None when it was not started
    """
    if not epic_id or task_status not in FORWARD_PROGRESS_STATUSES:
        return None
    try:
        epic = await entity_manager.get(epic_id)
    except (EntityNotFoundError, KeyError):
        log.warning(
            "Epic referenced by task no longer exists; skipping auto-start",
            epic_id=epic_id,
            task_id=task_id,
        )
        return None
    if epic.metadata.get("status", "planning") != "planning":
        return None

    started = await entity_manager.update(
        epic_id,
        {"status": EpicStatus.IN_PROGRESS, "started_at": datetime.now(UTC)},
    )
    log.info("Epic auto-started", epic_id=epic_id, task_id=task_id, task_status=str(task_status))
    return started


# =============================================================================
# State Machine Definition
# =============================================================================

# All statuses except ARCHIVED (which is terminal)
ALL_STATUSES = {s for s in TaskStatus if s != TaskStatus.ARCHIVED}

# Work has begun on a task in one of these, blocked included
FORWARD_PROGRESS_STATUSES = frozenset({TaskStatus.DOING, TaskStatus.REVIEW, TaskStatus.BLOCKED})


def is_valid_transition(from_status: TaskStatus, to_status: TaskStatus) -> bool:
    """Check if a status transition is valid.

    Allows any transition except out of ARCHIVED (terminal state).

    Args:
        from_status: Current status
        to_status: Target status

    Returns:
        True if transition is allowed
    """
    # No-op is valid, ARCHIVED is terminal, everything else is allowed
    return from_status == to_status or from_status != TaskStatus.ARCHIVED


def get_allowed_transitions(status: TaskStatus) -> set[TaskStatus]:
    """Get allowed transitions from a given status.

    Args:
        status: Current status

    Returns:
        Set of valid target statuses
    """
    if status == TaskStatus.ARCHIVED:
        return set()  # Terminal state
    return ALL_STATUSES | {TaskStatus.ARCHIVED}


def _observed_revision(entity: object) -> int | None:
    revision = getattr(entity, "observed_revision", None)
    return revision if type(revision) is int and revision >= 1 else None


class TaskWorkflowEngine:
    """Handles task status transitions and automations.

    Allows flexible status transitions - any status can transition to any
    other status, with one constraint:

    - ARCHIVED is a terminal state (no transitions out)

    This enables ad-hoc workflows without enforcing a rigid state machine.
    """

    def __init__(
        self,
        entity_manager: Any,
        relationship_manager: Any,
        graph_client: Any,
        organization_id: str,
    ) -> None:
        """Initialize workflow engine with graph managers."""
        self._entity_manager = entity_manager
        self._relationship_manager = relationship_manager
        self._graph_client = graph_client
        self._organization_id = organization_id

    async def _update_task_entity(
        self,
        task_id: str,
        updates: dict[str, Any],
        expected_revision: int | None,
        *,
        current_status: object = None,
        actor_id: str | None = None,
        observed_revision: int | None = None,
    ) -> Any:
        if expected_revision is None and observed_revision is not None:
            # The status this write decides from was read at that revision, so
            # the write lands only there: a caller without the entity lock gets
            # a conflict instead of acting on a status that has since moved.
            expected_revision = observed_revision
        if current_status is not None and "status" in updates:
            # The status read with this write decides whether the completion
            # record is stamped, kept, or cleared (see tasks.completion).
            updates = {
                **updates,
                **completion_updates(current_status, updates["status"], actor_id=actor_id),
            }
        if expected_revision is None:
            return await self._entity_manager.update(task_id, updates)
        return await self._entity_manager.update(
            task_id,
            updates,
            expected_revision=expected_revision,
        )

    async def _create_learning_artifact_links(self, relationships: list[Relationship]) -> list[str]:
        """Write a learning artifact's edges in one bulk relationship write."""
        if not relationships:
            return []
        return await self._relationship_manager.create_direct_bulk(
            relationships,
            generate_embeddings=True,
        )

    def _validate_transition(
        self,
        current_status: TaskStatus,
        target_status: TaskStatus,
    ) -> None:
        """Validate that a status transition is allowed.

        Args:
            current_status: Current task status
            target_status: Desired status

        Raises:
            InvalidTransitionError: If transition is not allowed
        """
        if not is_valid_transition(current_status, target_status):
            allowed = get_allowed_transitions(current_status)
            raise InvalidTransitionError(
                from_status=current_status.value,
                to_status=target_status.value,
                allowed=[s.value for s in allowed],
            )

    async def transition_task(
        self,
        task_id: str,
        target_status: TaskStatus,
        updates: dict | None = None,
        *,
        expected_revision: int | None = None,
    ) -> Task:
        """Transition a task to a new status with validation.

        This is the core transition method that all other workflow
        methods build upon. It validates the transition against the
        state machine before applying it.

        Args:
            task_id: Task UUID
            target_status: Desired status
            updates: Additional field updates to apply

        Returns:
            Updated task

        Raises:
            InvalidTransitionError: If transition is not allowed
            EntityNotFoundError: If task doesn't exist
        """
        log.info(
            "Transitioning task",
            task_id=task_id,
            target_status=target_status.value,
        )

        # Get current task
        entity = await self._entity_manager.get(task_id)
        task = self._entity_to_task(entity)

        # Validate transition
        self._validate_transition(task.status, target_status)

        # Build updates
        all_updates = updates or {}
        if target_status != task.status:
            all_updates["status"] = target_status

        # Apply updates
        if all_updates:
            updated_entity = await self._update_task_entity(
                task_id,
                all_updates,
                expected_revision,
                current_status=task.status,
                observed_revision=_observed_revision(entity),
            )
            task = self._entity_to_task(updated_entity)

        log.info(
            "Task transitioned",
            task_id=task_id,
            from_status=entity.metadata.get("status"),
            to_status=target_status.value,
        )
        return task

    async def start_task(
        self,
        task_id: str,
        assignee: str | None = None,
        *,
        expected_revision: int | None = None,
    ) -> Task:
        """Transition task to 'doing' status.

        Args:
            task_id: Task UUID
            assignee: Name to add to the task's assignees. A task already
                assigned to ``@ada`` is not assigned to ``ada`` as well.

        Returns:
            Updated task

        Raises:
            InvalidTransitionError: If task is not in TODO status
        """
        log.info("Starting task", task_id=task_id, assignee=assignee)

        # Get current task
        entity = await self._entity_manager.get(task_id)
        task = self._entity_to_task(entity)

        # Validate transition
        self._validate_transition(task.status, TaskStatus.DOING)

        # Build updates
        updates: dict = {
            "status": TaskStatus.DOING,
            "started_at": datetime.now(UTC),
        }

        assigned = {name.removeprefix("@") for name in task.assignees} | {*task.assignees}
        if assignee and assignee not in assigned:
            updates["assignees"] = [*task.assignees, assignee]

        # Auto-suggest branch name if not set
        if not task.branch_name:
            branch_name = self._generate_branch_name(task)
            updates["branch_name"] = branch_name
            log.info("Generated branch name", task_id=task_id, branch=branch_name)

        # Update task
        updated_entity = await self._update_task_entity(
            task_id,
            updates,
            expected_revision,
            current_status=task.status,
            observed_revision=_observed_revision(entity),
        )
        updated_task = self._entity_to_task(updated_entity)

        # Update project activity timestamp
        if task.project_id:
            await self.update_project_activity(task.project_id)

        # Auto-start epic if still in planning
        await start_planned_epic(
            self._entity_manager, task_id, updated_task.epic_id, updated_task.status
        )

        log.info("Task started successfully", task_id=task_id, branch=updated_task.branch_name)
        return updated_task

    async def submit_for_review(
        self,
        task_id: str,
        commit_shas: list[str],
        pr_url: str | None = None,
        *,
        expected_revision: int | None = None,
    ) -> Task:
        """Move task to review status.

        Args:
            task_id: Task UUID
            commit_shas: Git commit SHAs implementing this task
            pr_url: Pull request URL

        Returns:
            Updated task

        Raises:
            InvalidTransitionError: If task is not in DOING status
        """
        log.info("Submitting task for review", task_id=task_id, pr_url=pr_url)

        # Get current task and validate transition
        entity = await self._entity_manager.get(task_id)
        task = self._entity_to_task(entity)
        self._validate_transition(task.status, TaskStatus.REVIEW)

        updates: dict = {
            "status": TaskStatus.REVIEW,
            "commit_shas": commit_shas,
            "reviewed_at": datetime.now(UTC),
        }

        if pr_url:
            updates["pr_url"] = pr_url

        updated_entity = await self._update_task_entity(
            task_id,
            updates,
            expected_revision,
            current_status=task.status,
            observed_revision=_observed_revision(entity),
        )
        updated_task = self._entity_to_task(updated_entity)

        # Update project activity timestamp
        if task.project_id:
            await self.update_project_activity(task.project_id)

        # Auto-start epic if still in planning
        await start_planned_epic(
            self._entity_manager, task_id, updated_task.epic_id, updated_task.status
        )

        log.info("Task submitted for review", task_id=task_id, commits=len(commit_shas))
        return updated_task

    async def complete_task(
        self,
        task_id: str,
        actual_hours: float | None = None,
        learnings: str = "",
        *,
        create_episode: bool = True,
        expected_revision: int | None = None,
        completed_by: str | None = None,
    ) -> Task:
        """Mark task as done and capture learnings.

        Args:
            task_id: Task UUID
            actual_hours: Actual time spent on task
            learnings: What was learned completing this task
            create_episode: Whether to create learning episode synchronously.
                Set to False when using async job queue for episode creation.
            completed_by: Authenticated user completing the task. Stamped as
                ``completed_by`` and ``modified_by`` so the completion has an
                actor; nothing else in the row records who moved it to done.

        Returns:
            Updated task

        Raises:
            InvalidTransitionError: If task is not in DOING or REVIEW status
        """
        log.info("Completing task", task_id=task_id)

        # Get current task and validate transition
        entity = await self._entity_manager.get(task_id)
        task = self._entity_to_task(entity)
        self._validate_transition(task.status, TaskStatus.DONE)

        # Build updates
        # completed_at and completed_by come from the completion record rules:
        # stamped on the move into done, left alone when the task already was.
        updates: dict = {"status": TaskStatus.DONE}
        if completed_by:
            updates["modified_by"] = completed_by

        if actual_hours is not None:
            updates["actual_hours"] = actual_hours

        if learnings:
            updates["learnings"] = learnings

        # Update task
        updated_entity = await self._update_task_entity(
            task_id,
            updates,
            expected_revision,
            current_status=task.status,
            observed_revision=_observed_revision(entity),
            actor_id=completed_by,
        )
        updated_task = self._entity_to_task(updated_entity)

        # Create learning artifacts from completed task if learnings provided.
        # Skip if create_episode=False (caller will handle async jobs instead).
        if learnings and create_episode:
            await self._create_learning_episode(updated_task)
            await self._create_learning_procedure(updated_task)

        # Update project progress
        if task.project_id:
            await self._update_project_progress(task.project_id)

        # Auto-complete epic if all tasks are done
        epic_completed = await self._maybe_complete_epic(updated_task)
        if epic_completed:
            log.info("Epic auto-completed", epic_id=task.epic_id, task_id=task_id)

        log.info("Task completed successfully", task_id=task_id)
        return updated_task

    async def block_task(
        self,
        task_id: str,
        blocker_description: str,
        *,
        expected_revision: int | None = None,
    ) -> Task:
        """Mark task as blocked.

        Args:
            task_id: Task UUID
            blocker_description: Description of the blocker

        Returns:
            Updated task

        Raises:
            InvalidTransitionError: If task is not in DOING status
        """
        log.info("Blocking task", task_id=task_id)

        # Get current task and validate transition
        entity = await self._entity_manager.get(task_id)
        task = self._entity_to_task(entity)
        self._validate_transition(task.status, TaskStatus.BLOCKED)

        # Add blocker to list
        blockers = [*task.blockers_encountered, blocker_description]

        updates: dict = {
            "status": TaskStatus.BLOCKED,
            "blockers_encountered": blockers,
        }

        updated_entity = await self._update_task_entity(
            task_id,
            updates,
            expected_revision,
            current_status=task.status,
            observed_revision=_observed_revision(entity),
        )
        updated_task = self._entity_to_task(updated_entity)

        # Update project activity timestamp
        if task.project_id:
            await self.update_project_activity(task.project_id)

        # Auto-start epic if still in planning (blocked = still working on it)
        await start_planned_epic(
            self._entity_manager, task_id, updated_task.epic_id, updated_task.status
        )

        log.info("Task blocked", task_id=task_id, blocker=blocker_description)
        return updated_task

    async def unblock_task(
        self,
        task_id: str,
        *,
        expected_revision: int | None = None,
    ) -> Task:
        """Unblock a task and return to doing status.

        Args:
            task_id: Task UUID

        Returns:
            Updated task

        Raises:
            InvalidTransitionError: If task is not in BLOCKED status
        """
        log.info("Unblocking task", task_id=task_id)

        # Get current task and validate transition
        entity = await self._entity_manager.get(task_id)
        task = self._entity_to_task(entity)
        self._validate_transition(task.status, TaskStatus.DOING)

        updates: dict = {
            "status": TaskStatus.DOING,
        }

        updated_entity = await self._update_task_entity(
            task_id,
            updates,
            expected_revision,
            current_status=task.status,
            observed_revision=_observed_revision(entity),
        )
        updated_task = self._entity_to_task(updated_entity)

        # Update project activity timestamp
        if task.project_id:
            await self.update_project_activity(task.project_id)

        log.info("Task unblocked", task_id=task_id)
        return updated_task

    async def archive_task(
        self,
        task_id: str,
        reason: str = "",
        *,
        expected_revision: int | None = None,
    ) -> Task:
        """Archive a task without completing it.

        Args:
            task_id: Task UUID
            reason: Reason for archiving

        Returns:
            Updated task

        Raises:
            InvalidTransitionError: If task is already ARCHIVED
        """
        log.info("Archiving task", task_id=task_id, reason=reason)

        # Get current task and validate transition
        entity = await self._entity_manager.get(task_id)
        task = self._entity_to_task(entity)
        self._validate_transition(task.status, TaskStatus.ARCHIVED)

        updates: dict = {
            "status": TaskStatus.ARCHIVED,
        }
        if reason:
            updates["metadata"] = {**(task.metadata or {}), "archive_reason": reason}

        updated_entity = await self._update_task_entity(
            task_id,
            updates,
            expected_revision,
            current_status=task.status,
            observed_revision=_observed_revision(entity),
        )
        updated_task = self._entity_to_task(updated_entity)

        # Update project progress
        if task.project_id:
            await self._update_project_progress(task.project_id)

        # Auto-complete epic if all tasks are done/archived
        epic_completed = await self._maybe_complete_epic(updated_task)
        if epic_completed:
            log.info("Epic auto-completed", epic_id=task.epic_id, task_id=task_id)

        log.info("Task archived", task_id=task_id)
        return updated_task

    async def _create_learning_episode(self, task: Task) -> str:
        """Convert completed task into a knowledge episode.

        Args:
            task: Completed task with learnings

        Returns:
            Episode UUID
        """
        log.info("Creating learning episode from task", task_id=task.id)

        episode = build_learning_episode(task)

        episode_id = await self._entity_manager.create_direct(episode)

        await self._create_learning_artifact_links(
            [
                Relationship(
                    id=f"rel_episode_{task.id}",
                    source_id=episode_id,
                    target_id=task.id,
                    relationship_type=RelationshipType.DERIVED_FROM,
                ),
                *await self._inherited_knowledge_links(episode_id, task.id),
            ]
        )

        log.info("Learning episode created", episode_id=episode_id, task_id=task.id)
        return episode_id

    async def _create_learning_procedure(self, task: Task) -> str | None:
        """Convert completed task learnings into a reusable procedure."""
        log.info("Creating learning procedure from task", task_id=task.id)

        note_contents = await self._get_task_note_contents(task.id)
        procedure = build_learning_procedure(task, note_contents)
        if procedure is None:
            log.info("Learning procedure skipped", task_id=task.id)
            return None

        procedure_id = await self._entity_manager.create_direct(procedure)

        await self._create_learning_artifact_links(
            [
                Relationship(
                    id=f"rel_task_{task.id}_procedure",
                    source_id=task.id,
                    target_id=procedure_id,
                    relationship_type=RelationshipType.USES_PROCEDURE,
                ),
                Relationship(
                    id=f"rel_procedure_{task.id}",
                    source_id=procedure_id,
                    target_id=task.id,
                    relationship_type=RelationshipType.DERIVED_FROM,
                ),
                *await self._inherited_knowledge_links(procedure_id, task.id),
            ]
        )

        log.info("Learning procedure created", procedure_id=procedure_id, task_id=task.id)
        return procedure_id

    async def _get_task_note_contents(self, task_id: str) -> list[str]:
        get_notes = getattr(self._entity_manager, "get_notes_for_task", None)
        if not callable(get_notes):
            return []

        try:
            notes = await get_notes(task_id, limit=20)
        except Exception as exc:
            log.debug(
                "Failed to load task notes for distillation",
                task_id=task_id,
                error=str(exc),
            )
            return []

        return [note.content for note in notes if getattr(note, "content", "").strip()]

    async def _inherited_knowledge_links(
        self,
        source_id: str,
        task_id: str,
    ) -> list[Relationship]:
        """The REFERENCES edges a learning artifact inherits from its task."""
        task_relationships = await self._relationship_manager.get_for_entity(
            task_id,
            relationship_types=[
                RelationshipType.REQUIRES,
                RelationshipType.REFERENCES,
                RelationshipType.PART_OF,
            ],
        )

        return [
            Relationship(
                id=f"rel_inherit_{source_id}_{rel.target_id}",
                source_id=source_id,
                target_id=rel.target_id,
                relationship_type=RelationshipType.REFERENCES,
                metadata={"inherited_from_task": task_id},
            )
            for rel in task_relationships
        ]

    @_after_save
    async def update_project_activity(self, project_id: str) -> None:
        """Update project's last_activity_at timestamp.

        Called when any child entity (task/epic) changes. The task is the
        edited record; the project only learns that something happened, so
        this is a bookkeeping merge that leaves the project's revision alone.

        Args:
            project_id: Project UUID
        """
        now = datetime.now(UTC)
        await self._entity_manager.write_bookkeeping(
            project_id,
            {"last_activity_at": now.isoformat()},
        )
        log.debug(
            "Project activity updated", project_id=project_id, last_activity_at=now.isoformat()
        )

    async def _update_project_progress(self, project_id: str) -> None:
        """Update project progress statistics.

        The counters come from one aggregate over the project's tasks, and
        they land as bookkeeping on the project row, not as an edit of it.

        Args:
            project_id: Project UUID
        """
        log.debug("Updating project progress", project_id=project_id)
        try:
            counts = await self._entity_manager.count_by_status(
                EntityType.TASK,
                project_id=project_id,
            )
            total = sum(counts.values())
            done = counts.get("done", 0)
            doing = counts.get("doing", 0)

            now = datetime.now(UTC)
            await self._entity_manager.write_bookkeeping(
                project_id,
                {
                    "total_tasks": total,
                    "completed_tasks": done,
                    "in_progress_tasks": doing,
                    "last_activity_at": now.isoformat(),
                },
            )

            log.debug(
                "Project progress updated",
                project_id=project_id,
                total=total,
                done=done,
                doing=doing,
                last_activity_at=now.isoformat(),
            )
        except Exception:
            log.warning("Project progress update failed", project_id=project_id, exc_info=True)

    @_after_save
    async def _maybe_complete_epic(self, task: Task) -> bool | None:
        """Auto-complete epic if all its tasks are done.

        Epics are organizational containers - they auto-complete when all
        their tasks reach terminal states (done or archived).

        Args:
            task: The task that was just completed/archived

        Returns:
            True if epic was auto-completed, False if not, None if it could not be tried
        """
        epic_id = task.epic_id
        if not epic_id:
            return False

        log.debug("Checking epic auto-completion", epic_id=epic_id, task_id=task.id)

        try:
            epic = await self._entity_manager.get(epic_id)
        except (EntityNotFoundError, KeyError):
            log.warning(
                "Epic referenced by task no longer exists; skipping auto-completion",
                epic_id=epic_id,
                task_id=task.id,
            )
            return False
        current_status = str((epic.metadata or {}).get("status") or "planning")
        counts = await self._entity_manager.count_by_status(
            EntityType.TASK,
            epic_id=epic_id,
        )
        total = sum(counts.values())
        terminal = counts.get("done", 0) + counts.get("archived", 0)

        # Already completed or no tasks
        if current_status in ["completed", "archived"] or total == 0:
            return False

        # All tasks in terminal state - auto-complete the epic
        if total == terminal:
            log.info(
                "Auto-completing epic - all tasks done",
                epic_id=epic_id,
                total_tasks=total,
            )

            await self._entity_manager.update(
                epic_id,
                {
                    "status": EpicStatus.COMPLETED,
                    "completed_date": datetime.now(UTC),
                    "total_tasks": total,
                    "completed_tasks": terminal,
                },
            )
            return True

        # Update progress stats even if not complete: bookkeeping, not an edit
        await self._entity_manager.write_bookkeeping(
            epic_id,
            {
                "total_tasks": total,
                "completed_tasks": terminal,
            },
        )
        return False

    def _generate_branch_name(self, task: Task) -> str:
        """Generate standard branch name for task.

        Args:
            task: Task to generate branch for

        Returns:
            Generated branch name
        """
        task_num = task.id.removeprefix("task_")[:8]

        # Slugify title
        slug = task.title.lower()
        slug = re.sub(r"[^a-z0-9]+", "-", slug)
        slug = slug.strip("-")[:50]

        # Determine prefix based on feature/complexity
        if task.complexity == "epic":
            prefix = "epic"
        elif task.feature:
            prefix = "feature"
        else:
            prefix = "task"

        return f"{prefix}/{task_num}-{slug}"

    def _entity_to_task(self, entity) -> Task:
        """Convert Entity to Task model.

        Args:
            entity: Entity from entity manager

        Returns:
            Task instance
        """
        # If already a Task, return it directly
        if isinstance(entity, Task):
            return entity

        # Extract task-specific fields from metadata, excluding fields we pass explicitly
        metadata = _task_metadata(entity.metadata)
        excluded_keys = {
            "id",
            "entity_type",
            "title",
            "description",
            "name",
            "content",
            "metadata",
            "created_at",
            "updated_at",
        }
        task_fields = {k: v for k, v in metadata.items() if k not in excluded_keys}

        return Task(
            id=entity.id,
            entity_type=entity.entity_type,
            title=entity.name,
            description=entity.description,
            name=entity.name,
            content=entity.content,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
            metadata=metadata,
            # Task-specific fields from metadata
            **task_fields,
        )
