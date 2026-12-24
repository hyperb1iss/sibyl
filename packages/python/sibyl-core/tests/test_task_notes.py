"""A task note can be read by the people who can read its task, and nobody else."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl_core.auth.memory_policy import memory_metadata_read_allowed
from sibyl_core.models.tasks import AuthorType, Note, Task
from sibyl_core.projection.passages import PASSAGE_MIN_SOURCE_CHARS
from sibyl_core.services.graph import EntityManager, RelationshipManager
from sibyl_core.tasks.notes import (
    readdress_task_notes,
    settle_task_notes,
    shared_task_note_contents,
    write_task_note,
)
from tests.test_embedding_sweep import CountingProvider
from tests.test_embedding_sweep import runtime as runtime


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
    entities.create_direct_if_absent.side_effect = lambda note, **_: (note, True)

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
    entities.create_direct_if_absent.assert_awaited_once_with(note, generate_embedding=True)
    link = relationships.create.await_args.args[0]
    assert (link.source_id, link.target_id) == ("note_1", "task_1")


@pytest.fixture
def store(runtime: Any) -> SimpleNamespace:
    """Managers that embed what they write, as :func:`write_task_note` takes them."""
    group = runtime.client.group_id
    embeds = {"group_id": group, "embedding_provider": CountingProvider("current")}
    return SimpleNamespace(
        group_id=group,
        entity_manager=EntityManager(runtime.client, **embeds),
        relationship_manager=RelationshipManager(runtime.client, **embeds),
    )


async def _written(store: SimpleNamespace, task: Task, content: str = "blocked on legal") -> Any:
    await store.entity_manager.create_direct_if_absent(task)
    return await write_task_note(
        task,
        entity_manager=store.entity_manager,
        relationship_manager=store.relationship_manager,
        note_id="note_1",
        content=content,
        author_type=AuthorType.AGENT,
        author_name="Nova",
        created_at=datetime.now(UTC),
    )


async def test_a_note_written_again_keeps_its_readers(store: SimpleNamespace) -> None:
    first = await _written(store, _task({"project_id": "a", **_ADAS}))
    again = await _written(store, _task({"project_id": "b"}))

    assert (again.revision, again.created_at) == (first.revision, first.created_at)
    stored = await store.entity_manager.get("note_1")
    assert {"project_id": "a", **_ADAS}.items() <= stored.metadata.items()
    [link] = await store.relationship_manager.get_for_entity("note_1")
    assert link.target_id == "task_1"


async def test_a_vector_queued_before_a_move_brings_no_reader_back(store: SimpleNamespace) -> None:
    await _written(store, _task({"project_id": "a"}))
    queued = await store.entity_manager.update("note_1", {"content": "legal has agreed"})
    assert queued.embedding is None

    assert not await readdress_task_notes(_task({"project_id": "b"}), **vars(store))
    assert await store.entity_manager.backfill_embeddings_if_current([queued]) == ["note_1"]

    note = await store.entity_manager.get("note_1")
    assert note.embedding
    assert note.metadata["project_id"] == "b"


class _Notes:
    """The notes on one task, where a chosen write can fail once."""

    def __init__(self, notes: dict[str, dict[str, Any]], *, content: str = "short") -> None:
        self.rows = {name: dict(metadata) for name, metadata in notes.items()}
        self.content = content
        self.fails_on: int | None = None
        self.writes: list[str] = []

    async def get_notes_for_task(self, _task_id: str) -> list[Note]:
        return [
            Note(id=name, name=name, task_id="task_1", content=self.content, metadata=metadata)
            for name, metadata in self.rows.items()
        ]

    async def update(self, note_id: str, patch: dict[str, Any]) -> None:
        self.writes.append(note_id)
        if len(self.writes) == self.fails_on:
            raise ConnectionError("graph unavailable")
        merged = self.rows[note_id] | patch["metadata"]
        self.rows[note_id] = {key: value for key, value in merged.items() if value is not None}


def _task(metadata: dict[str, Any]) -> Task:
    return Task(
        id="task_1",
        title="Rotate the keys",
        project_id=metadata.get("project_id"),
        metadata=metadata,
    )


async def _move(notes: _Notes, before: dict[str, Any], after: dict[str, Any]) -> None:
    """Move the task as the route does, sending the change again when it fails."""
    managers = {"entity_manager": notes, "relationship_manager": AsyncMock(), "group_id": "org"}
    here = before
    for _ in range(2):
        if here != after:
            try:
                await settle_task_notes(_task(here), after.get("project_id"), **managers)
            except ConnectionError:
                continue
            here = after
        if not await readdress_task_notes(_task(here), **managers):
            return
    raise AssertionError("the second attempt should have finished the move")


_ADAS = {"memory_scope": "private", "principal_id": "ada"}
_TEAMS = {"memory_scope": "team", "scope_key": "platform", "principal_id": "ada"}


def _for(project: str, **more: Any) -> dict[str, Any]:
    return {"project_id": project, "memory_scope": "project", "scope_key": project, **more}


_NOTES_OF_A_PROJECT_TASK = {
    # name: (before, after)
    "ordinary": ({"project_id": "a"}, {"project_id": "b"}),
    "ordinary, with its writer": (
        {"project_id": "a", "principal_id": "ada"},
        {"project_id": "b", "principal_id": "ada"},
    ),
    "older than any audience": ({}, {"project_id": "b"}),
    "scoped to the task's project": (_for("a", principal_id="ada"), _for("b", principal_id="ada")),
    "scoped, without a project": (
        {"memory_scope": "project", "scope_key": "a"},
        _for("b"),
    ),
    "scoped to the project it left": (_for("a") | {"project_id": "b"}, _for("b")),
    "private": ({"project_id": "a", **_ADAS}, {"project_id": "b", **_ADAS}),
    "for a team": ({"project_id": "a", **_TEAMS}, {"project_id": "b", **_TEAMS}),
    "a third project's": ({"project_id": "c"}, _for("c") | {"project_id": "b"}),
    "scoped to a third project": (_for("c"), _for("c") | {"project_id": "b"}),
    "naming nobody": (
        {"project_id": "a", "memory_scope": "project"},
        {"project_id": "b", "memory_scope": "project"},
    ),
}


@pytest.mark.asyncio
@pytest.mark.parametrize("fails_on", range(14))
async def test_a_move_keeps_each_notes_readers_or_takes_it_along(fails_on: int) -> None:
    notes = _Notes({name: before for name, (before, _) in _NOTES_OF_A_PROJECT_TASK.items()})
    notes.fails_on = fails_on

    await _move(notes, {"project_id": "a"}, {"project_id": "b"})

    assert notes.rows == {name: after for name, (_, after) in _NOTES_OF_A_PROJECT_TASK.items()}
    written = len(notes.writes)
    await _move(notes, {"project_id": "b"}, {"project_id": "b"})
    assert len(notes.writes) == written


@pytest.mark.asyncio
async def test_the_notes_of_a_task_with_its_own_readers_move_with_it() -> None:
    private = _Notes({"hers": {"project_id": "a", **_ADAS}, "ordinary": {"project_id": "a"}})
    await _move(private, {"project_id": "a", **_ADAS}, {"project_id": "b", **_ADAS})
    assert private.rows == {name: {"project_id": "b", **_ADAS} for name in ("hers", "ordinary")}

    scoped = _Notes({"on the task": _for("a"), "hers": {"project_id": "a", **_ADAS}})
    await _move(scoped, _for("a"), _for("b"))
    assert scoped.rows == {"on the task": _for("b"), "hers": {"project_id": "b", **_ADAS}}


@pytest.mark.asyncio
async def test_a_task_that_leaves_every_project_opens_only_its_own_notes() -> None:
    notes = _Notes({"ordinary": {"project_id": "a"}, "scoped": _for("a"), "theirs": _for("c")})

    await _move(notes, {"project_id": "a"}, {})

    assert notes.rows == {
        "ordinary": {},
        "scoped": {"memory_scope": "project", "scope_key": "a"},
        "theirs": {"memory_scope": "project", "scope_key": "c"},
    }


@pytest.mark.asyncio
async def test_a_note_stays_unfinished_until_its_passages_have_moved(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    restamp = AsyncMock(side_effect=[ConnectionError("graph unavailable"), 1])
    monkeypatch.setattr("sibyl_core.tasks.notes.restamp_entity_passages", restamp)
    notes = _Notes({"long": {"project_id": "a"}}, content="x" * (PASSAGE_MIN_SOURCE_CHARS + 1))

    await _move(notes, {"project_id": "a"}, {"project_id": "b"})

    assert [call.kwargs["source"].metadata["project_id"] for call in restamp.await_args_list] == [
        "b",
        "b",
    ]
    assert notes.rows == {"long": {"project_id": "b"}}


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
