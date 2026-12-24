"""Deleting several entities at once takes their edges with them.

Passage retirement sweeps every index a memory could own, so it deletes up to
`MAX_PASSAGES_PER_SOURCE` ids per deleted row; one transaction for the range
replaces a round trip per index.
"""

from __future__ import annotations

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


@pytest.mark.parametrize("many", [False, True], ids=["delete", "delete_many"])
async def test_a_delete_does_not_fetch_the_edges_it_removes(
    client: SurrealGraphClient, monkeypatch: pytest.MonkeyPatch, many: bool
) -> None:
    """A well connected entity has thousands of edges, each with a vector of its own."""
    entities = EntityManager(client, group_id=GROUP)
    for uuid in ("hub", "leaf"):
        await entities.create_direct(
            Entity(id=uuid, name=uuid, entity_type=EntityType.NOTE), generate_embedding=False
        )
    await RelationshipManager(client, group_id=GROUP).create_direct_bulk(
        [
            Relationship(
                id="edge",
                source_id="hub",
                target_id="leaf",
                relationship_type=RelationshipType.RELATED_TO,
            )
        ]
    )
    fetched: list[dict[str, object]] = []
    execute = graph_entities._execute_graph_transaction

    async def recording(*args: Any, **params: Any) -> list[dict[str, object]]:
        rows = await execute(*args, **params)
        fetched.extend(rows)
        return rows

    monkeypatch.setattr(graph_entities, "_execute_graph_transaction", recording)

    removed = await (entities.delete_many(["hub"]) if many else entities.delete("hub"))

    assert removed == ({"hub"} if many else True)
    assert [row["uuid"] for row in fetched] == ["hub"]
    assert await client.execute_query("SELECT uuid FROM relates_to;") == []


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
