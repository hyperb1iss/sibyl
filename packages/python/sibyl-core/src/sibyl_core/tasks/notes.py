"""The notes on a task, and who may read them."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from functools import partial
from typing import Any

import structlog

from sibyl_core.models.entities import Entity, Relationship, RelationshipType
from sibyl_core.models.tasks import AuthorType, Note, Task
from sibyl_core.projection.passages import restamp_entity_passages, should_project_passages
from sibyl_core.services.graph_capture_availability import available_capture_projection_rows
from sibyl_core.services.graph_visibility import graph_row_read_allowed

log = structlog.get_logger()

# What decides who may read a task. A row that carries none of them is open to
# the whole organization.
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
    return {key: fields[key] for key in _AUDIENCE_KEYS if fields.get(key) is not None}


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
) -> Note:
    """Store a note on ``task``, readable by the people who can read the task.

    A note says nothing of its own about who may read it, so one stored without
    its task's audience is open to everybody in the organization.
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
    await entity_manager.create_direct(note)
    await relationship_manager.create(
        Relationship(
            id=f"rel_{note.id}_belongs_to_{task.id}",
            source_id=note.id,
            target_id=task.id,
            relationship_type=RelationshipType.BELONGS_TO,
        )
    )
    return note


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
    """The text of the notes that everybody in the task's project may read.

    What a finished task taught is stored for the whole project, so a note
    meant for fewer people stays out of it, even when its own writer finishes
    the task. The notes only add to the learnings, so failing to read them
    costs the additions and nothing else.
    """
    visible = partial(
        graph_row_read_allowed,
        principal_id=_ANY_PROJECT_READER,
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


async def readdress_task_notes(
    task: Entity,
    *,
    entity_manager: Any,
    relationship_manager: Any,
    group_id: str,
) -> list[str]:
    """Give the notes on ``task`` the readers it has now.

    Returns the notes that could not be rewritten, which keep their old
    readers. Running it again rewrites only those.
    """
    audience = {**dict.fromkeys(_AUDIENCE_KEYS), **task_note_audience(task)}
    failed: list[str] = []
    for note in await entity_manager.get_notes_for_task(task.id):
        if all(note.metadata.get(key) == value for key, value in audience.items()):
            continue
        try:
            moved = await entity_manager.update(note.id, {"metadata": audience})
            if should_project_passages(note):
                await restamp_entity_passages(
                    entity_manager=entity_manager,
                    source=moved,
                    relationship_manager=relationship_manager,
                    group_id=group_id,
                )
        except Exception as exc:
            log.warning(
                "task_note_readdress_failed",
                note_id=note.id,
                task_id=task.id,
                error_type=type(exc).__name__,
            )
            failed.append(note.id)
    return failed


__all__ = [
    "readable_task_notes",
    "readdress_task_notes",
    "shared_task_note_contents",
    "task_note_audience",
    "write_task_note",
]
