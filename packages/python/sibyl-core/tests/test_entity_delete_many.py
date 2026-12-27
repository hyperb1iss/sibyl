"""Deleting several entities at once takes their edges with them.

Passage retirement sweeps every index a memory could own, so it deletes up to
`MAX_PASSAGES_PER_SOURCE` ids per deleted row; one transaction for the range
replaces a round trip per index.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server. Each needs something the other doesn't: only the embedded engine
leaves links behind, and only the server limits the length of an indexed list.
"""

from __future__ import annotations

import itertools
import json
import re
from collections.abc import AsyncIterator
from typing import Any

import pytest

from sibyl_core.errors import RevisionConflictError
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services import graph_entities
from sibyl_core.services.graph import (
    EntityManager,
    RelationshipManager,
    SurrealGraphClient,
    prepare_graph_schema,
)
from sibyl_core.services.graph_client import mark_graph_schema_dirty
from tests.conftest import StoreConnection

GROUP = "delete-many-org"


@pytest.fixture(params=["embedded", "live"])
def connection(request: pytest.FixtureRequest) -> StoreConnection:
    if request.param == "live":
        request.getfixturevalue("live_namespace")
    return request.getfixturevalue("store_connection")


@pytest.fixture
async def client(connection: StoreConnection) -> AsyncIterator[SurrealGraphClient]:
    client = SurrealGraphClient(group_id=GROUP, **connection.graph)
    await client.connect()
    try:
        await prepare_graph_schema(client)
        yield client
    finally:
        await client.close()
        # Each test has a store of its own, and preparing one is remembered per group.
        mark_graph_schema_dirty(GROUP)


async def stored(client: SurrealGraphClient, table: str) -> set[str]:
    return {row["uuid"] for row in await client.execute_query(f"SELECT uuid FROM {table};")}


async def test_delete_many_removes_rows_and_links_and_reports_what_existed(
    client: SurrealGraphClient,
) -> None:
    """Every note is linked to a kept one both ways, and to the next note.

    The links between the notes show a missing lookup. The embedded engine stops
    at a link that already went and leaves the note's other ones. Which it meets
    first is random, so one pair of notes would show it only half of the time.
    """
    entities = EntityManager(client, group_id=GROUP)
    doomed = [f"note-{i}" for i in range(40)]
    await entities.create_direct_bulk(
        [
            Entity(id=uuid, name=uuid, entity_type=EntityType.NOTE)
            for uuid in (*doomed, "kept", "also-kept")
        ],
        generate_embeddings=False,
    )
    pairs = [
        *((uuid, "kept") for uuid in doomed),
        *(("kept", uuid) for uuid in doomed),
        *itertools.pairwise(doomed),
        ("kept", "also-kept"),
    ]
    await RelationshipManager(client, group_id=GROUP).create_direct_bulk(
        [
            Relationship(
                id=f"{source}>{target}",
                source_id=source,
                target_id=target,
                relationship_type=RelationshipType.RELATED_TO,
            )
            for source, target in pairs
        ]
    )
    assert len(await stored(client, "relates_to")) == len(pairs)

    removed = await entities.delete_many([*doomed, "note-missing", doomed[0]])

    assert removed == set(doomed)
    assert await stored(client, "entity") == {"kept", "also-kept"}
    assert await stored(client, "relates_to") == {"kept>also-kept"}


async def test_the_database_drops_the_mentions_of_a_deleted_entity(
    client: SurrealGraphClient,
) -> None:
    """`delete_many` never names `mentions`: its rows go with the entity they end at."""
    entities = EntityManager(client, group_id=GROUP)
    for uuid in ("note-a", "note-b", "kept"):
        await entities.create_direct(
            Entity(id=uuid, name=uuid, entity_type=EntityType.NOTE), generate_embedding=False
        )
    await RelationshipManager(client, group_id=GROUP).create_direct_bulk(
        [
            Relationship(
                id=f"{source}>{target}",
                source_id=source,
                target_id=target,
                relationship_type=RelationshipType.RELATED_TO,
            )
            for source, target in (("note-a", "note-b"), ("kept", "note-b"), ("note-a", "kept"))
        ]
    )
    await client.execute_query(
        """
        CREATE episode SET uuid = 'talk', name = 'talk', content = 'talk', source = 'text',
            source_description = 'talk', group_id = $group;
        """,
        group=GROUP,
    )
    for uuid in ("note-a", "note-b", "kept"):
        await client.execute_query(
            """
            LET $talk = (SELECT VALUE id FROM episode WHERE uuid = 'talk')[0];
            LET $note = (SELECT VALUE id FROM entity WHERE uuid = $uuid)[0];
            RELATE $talk->mentions->$note SET uuid = $uuid, group_id = $group,
                source_id = 'talk', target_id = $uuid;
            """,
            group=GROUP,
            uuid=uuid,
        )
    assert await stored(client, "mentions") == {"note-a", "note-b", "kept"}

    await entities.delete_many(["note-a", "note-b"])

    assert await stored(client, "mentions") == {"kept"}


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
    """Reading all edges for each id made one delete take seconds on a real graph.

    The server reads the whole table for a list of more than 32 ids.
    """
    sent: list[tuple[str, dict[str, Any]]] = []
    execute = graph_entities._execute_graph_transaction

    async def recording(client: Any, query: str, **params: Any) -> list[dict[str, Any]]:
        sent.append((query, params))
        return await execute(client, query, **params)

    monkeypatch.setattr(graph_entities, "_execute_graph_transaction", recording)

    await EntityManager(client, group_id=GROUP).delete_many(
        [f"note-{i}" for i in range(count)], at_revision=("note-0", 1)
    )

    ((query, params),) = sent
    searches = re.findall(r"\((SELECT [^()]+)\)|(DELETE FROM [^;]+);", query)
    tables = set()
    for search in (select or delete for select, delete in searches):
        plan = json.dumps(await client.execute_query(f"{search} EXPLAIN;", **params))
        assert re.search("Iterate Index|IndexScan", plan), search
        assert not re.search("Iterate Table|TableScan", plan), search
        tables.update(re.findall(r"FROM (\w+)", search))
    assert tables == {"relates_to", "entity"}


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
    assert fetched == [{"deleted": ["hub"]}]
    assert await client.execute_query("SELECT uuid FROM relates_to;") == []


async def test_a_delete_at_a_revision_takes_all_or_nothing(client: SurrealGraphClient) -> None:
    entities = EntityManager(client, group_id=GROUP)
    for uuid in ("task", "note"):
        await entities.create_direct(
            Entity(id=uuid, name=uuid, entity_type=EntityType.NOTE), generate_embedding=False
        )
    await entities.update("task", {"content": "changed since"})

    with pytest.raises(RevisionConflictError) as refused:
        await entities.delete_many(["note", "task"], at_revision=("task", 1))

    assert refused.value.details["actual_revision"] == 2
    assert await stored(client, "entity") == {"task", "note"}
    assert await entities.delete_many(["note", "gone"], at_revision=("gone", 1)) == {"note"}
    assert await entities.delete_many(["task"], at_revision=("task", 2)) == {"task"}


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
