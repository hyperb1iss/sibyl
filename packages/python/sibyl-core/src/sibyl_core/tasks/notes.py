"""Writing a note onto a task."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sibyl_core.models.entities import Entity, Relationship, RelationshipType
from sibyl_core.models.tasks import AuthorType, Note

# What decides who may read a task. A row that carries none of them is open to
# the whole organization.
_AUDIENCE_KEYS = ("project_id", "memory_scope", "scope_key", "principal_id")


def task_note_audience(task: Entity) -> dict[str, Any]:
    """The fields that let exactly the readers of ``task`` read a note on it."""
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


__all__ = ["task_note_audience", "write_task_note"]
