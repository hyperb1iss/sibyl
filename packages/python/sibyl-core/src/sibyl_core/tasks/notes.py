"""The notes on a task, and who may read them."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from functools import partial
from typing import Any

import structlog

from sibyl_core.models.entities import Entity, Relationship, RelationshipType
from sibyl_core.models.tasks import AuthorType, Note, Task
from sibyl_core.projection.passages import restamp_entity_passages, should_project_passages
from sibyl_core.services.graph_capture_availability import available_capture_projection_rows
from sibyl_core.services.graph_visibility import graph_row_read_allowed
from sibyl_core.services.graph_write_authority import row_project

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
) -> Entity:
    """Store a note on ``task``, readable by the people who can read the task.

    A note says nothing of its own about who may read it, so one stored without
    its task's audience is open to everybody in the organization. Writing the
    same note again keeps the stored one as it stands, readers included, and
    only finishes its link to the task.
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
    await relationship_manager.create(
        Relationship(
            id=f"rel_{note.id}_belongs_to_{task.id}",
            source_id=note.id,
            target_id=task.id,
            relationship_type=RelationshipType.BELONGS_TO,
        )
    )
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


def _reading_project(metadata: Mapping[str, Any]) -> str | None:
    """The project whose people read a row, where a project decides that."""
    scope = metadata.get("memory_scope")
    if scope is None:
        return metadata.get("project_id")
    return metadata.get("scope_key") if scope == "project" else None


def _audience_after_move(metadata: Mapping[str, Any], task: Mapping[str, Any]) -> dict[str, Any]:
    """Who reads a note once its task is where ``task`` says.

    A note without a scope is read by whoever reads the task. One with a scope
    keeps the readers it names, except that a note for the people of its own
    project goes on being one in the new project.
    """
    project, home = task["project_id"], metadata.get("project_id")
    if metadata.get("memory_scope") is None:
        return dict(task) if task["memory_scope"] else {"project_id": project}
    audience = {key: metadata.get(key) for key in _AUDIENCE_KEYS} | {"project_id": project}
    if project and home and _reading_project(metadata) == home:
        audience["scope_key"] = project
    return audience


async def _rewrite_note_audience(
    note: Any,
    audience: Mapping[str, Any],
    *,
    entity_manager: Any,
    relationship_manager: Any,
    group_id: str,
) -> None:
    """Give a note and its passages these readers.

    The passages go first. The note is what shows whether the work is done, so
    a run that stops in between is picked up by the next one.
    """
    if all(note.metadata.get(key) == value for key, value in audience.items()):
        return
    if should_project_passages(note):
        await restamp_entity_passages(
            entity_manager=entity_manager,
            source=note.model_copy(update={"metadata": {**note.metadata, **audience}}),
            relationship_manager=relationship_manager,
            group_id=group_id,
        )
    await entity_manager.update(note.id, {"metadata": dict(audience)})


async def settle_task_notes(
    task: Entity,
    destination: str | None,
    *,
    entity_manager: Any,
    relationship_manager: Any,
    group_id: str,
) -> None:
    """Before ``task`` moves, mark which of its notes go along.

    Only now does the task still say which project it is leaving. A note read
    by that project's people gets it as its project, and goes along. A note
    read by the people of a third project is put where the task is going, with
    its readers spelled out, and is never opened to anybody else. Marking lets
    nobody new read a note, so the task may still fail to move after it.
    """
    home = row_project(task)
    for note in await entity_manager.get_notes_for_task(task.id):
        readers = _reading_project(note.metadata)
        if readers is None or readers == destination:
            continue
        audience = (
            {"project_id": home}
            if readers == home
            else {"project_id": destination, "memory_scope": "project", "scope_key": readers}
        )
        await _rewrite_note_audience(
            note,
            audience,
            entity_manager=entity_manager,
            relationship_manager=relationship_manager,
            group_id=group_id,
        )


async def readdress_task_notes(
    task: Entity,
    *,
    entity_manager: Any,
    relationship_manager: Any,
    group_id: str,
) -> list[str]:
    """Take the notes on ``task`` along to the project it is in now.

    Returns the notes that could not be rewritten, which keep their old
    readers. Running it again rewrites only those.
    """
    now = {**dict.fromkeys(_AUDIENCE_KEYS), **task_note_audience(task)}
    failed: list[str] = []
    for note in await entity_manager.get_notes_for_task(task.id):
        try:
            await _rewrite_note_audience(
                note,
                _audience_after_move(note.metadata, now),
                entity_manager=entity_manager,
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
    "settle_task_notes",
    "shared_task_note_contents",
    "task_note_audience",
    "write_task_note",
]
