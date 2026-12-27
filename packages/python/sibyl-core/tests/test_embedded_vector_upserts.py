"""A stored row that is saved again keeps the embedded engine alive.

The engine aborts the whole process when an insert brings a vector to a row that
is already stored, every time when it is the first vector of the table. So each
save runs in a process of its own.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.content_schema import EMBEDDING_DIM as MEMORY_DIM
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema
from sibyl_core.backends.surreal.schema import EMBEDDING_DIM as ENTRY_DIM
from sibyl_core.embeddings.providers import (
    DeterministicEmbeddingProvider,
    EmbeddingInputKind,
    EmbeddingMetadata,
    entity_embedding_text,
)
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.content_models import RawMemory, raw_memory_record
from sibyl_core.services.content_raw_persistence import replace_raw_memory_records_bulk
from sibyl_core.services.graph import EntityManager, SurrealGraphClient
from sibyl_core.services.graph_runtime import prepare_graph_schema
from tests.conftest import reading


def _vector(dimensions: int) -> list[float]:
    return [1.0, *[0.0] * (dimensions - 1)]


def _entry(text: str, vector: list[float] | None = None, entity_id: str = "entry") -> Entity:
    return Entity(
        id=entity_id,
        entity_type=EntityType.PATTERN,
        name="Entry",
        content=text,
        created_by="alice",
        embedding=vector,
    )


async def _save_one(manager: EntityManager, *entries: Entity) -> None:
    for entry in entries:
        await manager.create_direct(entry, generate_embedding=False)


async def _save_in_bulk(manager: EntityManager, *entries: Entity) -> None:
    await manager.create_direct_bulk(entries)


async def _save_with_authority(manager: EntityManager, *entries: Entity) -> None:
    ids = [entry.id for entry in entries]
    await manager.create_direct_bulk_authorized(entries, own_ids=reading(*ids))


_ENTRY_SAVES = {
    "one": _save_one,
    "bulk": _save_in_bulk,
    "authority": _save_with_authority,
}


async def _empty_graph() -> tuple[SurrealGraphClient, EntityManager]:
    client = SurrealGraphClient(group_id=str(uuid4()), url="memory://")
    await prepare_graph_schema(client)
    return client, EntityManager(client, group_id=client.group_id)


async def _save_an_entry_again(way: str) -> None:
    client, manager = await _empty_graph()
    save, vector = _ENTRY_SAVES[way], _vector(ENTRY_DIM)
    await save(manager, _entry("first"))
    await save(manager, _entry("second", vector), _entry("new", vector, "another"))
    # An authorized save takes no vector along: one is made from what it leaves.
    stored = None if way == "authority" else vector

    rows = await client.execute_query("SELECT * FROM entity ORDER BY uuid DESC;")
    assert [(row["content"], row.get("name_embedding"), row["revision"]) for row in rows] == [
        ("second", stored, 2),
        ("new", stored, 1),
    ]
    await client.close()


class _SavesMeanwhile(DeterministicEmbeddingProvider):
    """While the first text is with the provider, its entry gets another one."""

    def __init__(self, save: Callable[[], Awaitable[None]]) -> None:
        super().__init__(
            EmbeddingMetadata(
                provider="deterministic",
                model="offline",
                dimensions=ENTRY_DIM,
                cache_namespace="graph",
                tokenizer_estimate_method="utf8-byte-length",
            )
        )
        self._saves = [save]

    async def embed_texts(
        self, texts: Sequence[str], *, input_kind: EmbeddingInputKind = "document"
    ) -> list[list[float]]:
        while self._saves:
            await self._saves.pop()()
        return await super().embed_texts(texts, input_kind=input_kind)


async def _cross_two_saves() -> None:
    client, _ = await _empty_graph()

    async def stored(*entries: Entity) -> list[Entity]:
        ids = [entry.id for entry in entries]
        return await manager.create_direct_bulk_authorized(entries, own_ids=reading(*ids))

    async def contents() -> dict[str, tuple[str, list[float] | None]]:
        rows = await client.execute_query("SELECT * FROM entity;")
        return {row["uuid"]: (row["content"], row.get("name_embedding")) for row in rows}

    second: list[Entity] = []

    async def save_the_second() -> None:
        second.extend(await stored(_entry("second")))

    provider = _SavesMeanwhile(save_the_second)
    manager = EntityManager(client, group_id=client.group_id, embedding_provider=provider)
    first = await stored(_entry("first"), _entry("another", entity_id="another"))

    # What `embed_stored` calls, without its answer to an error.
    written = await manager.backfill_embeddings_if_current(first)
    assert written == ["another"]
    assert (await contents())["entry"] == ("second", None)

    await manager.embed_stored(second)
    await manager.embed_stored(first)
    [vector] = await provider.embed_texts([entity_embedding_text(second[0])])
    assert (await contents())["entry"] == ("second", vector)

    # An index that was left broken ends the process at one of the next writes.
    for number in range(20):
        saved = await stored(_entry(f"text {number}"), _entry("new", entity_id=f"new {number}"))
        await manager.embed_stored(saved)
    assert all(vector for _content, vector in (await contents()).values())
    await client.close()


def _capture(text: str, vector: list[float] | None = None, memory_id: str = "memory") -> dict:
    now = datetime.now(UTC)
    return raw_memory_record(
        RawMemory(
            id=memory_id,
            organization_id="organization",
            source_id="source",
            principal_id="alice",
            raw_content=text,
            embedding=vector,
            captured_at=now,
            created_at=now,
        )
    )


async def _save_a_memory_again() -> None:
    client = SurrealContentClient(url="memory://", namespace=f"saved_again_{uuid4().hex}")
    await bootstrap_content_schema(client)
    vector = _vector(MEMORY_DIM)
    await replace_raw_memory_records_bulk(client, [_capture("first")])
    rows = await replace_raw_memory_records_bulk(
        client, [_capture("second", vector), _capture("new", vector, "another")]
    )

    stored = await client.execute_query("SELECT * OMIT id FROM raw_captures ORDER BY created_at;")
    assert rows == stored
    assert [(row["raw_content"], row["embedding"], row["revision"]) for row in rows] == [
        ("second", vector, 2),
        ("new", vector, 1),
    ]
    await client.close()


def _runs_to_its_end(*scenario: str) -> None:
    done = subprocess.run(
        [sys.executable, __file__, *scenario],
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)},
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]


@pytest.mark.parametrize("way", _ENTRY_SAVES)
def test_an_entry_gets_its_first_vector_when_it_is_saved_again(way: str) -> None:
    _runs_to_its_end("entry", way)


def test_of_two_saves_that_cross_the_later_text_gets_its_vector() -> None:
    _runs_to_its_end("crossing")


def test_a_raw_memory_gets_its_first_vector_when_it_is_saved_again() -> None:
    _runs_to_its_end("memory")


async def test_an_entry_that_is_there_is_not_inserted_a_second_time() -> None:
    client, manager = await _empty_graph()
    vector = _vector(ENTRY_DIM)
    await manager.create_direct(_entry("stored", vector), generate_embedding=False)

    found, created = await manager.create_direct_if_absent(_entry("other", vector))

    rows = await client.execute_query("SELECT * FROM entity;")
    assert (created, found.content) == (False, "stored")
    assert [(row["content"], row["revision"]) for row in rows] == [("stored", 1)]
    await client.close()


async def test_an_entry_that_is_twice_in_a_batch_is_saved_twice() -> None:
    client, manager = await _empty_graph()
    first, second = _vector(ENTRY_DIM), [2.0] * ENTRY_DIM

    await _save_in_bulk(
        manager,
        _entry("first", first),
        _entry("another", first, "another"),
        _entry("second", second),
    )

    rows = await client.execute_query("SELECT * FROM entity ORDER BY uuid;")
    assert [(row["content"], row["name_embedding"], row["revision"]) for row in rows] == [
        ("another", first, 1),
        ("second", second, 2),
    ]
    await client.close()


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["entry", chosen]:
            asyncio.run(_save_an_entry_again(chosen))
        case ["crossing"]:
            asyncio.run(_cross_two_saves())
        case ["memory"]:
            asyncio.run(_save_a_memory_again())
