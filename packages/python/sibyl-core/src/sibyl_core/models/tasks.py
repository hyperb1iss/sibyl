"""Task management models for the knowledge graph."""

import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field, model_validator

from sibyl_core.models.entities import Entity, EntityType

# The longest title a task can be given. The store holds every write to it
# (`graph_entity_store.enforce_title_limit`). `Task` itself takes any length,
# because it also describes rows that are stored already, and a title that is
# too long must not fail the list it is in.
MAX_TITLE_LENGTH = 200


class TaskStatus(StrEnum):
    """Task workflow states."""

    BACKLOG = "backlog"  # Future work, not yet committed
    TODO = "todo"  # Committed to sprint/milestone
    DOING = "doing"  # Active development
    BLOCKED = "blocked"  # Waiting on something
    REVIEW = "review"  # In code review
    DONE = "done"  # Completed and merged
    ARCHIVED = "archived"  # Closed without completion


class TaskPriority(StrEnum):
    """Task priority levels."""

    CRITICAL = "critical"  # P0: System down, blocking everything
    HIGH = "high"  # P1: Important feature, blocking other work
    MEDIUM = "medium"  # P2: Normal priority
    LOW = "low"  # P3: Nice to have
    SOMEDAY = "someday"  # P4: Future consideration


class TaskComplexity(StrEnum):
    """Task complexity for effort estimation."""

    TRIVIAL = "trivial"  # < 30 minutes
    SIMPLE = "simple"  # 30m - 2 hours
    MEDIUM = "medium"  # 2 - 8 hours (1 day)
    COMPLEX = "complex"  # 1 - 3 days
    EPIC = "epic"  # > 3 days (should be broken down)


class Task(Entity):
    """A work item tracked in the knowledge graph."""

    entity_type: EntityType = EntityType.TASK

    # Core task fields
    title: str = Field(..., description="Task title")
    description: str = Field(default="", description="Detailed description")
    status: TaskStatus = Field(default=TaskStatus.TODO, description="Current status")
    priority: TaskPriority = Field(default=TaskPriority.MEDIUM, description="Priority level")
    task_order: int = Field(default=0, description="Order within project (higher = more important)")

    # Project organization
    # NOTE: project_id is optional during transition to shared project pattern.
    # After running the historical shared-project migration,
    # all entities will have a project_id (using shared project for org-wide knowledge).
    # TODO: Make this required after migration completes across all deployments.
    project_id: str | None = Field(default=None, description="Parent project UUID (optional)")
    epic_id: str | None = Field(
        default=None,
        description=(
            "DEPRECATED alias for parent_task_id (a task with children IS an epic). "
            "Still fully functional; prefer parent_task_id for new work."
        ),
    )
    # epic_id is a deprecated alias: a task with children IS an epic. Both fields
    # coexist during the work-item unification; epic_id stays fully functional.
    parent_task_id: str | None = Field(
        default=None, description="Parent work item UUID (the task this is a subtask of)"
    )
    feature: str | None = Field(default=None, description="Feature area (lightweight grouping)")
    sprint: str | None = Field(default=None, description="Sprint/milestone")

    # Assignment and time
    assignees: list[str] = Field(default_factory=list, description="Assigned team members")
    due_date: datetime | None = Field(default=None, description="Due date")
    estimated_hours: float | None = Field(default=None, description="Estimated effort")
    actual_hours: float | None = Field(default=None, description="Actual time spent")

    # Knowledge integration
    domain: str | None = Field(default=None, description="Knowledge domain (auth, db, api, etc)")
    technologies: list[str] = Field(default_factory=list, description="Technologies involved")
    complexity: TaskComplexity = Field(default=TaskComplexity.MEDIUM, description="Task complexity")
    tags: list[str] = Field(default_factory=list, description="Auto-generated and manual tags")

    # Git integration
    branch_name: str | None = Field(default=None, description="Associated Git branch")
    commit_shas: list[str] = Field(
        default_factory=list, description="Commits implementing this task"
    )
    pr_url: str | None = Field(default=None, description="Pull request URL")

    # Learning capture
    learnings: str = Field(default="", description="What was learned completing this task")
    blockers_encountered: list[str] = Field(default_factory=list, description="Blockers faced")

    # Status timestamps
    started_at: datetime | None = Field(default=None, description="When work started")
    completed_at: datetime | None = Field(default=None, description="When completed")
    reviewed_at: datetime | None = Field(default=None, description="When reviewed")

    @model_validator(mode="before")
    @classmethod
    def set_entity_fields(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Set name and content from task-specific fields."""
        if isinstance(data, dict):
            if "name" not in data and "title" in data:
                data["name"] = data["title"]
            if "content" not in data and "description" in data:
                data["content"] = data["description"]
        return data


class ProjectStatus(StrEnum):
    """Project lifecycle states."""

    PLANNING = "planning"  # Not started yet
    ACTIVE = "active"  # Active development
    ON_HOLD = "on_hold"  # Paused
    COMPLETED = "completed"  # Finished
    ARCHIVED = "archived"  # Historical record


class Project(Entity):
    """A project containing tasks and tracking overall progress."""

    entity_type: EntityType = EntityType.PROJECT

    # Project metadata
    title: str = Field(..., description="Project name")
    description: str = Field(default="", description="Project description")
    status: ProjectStatus = Field(default=ProjectStatus.ACTIVE, description="Project status")

    # Organization
    repository_url: str | None = Field(default=None, description="GitHub repo URL")
    repo_path: str | None = Field(default=None, description="Local filesystem path to repository")
    features: list[str] = Field(default_factory=list, description="Major feature areas")
    tech_stack: list[str] = Field(default_factory=list, description="Technologies used")

    # Timeline
    start_date: datetime | None = Field(default=None, description="Project start")
    target_date: datetime | None = Field(default=None, description="Target completion")
    completed_date: datetime | None = Field(default=None, description="Actual completion")

    # Progress tracking
    total_tasks: int = Field(default=0, description="Total tasks in project")
    completed_tasks: int = Field(default=0, description="Tasks completed")
    in_progress_tasks: int = Field(default=0, description="Tasks in progress")

    # Activity tracking
    last_activity_at: datetime | None = Field(
        default=None, description="Last activity (task/epic change) timestamp"
    )

    # Knowledge domain
    knowledge_domains: list[str] = Field(
        default_factory=list, description="Knowledge domains this project touches"
    )

    # Metadata
    team_members: list[str] = Field(default_factory=list, description="Team member IDs/emails")
    tags: list[str] = Field(default_factory=list, description="Project tags")

    @model_validator(mode="before")
    @classmethod
    def set_entity_fields(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Set name and content from project-specific fields."""
        if isinstance(data, dict):
            if "name" not in data and "title" in data:
                data["name"] = data["title"]
            if "content" not in data and "description" in data:
                data["content"] = data["description"]
        return data


class EpicStatus(StrEnum):
    """Epic lifecycle states.

    DEPRECATED as a stored field: a task with children IS an epic (W14), and a
    container's status derives from its subtasks via ``derive_container_status``
    rather than being stored separately. Retained as the enum that derivation
    returns and that the deprecated ``Epic`` view exposes.
    """

    PLANNING = "planning"  # Scoping, not started
    IN_PROGRESS = "in_progress"  # Active development
    BLOCKED = "blocked"  # Waiting on something
    COMPLETED = "completed"  # All work done
    ARCHIVED = "archived"  # Historical record


def derive_container_status(child_statuses: Iterable[TaskStatus]) -> EpicStatus:
    """Derive a container work-item's status from its children's statuses.

    This is the unified container-status rule: a task with children IS an epic,
    and its status is a function of its subtasks rather than a separately stored
    value. W14/U5 retires the standalone ``EpicStatus`` field in favor of this
    derivation; U3/U4 consume it. Precedence is strict and order-sensitive:

    - no children -> PLANNING (nothing scoped yet)
    - any child DOING or REVIEW -> IN_PROGRESS (work is live)
    - else any child BLOCKED -> BLOCKED
    - else all children terminal (DONE/ARCHIVED) with at least one DONE -> COMPLETED
    - else all children ARCHIVED -> ARCHIVED (closed without completion)
    - else (only TODO/BACKLOG, or a terminal-free mix) -> PLANNING
    """
    statuses = set(child_statuses)
    if not statuses:
        return EpicStatus.PLANNING
    if statuses & {TaskStatus.DOING, TaskStatus.REVIEW}:
        return EpicStatus.IN_PROGRESS
    if TaskStatus.BLOCKED in statuses:
        return EpicStatus.BLOCKED
    if statuses <= {TaskStatus.DONE, TaskStatus.ARCHIVED}:
        if TaskStatus.DONE in statuses:
            return EpicStatus.COMPLETED
        return EpicStatus.ARCHIVED
    return EpicStatus.PLANNING


class Epic(Entity):
    """A feature initiative grouping related tasks within a project.

    DEPRECATED as a standalone entity: a task with children IS an epic (W14).
    Model epics as a parent task plus subtasks (``parent_task_id``); a
    container's status derives from its children via ``derive_container_status``.
    This class is retained as a read-only projection (see ``derived_from_task``)
    and as sugar behind ``sibyl epic``; it stays fully functional, nothing is
    removed.

    Epics provide a layer between Projects and Tasks for organizing
    larger feature work that spans multiple tasks and sessions.
    """

    entity_type: EntityType = EntityType.EPIC

    # Core fields
    title: str = Field(..., max_length=200, description="Epic title")
    description: str = Field(default="", description="Epic description and goals")
    status: EpicStatus = Field(default=EpicStatus.PLANNING, description="Epic status")
    priority: TaskPriority = Field(default=TaskPriority.MEDIUM, description="Priority level")

    # Hierarchy - epics belong to projects
    project_id: str = Field(..., description="Parent project UUID (required)")

    # Timeline
    start_date: datetime | None = Field(default=None, description="When work started")
    target_date: datetime | None = Field(default=None, description="Target completion")
    completed_date: datetime | None = Field(default=None, description="Actual completion")

    # Progress tracking (computed or cached)
    total_tasks: int = Field(default=0, description="Total tasks in epic")
    completed_tasks: int = Field(default=0, description="Tasks completed")

    # Team and organization
    assignees: list[str] = Field(default_factory=list, description="Epic leads/owners")
    tags: list[str] = Field(default_factory=list, description="Epic tags")

    # Learning capture
    learnings: str = Field(default="", description="What was learned completing this epic")

    @model_validator(mode="before")
    @classmethod
    def set_entity_fields(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Set name and content from epic-specific fields."""
        if isinstance(data, dict):
            if "name" not in data and "title" in data:
                data["name"] = data["title"]
            if "content" not in data and "description" in data:
                data["content"] = data["description"]
        return data

    @classmethod
    def derived_from_task(cls, parent: "Task", children: Sequence["Task"]) -> "Epic":
        """Project a parent task and its subtasks into an Epic-shaped view.

        A task with children IS an epic (W14): this builds the read-only epic
        view from in-memory objects with no persistence. Status and progress are
        derived from the children; identity, scoping, and ownership come from the
        parent. Timeline fields are left at defaults — they are not derivable
        from a flat child list and stay the parent's concern.
        """
        return cls(
            id=parent.id,
            name=parent.title,
            title=parent.title,
            description=parent.description,
            project_id=parent.project_id or "",
            status=derive_container_status(child.status for child in children),
            priority=parent.priority,
            total_tasks=len(children),
            completed_tasks=sum(1 for child in children if child.status == TaskStatus.DONE),
            assignees=list(parent.assignees),
            tags=list(parent.tags),
        )


class Team(Entity):
    """A team of people working together."""

    entity_type: EntityType = EntityType.TEAM

    # Note: Team uses 'name' directly from Entity, no title field needed
    members: list[str] = Field(default_factory=list, description="Team member IDs/emails")
    focus_areas: list[str] = Field(default_factory=list, description="Areas of responsibility")

    @model_validator(mode="before")
    @classmethod
    def set_entity_fields(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Set content from description."""
        if isinstance(data, dict) and "content" not in data and "description" in data:
            data["content"] = data["description"]
        return data


class ErrorPattern(Entity):
    """A recurring error pattern and its solution."""

    entity_type: EntityType = EntityType.ERROR_PATTERN

    error_message: str = Field(..., description="Error message or pattern")
    root_cause: str = Field(..., description="Root cause of the error")
    solution: str = Field(..., description="How to fix it")
    prevention: str = Field(default="", description="How to prevent it")

    languages: list[str] = Field(default_factory=list, description="Languages where this occurs")
    technologies: list[str] = Field(default_factory=list, description="Technologies involved")

    occurrence_count: int = Field(default=1, description="How many times encountered")
    last_encountered: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @model_validator(mode="before")
    @classmethod
    def set_entity_fields(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Set name and content from error pattern fields."""
        if isinstance(data, dict):
            if "name" not in data and "error_message" in data:
                data["name"] = data["error_message"][:100]
            if "content" not in data:
                parts = []
                if "error_message" in data:
                    parts.append(f"Error: {data['error_message']}")
                if "root_cause" in data:
                    parts.append(f"Root Cause: {data['root_cause']}")
                if "solution" in data:
                    parts.append(f"Solution: {data['solution']}")
                if data.get("prevention"):
                    parts.append(f"Prevention: {data['prevention']}")
                data["content"] = "\n\n".join(parts)
        return data


class Milestone(Entity):
    """A milestone or sprint in project timeline."""

    entity_type: EntityType = EntityType.MILESTONE

    # Note: Milestone uses 'name' directly from Entity, overriding with specific description
    project_id: str = Field(..., description="Parent project UUID")

    start_date: datetime | None = Field(default=None, description="Milestone start")
    end_date: datetime | None = Field(default=None, description="Milestone end")
    target_date: datetime | None = Field(default=None, description="Target completion")

    total_tasks: int = Field(default=0, description="Total tasks in milestone")
    completed_tasks: int = Field(default=0, description="Tasks completed")

    @model_validator(mode="before")
    @classmethod
    def set_entity_fields(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Set content from description."""
        if isinstance(data, dict) and "content" not in data and "description" in data:
            data["content"] = data["description"]
        return data


class TimeEntry(BaseModel):
    """Time tracking entry for tasks."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), description="Entry ID")
    task_id: str = Field(..., description="Associated task UUID")
    user: str = Field(..., description="User who performed the work")
    duration_minutes: int = Field(..., description="Duration in minutes")
    description: str = Field(default="", description="Work description")
    started_at: datetime = Field(..., description="When work started")
    ended_at: datetime = Field(..., description="When work ended")
    tags: list[str] = Field(default_factory=list, description="Entry tags")


class SimilarTaskInfo(BaseModel):
    """A similar completed task used for effort estimation."""

    task_id: str = Field(..., description="Task UUID")
    title: str = Field(..., description="Task title")
    similarity_score: float = Field(..., ge=0.0, le=1.0, description="Similarity score")
    actual_hours: float = Field(..., ge=0.0, description="Actual hours spent")


class TaskEstimate(BaseModel):
    """Effort estimation result for a task."""

    estimated_hours: float | None = Field(default=None, description="Estimated hours")
    confidence: float = Field(default=0.0, ge=0.0, le=1.0, description="Confidence in estimate")
    based_on_tasks: int = Field(default=0, description="Number of similar tasks used")
    similar_tasks: list[SimilarTaskInfo] = Field(
        default_factory=list, description="Similar tasks used for estimation"
    )
    reason: str = Field(default="", description="Explanation of estimate")


class TaskKnowledgeSuggestion(BaseModel):
    """Suggested knowledge entities for a task."""

    patterns: list[tuple[str, float]] = Field(
        default_factory=list, description="Suggested patterns (id, score)"
    )
    rules: list[tuple[str, float]] = Field(
        default_factory=list, description="Applicable rules (id, score)"
    )
    templates: list[tuple[str, float]] = Field(
        default_factory=list, description="Relevant templates (id, score)"
    )
    procedures: list[tuple[str, float]] = Field(
        default_factory=list, description="Relevant procedures (id, score)"
    )
    past_learnings: list[tuple[str, float]] = Field(
        default_factory=list, description="Related episodes (id, score)"
    )
    error_patterns: list[tuple[str, float]] = Field(
        default_factory=list, description="Relevant error patterns (id, score)"
    )


class AuthorType(StrEnum):
    """Author type for notes."""

    AGENT = "agent"  # Assistant-authored; wire value retained for compatibility
    USER = "user"  # Human authored


class Note(Entity):
    """A timestamped note on a task.

    Notes provide a way for assistants and users to add progress updates,
    findings, and observations to tasks. They are stored as separate
    entities with BELONGS_TO relationships to their parent task.
    """

    entity_type: EntityType = EntityType.NOTE

    # Core fields
    task_id: str = Field(..., description="Parent task UUID (required)")
    author_type: AuthorType = Field(default=AuthorType.USER, description="Assistant or user")
    author_name: str = Field(
        default="",
        description="Author identifier (user email or assistant name)",
    )

    @model_validator(mode="before")
    @classmethod
    def set_entity_fields(cls, data: dict[str, Any]) -> dict[str, Any]:
        """Set name from content preview."""
        if isinstance(data, dict) and "name" not in data and "content" in data:
            content = data["content"]
            # Use first 50 chars of content as name
            data["name"] = content[:50] + ("..." if len(content) > 50 else "")
        return data
