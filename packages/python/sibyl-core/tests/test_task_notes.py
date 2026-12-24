"""A task note can be read by the people who can read its task, and nobody else."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl_core.auth.memory_policy import memory_metadata_read_allowed
from sibyl_core.models.tasks import AuthorType, Task
from sibyl_core.tasks.notes import write_task_note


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
