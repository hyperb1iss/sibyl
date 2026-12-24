"""A second copy of a row's metadata inside it: who still writes one, and who reads it.

Rows from before Sibyl 1.3 hold one, and readers fill what a row lacks from it.
Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl_core.auth.memory_policy import METADATA_COPY_KEY, UNREADABLE_PROJECT_ID
from sibyl_core.migrate.personal_archive_prepared import graph_archive_body
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services.graph import EntityManager, RelationshipManager
from sibyl_core.services.graph_entity_store import entity_as_updated
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.tools.admin import (
    BackupData,
    _entity_from_backup_data,
    create_backup,
    restore_backup,
)
from tests.test_entity_rewrites import connection as connection
from tests.test_entity_rewrites import manager as manager

HIDDEN = {"memory_scope": "private", "principal_id": "ada", "lifecycle_state": "archived"}
COPIES = [
    pytest.param(HIDDEN, id="object"),
    pytest.param(json.dumps(HIDDEN), id="text"),
    pytest.param({"metadata": HIDDEN}, id="object, twice"),
    pytest.param(json.dumps({"metadata": HIDDEN}), id="text, twice"),
    pytest.param(5, id="number"),
]


def _entity(row: str, kind: EntityType = EntityType.DECISION, **metadata: Any) -> Entity:
    text = {"name": "Keys", "description": "How we rotate them", "content": "By hand."}
    return Entity(id=row, entity_type=kind, metadata=metadata, **text)


async def _attributes(manager: EntityManager, row: str) -> dict[str, Any]:
    [found] = await manager._client.execute_query(
        "SELECT VALUE attributes FROM entity WHERE uuid = $uuid;", uuid=row
    )
    return found


@pytest.mark.parametrize("copy", COPIES)
async def test_no_write_stores_a_copy(manager: EntityManager, copy: object) -> None:
    """Metadata reaches these from captures, jobs and archives, which check no request."""
    await manager.create_direct(_entity("one", metadata=copy, kept=1), generate_embedding=False)
    await manager.create_direct_bulk([_entity("two", metadata=copy, kept=1)])
    await manager.create_direct_authorized(
        _entity("three", metadata=copy, kept=1),
        principal_id="grace",
        project_id=None,
        can_read=lambda _row: True,
    )
    await manager.create_direct(_entity("four"), generate_embedding=False)
    await manager.update("four", {"metadata": {"metadata": copy, "kept": 1}})

    for row in ("one", "two", "three", "four"):
        stored = await _attributes(manager, row)
        assert (METADATA_COPY_KEY in stored, stored["kept"]) == (False, 1), row
        read = (await manager.get(row)).metadata
        assert [key for key in (*HIDDEN, METADATA_COPY_KEY) if key in read] == [], row


@pytest.mark.parametrize("copy", COPIES[:2])
def test_a_restore_and_an_import_keep_what_only_a_copy_says(copy: object) -> None:
    """Without it the row would lose its owner, and be open to the organization."""
    entity = _entity("row", metadata=copy, project_id="keys")
    restored = _entity_from_backup_data(entity.model_dump(mode="json")).metadata
    imported = graph_archive_body(entity, organization_id="org")["metadata"]
    for metadata in (restored, imported):
        kept = {key: metadata.get(key) for key in (*HIDDEN, "project_id", METADATA_COPY_KEY)}
        assert kept == {**HIDDEN, "project_id": "keys", METADATA_COPY_KEY: None}


@pytest.mark.parametrize("audience", [None, "", "keys"])
def test_a_restore_and_an_import_open_no_row_whose_copy_cannot_be_read(
    audience: str | None,
) -> None:
    unclosed = json.dumps({"project_id": audience, "memory_scope": None})[:-1]
    entity = _entity("row", metadata=unclosed)
    restored = _entity_from_backup_data(entity.model_dump(mode="json")).metadata
    imported = graph_archive_body(entity, organization_id="org")["metadata"]
    closed = UNREADABLE_PROJECT_ID if audience else None
    assert [metadata.get("project_id") for metadata in (restored, imported)] == [closed] * 2


@pytest.mark.parametrize("copy", COPIES)
async def test_no_edge_is_stored_with_a_copy(manager: EntityManager, copy: object) -> None:
    await manager.create_direct_bulk([_entity("one"), _entity("two")])
    edges = RelationshipManager(manager._client, group_id=manager._group_id)
    [single, bulk] = [
        Relationship(
            id=f"edge_{number}",
            relationship_type=kind,
            source_id="one",
            target_id="two",
            metadata={"metadata": copy, "kept": 1},
        )
        for number, kind in enumerate((RelationshipType.RELATED_TO, RelationshipType.DEPENDS_ON))
    ]
    await edges.create(single)
    await edges.create_bulk([bulk])
    stored = await manager._client.execute_query("SELECT VALUE attributes FROM relates_to;")
    assert [(METADATA_COPY_KEY in row, row["kept"]) for row in stored] == [(False, 1)] * 2


LINK = {"weight": 0.4, "project_id": "keys", "memory_scope": "project", "scope_key": "keys"}
ONLY_IN_THE_COPY = {"weight": 1.0, "metadata": {"metadata": LINK}}
LINKS = [
    pytest.param(ONLY_IN_THE_COPY, LINK, id="object"),
    pytest.param({"metadata": {"metadata": json.dumps(LINK)}}, LINK, id="text"),
    pytest.param({"weight": 0.4, "metadata": {}}, {"weight": 0.4}, id="weight beside it"),
    pytest.param(
        {"weight": 0.7, "metadata": {"metadata": LINK}}, LINK | {"weight": 0.7}, id="both"
    ),
    pytest.param(
        {"metadata": {"weight": 1, "metadata": LINK}}, LINK | {"weight": 1.0}, id="its own weight"
    ),
    pytest.param(
        {"weight": 0.7, "metadata": {"weight": 0.2}}, {"weight": 0.2}, id="another weight beside it"
    ),
    pytest.param({"metadata": {"metadata": "{unclosed"}}, {}, id="unreadable"),
    pytest.param({"metadata": {"metadata": {"weight": -1}}}, None, id="weight no reader takes"),
]


@pytest.fixture
async def edges(manager: EntityManager, monkeypatch: pytest.MonkeyPatch) -> RelationshipManager:
    """The links of a graph that a backup and a restore work on."""
    edges = RelationshipManager(manager._client, group_id=manager._group_id)
    runtime = GraphRuntime(manager._client, manager, edges)
    monkeypatch.setattr("sibyl_core.tools.admin.get_graph_runtime", AsyncMock(return_value=runtime))
    await manager.create_direct_bulk([_entity("one"), _entity("two")])
    return edges


async def _backup(edges: RelationshipManager) -> BackupData:
    saved = (await create_backup(organization_id=edges._group_id)).backup_data
    assert saved is not None
    return saved


@pytest.mark.parametrize("version", ["2.0", "3.0"])
@pytest.mark.parametrize(("link", "kept"), LINKS)
async def test_a_restore_keeps_what_a_link_says(
    edges: RelationshipManager, version: str, link: dict[str, Any], kept: dict[str, Any] | None
) -> None:
    """Archives of older versions hold it where the writer takes nothing from."""
    ends = {"source_id": "one", "target_id": "two", "relationship_type": "RELATED_TO"}
    saved = replace(await _backup(edges), relationships=[{"id": "edge", **ends, **link}])
    assert saved.version == "3.0"
    if version == "2.0":
        saved = replace(saved, version=version, source_integrity=None, lineage_validation=[])

    result = await restore_backup(saved, organization_id=edges._group_id, clean=True)

    assert (result.success, result.relationships_restored) == (True, 1), result.message
    [stored] = await edges._client.execute_query("SELECT VALUE attributes FROM relates_to;")
    assert METADATA_COPY_KEY not in stored
    read = await edges.list_all()
    if kept is None:
        assert read == []
        return
    [edge] = read
    assert edge.weight == kept.get("weight", 1.0)
    assert {key: edge.metadata[key] for key in LINK if key in edge.metadata} == kept


@pytest.mark.parametrize("encode", [dict, json.dumps])
async def test_a_link_with_a_copy_reads_the_same_after_a_backup_and_a_restore(
    edges: RelationshipManager, encode: Any
) -> None:
    """Also where the copy holds one more, which no reader looks into."""
    await edges.create(
        Relationship(
            id="edge",
            relationship_type=RelationshipType.RELATED_TO,
            source_id="one",
            target_id="two",
        )
    )
    copy = encode({**LINK, "metadata": {"note": "unread", "confidence": 0.1}})
    await edges._client.execute_query(
        "UPDATE relates_to SET attributes = {metadata: $copy};", copy=copy
    )
    before = await edges.get("edge")
    assert (before.weight, before.metadata["project_id"]) == (0.4, "keys")

    result = await restore_backup(await _backup(edges), organization_id=edges._group_id, clean=True)

    assert result.success, result.message
    after = await edges.get("edge")
    assert after.weight == before.weight
    for key in (*LINK, "note", "confidence"):
        assert after.metadata.get(key) == before.metadata.get(key), key


EDITS: list[dict[str, Any]] = [
    {"name": "Locks", "tags": ["a"], "category": "ops", "languages": ["python"]},
    {"description": "When", "content": "Every month.", "modified_by": "grace"},
    {"metadata": {"project_id": "other", "scope_key": "other", "memory_scope": "project"}},
    {"metadata": {"project_id": None, "feature": None}},
    {"metadata": {"plan": {"b": 2}, "list": [1], "epic_id": "epic_2", "status": "done"}},
    {"metadata": {"plan": None, "lifecycle_state": "archived", "lifecycle_flags": ["hidden"]}},
    {"metadata": {"created_by": "grace", "principal_id": "grace"}},
    {"metadata": {"metadata": HIDDEN}, "metadata_note": "one"},
]
STORED = {"project_id": "keys", "feature": "queues", "status": "todo"}
PLAN = {"plan": {"a": 1, "b": 1}}
AUDIENCE = {"memory_scope": "project", "scope_key": "keys", "principal_id": "ada"}


@pytest.mark.parametrize("edit", EDITS, ids=lambda edit: ", ".join(edit.get("metadata", edit)))
async def test_an_edit_is_foreseen_as_the_store_makes_it(
    manager: EntityManager, edit: dict[str, Any]
) -> None:
    for row, kind, extra in (
        ("plain", EntityType.DECISION, PLAN),
        ("scoped", EntityType.DECISION, {**AUDIENCE, **PLAN}),
        ("task", EntityType.TASK, AUDIENCE),
        # The store replaces an object that only the copy holds, and this merges it.
        # Nothing decides from inside one who reads a row, so there is none here.
        ("older", EntityType.DECISION, AUDIENCE),
        # A copy inside the copy counts for no reader, before the edit or after.
        ("oldest", EntityType.DECISION, AUDIENCE),
    ):
        await manager.create_direct(_entity(row, kind, **STORED, **extra), generate_embedding=False)
        if row in ("older", "oldest"):
            inner = {"metadata": {**HIDDEN, "epic_id": "epic_1"}} if row == "oldest" else {}
            await manager._client.execute_query(
                """
                UPDATE entity SET project_id = NONE, memory_scope = NONE, scope_key = NONE,
                    principal_id = NONE, attributes = {metadata: $copy}
                WHERE uuid = $uuid;
                """,
                uuid=row,
                copy=json.dumps({**STORED, **extra, **inner}),
            )
        foreseen = entity_as_updated(await manager.get(row), edit)
        await manager.update(row, edit)
        stored = await manager.get(row)

        apart = {"updated_at", "revision"}
        for entity in (foreseen, stored):
            entity.metadata = {
                key: value
                for key, value in entity.metadata.items()
                if key not in {*apart, METADATA_COPY_KEY}
            }
        assert foreseen.model_dump(exclude={*apart, "embedding"}) == stored.model_dump(
            exclude={*apart, "embedding"}
        ), row
