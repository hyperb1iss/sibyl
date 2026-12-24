"""A task note can be read by the people who can read its task, and nobody else."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl_core.auth.memory_policy import memory_metadata_read_allowed
from sibyl_core.models.tasks import AuthorType, Note, Task
from sibyl_core.projection.passages import PASSAGE_MIN_SOURCE_CHARS
from sibyl_core.tasks.notes import (
    readdress_task_notes,
    shared_task_note_contents,
    write_task_note,
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("audience", "stranger_reads"),
    [
        ({"project_id": "project_a1b2c3d4e5f6"}, False),
        ({"memory_scope": "private", "principal_id": "ada"}, False),
        ({"memory_scope": "team", "scope_key": "platform", "principal_id": "ada"}, False),
        ({}, True),
    ],
)
async def test_a_note_has_the_audience_of_its_task(
    audience: dict[str, Any], stranger_reads: bool
) -> None:
    task = Task(
        id="task_1",
        title="Rotate the keys",
        project_id=audience.get("project_id"),
        metadata=audience,
    )
    entities, relationships = AsyncMock(), AsyncMock()

    note = await write_task_note(
        task,
        entity_manager=entities,
        relationship_manager=relationships,
        note_id="note_1",
        content="blocked on legal",
        author_type=AuthorType.AGENT,
        author_name="Nova",
        created_at=datetime.now(UTC),
    )

    def readable(row: Task | Any) -> bool:
        return memory_metadata_read_allowed(
            row.metadata,
            principal_id="stranger",
            private_scope_granted=True,
            accessible_projects=set(),
            accessible_teams=set(),
        )

    assert readable(note) is readable(task) is stranger_reads
    entities.create_direct.assert_awaited_once_with(note)
    link = relationships.create.await_args.args[0]
    assert (link.source_id, link.target_id) == ("note_1", "task_1")


def _note(note_id: str, *, project: str, content: str = "blocked on legal") -> Note:
    return Note(
        id=note_id,
        name=note_id,
        task_id="task_1",
        content=content,
        metadata={"project_id": project, "author_name": "Ada"},
    )


async def _readdress(notes: list[Note], *, unwritable: str | None = None) -> tuple[Any, list[str]]:
    task = Task(id="task_1", title="Rotate the keys", project_id="project_new")
    manager = AsyncMock()
    manager.get_notes_for_task.return_value = notes

    async def update(note_id: str, _patch: dict[str, Any]) -> Note:
        if note_id == unwritable:
            raise ConnectionError("graph unavailable")
        return _note(note_id, project="project_new")

    manager.update.side_effect = update
    failed = await readdress_task_notes(
        task, entity_manager=manager, relationship_manager=AsyncMock(), group_id="org"
    )
    return manager, failed


@pytest.mark.asyncio
async def test_notes_go_where_their_task_goes(monkeypatch: pytest.MonkeyPatch) -> None:
    restamp = AsyncMock()
    monkeypatch.setattr("sibyl_core.tasks.notes.restamp_entity_passages", restamp)
    long_text = "x" * (PASSAGE_MIN_SOURCE_CHARS + 1)

    manager, failed = await _readdress(
        [
            _note("note_short", project="project_old"),
            _note("note_long", project="project_old", content=long_text),
            _note("note_moved", project="project_new"),
        ]
    )

    assert failed == []
    manager.get_notes_for_task.assert_awaited_once_with("task_1")
    assert {call.args[0]: call.args[1]["metadata"] for call in manager.update.await_args_list} == {
        note_id: {
            "project_id": "project_new",
            "memory_scope": None,
            "scope_key": None,
            "principal_id": None,
        }
        for note_id in ("note_short", "note_long")
    }
    assert [call.kwargs["source"].id for call in restamp.await_args_list] == ["note_long"]


@pytest.mark.asyncio
async def test_one_note_that_cannot_be_moved_does_not_hold_back_the_others() -> None:
    manager, failed = await _readdress(
        [_note("note_a", project="project_old"), _note("note_b", project="project_old")],
        unwritable="note_a",
    )

    assert failed == ["note_a"]
    assert [call.args[0] for call in manager.update.await_args_list] == ["note_a", "note_b"]


@pytest.mark.asyncio
async def test_a_task_shares_only_the_notes_its_whole_project_may_read() -> None:
    def note(name: str, **audience: Any) -> Note:
        return Note(id=name, name=name, task_id="task_1", content=name, metadata=audience)

    private = {"memory_scope": "private", "principal_id": "ada"}
    manager = AsyncMock()
    manager.get_notes_for_task.return_value = [
        *(note(f"private {index}", **private) for index in range(20)),
        note("team", memory_scope="team", scope_key="platform", principal_id="ada"),
        note("other project", project_id="project_b"),
        note("other project scope", memory_scope="project", scope_key="project_b"),
        note("redacted", project_id="project_a", lifecycle_flags=["redacted"]),
        note("project", project_id="project_a"),
        note("project scope", memory_scope="project", scope_key="project_a", principal_id="ada"),
    ]

    shared = await shared_task_note_contents(
        Task(id="task_1", title="Rotate the keys", project_id="project_a"),
        entity_manager=manager,
        group_id="org",
    )

    assert shared == ["project", "project scope"]
