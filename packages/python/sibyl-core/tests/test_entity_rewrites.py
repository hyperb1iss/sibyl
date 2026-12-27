"""A write leaves on its row what landed there since it was read.

Counts, activity, probe receipts and vectors land without an edit, so nothing
refuses a write that has read the row before them. Runs on the embedded engine
and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest

from sibyl_core.migrate.scope_backfill import backfill_entity_scope_in_org
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import graph_write_authority
from sibyl_core.services.bookkeeping import ENTITY_BOOKKEEPING
from sibyl_core.services.graph import EntityManager, SurrealGraphClient, prepare_graph_schema
from sibyl_core.services.graph_client import mark_graph_schema_dirty
from tests.bookkeeping_writes import ENTITY_BOOKKEEPING_WRITES, entity_vector
from tests.conftest import StoreConnection, reading
from tests.test_embedding_sweep import _vector

GROUP = "entity-rewrites-org"
type Land = Callable[[], Awaitable[None]]


@pytest.fixture(params=["embedded", "live"])
def connection(request: pytest.FixtureRequest) -> StoreConnection:
    if request.param == "live":
        request.getfixturevalue("live_namespace")
    return request.getfixturevalue("store_connection")


@pytest.fixture
async def manager(connection: StoreConnection) -> AsyncIterator[EntityManager]:
    client = SurrealGraphClient(group_id=GROUP, **connection.graph)
    try:
        await prepare_graph_schema(client)
        yield EntityManager(client, group_id=GROUP)
    finally:
        await client.close()
        mark_graph_schema_dirty(GROUP)


def _note(**changes: Any) -> Entity:
    metadata = {
        "summary": "Rotate monthly.",
        "principal_id": "ada",
        "raw_memory_id": "raw_1",
        "retrieval_count": 1,
        "last_recalled_at": "2026-01-01T00:00:00+00:00",
        "total_tasks": 1,
        "last_activity_at": "2026-01-01T00:00:00+00:00",
        "probe_rehearsal": {"retrievable": 0},
        **changes.pop("metadata", {}),
    }
    fields = {
        "entity_type": EntityType.NOTE,
        "name": "Keys",
        "description": "How we rotate them",
        "content": "Every month, by hand.",
        **changes,
    }
    return Entity(id="note_1", created_by="ada", metadata=metadata, **fields)


async def _row(manager: EntityManager) -> dict[str, Any]:
    [row] = await manager._client.execute_query("SELECT * FROM entity WHERE uuid = 'note_1';")
    return row


def _bookkeeping(row: dict[str, Any]) -> list[dict[str, Any]]:
    """Both copies of it. A count that was never written reads as none or as 0."""
    kept = ENTITY_BOOKKEEPING - {"updated_at"}
    return [{key: place.get(key) or None for key in kept} for place in (row, row["attributes"])]


async def _alone(manager: EntityManager, land: Land, _: pytest.MonkeyPatch) -> None:
    await land()
    await manager.create_direct(_note(), generate_embedding=False)


async def _in_a_batch(manager: EntityManager, land: Land, _: pytest.MonkeyPatch) -> None:
    await land()
    await manager.create_direct_bulk([_note()])


async def _by_its_author(manager: EntityManager, land: Land, patch: pytest.MonkeyPatch) -> None:
    execute = graph_write_authority.execute_graph_transaction

    async def land_after_the_read(client: Any, query: str, **params: Any) -> Any:
        result = await execute(client, query, **params)
        if "RETURN {rows:" in query:
            await land()
        return result

    patch.setattr(graph_write_authority, "execute_graph_transaction", land_after_the_read)
    await manager.create_direct_bulk_authorized([_note()], own_ids=reading("note_1"))


async def _by_the_scope_backfill(manager: EntityManager, land: Land, _: pytest.MonkeyPatch) -> None:
    class Captures:
        async def audience(self, raw_memory_id: str) -> tuple[str, str | None, str | None]:
            await land()
            return "private", None, "ada"

        async def writer(self, entity_id: str) -> str | None:
            return None

    result = await backfill_entity_scope_in_org(
        manager._client,
        group_id=GROUP,
        captures=Captures(),
        members={"ada"},
        bots=(),
        dry_run=False,
    )
    assert result.stamped == 1


@pytest.mark.parametrize("rewrite", [_alone, _in_a_batch, _by_its_author, _by_the_scope_backfill])
async def test_a_rewrite_leaves_what_landed_since_the_read(
    manager: EntityManager, monkeypatch: pytest.MonkeyPatch, rewrite: Any
) -> None:
    await manager.create_direct(_note())
    landed: list[dict[str, Any]] = []

    async def land() -> None:
        for write in ENTITY_BOOKKEEPING_WRITES:
            await write(manager._client, "note_1")
        landed.append(await _row(manager))

    await rewrite(manager, land, monkeypatch)
    after = await _row(manager)
    assert after["revision"] == landed[0]["revision"] + 1
    assert _bookkeeping(after) == _bookkeeping(landed[0])


async def test_a_rewrite_keeps_counts_that_only_an_old_snapshot_has(
    manager: EntityManager,
) -> None:
    await manager.create_direct(_note())
    await manager._client.execute_query(
        "UPDATE entity SET attributes.total_tasks = NONE, attributes.metadata = $snapshot;",
        snapshot=json.dumps({"total_tasks": 4}),
    )
    without_counts = _note()
    del without_counts.metadata["total_tasks"]
    await manager.create_direct_bulk_authorized([without_counts], own_ids=reading("note_1"))
    attributes = (await _row(manager))["attributes"]
    assert (attributes["total_tasks"], attributes.get("metadata")) == (4, None)


async def _save_alone(manager: EntityManager, note: Entity) -> None:
    await manager.create_direct(note, generate_embedding=False)


async def _save_in_a_batch(manager: EntityManager, note: Entity) -> None:
    await manager.create_direct_bulk([note])


async def _save_as_its_author(manager: EntityManager, note: Entity) -> None:
    await manager.create_direct_bulk_authorized([note], own_ids=reading(note.id))


@pytest.mark.parametrize("save", [_save_alone, _save_in_a_batch, _save_as_its_author])
async def test_a_vector_goes_with_the_text_it_was_made_from(
    manager: EntityManager, save: Any
) -> None:
    for change in (
        {"entity_type": EntityType.PATTERN},
        {"name": "Locks"},
        {"description": "How we change them"},
        {"content": "Every week."},
        {"metadata": {"summary": "Rotate weekly."}},
        {"metadata": {"summary": None}},
    ):
        await manager.create_direct(_note())
        await entity_vector(manager._client, "note_1")
        before = await _row(manager)
        await save(manager, _note(**change))
        row = await _row(manager)
        # In the write that brings the text, so no reader finds one without the other.
        assert row["revision"] == before["revision"] + 1
        assert before["name_embedding"] and row.get("name_embedding") is None, change
        # A stamp without a vector is what the embedding sweep looks for.
        assert row["attributes"]["embedding_metadata"] == {"model": "arrived"}


async def test_a_rewrite_brings_its_own_vector(manager: EntityManager) -> None:
    await manager.create_direct(_note())
    await entity_vector(manager._client, "note_1")
    stamp = {"embedding_metadata": {"model": "mine"}}
    await manager.create_direct(_note(embedding=_vector(0.25), metadata=stamp))
    row = await _row(manager)
    assert (row["name_embedding"][0], row["attributes"]["embedding_metadata"]) == (
        0.25,
        {"model": "mine"},
    )


async def test_a_kept_vector_keeps_the_name_of_its_model(manager: EntityManager) -> None:
    """A write that makes no vector still names the model it is owed one from."""
    owed = _note(metadata={"embedding_metadata": {"model": "configured"}})
    await manager.create_direct(_note())
    await entity_vector(manager._client, "note_1")
    for stamp in ({"model": "arrived"}, None):
        await manager._client.execute_query(
            "UPDATE entity SET attributes.embedding_metadata = $stamp;", stamp=stamp
        )
        await manager.create_direct(owed, generate_embedding=False)
        row = await _row(manager)
        assert (row["name_embedding"][0], row["attributes"].get("embedding_metadata")) == (
            0.5,
            stamp,
        )


async def test_a_first_write_brings_its_own_counts(manager: EntityManager) -> None:
    await manager.create_direct(_note(metadata={"retrieval_count": 7}))
    row = await _row(manager)
    assert (row["retrieval_count"], row["attributes"]["retrieval_count"]) == (7, 7)
    assert row["attributes"]["total_tasks"] == 1
