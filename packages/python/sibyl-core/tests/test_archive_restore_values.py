"""A clean or overwriting restore brings back the values that were edited since.

An edit of a status, a tag or other metadata leaves the generation of a row
alone, so equal generations don't say that a row still is what the archive has.
"""

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.backends.surreal.schema import EMBEDDING_DIM
from sibyl_core.backends.surreal.schema_work_item_columns import (
    canonicalize_entity_work_item_columns,
)
from sibyl_core.embeddings.provenance import is_unverified_embedding_metadata
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services import source_archive_store
from sibyl_core.tools.admin import create_backup, restore_backup
from tests.test_archive_restore_batching import record_requests
from tests.test_reflection_identity import runtime as runtime
from tests.test_source_integrity_archive import destination as destination

CLEAN = {"clean": True, "skip_existing": False}
OVERWRITE = {"clean": False, "skip_existing": False}
MERGE = {"clean": False, "skip_existing": True}
TASKS = tuple(f"task-{index}" for index in range(4))
EDIT = {"status": "doing", "priority": "critical", "tags": ["after"], "assignees": ["someone"]}


@pytest.fixture(params=["embedded", "live"])
def graph(request, monkeypatch):
    """The graph on the embedded engine, then on the server the live tests name."""
    if request.param == "live":
        request.getfixturevalue("live_namespace")
    graph = request.getfixturevalue("runtime")
    monkeypatch.setattr("sibyl_core.tools.admin.get_graph_runtime", AsyncMock(return_value=graph))
    return graph


async def seed(graph) -> None:
    await graph.entity_manager.create_direct_bulk(
        [
            Entity(
                id=task,
                entity_type=EntityType.TASK,
                name=task,
                content="The words of the task",
                metadata={
                    "project_id": "project_a",
                    "status": "todo",
                    "priority": "low",
                    "tags": ["before"],
                    "pinned": True,
                },
                embedding=[1.0] + [0.0] * (EMBEDDING_DIM - 1),
            )
            for task in TASKS
        ]
    )
    await graph.relationship_manager.create_direct_bulk(
        [
            Relationship(
                id=f"rel_{task}_belongs_to_project_a",
                source_id=task,
                target_id="project_a",
                relationship_type=RelationshipType.BELONGS_TO,
            )
            for task in TASKS
        ]
    )
    # A time that the SDK reads shortened, and a value that it can't tell from none.
    await graph.client.execute_query(
        "UPDATE entity SET attributes.due_at = d'2026-09-10T02:47:11.572211763Z', "
        "attributes.nothing = NULL WHERE entity_type = 'task';"
    )


async def archive_of(graph):
    backup = await create_backup(organization_id=graph.client.group_id)
    assert backup.success, backup.message
    return backup.backup_data


async def restore(graph, archive, mode):
    result = await restore_backup(archive, organization_id=graph.client.group_id, **mode)
    assert result.success, result.errors
    return result


async def rows(graph):
    """What each row says. Python cuts times, and takes true for 1, so the server spells them."""
    found = normalize_records(
        await graph.client.execute_query(
            "SELECT uuid, revision, status, priority, tags, project_id, name, content, "
            "attributes.status AS shown_status, attributes.tags AS shown_tags, "
            "attributes.assignees AS assignees, type::string(attributes.due_at ?? '') AS due_at, "
            "type::string(attributes.pinned ?? '') AS pinned, "
            "attributes.completed_tasks AS completed_tasks, type::string(updated_at ?? '') AS updated_at, "
            "retrieval_count FROM entity ORDER BY uuid;"
        )
    )
    return {row["uuid"]: row for row in found}


def without_revision(found: dict[str, dict]) -> dict[str, dict]:
    return {
        uuid: {key: value for key, value in row.items() if key != "revision"}
        for uuid, row in found.items()
    }


def written(sent: list[tuple[str, dict]]) -> list[str]:
    """The source rows that these requests wrote."""
    return [
        entry["record"]["uuid"]
        for query, params in sent
        if query.startswith("BEGIN TRANSACTION")
        for entry in params.get("writes", [])
    ]


async def links(graph, task):
    return [
        row["target_id"]
        for row in normalize_records(
            await graph.client.execute_query(
                "SELECT target_id FROM relates_to WHERE source_id = $task AND name = 'BELONGS_TO';",
                task=task,
            )
        )
    ]


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE], ids=["clean", "overwrite"])
async def test_values_edited_since_the_backup_come_back(graph, mode):
    await seed(graph)
    archive = await archive_of(graph)
    before = await rows(graph)
    await graph.entity_manager.update("task-0", {"metadata": EDIT})
    await graph.entity_manager.update("task-1", {"metadata": {"pinned": 1}})
    # What the project counts follows its tasks, so it has to come back with them.
    await graph.entity_manager.write_bookkeeping("project_a", {"completed_tasks": 4})
    edited = await rows(graph)
    assert edited["task-0"]["status"] == "doing"

    result = await restore(graph, archive, mode)

    after = await rows(graph)
    assert without_revision(after) == without_revision(before)
    assert after["task-0"]["revision"] == edited["task-0"]["revision"] + 1
    assert (result.entities_restored, result.entities_skipped) == (3, len(before) - 3)
    assert not result.integrity_conflicts
    task = await graph.entity_manager.get("task-0")
    assert task.metadata["priority"] == "low"
    assert not task.metadata.get("assignees")
    assert await links(graph, "task-0") == [task.metadata["project_id"]]


async def test_a_merge_leaves_what_is_there(graph):
    await seed(graph)
    archive = await archive_of(graph)
    await graph.entity_manager.update("task-0", {"metadata": EDIT})
    await graph.entity_manager.update("task-1", {"metadata": {"project_id": "project_b"}})
    edited = await rows(graph)

    result = await restore(graph, archive, MERGE)

    assert await rows(graph) == edited
    assert result.entities_restored == 0
    assert not result.integrity_conflicts


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE], ids=["clean", "overwrite"])
@pytest.mark.parametrize(
    "audience",
    [{"project_id": "project_b"}, {"memory_scope": "private", "principal_id": "someone"}],
    ids=["project", "person"],
)
async def test_a_changed_audience_stays_and_is_reported(graph, mode, audience):
    await seed(graph)
    archive = await archive_of(graph)
    await graph.entity_manager.update("task-0", {"metadata": {**EDIT, **audience}})
    edited = await rows(graph)

    result = await restore(graph, archive, mode)

    assert await rows(graph) == edited
    kept = await graph.entity_manager.get("task-0")
    assert audience.items() <= kept.metadata.items()
    assert result.entities_restored == 0
    assert result.integrity_conflicts == [
        {
            "organization_id": graph.client.group_id,
            "source_id": "task-0",
            "reason": "retained_source_authority",
        }
    ]


async def test_a_task_that_was_moved_back_gets_its_values_again(graph):
    await seed(graph)
    archive = await archive_of(graph)
    before = await rows(graph)
    await graph.entity_manager.update("task-0", {"metadata": {**EDIT, "project_id": "project_b"}})
    await restore(graph, archive, CLEAN)
    await graph.entity_manager.update("task-0", {"metadata": {"project_id": "project_a"}})
    assert (await rows(graph))["task-0"]["status"] == "doing"

    result = await restore(graph, archive, CLEAN)

    assert without_revision(await rows(graph)) == without_revision(before)
    assert not result.integrity_conflicts
    assert await links(graph, "task-0") == ["project_a"]


async def test_a_row_that_recall_leaves_out_stays_as_it_is(graph):
    await seed(graph)
    await graph.entity_manager.update("task-0", {"metadata": {"excluded_from_recall": True}})
    archive = await archive_of(graph)
    await graph.entity_manager.update("task-0", {"metadata": EDIT})
    edited = await rows(graph)

    result = await restore(graph, archive, CLEAN)

    assert await rows(graph) == edited
    assert [row["reason"] for row in result.integrity_conflicts] == ["retained_source_revocation"]


async def test_a_second_run_writes_no_row_again(graph, monkeypatch):
    await seed(graph)
    archive = await archive_of(graph)
    await graph.entity_manager.update("task-0", {"metadata": EDIT})
    # Other words move the generation, which a restore never takes back.
    await graph.entity_manager.update("task-1", {"content": "Other words"})
    await restore(graph, archive, CLEAN)
    first = await rows(graph)
    assert first["task-1"]["content"] == "The words of the task"
    task = await graph.entity_manager.get("task-0")
    assert is_unverified_embedding_metadata(task.metadata["embedding_metadata"])
    sent = record_requests(monkeypatch, graph.client)

    second = await restore(graph, archive, CLEAN)

    assert written(sent) == []
    assert second.entities_restored == 0
    assert await rows(graph) == first


async def test_a_recall_since_the_backup_is_no_reason_to_write(graph, monkeypatch):
    await seed(graph)
    archive = await archive_of(graph)
    await graph.client.execute_query(
        "UPDATE entity SET retrieval_count = 7, attributes.retrieval_count = 7, "
        "last_recalled_at = time::now(), attributes.last_recalled_at = time::now();"
    )
    sent = record_requests(monkeypatch, graph.client)

    result = await restore(graph, archive, CLEAN)

    assert written(sent) == []
    assert result.entities_restored == 0


async def test_an_interrupted_restore_goes_on_where_it_stopped(graph, monkeypatch):
    monkeypatch.setattr(source_archive_store, "ARCHIVE_RESTORE_BATCH_SIZE", 2)
    await seed(graph)
    archive = await archive_of(graph)
    before = await rows(graph)
    for task in TASKS:
        await graph.entity_manager.update(task, {"metadata": EDIT})
    execute = graph.client.execute_query
    # Two requests wipe the four links, and the third writes the first two tasks.
    record_requests(monkeypatch, graph.client, fail_on=4)

    stopped = await restore_backup(archive, organization_id=graph.client.group_id, **CLEAN)

    assert not stopped.success
    assert any("running the same import again finishes it" in error for error in stopped.errors)
    monkeypatch.setattr(graph.client, "execute_query", execute)
    partial = await rows(graph)
    landed = [task for task in TASKS if partial[task]["status"] == "todo"]
    assert landed == ["task-0", "task-1"]
    sent = record_requests(monkeypatch, graph.client)

    result = await restore(graph, archive, CLEAN)

    assert written(sent) == ["task-2", "task-3"]
    assert result.entities_restored == 2
    assert without_revision(await rows(graph)) == without_revision(before)
    for task in TASKS:
        assert await links(graph, task) == ["project_a"]


async def older_row(graph) -> None:
    """A task as it was stored before a project, a status and a priority had columns."""
    copy = {"project_id": "project_a", "status": "todo", "priority": "high"}
    await graph.entity_manager.create_direct(
        Entity(id="older", entity_type=EntityType.TASK, name="Older task", content="Words")
    )
    await graph.client.execute_query(
        "UPDATE entity SET attributes = { entity_type: 'task', description: '', metadata: $copy }, "
        "project_id = NONE, status = NONE, priority = NONE WHERE uuid = 'older';",
        copy=json.dumps(copy),
    )


async def listed(graph) -> list[str]:
    found = await graph.entity_manager.list_by_type(EntityType.TASK, project_id="project_a")
    return [task.id for task in found]


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE, MERGE], ids=["clean", "overwrite", "merge"])
async def test_an_older_task_stays_in_its_project_on_an_upgraded_server(graph, monkeypatch, mode):
    await older_row(graph)
    archive = await archive_of(graph)
    await canonicalize_entity_work_item_columns(graph.client.execute_query)
    before = await rows(graph)
    assert await listed(graph) == ["older"]
    sent = record_requests(monkeypatch, graph.client)

    result = await restore(graph, archive, mode)

    assert (result.entities_restored, written(sent)) == (0, [])
    assert await rows(graph) == before
    assert await listed(graph) == ["older"]


async def test_an_older_task_is_in_its_project_on_an_empty_server(
    runtime, destination, monkeypatch
):
    await older_row(runtime)
    monkeypatch.setattr("sibyl_core.tools.admin.get_graph_runtime", AsyncMock(return_value=runtime))
    archive = await archive_of(runtime)
    monkeypatch.setattr(
        "sibyl_core.tools.admin.get_graph_runtime", AsyncMock(return_value=destination)
    )

    await restore(destination, archive, CLEAN)

    assert await listed(destination) == ["older"]
    task = (await rows(destination))["older"]
    assert (task["project_id"], task["status"], task["priority"]) == ("project_a", "todo", "high")


@pytest.fixture
async def saved_again(graph):
    """A decision that was deleted since the backup, and saved again under its title."""
    entry = Entity(
        id="decision",
        entity_type=EntityType.DECISION,
        name="Where the gate is",
        content="The words from before",
    )
    other = entry.model_copy(update={"id": "other", "name": "Where the key is"})
    await graph.entity_manager.create_direct_bulk([entry, other])
    await graph.relationship_manager.create_direct_bulk(
        [
            Relationship(
                id="mentions",
                source_id="other",
                target_id="decision",
                relationship_type=RelationshipType.RELATED_TO,
            )
        ]
    )
    archive = await archive_of(graph)
    await graph.entity_manager.delete("decision")
    await graph.entity_manager.create_direct(
        entry.model_copy(
            update={"content": "The words from after", "created_at": datetime.now(UTC)}
        )
    )
    return archive


async def linked(graph) -> int:
    found = await graph.client.execute_query("SELECT uuid FROM relates_to WHERE uuid = 'mentions';")
    return len(normalize_records(found))


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE, MERGE], ids=["clean", "overwrite", "merge"])
async def test_an_entry_that_was_deleted_stays_deleted_when_its_title_is_used_again(
    graph, saved_again, mode
):
    # Edits don't make the new row the old one.
    for status in ("open", "closed", "open"):
        await graph.entity_manager.update("decision", {"metadata": {"status": status}})
    before = await rows(graph)
    if mode is CLEAN:
        # The new one is newer than the backup, and goes like any other.
        del before["decision"]

    for _run in range(2):
        result = await restore(graph, saved_again, mode)

        assert await rows(graph) == before
        assert await linked(graph) == 0
        kept = [row for row in result.integrity_conflicts if row["source_id"] == "decision"]
        assert [row["reason"] for row in kept] == ["retained_tombstone"]


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE], ids=["clean", "overwrite"])
async def test_an_entry_from_another_server_replaces_the_one_with_its_title(
    graph, saved_again, mode
):
    await graph.client.execute_query(
        "UPDATE source_states SET incarnation = 'here' WHERE source_id = 'decision';"
    )

    result = await restore(graph, saved_again, mode)

    assert result.entities_restored == 1
    assert (await rows(graph))["decision"]["content"] == "The words from before"
    assert await linked(graph) == 1


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE], ids=["clean", "overwrite"])
@pytest.mark.parametrize("edited", ["after the newer backup", "after the older backup"])
async def test_an_entry_comes_back_from_the_newer_backup_after_an_older_one(
    graph, saved_again, mode, edited
):
    """The row keeps the record ID of the older one, though nobody deleted it here since."""
    newer = await archive_of(graph)
    for table in ("entity", "relates_to", "source_states"):
        await graph.client.execute_query(f"DELETE {table} RETURN NONE;")
    await restore(graph, saved_again, mode)
    if edited == "after the newer backup":
        await restore(graph, newer, mode)
        assert (await rows(graph))["decision"]["content"] == "The words from after"
    for words in ("Edited", "Edited twice", "Edited three times"):
        await graph.entity_manager.update("decision", {"content": words})

    result = await restore(graph, newer, mode)

    assert (await rows(graph))["decision"]["content"] == "The words from after"
    assert [row["reason"] for row in result.integrity_conflicts] == ["incoming_lineage_not_adopted"]


@pytest.mark.parametrize(
    ("archived", "stored", "again"),
    [
        ("entity:one", "entity:one", False),
        ("entity:one", "entity:two", True),
        # SurrealDB 3 and 4 quote the same ID in different ways.
        ("entity:⟨on-e⟩", "entity:`on-e`", False),
        ("entity:⟨on-e⟩", "entity:`tw-o`", True),
    ],
)
def test_a_row_that_was_saved_again_has_a_record_of_its_own(archived, stored, again):
    history = {"incarnation": "here", "generation": 1}

    assert (
        source_archive_store._saved_again(
            {"archive_record_key": archived},
            history,
            {"archive_record_key": stored},
            history | {"generation": 4},
        )
        is again
    )


@pytest.mark.parametrize(
    ("archived", "stored", "again"),
    [(1, 2, True), (1, 1, False), (2, 1, False), (None, 2, True), (1, None, True)],
)
def test_a_row_that_was_saved_again_is_younger(archived, stored, again):
    """Every row has the time. If an archive lacks it, the record alone decides."""
    history = {"incarnation": "here", "generation": 1}
    row, held = (
        {"archive_record_key": f"entity:{name}"}
        | ({"created_at": datetime(2026, 12, day, tzinfo=UTC)} if day else {})
        for name, day in (("one", archived), ("two", stored))
    )

    assert (
        source_archive_store._saved_again(row, history, held, history | {"generation": 4}) is again
    )
