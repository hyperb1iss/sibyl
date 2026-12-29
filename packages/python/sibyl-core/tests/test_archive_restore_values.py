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


CUTS = [f"cut-{number}" for number in range(6)]


async def cut(graph, words: str, pieces: int, *, in_place: bool = False) -> None:
    """Cut the decision into passages. Their IDs sort before the entry's.

    A revise and an edit by an agent delete the old passages first. An edit on the
    web writes the new ones over them and deletes those that are left over.
    """
    there = await rows(graph)
    kept = [uuid for uuid in CUTS[:pieces] if in_place and uuid in there]
    await graph.entity_manager.delete_many([uuid for uuid in CUTS if uuid not in kept])
    says = {uuid: f"{words} {uuid}/{pieces}" for uuid in CUTS[:pieces]}
    for uuid in kept:
        await graph.entity_manager.update(uuid, {"content": says[uuid]})
    made = [uuid for uuid in says if uuid not in kept]
    now, project = datetime.now(UTC), there["decision"]["project_id"]
    await graph.entity_manager.create_direct_bulk(
        [
            Entity(
                id=uuid,
                entity_type=EntityType.PASSAGE,
                name=uuid,
                content=says[uuid],
                metadata={"parent_entity_id": "decision"}
                | ({"project_id": project} if project else {}),
                created_at=now,
            )
            for uuid in made
        ]
    )
    await graph.relationship_manager.create_direct_bulk(
        [
            Relationship(
                id=f"part-{uuid}",
                source_id=uuid,
                target_id="decision",
                relationship_type=RelationshipType.PART_OF,
            )
            for uuid in made
        ]
    )


async def cuts(graph) -> dict[str, str]:
    """What each passage says that is linked to the decision."""
    found = await graph.client.execute_query(
        "SELECT in.uuid AS uuid, in.content AS content FROM relates_to WHERE name = 'PART_OF';"
    )
    linked = {row["uuid"]: row["content"] for row in normalize_records(found)}
    assert linked.keys() == {uuid for uuid in await rows(graph) if uuid in CUTS}
    return linked


def archived(archive, *uuids: str) -> dict[str, str]:
    """What these rows say in a backup, if it has them."""
    records = [row["record"] for row in archive.source_integrity["source_rows"]]
    return {row["uuid"]: row["content"] for row in records if row["uuid"] in uuids}


def known_to(archive) -> set[str]:
    """The rows that a backup knows, with those that were deleted before it."""
    return {row["source_id"] for row in archive.source_integrity["source_states"]}


async def live_in_the_ledger(graph) -> set[str]:
    """The rows that are there, as their histories have it."""
    found = await graph.client.execute_query(
        "SELECT source_id FROM source_states WHERE deleted = false;"
    )
    return {row["source_id"] for row in normalize_records(found)}


async def make_empty(graph) -> None:
    """Leave the graph like that of a server which never had one."""
    for table in ("entity", "relates_to", "source_states"):
        await graph.client.execute_query(f"DELETE {table} RETURN NONE;")


@pytest.fixture
async def in_pieces(graph, monkeypatch):
    """A backup of a decision with three passages."""
    # An entry and its passages are often in different batches.
    monkeypatch.setattr(source_archive_store, "ARCHIVE_RESTORE_BATCH_SIZE", 1)
    await graph.entity_manager.create_direct(
        Entity(
            id="decision",
            entity_type=EntityType.DECISION,
            name="Where the gate is",
            content="The words from before",
            metadata={"project_id": "project_a"},
        )
    )
    await cut(graph, "Before", 3)
    return await archive_of(graph)


async def after(graph, first, steps):
    """Take these steps after the first backup. Returns the last one that was made."""
    last = first
    for number, (step, *value) in enumerate(steps):
        match step:
            case "edit" | "edit on the web":
                await graph.entity_manager.update("decision", {"content": f"Words {number}"})
                await cut(graph, f"Words {number}", *value, in_place=step != "edit")
            case "rename":
                await graph.entity_manager.update("decision", {"name": f"Name {number}"})
                await cut(graph, f"Name {number}", *value)
            case "cut again":
                await cut(graph, f"Before, cut {number}", *value)
            case "move":
                for uuid in ("decision", *await cuts(graph)):
                    await graph.entity_manager.update(
                        uuid, {"metadata": {"project_id": "project_b"}}
                    )
            case "delete":
                await graph.entity_manager.delete_many(value)
            case "backup":
                last = await archive_of(graph)
            case "new server":
                await make_empty(graph)
            case "older backup":
                await restore(graph, first, CLEAN)
    return last


WAYS = {
    "as many": [("edit", 3)],
    "fewer": [("edit", 2)],
    "more": [("edit", 5)],
    "fewer, then more": [("edit", 2), ("edit", 4)],
    "fewer on the web": [("edit on the web", 2)],
    "more on the web": [("edit on the web", 5)],
    "cut into fewer": [("cut again", 1)],
    "cut into as many": [("cut again", 3)],
    "cut into more": [("cut again", 5)],
    "one deleted": [("delete", "cut-1")],
    "all deleted": [("delete", *CUTS)],
    "all deleted, and the entry edited": [("edit", 0)],
    "never here": [("new server",)],
    # The rest restores a newer backup after the first one.
    "listed as deleted": [("edit", 2), ("backup",), ("older backup",)],
    "listed as deleted on the web": [("edit on the web", 2), ("backup",), ("older backup",)],
    "listed as deleted by another cut": [("cut again", 1), ("backup",), ("older backup",)],
    "more in the backup": [("edit", 5), ("backup",), ("older backup",)],
    "new server, listed as deleted": [
        *(("edit", 2), ("backup",), ("new server",), ("older backup",)),
        ("cut again", 4),
    ],
    "new server, listed as deleted by another cut": [
        *(("cut again", 1), ("backup",), ("new server",), ("older backup",)),
    ],
    "new server, more in the backup": [
        *(("edit", 2), ("edit", 5), ("backup",), ("new server",), ("older backup",)),
        ("cut again", 2),
    ],
    "new server, edited often in the backup": [
        *(("edit", 2), ("edit", 5), ("edit", 5), ("backup",), ("new server",), ("older backup",)),
        ("delete", "cut-1"),
    ],
    "new server, moved in the backup": [
        *(("edit", 2), ("move",), ("backup",), ("new server",), ("older backup",)),
        ("cut again", 4),
    ],
    "new server, entry deleted in the backup": [
        *(("delete", "decision", *CUTS), ("backup",), ("new server",), ("older backup",)),
        ("cut again", 4),
    ],
    # Each server edited the entry once, which gives both edits the same generation.
    "edited on both servers": [
        *(("edit", 5), ("backup",), ("new server",), ("older backup",)),
        ("edit", 2),
    ],
    "renamed on both servers": [
        *(("rename", 5), ("backup",), ("new server",), ("older backup",)),
        ("rename", 2),
    ],
}


async def stopped_after_the_entry(graph, archive, mode, monkeypatch) -> None:
    execute = graph.client.execute_query
    stored = await execute(
        "SELECT VALUE type::string(id) FROM entity WHERE string::starts_with(uuid, 'cut-');"
    )

    async def stops_at_the_passages(query, **parameters):
        written = [row["record"]["uuid"] for row in parameters.get("writes", [])]
        if any(uuid in CUTS for uuid in written) or (
            set(stored) & set(parameters.get("deletes", []))
        ):
            raise ConnectionError("the graph is away")
        return await execute(query, **parameters)

    with monkeypatch.context() as patch:
        patch.setattr(graph.client, "execute_query", stops_at_the_passages)
        stopped = await restore_backup(archive, organization_id=graph.client.group_id, **mode)
    assert not stopped.success


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE], ids=["clean", "overwrite"])
@pytest.mark.parametrize("stopped", [False, True], ids=["in one go", "stopped first"])
@pytest.mark.parametrize("steps", WAYS.values(), ids=WAYS)
async def test_an_entry_ends_with_exactly_the_passages_of_the_backup(
    graph, in_pieces, monkeypatch, steps, stopped, mode
):
    archive = await after(graph, in_pieces, steps)
    if stopped:
        await stopped_after_the_entry(graph, archive, mode, monkeypatch)

    await restore(graph, archive, mode)

    found = await rows(graph)
    assert {uuid: found[uuid]["content"] for uuid in ("decision", *CUTS) if uuid in found} == (
        archived(archive, "decision", *CUTS)
    )
    assert await cuts(graph) == archived(archive, *CUTS)
    assert {found[uuid]["project_id"] for uuid in ("decision", *CUTS) if uuid in found} <= {
        "project_b" if ("move",) in steps else "project_a"
    }
    assert await live_in_the_ledger(graph) == found.keys()
    sent = record_requests(monkeypatch, graph.client)
    await restore(graph, archive, mode)
    assert [query for query, parameters in sent if "ledger_writes" in parameters] == []
    assert await rows(graph) == found


@pytest.mark.parametrize("steps", WAYS.values(), ids=WAYS)
async def test_a_merge_takes_no_passage_from_an_entry_and_mixes_no_texts(graph, in_pieces, steps):
    archive = await after(graph, in_pieces, steps)
    was_there = "decision" in await rows(graph)
    before = await cuts(graph)

    result = await restore(graph, archive, MERGE)

    found = await rows(graph)
    is_there = "decision" in found
    assert await cuts(graph) == (before if was_there and is_there else archived(archive, *CUTS))
    assert await live_in_the_ledger(graph) == found.keys()
    assert {row["source_id"] for row in result.integrity_conflicts} <= known_to(archive)


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE, MERGE], ids=["clean", "overwrite", "merge"])
@pytest.mark.parametrize(
    "steps",
    [
        [("move",)],
        [("edit", 2), ("move",)],
        [("edit", 5), ("move",)],
        [("edit", 2), ("backup",), ("older backup",), ("move",), ("cut again", 4)],
    ],
    ids=["as many", "fewer", "more", "listed as deleted"],
)
async def test_an_entry_that_is_held_back_keeps_its_passages(graph, in_pieces, steps, mode):
    archive = await after(graph, in_pieces, steps)
    before = await rows(graph)
    # Clean takes what the backup doesn't list, whatever became of the entry.
    goes = {uuid for uuid in CUTS if mode is CLEAN and uuid not in known_to(archive)}

    result = await restore(graph, archive, mode)

    held = {row["source_id"]: row["reason"] for row in result.integrity_conflicts}
    assert mode is MERGE or held["decision"] == "retained_source_authority"
    assert await rows(graph) == {uuid: row for uuid, row in before.items() if uuid not in goes}


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE], ids=["clean", "overwrite"])
async def test_only_a_passage_goes_the_way_of_its_entry(graph, in_pieces, mode):
    """An older row of another kind can name an entry too, and so can one of another group."""
    says_so = "UPDATE entity SET attributes.parent_entity_id = 'decision' WHERE uuid = $task;"
    await seed(graph)
    await graph.client.execute_query(says_so, task="task-0")
    archive = await archive_of(graph)
    await graph.entity_manager.update("task-0", {"metadata": {"project_id": "project_b"}})
    await after(graph, archive, [("edit", 2), ("delete", "task-1")])
    await graph.entity_manager.create_direct(
        Entity(id="later", entity_type=EntityType.TASK, name="later", content="Later")
    )
    await graph.client.execute_query(says_so, task="later")
    await graph.client.execute_query(
        "CREATE entity SET uuid = 'elsewhere', name = 'elsewhere', entity_type = 'passage', "
        "group_id = 'another', content = 'Later', revision = 1, "
        "attributes = { parent_entity_id: 'decision' };"
    )

    await restore(graph, archive, mode)

    found = await rows(graph)
    assert found["decision"]["content"] == "The words from before"
    assert found["task-0"]["project_id"] == "project_b"
    assert ("later" in found) is (mode is OVERWRITE)
    assert found["elsewhere"]["content"] == "Later"


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE, MERGE], ids=["clean", "overwrite", "merge"])
@pytest.mark.parametrize("when", ["in the backup", "since the backup"])
async def test_a_passage_that_names_a_passage_is_a_row_like_any_other(graph, in_pieces, when, mode):
    """An older server let a request name any parent. These IDs sort before and after it."""
    names = {"a-note": "cut-2", "z-note": "cut-2", "own-note": "own-note", "b-note": "a-note"}
    notes = [
        Entity(
            id=uuid,
            entity_type=EntityType.PASSAGE,
            name=uuid,
            content=f"Note {uuid}",
            metadata={"parent_entity_id": parent, "project_id": "project_a"},
        )
        for uuid, parent in names.items()
    ]
    if when == "in the backup":
        await graph.entity_manager.create_direct_bulk(notes)
        archive = await after(graph, in_pieces, [("backup",), ("edit", 2)])
        await graph.entity_manager.update("a-note", {"content": "Another note"})
    else:
        # The backup lists the passage that they name as deleted.
        steps = [("edit", 2), ("backup",), ("older backup",)]
        archive = await after(graph, in_pieces, steps)
        await graph.entity_manager.create_direct_bulk(notes)
    before = await rows(graph)

    await restore(graph, archive, mode)

    found = await rows(graph)
    if when == "in the backup":
        first = "Another note" if mode is MERGE else "Note a-note"
        assert {uuid: found[uuid]["content"] for uuid in names} == {
            uuid: first if uuid == "a-note" else f"Note {uuid}" for uuid in names
        }
    else:
        assert found.keys() & names.keys() == (set() if mode is CLEAN else names.keys())
    kept = before if mode is MERGE else archived(archive, *CUTS)
    assert (await cuts(graph)).keys() == kept.keys() & set(CUTS)


async def test_a_merge_that_was_stopped_after_a_new_entry_brings_its_passages_next_time(
    graph, in_pieces, monkeypatch
):
    await make_empty(graph)
    await stopped_after_the_entry(graph, in_pieces, MERGE, monkeypatch)
    assert "decision" in await rows(graph)
    assert await cuts(graph) == {}

    await restore(graph, in_pieces, MERGE)

    assert await cuts(graph) == archived(in_pieces, *CUTS)


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE, MERGE], ids=["clean", "overwrite", "merge"])
async def test_a_passage_decides_for_itself_when_the_backup_has_no_entry_for_it(
    graph, in_pieces, mode
):
    archive = await after(graph, in_pieces, [("delete", "decision"), ("backup",)])
    await graph.entity_manager.delete("cut-0")
    await graph.entity_manager.update("cut-1", {"metadata": {"project_id": "project_b"}})
    before = await rows(graph)

    result = await restore(graph, archive, mode)

    assert await rows(graph) == before
    held = {row["source_id"]: row["reason"] for row in result.integrity_conflicts}
    assert held == {"cut-0": "retained_tombstone"} | (
        {} if mode is MERGE else {"cut-1": "retained_source_authority"}
    )


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE, MERGE], ids=["clean", "overwrite", "merge"])
async def test_what_a_deleted_entry_left_behind_goes_unless_the_backup_is_merged(
    graph, in_pieces, mode
):
    await after(graph, in_pieces, [("cut again", 5), ("delete", "decision")])

    await restore(graph, in_pieces, mode)

    left = {uuid for uuid in await rows(graph) if uuid in ("decision", *CUTS)}
    assert left == (set(CUTS[:5]) if mode is MERGE else set())


async def title_used_again(graph, pieces: int) -> None:
    """The entry is deleted, and another one is saved under its title."""
    await graph.entity_manager.delete("decision")
    await graph.entity_manager.create_direct(
        Entity(
            id="decision",
            entity_type=EntityType.DECISION,
            name="Where the gate is",
            content="The words from after",
            metadata={"project_id": "project_a"},
            created_at=datetime.now(UTC),
        )
    )
    await cut(graph, "After", pieces)


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE, MERGE], ids=["clean", "overwrite", "merge"])
@pytest.mark.parametrize("pieces", [2, 3, 5])
async def test_the_passages_of_a_new_entry_stay_or_go_with_it(graph, in_pieces, mode, pieces):
    await title_used_again(graph, pieces)
    passages = await cuts(graph)

    result = await restore(graph, in_pieces, mode)

    assert await cuts(graph) == ({} if mode is CLEAN else passages)
    assert {row["reason"] for row in result.integrity_conflicts} == {"retained_tombstone"}


@pytest.mark.parametrize("mode", [CLEAN, OVERWRITE], ids=["clean", "overwrite"])
@pytest.mark.parametrize("pieces", [2, 3, 5])
async def test_the_passages_of_a_new_entry_go_when_clean_was_stopped_after_it(
    graph, in_pieces, monkeypatch, pieces, mode
):
    """On the next run the entry is gone, as if it was only deleted."""
    await title_used_again(graph, pieces)

    await stopped_after_the_entry(graph, in_pieces, CLEAN, monkeypatch)

    left = await rows(graph)
    assert "decision" not in left
    assert not left.keys().isdisjoint(CUTS)
    for _run in range(2):
        await restore(graph, in_pieces, mode)
        assert await cuts(graph) == {}
