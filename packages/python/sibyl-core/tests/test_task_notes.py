"""A task note can be read by the people who can read its task, and nobody else."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl_core.ai.operational_distillation import (
    DistilledOperationalNotes,
    build_operational_note_entities,
)
from sibyl_core.auth.memory_policy import memory_metadata_read_allowed
from sibyl_core.backends.surreal.in_clumps import IN_CLUMP
from sibyl_core.errors import EntityNotFoundError, RevisionConflictError
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.experience import (
    OperationalEvidencePart,
    OperationalExperience,
    OperationalObservation,
)
from sibyl_core.models.reflection import ReflectionCandidate
from sibyl_core.models.tasks import AuthorType, Note, Task
from sibyl_core.services import graph_entities, graph_write_authority
from sibyl_core.services.graph import EntityManager, RelationshipManager
from sibyl_core.services.graph_task_notes import NOTES_GO_ALONG
from sibyl_core.services.memory_promotion import _entity_from_candidate
from sibyl_core.services.surreal_content import MemoryScope
from sibyl_core.tasks.notes import shared_task_note_contents, write_task_note
from tests.test_embedding_sweep import CountingProvider
from tests.test_embedding_sweep import runtime as runtime
from tests.test_ordinary_cohort import content_store as content_store


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("audience", "readers"),
    [
        ({"project_id": "project_a1b2c3d4e5f6"}, {"member"}),
        ({"memory_scope": "private", "principal_id": "ada"}, {"ada"}),
        ({"memory_scope": "team", "scope_key": "platform", "principal_id": "ada"}, {"member"}),
        ({}, {"ada"}),
    ],
)
async def test_a_note_has_the_audience_of_its_task(
    audience: dict[str, Any], readers: set[str]
) -> None:
    task = Task(
        id="task_1",
        title="Rotate the keys",
        project_id=audience.get("project_id"),
        created_by="ada",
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

    # Ada wrote the task and belongs to nothing; the member belongs to its
    # project and team; the stranger to neither.
    memberships = {
        "ada": (set(), set()),
        "member": ({"project_a1b2c3d4e5f6"}, {"platform"}),
        "stranger": (set(), set()),
    }

    def readable_by(row: Task | Any) -> set[str]:
        return {
            reader
            for reader, (projects, teams) in memberships.items()
            if memory_metadata_read_allowed(
                row.metadata,
                principal_id=reader,
                row_author_id=row.created_by,
                private_scope_granted=True,
                accessible_projects=projects,
                accessible_teams=teams,
            )
        }

    assert readable_by(note) == readable_by(task) == readers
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


@pytest.mark.usefixtures("content_store")
async def test_a_vector_queued_before_a_move_brings_no_reader_back(store: SimpleNamespace) -> None:
    await _written(store, _task({"project_id": "a"}))
    queued = await store.entity_manager.update("note_1", {"content": "legal has agreed"})
    assert queued.embedding is None

    await store.entity_manager.update("task_1", {"metadata": {"project_id": "b"}})
    assert await store.entity_manager.backfill_embeddings_if_current([queued]) == ["note_1"]

    note = await store.entity_manager.get("note_1")
    assert note.embedding
    assert note.metadata["project_id"] == "b"


_AUDIENCE = ("project_id", "memory_scope", "scope_key", "principal_id")


def _task(metadata: dict[str, Any]) -> Task:
    return Task(
        id="task_1",
        title="Rotate the keys",
        project_id=metadata.get("project_id"),
        metadata=metadata,
    )


_ADAS = {"memory_scope": "private", "principal_id": "ada"}
_TEAMS = {"memory_scope": "team", "scope_key": "platform", "principal_id": "ada"}


def _for(project: str, **more: Any) -> dict[str, Any]:
    return {"project_id": project, "memory_scope": "project", "scope_key": project, **more}


_NOTES_OF_A_PROJECT_TASK = {
    # name: (before, after), where one that stays has the same readers and project.
    "ordinary": ({"project_id": "a"}, {"project_id": "b"}),
    "ordinary, with its writer": (
        {"project_id": "a", "principal_id": "ada"},
        {"project_id": "b", "principal_id": "ada"},
    ),
    "scoped to the project": (_for("a", principal_id="ada"), _for("b", principal_id="ada")),
    "scoped, without a project": ({"memory_scope": "project", "scope_key": "a"}, _for("b")),
    "older than any audience": ({}, {}),
    "private": ({"project_id": "a", **_ADAS}, {"project_id": "a", **_ADAS}),
    "for a team": ({"project_id": "a", **_TEAMS}, {"project_id": "a", **_TEAMS}),
    "a third project's": ({"project_id": "c"}, {"project_id": "c"}),
    "scoped to a third project": (_for("c"), _for("c")),
}


async def _task_with(
    store: SimpleNamespace,
    notes: dict[str, dict[str, Any]],
    *,
    project: str | None = "a",
    passages: int = 2,
    readers: dict[str, Any] | None = None,
) -> None:
    """Store a task and its notes, each with the passages cut from it."""

    def row(name: str, kind: EntityType, **metadata: Any) -> Entity:
        return Entity(
            id=name,
            entity_type=kind,
            name=name,
            content=name,
            created_by="grace",
            metadata=metadata,
        )

    task = row(
        "task_1", EntityType.TASK, **(readers or {}), **({"project_id": project} if project else {})
    )
    rows = [row(name, EntityType.NOTE, task_id="task_1", **notes[name]) for name in notes]
    cut = [
        row(
            f"{name}, passage {index}",
            EntityType.PASSAGE,
            parent_entity_id=name,
            source_entity_type="note",
            **notes[name],
        )
        for name in notes
        for index in range(passages)
    ]
    await store.entity_manager.create_direct_bulk([task, *rows, *cut])


async def _audiences(store: SimpleNamespace, kind: EntityType) -> dict[str, dict[str, Any]]:
    """What the rows of a type say of their readers, where column and attribute agree."""
    found = {}
    for row in await store.entity_manager._client.execute_query(
        "SELECT uuid, project_id, memory_scope, attributes FROM entity WHERE entity_type = $kind;",
        kind=kind.value,
    ):
        stamps = {key: row["attributes"].get(key) for key in _AUDIENCE}
        assert (stamps["project_id"], stamps["memory_scope"]) == (
            row.get("project_id"),
            row.get("memory_scope"),
        )
        found[row["uuid"]] = {key: value for key, value in stamps.items() if value}
    return found


async def _everything(store: SimpleNamespace) -> list[dict[str, dict[str, Any]]]:
    return [
        await _audiences(store, kind)
        for kind in (EntityType.TASK, EntityType.NOTE, EntityType.PASSAGE)
    ]


async def _move(store: SimpleNamespace, project: str | None, **more: Any) -> None:
    await store.entity_manager.update("task_1", {"metadata": {"project_id": project}}, **more)


async def test_only_what_the_old_projects_people_read_moves_with_a_task(
    store: SimpleNamespace,
) -> None:
    await _task_with(store, {name: old for name, (old, _) in _NOTES_OF_A_PROJECT_TASK.items()})
    before = await _everything(store)

    await _move(store, "b")

    after = {name: new for name, (_, new) in _NOTES_OF_A_PROJECT_TASK.items()}
    assert await _everything(store) == [
        {"task_1": {"project_id": "b"}},
        after,
        {f"{name}, passage {index}": after[name] for name in after for index in range(2)},
    ]

    await _move(store, "a")
    before[1]["scoped, without a project"] = _for("a")
    before[2] |= {f"scoped, without a project, passage {index}": _for("a") for index in range(2)}
    assert await _everything(store) == before


@pytest.mark.parametrize(
    ("readers", "left"),
    [
        ({}, {"memory_scope": "private", "principal_id": "grace"}),
        (_ADAS, _ADAS),
        (
            {"memory_scope": "team", "scope_key": "platform"},
            {"memory_scope": "team", "scope_key": "platform"},
        ),
    ],
    ids=["its writer's", "somebody's", "a team's"],
)
async def test_a_task_that_leaves_every_project_leaves_its_readers_on_the_notes(
    store: SimpleNamespace, readers: dict[str, Any], left: dict[str, Any]
) -> None:
    """Without a project the task is still read by somebody, and a note by its own writer."""
    notes = {"ordinary": {"project_id": "a"}, "scoped": _for("a"), "hers": _ADAS}
    await _task_with(store, notes, readers=readers)

    await _move(store, None)
    [_, moved, passages] = await _everything(store)
    assert moved == {**notes, "ordinary": left}
    assert passages["ordinary, passage 0"] == left

    # What was private outside a project is not opened by joining one.
    await _move(store, "b")
    [_, moved, passages] = await _everything(store)
    assert moved == {**notes, "ordinary": left}
    assert passages["ordinary, passage 0"] == left


@pytest.mark.parametrize("statement", range(NOTES_GO_ALONG.count(";\n")))
async def test_a_move_that_fails_anywhere_moves_nothing(
    store: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, statement: int
) -> None:
    await _task_with(store, {"ordinary": {"project_id": "a"}, "scoped": _for("a")})
    before = await _everything(store)
    statements = NOTES_GO_ALONG.split(";\n")
    statements.insert(statement + 1, "THROW 'the store went away'")
    with monkeypatch.context() as broken:
        broken.setattr(graph_entities, "NOTES_GO_ALONG", ";\n".join(statements))
        with pytest.raises(Exception, match="failed transaction"):
            await _move(store, "b")

    assert await _everything(store) == before


async def test_a_move_from_an_old_revision_moves_nothing(store: SimpleNamespace) -> None:
    await _task_with(store, {"ordinary": {"project_id": "a"}})
    seen = await store.entity_manager.get("task_1")
    await store.entity_manager.update("task_1", {"name": "Rotate every key"})
    before = await _everything(store)

    with pytest.raises(RevisionConflictError):
        await _move(store, "b", expected_revision=seen.revision)

    assert await _everything(store) == before


async def test_a_task_takes_every_note_however_many(store: SimpleNamespace) -> None:
    # More notes than the lookups by index cover.
    notes = {f"note {index}": {"project_id": "a"} for index in range(IN_CLUMP * 5)}
    await _task_with(store, notes, passages=1)

    await _move(store, "b")

    [_, moved, passages] = await _everything(store)
    assert [*moved.values(), *passages.values()] == [{"project_id": "b"}] * len(notes) * 2


_WRITES = {
    "once": lambda manager, row: manager.create_direct_if_absent(row),
    "over": lambda manager, row: manager.create_direct(row, generate_embedding=False),
    "authorized": lambda manager, row: manager.create_direct_authorized(
        row,
        principal_id="ada",
        project_id=row.metadata["project_id"],
        can_read=lambda _row: True,
    ),
    "bulk": lambda manager, row: manager.create_direct_bulk([row]),
}


@pytest.mark.parametrize("write", _WRITES)
async def test_a_note_and_its_passages_are_stored_where_the_task_is_by_then(
    store: SimpleNamespace, write: str
) -> None:
    await store.entity_manager.create_direct_if_absent(_task({"project_id": "a"}))
    await _move(store, "b")
    before = await store.entity_manager.get("task_1")
    readers = {
        "none": {"project_id": "a"},
        "keyed": _for("a", principal_id="ada"),
        "hers": {"project_id": "a", **_ADAS},
    }
    for note_id, audience in readers.items():
        rows = [
            Entity(
                id=note_id,
                name=note_id,
                entity_type=EntityType.NOTE,
                created_by="ada",
                metadata={"task_id": "task_1", **audience},
            ),
            Entity(
                id=f"{note_id}-passage",
                name=note_id,
                entity_type=EntityType.PASSAGE,
                created_by="ada",
                metadata={
                    "parent_entity_id": note_id,
                    "source_entity_type": "note",
                    **audience,
                },
            ),
        ]
        for row in rows:
            await _WRITES[write](store.entity_manager, row)

    stored = {"none": {"project_id": "b"}, "keyed": _for("b", principal_id="ada")}
    for kind, suffix in ((EntityType.NOTE, ""), (EntityType.PASSAGE, "-passage")):
        rows = await _audiences(store, kind)
        for note_id, audience in {**readers, **stored}.items():
            assert rows[note_id + suffix] == audience
    # Only a move or a delete of the task may get in the way of a note.
    after = await store.entity_manager.get("task_1")
    assert (after.revision, after.metadata) == (before.revision, before.metadata)


@pytest.mark.parametrize("write", _WRITES)
@pytest.mark.parametrize("project", [5, 0, False, [], ["a"], {}, b"a"])
async def test_a_note_is_stored_though_its_tasks_project_is_not_text(
    store: SimpleNamespace, write: str, project: object
) -> None:
    """Nothing says where the note belongs then, so it stays where it says it is."""
    manager = store.entity_manager
    await manager.create_direct_if_absent(_task({"project_id": "a"}))
    await manager._client.execute_query(
        "UPDATE entity SET attributes.project_id = $project WHERE uuid = 'task_1';", project=project
    )
    note = Entity(
        id="note_1",
        name="note_1",
        entity_type=EntityType.NOTE,
        metadata={"task_id": "task_1", "project_id": "b"},
    )

    async with asyncio.timeout(20):
        await _WRITES[write](manager, note)

    assert await _audiences(store, EntityType.NOTE) == {"note_1": {"project_id": "b"}}


@pytest.mark.parametrize("write", _WRITES)
@pytest.mark.parametrize(
    ("row", "missing"),
    [
        ({"entity_type": EntityType.NOTE, "task_id": "gone"}, "Task not found: gone"),
        (
            {
                "entity_type": EntityType.PASSAGE,
                "parent_entity_id": "gone",
                "source_entity_type": "note",
            },
            "Note not found: gone",
        ),
    ],
)
async def test_nothing_is_stored_beside_what_is_gone(
    store: SimpleNamespace, write: str, row: dict[str, Any], missing: str
) -> None:
    kind, metadata = row["entity_type"], {k: v for k, v in row.items() if k != "entity_type"}
    late = Entity(
        id="late", name="late", entity_type=kind, metadata={**metadata, "project_id": "a"}
    )
    with pytest.raises(EntityNotFoundError, match=missing):
        await _WRITES[write](store.entity_manager, late)
    assert not await _audiences(store, kind)


async def _rewrite_while(
    store: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, happens: Callable[[], Awaitable[Any]]
) -> tuple[dict[str, Any], Callable[[], Awaitable[Entity]]]:
    """Ada's note with its metadata in an old snapshot, and her next version of it.

    What happens to the task does so between the read and the write. The note
    is private, so a move of the task leaves it alone.
    """
    manager = store.entity_manager
    note = Entity(
        id="note_1",
        name="Hers",
        entity_type=EntityType.NOTE,
        content="blocked on legal",
        created_by="ada",
        metadata={"task_id": "task_1", "project_id": "a", **_ADAS},
    )
    await manager.create_direct_if_absent(_task({"project_id": "a"}))
    await manager.create_direct(note, generate_embedding=False)
    await manager._client.execute_query(
        "UPDATE entity SET attributes.metadata = $snapshot WHERE uuid = 'note_1';",
        snapshot=json.dumps({"color": "red"}),
    )
    execute = graph_write_authority.execute_graph_transaction

    async def then_it_happens(client: Any, query: str, **params: Any) -> Any:
        result = await execute(client, query, **params)
        if "RETURN {rows:" in query:
            await happens()
        return result

    monkeypatch.setattr(graph_write_authority, "execute_graph_transaction", then_it_happens)
    return await _stored_note(store), lambda: manager.create_direct_authorized(
        note.model_copy(update={"content": "legal has agreed"}),
        principal_id="ada",
        project_id="a",
        can_read=lambda _row: True,
    )


async def _stored_note(store: SimpleNamespace) -> dict[str, Any]:
    [row] = await store.entity_manager._client.execute_query(
        "SELECT * FROM entity WHERE uuid = 'note_1';"
    )
    return row


async def test_a_rewrite_refused_for_a_deleted_task_leaves_an_old_note_as_it_was(
    store: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    before, rewrite = await _rewrite_while(
        store, monkeypatch, lambda: store.entity_manager.delete("task_1")
    )
    with pytest.raises(EntityNotFoundError, match="Task not found: task_1"):
        await rewrite()
    assert await _stored_note(store) == before


async def test_a_rewrite_of_an_old_note_lands_though_its_task_moved(
    store: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    before, rewrite = await _rewrite_while(store, monkeypatch, lambda: _move(store, "b"))
    await rewrite()
    stored = await _stored_note(store)
    assert (stored["content"], stored["revision"]) == ("legal has agreed", before["revision"] + 1)
    assert stored["attributes"]["color"] == "red"
    assert stored["attributes"].get("metadata") is None
    audience = {"project_id": "a", **_ADAS}
    assert (await _audiences(store, EntityType.NOTE))["note_1"] == audience
    assert (await store.entity_manager.get("task_1")).metadata["project_id"] == "b"


def test_a_note_made_from_a_capture_goes_on_no_task() -> None:
    """The capture's metadata comes from its writer, who can name any task there."""
    metadata = {"task_id": "task_1", "seen": "twice"}
    promoted = _entity_from_candidate(
        ReflectionCandidate(
            kind="note",
            title="Keys",
            content="Rotate them.",
            reason="useful",
            confidence=0.9,
            metadata=metadata,
        ),
        organization_id="org",
        principal_id="ada",
        domain=None,
        project="b",
        source_id=None,
        memory_scope=MemoryScope.PROJECT,
        scope_key="b",
        policy_metadata={},
    )
    evidence = OperationalEvidencePart(id="e1", content_type="text", content="x")
    [distilled] = build_operational_note_entities(
        DistilledOperationalNotes(workflow="Rotate them."),
        experience=OperationalExperience(
            source_id="run",
            goal="Rotate the keys",
            observations=(OperationalObservation(id="o1", ordinal=1, evidence=(evidence,)),),
            project_id="b",
            metadata=metadata,
        ),
        organization_id="org",
        created_by="ada",
        content_hash="h",
    )
    for note in (promoted, distilled):
        assert note.entity_type is EntityType.NOTE
        assert (note.metadata["project_id"], note.metadata["seen"]) == ("b", "twice")
        assert "task_id" not in note.metadata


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "task",
    [{"created_by": "ada"}, {"project_id": "project_a", "metadata": _ADAS}],
    ids=["outside every project", "private in a project"],
)
async def test_what_a_private_task_taught_includes_its_owners_notes(task: dict[str, Any]) -> None:
    def note(name: str, **audience: Any) -> Note:
        return Note(id=name, name=name, task_id="task_1", content=name, metadata=audience)

    manager = AsyncMock()
    manager.get_notes_for_task.return_value = [
        note("hers", **_ADAS),
        note("his", memory_scope="private", principal_id="bo"),
        note("other project", project_id="project_b"),
    ]

    shared = await shared_task_note_contents(
        Task(id="task_1", title="Rotate the keys", **task), entity_manager=manager, group_id="org"
    )

    assert shared == ["hers"]
