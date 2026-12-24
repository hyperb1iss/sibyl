"""Deleting several entities at once takes their edges with them.

Passage retirement sweeps every index a memory could own, so it deletes up to
`MAX_PASSAGES_PER_SOURCE` ids per deleted row; one transaction for the range
replaces a round trip per index.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any

import pytest

from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services import graph_entities
from sibyl_core.services.graph import (
    EntityManager,
    RelationshipManager,
    SurrealGraphClient,
    prepare_graph_schema,
)
from sibyl_core.services.graph_client import mark_graph_schema_dirty

GROUP = "delete-many-org"


@pytest.fixture
async def client() -> AsyncIterator[SurrealGraphClient]:
    client = SurrealGraphClient(group_id=GROUP, url="memory://")
    await client.connect()
    try:
        await prepare_graph_schema(client)
        yield client
    finally:
        await client.close()
        # Each test has a store of its own, and preparing one is remembered per group.
        mark_graph_schema_dirty(GROUP)


async def test_delete_many_removes_rows_and_edges_and_reports_what_existed(
    client: SurrealGraphClient,
) -> None:
    entities = EntityManager(client, group_id=GROUP)
    relationships = RelationshipManager(client, group_id=GROUP)
    for uuid in ("note-a", "note-b", "note-kept"):
        await entities.create_direct(
            Entity(id=uuid, name=uuid, entity_type=EntityType.NOTE), generate_embedding=False
        )
    await relationships.create_direct_bulk(
        [
            Relationship(
                id="edge-a-kept",
                source_id="note-a",
                target_id="note-kept",
                relationship_type=RelationshipType.RELATED_TO,
            ),
            Relationship(
                id="edge-kept-b",
                source_id="note-kept",
                target_id="note-b",
                relationship_type=RelationshipType.RELATED_TO,
            ),
            Relationship(
                id="edge-a-b",
                source_id="note-a",
                target_id="note-b",
                relationship_type=RelationshipType.RELATED_TO,
            ),
        ]
    )

    removed = await entities.delete_many(["note-a", "note-b", "note-missing", "note-a"])

    assert removed == {"note-a", "note-b"}
    rows = await client.execute_query(
        "SELECT uuid FROM entity WHERE group_id = $group;", group=GROUP
    )
    assert {row["uuid"] for row in rows} == {"note-kept"}
    edges = await client.execute_query(
        "SELECT uuid FROM relates_to WHERE group_id = $group;", group=GROUP
    )
    assert edges == []


async def test_delete_many_keeps_the_rows_of_another_organization(
    client: SurrealGraphClient,
) -> None:
    theirs = EntityManager(client, group_id="other-org")
    for uuid in ("their-note", "their-other-note"):
        await theirs.create_direct(
            Entity(id=uuid, name=uuid, entity_type=EntityType.NOTE), generate_embedding=False
        )
    await RelationshipManager(client, group_id="other-org").create_direct_bulk(
        [
            Relationship(
                id="their-edge",
                source_id="their-note",
                target_id="their-other-note",
                relationship_type=RelationshipType.RELATED_TO,
            )
        ]
    )
    ours = EntityManager(client, group_id=GROUP)

    assert await ours.delete_many(["their-note"]) == set()
    assert await ours.delete("their-note") is False
    assert len(await client.execute_query("SELECT uuid FROM entity;")) == 2
    assert len(await client.execute_query("SELECT uuid FROM relates_to;")) == 1


@pytest.mark.parametrize("count", [1, 40], ids=["one", "past one clump"])
async def test_a_delete_finds_every_row_by_index(
    client: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    """Reading all edges for each id made one delete take seconds on a real graph."""
    sent: list[tuple[str, dict[str, Any]]] = []
    execute = graph_entities._execute_graph_transaction

    async def recording(client: Any, query: str, **params: Any) -> list[dict[str, Any]]:
        sent.append((query, params))
        return await execute(client, query, **params)

    monkeypatch.setattr(graph_entities, "_execute_graph_transaction", recording)

    await EntityManager(client, group_id=GROUP).delete_many([f"note-{i}" for i in range(count)])

    ((query, params),) = sent
    searches = re.findall(r"\((SELECT [^()]+)\)|(DELETE FROM [^;]+);", query)
    tables = set()
    for search in (select or delete for select, delete in searches):
        plan = json.dumps(await client.execute_query(f"{search} EXPLAIN;", **params))
        assert "Iterate Index" in plan and "Iterate Table" not in plan, search
        tables.update(re.findall(r"FROM (\w+)", search))
    assert tables == {"relates_to", "mentions", "entity"}


async def test_delete_many_with_nothing_to_delete_touches_nothing(
    client: SurrealGraphClient,
) -> None:
    entities = EntityManager(client, group_id=GROUP)
    await entities.create_direct(
        Entity(id="note-kept", name="kept", entity_type=EntityType.NOTE), generate_embedding=False
    )

    assert await entities.delete_many([]) == set()
    assert await entities.delete_many(["note-missing"]) == set()
    rows = await client.execute_query(
        "SELECT uuid FROM entity WHERE group_id = $group;", group=GROUP
    )
    assert [row["uuid"] for row in rows] == ["note-kept"]
