"""Tests for the W14 collapse-epics data migration.

These run the real migration SQL against an ephemeral SurrealDB graph, in memory
or in a namespace of its own on a test server, never a live org, so the round-trip (status mapping, parent repointing, marker
storage, reversibility, idempotency, org isolation) is exercised end to end.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

from sibyl_core.auth.memory_policy import UNREADABLE_PROJECT_ID
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.backends.surreal.schema import render_surreal_compatible_sql
from sibyl_core.migrate.collapse_epics import (
    MIGRATED_FROM_EPIC_STATUS_KEY,
    collapse_epics_in_org,
)
from sibyl_core.models.entities import EntityType
from sibyl_core.models.tasks import Epic, EpicStatus, Task, TaskStatus
from sibyl_core.services.graph_client import (
    SurrealGraphClient,
    mark_graph_schema_dirty,
    prepare_graph_schema,
)
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_entity_store import (
    _ENTITY_BULK_UPSERT_QUERY,
    _entity_record,
)
from sibyl_core.services.graph_visibility import graph_row_read_allowed
from tests.conftest import StoreConnection


@pytest.fixture(params=["embedded", "live"])
def connection(request: pytest.FixtureRequest) -> StoreConnection:
    if request.param == "live":
        request.getfixturevalue("live_namespace")
    return request.getfixturevalue("store_connection")


async def _make_graph(
    group_id: str, connection: StoreConnection | None = None
) -> tuple[SurrealGraphClient, EntityManager]:
    store = connection.graph if connection else {"url": "memory://"}
    client = SurrealGraphClient(group_id=group_id, **store)
    await client.connect()
    await prepare_graph_schema(client)
    return client, EntityManager(client, group_id=group_id)


def _epic(*, title: str, status: EpicStatus, project_id: str = "project-1") -> Epic:
    return Epic(
        id=f"epic_{uuid.uuid4().hex[:8]}",
        name=title,
        title=title,
        project_id=project_id,
        status=status,
    )


def _task(
    *,
    title: str,
    status: TaskStatus = TaskStatus.TODO,
    epic_id: str | None = None,
    project_id: str = "project-1",
) -> Task:
    return Task(
        id=f"task_{uuid.uuid4().hex[:8]}",
        name=title,
        title=title,
        status=status,
        epic_id=epic_id,
        project_id=project_id,
    )


async def _create_legacy_epic_child(
    client: SurrealGraphClient,
    task: Task,
    *,
    group_id: str,
) -> None:
    record = _entity_record(task, group_id=group_id)
    record["parent_task_id"] = None
    attributes = dict(record["attributes"])
    attributes.pop("parent_task_id", None)
    raw_metadata = attributes.get("metadata")
    if isinstance(raw_metadata, str):
        metadata = json.loads(raw_metadata)
        metadata.pop("parent_task_id", None)
        attributes["metadata"] = json.dumps(metadata)
    record["attributes"] = attributes
    query = render_surreal_compatible_sql(_ENTITY_BULK_UPSERT_QUERY, url=client._url)
    await client.execute_query(query, rows=[record])


@pytest.mark.asyncio
async def test_forward_converts_epic_and_repoints_children() -> None:
    group_id = "00000000-0000-0000-0000-0000000000a1"
    client, manager = await _make_graph(group_id)

    epic = _epic(title="Launch", status=EpicStatus.IN_PROGRESS)
    await manager.create_direct(epic)
    child_a = _task(title="Child A", status=TaskStatus.DOING, epic_id=epic.id)
    child_b = _task(title="Child B", status=TaskStatus.TODO, epic_id=epic.id)
    await _create_legacy_epic_child(client, child_a, group_id=group_id)
    await _create_legacy_epic_child(client, child_b, group_id=group_id)

    result = await collapse_epics_in_org(client, group_id=group_id, dry_run=False)

    assert result.success is True
    assert result.epics_converted == 1
    assert result.children_repointed == 2

    converted = await manager.get(epic.id)
    assert converted.entity_type is EntityType.TASK
    meta = converted.metadata or {}
    # IN_PROGRESS -> DOING, with the original epic status stashed for reversal.
    assert meta.get("status") == TaskStatus.DOING.value
    assert meta.get(MIGRATED_FROM_EPIC_STATUS_KEY) == EpicStatus.IN_PROGRESS.value

    for child_id in (child_a.id, child_b.id):
        child = await manager.get(child_id)
        child_meta = child.metadata or {}
        assert child_meta.get("parent_task_id") == epic.id
        # epic_id stays populated until U5 so the flip is reversible.
        assert child_meta.get("epic_id") == epic.id

    await client.close()


@pytest.mark.asyncio
async def test_forward_maps_every_epic_status() -> None:
    group_id = "00000000-0000-0000-0000-0000000000a2"
    client, manager = await _make_graph(group_id)

    cases = {
        EpicStatus.PLANNING: TaskStatus.TODO,
        EpicStatus.IN_PROGRESS: TaskStatus.DOING,
        EpicStatus.BLOCKED: TaskStatus.BLOCKED,
        EpicStatus.COMPLETED: TaskStatus.DONE,
        EpicStatus.ARCHIVED: TaskStatus.ARCHIVED,
    }
    epics = {}
    for epic_status in cases:
        epic = _epic(title=f"E-{epic_status.value}", status=epic_status)
        await manager.create_direct(epic)
        epics[epic_status] = epic

    result = await collapse_epics_in_org(client, group_id=group_id, dry_run=False)
    assert result.success is True
    assert result.epics_converted == len(cases)

    for epic_status, expected_task_status in cases.items():
        converted = await manager.get(epics[epic_status].id)
        assert converted.entity_type is EntityType.TASK
        assert (converted.metadata or {}).get("status") == expected_task_status.value
        assert (converted.metadata or {}).get(MIGRATED_FROM_EPIC_STATUS_KEY) == epic_status.value

    await client.close()


@pytest.mark.asyncio
async def test_forward_is_idempotent() -> None:
    group_id = "00000000-0000-0000-0000-0000000000a3"
    client, manager = await _make_graph(group_id)

    epic = _epic(title="Launch", status=EpicStatus.COMPLETED)
    await manager.create_direct(epic)
    child = _task(title="Child", status=TaskStatus.DONE, epic_id=epic.id)
    await _create_legacy_epic_child(client, child, group_id=group_id)

    first = await collapse_epics_in_org(client, group_id=group_id, dry_run=False)
    assert first.epics_converted == 1
    assert first.children_repointed == 1

    second = await collapse_epics_in_org(client, group_id=group_id, dry_run=False)
    assert second.success is True
    # Nothing left to convert; the child already points at its parent.
    assert second.epics_converted == 0
    assert second.children_repointed == 0

    converted = await manager.get(epic.id)
    assert converted.entity_type is EntityType.TASK
    assert (converted.metadata or {}).get("status") == TaskStatus.DONE.value

    await client.close()


@pytest.mark.asyncio
async def test_reverse_restores_epic_and_clears_parent() -> None:
    group_id = "00000000-0000-0000-0000-0000000000a4"
    client, manager = await _make_graph(group_id)

    epic = _epic(title="Launch", status=EpicStatus.BLOCKED)
    await manager.create_direct(epic)
    child = _task(title="Child", status=TaskStatus.BLOCKED, epic_id=epic.id)
    await _create_legacy_epic_child(client, child, group_id=group_id)

    forward = await collapse_epics_in_org(client, group_id=group_id, dry_run=False)
    assert forward.epics_converted == 1

    reverse = await collapse_epics_in_org(client, group_id=group_id, reverse=True, dry_run=False)
    assert reverse.success is True
    assert reverse.epics_converted == 1
    assert reverse.children_repointed == 1

    restored = await manager.get(epic.id)
    assert restored.entity_type is EntityType.EPIC
    meta = restored.metadata or {}
    # Original status restored, marker removed.
    assert meta.get("status") == EpicStatus.BLOCKED.value
    assert MIGRATED_FROM_EPIC_STATUS_KEY not in meta

    child_after = await manager.get(child.id)
    child_meta = child_after.metadata or {}
    assert not child_meta.get("parent_task_id")
    # epic_id was never cleared, so the linkage is fully restored.
    assert child_meta.get("epic_id") == epic.id

    await client.close()


@pytest.mark.asyncio
async def test_reverse_is_idempotent_on_unconverted_graph() -> None:
    group_id = "00000000-0000-0000-0000-0000000000a5"
    client, manager = await _make_graph(group_id)

    # A plain epic + child that were never collapsed: reverse is a no-op.
    epic = _epic(title="Untouched", status=EpicStatus.PLANNING)
    await manager.create_direct(epic)
    await manager.create_direct(_task(title="Child", epic_id=epic.id))

    result = await collapse_epics_in_org(client, group_id=group_id, reverse=True, dry_run=False)
    assert result.success is True
    assert result.epics_converted == 0
    assert result.children_repointed == 0

    untouched = await manager.get(epic.id)
    assert untouched.entity_type is EntityType.EPIC

    await client.close()


@pytest.mark.asyncio
async def test_dry_run_writes_nothing() -> None:
    group_id = "00000000-0000-0000-0000-0000000000a6"
    client, manager = await _make_graph(group_id)

    epic = _epic(title="Launch", status=EpicStatus.PLANNING)
    await manager.create_direct(epic)
    child = _task(title="Child", epic_id=epic.id)
    await _create_legacy_epic_child(client, child, group_id=group_id)

    result = await collapse_epics_in_org(client, group_id=group_id, dry_run=True)
    assert result.success is True
    # Counts are reported...
    assert result.epics_converted == 1
    assert result.children_repointed == 1

    # ...but nothing changed on disk.
    epic_after = await manager.get(epic.id)
    assert epic_after.entity_type is EntityType.EPIC
    assert (epic_after.metadata or {}).get("status") == EpicStatus.PLANNING.value
    assert MIGRATED_FROM_EPIC_STATUS_KEY not in (epic_after.metadata or {})

    child_after = await manager.get(child.id)
    assert not (child_after.metadata or {}).get("parent_task_id")

    await client.close()


async def _stored(client: SurrealGraphClient) -> dict[str, dict[str, Any]]:
    rows = normalize_records(await client.execute_query("SELECT * FROM entity;"))
    return {row["uuid"]: row for row in rows}


@pytest.mark.asyncio
@pytest.mark.parametrize("reverse", [False, True])
async def test_what_changes_during_the_run_is_not_written_over(
    monkeypatch: pytest.MonkeyPatch, connection: StoreConnection, reverse: bool
) -> None:
    """An epic moves together with its tasks, or waits for the next run."""
    client, manager = await _make_graph(f"org-epics-moving-{reverse}", connection)
    children: dict[str, str] = {}
    for name in ("still", "edited", "gone", "again", "edited_child", "gone_child"):
        epic = _epic(title=name, status=EpicStatus.IN_PROGRESS)
        epic.id = name
        await manager.create_direct(epic)
        child = _task(title=f"{name} task", status=TaskStatus.DOING, epic_id=name)
        await _create_legacy_epic_child(client, child, group_id=client.group_id)
        children[name] = child.id
    if reverse:
        assert (
            await collapse_epics_in_org(client, group_id=client.group_id, dry_run=False)
        ).epics_converted == 6
    before = await _stored(client)
    write = client.execute_query_raw

    async def somebody_works_meanwhile(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(client, "execute_query_raw", write)
        await manager.update("edited", {"content": "new body"})
        await manager.delete("gone")
        # The same id at the same revision, and still another row.
        again = await manager.get("again")
        await manager.delete("again")
        await manager.create_direct(again.model_copy(update={"content": "saved again"}))
        await manager.update(children["edited_child"], {"content": "new body"})
        await manager.delete(children["gone_child"])
        return await write(*args, **kwargs)

    monkeypatch.setattr(client, "execute_query_raw", somebody_works_meanwhile)
    result = await collapse_epics_in_org(
        client, group_id=client.group_id, reverse=reverse, dry_run=False
    )

    after = await _stored(client)
    assert set(before) - set(after) == {"gone", children["gone_child"]}
    assert after["edited"]["content"] == after[children["edited_child"]]["content"] == "new body"
    old, new = ("task", "epic") if reverse else ("epic", "task")
    kinds = {name: after[name]["entity_type"] for name in children if name in after}
    assert kinds == {"still": new} | dict.fromkeys(
        ("edited", "again", "edited_child", "gone_child"), old
    )
    assert after["again"]["revision"] == before["again"]["revision"]
    parents = {
        name: after[child].get("parent_task_id")
        for name, child in children.items()
        if child in after
    }
    assert parents["still"] == (None if reverse else "still")
    assert parents["edited"] == before[children["edited"]].get("parent_task_id")
    # The run says what it did and what is left, and the next one reaches it.
    assert (result.epics_converted, result.children_repointed, result.epics_left) == (1, 1, 4)
    again = await collapse_epics_in_org(
        client, group_id=client.group_id, reverse=reverse, dry_run=False
    )
    assert (again.epics_converted, again.epics_left) == (4, 0)
    final = await _stored(client)
    assert {final[name]["entity_type"] for name in kinds} == {new}
    assert final["edited"]["content"] == final[children["edited_child"]]["content"] == "new body"
    await client.close()
    # The next store starts empty, and preparing one is remembered per group.
    mark_graph_schema_dirty(client.group_id)


@pytest.mark.asyncio
async def test_an_epic_inside_another_comes_back_as_an_epic() -> None:
    client, manager = await _make_graph("org-epics-nested")
    outer = _epic(title="Outer", status=EpicStatus.IN_PROGRESS)
    await manager.create_direct(outer)
    inner = _epic(title="Inner", status=EpicStatus.PLANNING)
    inner.metadata = {**inner.metadata, "epic_id": outer.id, "parent_task_id": outer.id}
    await manager.create_direct(inner)

    for reverse in (False, True):
        result = await collapse_epics_in_org(
            client, group_id=client.group_id, reverse=reverse, dry_run=False
        )
        assert (result.epics_converted, result.epics_left) == (2, 0)

    stored = await _stored(client)
    assert {stored[epic.id]["entity_type"] for epic in (outer, inner)} == {"epic"}
    assert stored[inner.id]["parent_task_id"] == outer.id
    await client.close()


@pytest.mark.asyncio
async def test_only_what_makes_an_epic_a_task_is_written() -> None:
    client, manager = await _make_graph("org-epics-narrow")
    epic = _epic(title="Launch", status=EpicStatus.IN_PROGRESS)
    await manager.create_direct(epic)
    child = _task(title="Child", status=TaskStatus.DOING, epic_id=epic.id)
    await _create_legacy_epic_child(client, child, group_id=client.group_id)
    await client.execute_query(
        "UPDATE entity SET description = NONE, attributes.description = NONE;"
    )
    before = await _stored(client)

    def changed(after: dict[str, Any], row: str) -> set[str]:
        old, new = before[row], after[row]
        inside = {
            f"attributes.{key}"
            for key in {*old["attributes"], *new["attributes"]}
            if old["attributes"].get(key) != new["attributes"].get(key)
        }
        return inside | {
            key for key in {*old, *new} - {"attributes"} if old.get(key) != new.get(key)
        }

    await collapse_epics_in_org(client, group_id=client.group_id, dry_run=False)

    after = await _stored(client)
    assert changed(after, epic.id) == {
        "entity_type",
        "labels",
        "status",
        "revision",
        "attributes.entity_type",
        "attributes.status",
        f"attributes.{MIGRATED_FROM_EPIC_STATUS_KEY}",
    }
    assert changed(after, child.id) == {"parent_task_id", "revision", "attributes.parent_task_id"}
    assert after[epic.id]["labels"] == ["task", "Entity"]

    await collapse_epics_in_org(client, group_id=client.group_id, reverse=True, dry_run=False)
    restored = await _stored(client)
    assert changed(restored, epic.id) == changed(restored, child.id) == {"revision"}
    await client.close()


@pytest.mark.asyncio
async def test_an_epic_whose_old_metadata_cannot_be_read_stays_closed_until_its_repair(
    connection: StoreConnection,
) -> None:
    """The text names the project. What stands for it when it is read is not stored."""
    client, manager = await _make_graph("org-epics-unreadable", connection)
    epic = _epic(title="Launch", status=EpicStatus.IN_PROGRESS, project_id="proj-a")
    await manager.create_direct(epic)

    async def store_text(odd: str) -> None:
        await client.execute_query(
            "UPDATE entity SET project_id = NONE, attributes.project_id = NONE,"
            " attributes.metadata = $text;",
            text=f'{{"project_id": "proj-a", "odd": {odd}}}',
        )

    async def opens() -> bool:
        return graph_row_read_allowed(
            await manager.get(epic.id),
            principal_id="ada",
            accessible_projects={"proj-a"},
            allowed_memory_scope_keys=None,
        )

    for reverse, entity_type in ((False, "task"), (True, "epic")):
        await store_text(r'"\ud83d"')
        done = await collapse_epics_in_org(
            client, group_id=client.group_id, reverse=reverse, dry_run=False
        )
        assert (done.success, done.epics_converted) == (True, 1)
        row = (await _stored(client))[epic.id]
        assert (row["entity_type"], row.get("project_id")) == (entity_type, None)
        assert UNREADABLE_PROJECT_ID not in json.dumps(row, default=str)
        assert not await opens()

        await store_text(r'"\ud83d\ude00"')
        assert await opens()
    await client.close()


@pytest.mark.asyncio
async def test_child_without_epic_is_untouched() -> None:
    group_id = "00000000-0000-0000-0000-0000000000a7"
    client, manager = await _make_graph(group_id)

    epic = _epic(title="Launch", status=EpicStatus.IN_PROGRESS)
    await manager.create_direct(epic)
    orphan = _task(title="Orphan", status=TaskStatus.TODO, epic_id=None)
    await manager.create_direct(orphan)

    result = await collapse_epics_in_org(client, group_id=group_id, dry_run=False)
    assert result.success is True
    assert result.epics_converted == 1
    assert result.children_repointed == 0

    orphan_after = await manager.get(orphan.id)
    orphan_meta = orphan_after.metadata or {}
    assert not orphan_meta.get("parent_task_id")
    assert not orphan_meta.get("epic_id")
    assert orphan_after.entity_type is EntityType.TASK

    await client.close()


@pytest.mark.asyncio
async def test_org_isolation() -> None:
    group_a = "00000000-0000-0000-0000-0000000000b1"
    group_b = "00000000-0000-0000-0000-0000000000b2"
    client_a, manager_a = await _make_graph(group_a)
    client_b, manager_b = await _make_graph(group_b)

    epic_a = _epic(title="Org A epic", status=EpicStatus.IN_PROGRESS)
    await manager_a.create_direct(epic_a)
    epic_b = _epic(title="Org B epic", status=EpicStatus.IN_PROGRESS)
    await manager_b.create_direct(epic_b)

    # Run the migration only against org A.
    result = await collapse_epics_in_org(client_a, group_id=group_a, dry_run=False)
    assert result.success is True
    assert result.epics_converted == 1

    converted_a = await manager_a.get(epic_a.id)
    assert converted_a.entity_type is EntityType.TASK

    # Org B's epic must be completely untouched.
    untouched_b = await manager_b.get(epic_b.id)
    assert untouched_b.entity_type is EntityType.EPIC
    assert (untouched_b.metadata or {}).get("status") == EpicStatus.IN_PROGRESS.value
    assert MIGRATED_FROM_EPIC_STATUS_KEY not in (untouched_b.metadata or {})

    await client_a.close()
    await client_b.close()


@pytest.mark.asyncio
async def test_round_trip_preserves_epic_only_metadata() -> None:
    """Forward then reverse must not lose epic-only fields or custom metadata."""
    group_id = "00000000-0000-0000-0000-0000000000b3"
    client, manager = await _make_graph(group_id)

    epic = Epic(
        id=f"epic_{uuid.uuid4().hex[:8]}",
        name="Launch",
        title="Launch",
        project_id="project-7",
        status=EpicStatus.COMPLETED,
        total_tasks=4,
        completed_tasks=4,
    )
    epic.metadata["custom_key"] = "keep-me"
    await manager.create_direct(epic)

    await collapse_epics_in_org(client, group_id=group_id, dry_run=False)
    await collapse_epics_in_org(client, group_id=group_id, reverse=True, dry_run=False)

    restored = await manager.get(epic.id)
    assert restored.entity_type is EntityType.EPIC
    meta = restored.metadata or {}
    assert meta.get("status") == EpicStatus.COMPLETED.value
    assert meta.get("project_id") == "project-7"
    assert meta.get("custom_key") == "keep-me"
    assert int(meta.get("total_tasks") or 0) == 4
    assert MIGRATED_FROM_EPIC_STATUS_KEY not in meta

    await client.close()


@pytest.mark.asyncio
async def test_reverse_drops_the_marker_on_a_pre_flattening_row() -> None:
    """The rollback clears the marker, so a snapshot must not hand it back.

    On a row whose metadata lives only in the JSON snapshot, a marker taken off
    the row alone comes back on the next read, and the reverse pass would keep
    selecting the same row forever.
    """
    group_id = "00000000-0000-0000-0000-0000000000c1"
    client, manager = await _make_graph(group_id)

    epic = Epic(
        id=f"epic_{uuid.uuid4().hex[:8]}",
        name="Launch",
        title="Launch",
        project_id="project-9",
        status=EpicStatus.COMPLETED,
    )
    await manager.create_direct(epic)
    await collapse_epics_in_org(client, group_id=group_id, dry_run=False)

    converted = await manager.get(epic.id)
    # Forge the pre-flattening shape: metadata only in the JSON snapshot.
    await client.execute_query(
        """
        UPDATE entity SET
            attributes.metadata = $snapshot,
            attributes.migrated_from_epic_status = NONE,
            attributes.snapshot_only = NONE
        WHERE group_id = $group_id AND uuid = $uuid;
        """,
        group_id=group_id,
        uuid=epic.id,
        snapshot=json.dumps(
            {
                MIGRATED_FROM_EPIC_STATUS_KEY: (converted.metadata or {}).get(
                    MIGRATED_FROM_EPIC_STATUS_KEY
                ),
                "snapshot_only": "lives nowhere else",
            }
        ),
    )

    await collapse_epics_in_org(client, group_id=group_id, reverse=True, dry_run=False)

    restored = await manager.get(epic.id)
    meta = restored.metadata or {}

    assert restored.entity_type is EntityType.EPIC
    assert MIGRATED_FROM_EPIC_STATUS_KEY not in meta
    assert meta.get("snapshot_only") == "lives nowhere else"

    await client.close()
