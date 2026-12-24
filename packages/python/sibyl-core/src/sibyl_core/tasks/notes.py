"""The notes on a task, and who may read them."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from functools import partial
from typing import Any

import structlog

from sibyl_core.auth.memory_policy import memory_row_names_audience
from sibyl_core.models.entities import Entity, Relationship, RelationshipType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.models.tasks import AuthorType, Note, Task
from sibyl_core.services.graph_capture_availability import available_capture_projection_rows
from sibyl_core.services.graph_visibility import graph_row_read_allowed

log = structlog.get_logger()

# What decides who may read a task.
_AUDIENCE_KEYS = ("project_id", "memory_scope", "scope_key", "principal_id")

# Stands for a reader who wrote nothing and was given nothing by name, so what
# this reader may see is open to everybody who shares the project.
_ANY_PROJECT_READER = "any-project-reader"
_SHARED_NOTE_LIMIT = 20


def task_note_audience(task: Entity) -> dict[str, Any]:
    """The fields that let exactly the readers of ``task`` read a note on it.

    What the task taught carries them too.
    """
    fields = dict(task.metadata)
    if project_id := getattr(task, "project_id", None):
        fields["project_id"] = project_id
    audience = {key: fields[key] for key in _AUDIENCE_KEYS if fields.get(key) is not None}
    if not memory_row_names_audience(audience) and task.created_by:
        # Such a task is its writer's own, and so is what is said about it.
        return {"memory_scope": MemoryScope.PRIVATE.value, "principal_id": task.created_by}
    return audience


async def write_task_note(
    task: Entity,
    *,
    entity_manager: Any,
    relationship_manager: Any,
    note_id: str,
    content: str,
    author_type: AuthorType,
    author_name: str,
    created_at: datetime,
    created_by: str | None = None,
) -> Entity:
    """Store a note on ``task``, readable by the people who can read the task.

    A note says nothing of its own about who may read it, so one stored without
    its task's audience is hidden from the people working on the task. Writing
    the same note again keeps the stored one as it stands, readers included, and
    only finishes its link to the task. A task that is gone by now raises
    ``EntityNotFoundError``.
    """
    note = Note(
        id=note_id,
        name=content[:50] + ("..." if len(content) > 50 else ""),
        task_id=task.id,
        content=content,
        author_type=author_type,
        author_name=author_name,
        created_at=created_at,
        created_by=created_by,
        metadata=task_note_audience(task),
    )
    stored, _created = await entity_manager.create_direct_if_absent(note, generate_embedding=True)
    link = Relationship(
        id=f"rel_{note.id}_belongs_to_{task.id}",
        source_id=note.id,
        target_id=task.id,
        relationship_type=RelationshipType.BELONGS_TO,
    )
    try:
        await relationship_manager.create(link)
    except ValueError:
        # A link needs both its ends, and the task can go right after the write.
        await entity_manager.get(task.id)
        raise
    return stored


async def readable_task_notes(
    task_id: str,
    *,
    entity_manager: Any,
    group_id: str,
    visible: Callable[[Any], bool],
    limit: int,
) -> list[Entity]:
    """The newest notes on a task among those its reader may see.

    A note says itself who may read it, which can be fewer people than may read
    the task. ``limit`` counts only what the reader may see, so a hidden note
    neither shows nor takes another's place.
    """
    notes = [note for note in await entity_manager.get_notes_for_task(task_id) if visible(note)]
    current = await available_capture_projection_rows(
        group_id, {note.id: note for note in notes}, source_visible=visible
    )
    return [note for note in notes if note.id in current][: max(limit, 1)]


async def shared_task_note_contents(task: Task, *, entity_manager: Any, group_id: str) -> list[str]:
    """The text of the notes that everybody who reads the task may read.

    What a finished task taught is stored for those same people, so a note
    meant for fewer of them stays out of it, even when its own writer finishes
    the task. The notes only add to the learnings, so failing to read them
    costs the additions and nothing else.
    """
    audience = task_note_audience(task)
    private = audience.get("memory_scope") == MemoryScope.PRIVATE
    visible = partial(
        graph_row_read_allowed,
        principal_id=audience.get("principal_id") if private else _ANY_PROJECT_READER,
        accessible_projects={task.project_id} if task.project_id else set(),
        allowed_memory_scope_keys=None,
    )
    try:
        notes = await readable_task_notes(
            task.id,
            entity_manager=entity_manager,
            group_id=group_id,
            visible=visible,
            limit=_SHARED_NOTE_LIMIT,
        )
    except Exception as exc:
        log.warning("task_learning_notes_unread", task_id=task.id, error_type=type(exc).__name__)
        return []
    return [note.content for note in notes if note.content.strip()]


__all__ = [
    "readable_task_notes",
    "shared_task_note_contents",
    "task_note_audience",
    "write_task_note",
]
