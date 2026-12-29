"""Whatever happens to a write with vectors, the embedded engine and its indexes stay whole.

The engine of releases up to 1.10.0 ended the whole process after an insert brought a
vector to a row that is already stored, and after a statement was taken back that had
written a vector. So each case runs in a process of its own.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import anyio
import pytest
from surrealdb import AsyncEmbeddedSurrealConnection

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
from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind, SourceObservation
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.content_client import get_shared_surreal_content_client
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


async def _empty_graph(
    url: str = "memory://", group: str | None = None
) -> tuple[SurrealGraphClient, EntityManager]:
    client = SurrealGraphClient(group_id=group or str(uuid4()), url=url)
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
    # Which entries may be shown is asked there.
    await bootstrap_content_schema(await get_shared_surreal_content_client())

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


async def _intact(client: SurrealGraphClient) -> int:
    """How many entries there are. Each is found by its text, and by its vector if it has one.

    One statement, because a save can still land after its caller was cancelled.
    """
    [found] = await client.execute_query(
        """
        RETURN [{
            rows: (SELECT VALUE uuid FROM entity),
            embedded: (SELECT VALUE uuid FROM entity WHERE name_embedding != NONE),
            by_text: (SELECT VALUE uuid FROM entity
                WHERE content @@ 'first' OR content @@ 'later' OR content @@ 'text'),
            by_vector: (SELECT VALUE uuid FROM entity WHERE name_embedding <|1000, 400|> $vector)
        }];
        """,
        vector=_vector(ENTRY_DIM),
    )
    assert sorted(found["by_text"]) == sorted(found["rows"])
    assert sorted(found["by_vector"]) == sorted(found["embedded"])
    return len(found["rows"])


async def _still_writes(client: SurrealGraphClient, stored: int) -> None:
    """An index that was left broken ends the process at one of the next writes."""
    manager = EntityManager(client, group_id=client.group_id)
    vector = _vector(ENTRY_DIM)
    await _save_one(manager, *(_entry("later", vector, f"later {n}") for n in range(5)))
    assert await _intact(client) == stored + 5
    await client.close()


def _once_running(words: bytes, act: Callable[[], object]) -> None:
    """Act as soon as the engine has begun with a statement that has these words."""
    send = AsyncEmbeddedSurrealConnection._send

    async def noticed(self, message, process, bypass=False):
        if words in message.WS_CBOR_DESCRIPTOR:
            AsyncEmbeddedSurrealConnection._send = send
            # The loop gets there once this task waits for the engine.
            asyncio.get_running_loop().call_soon(act)
        return await send(self, message, process, bypass)

    AsyncEmbeddedSurrealConnection._send = noticed


async def _cancel_saves(way: str) -> None:
    client, manager = await _empty_graph()

    def save(number: int) -> Awaitable[object]:
        ids = [f"{number}-{n}" for n in range(20)]
        return manager.create_direct_bulk([_entry("first", _vector(ENTRY_DIM), id) for id in ids])

    began = time.monotonic()
    await save(0)
    took, stored, stopped = time.monotonic() - began, 20, 0
    # Each is stopped a little later than the one before, up to when it would be done.
    for number in range(1, 21):
        if way == "task":
            saving = asyncio.ensure_future(save(number))
            asyncio.get_running_loop().call_later(took * number / 20, saving.cancel)
            await asyncio.wait({saving})
            stopped += saving.cancelled()
        else:
            with anyio.move_on_after(took * number / 20) as scope:
                await save(number)
            stopped += scope.cancelled_caught
        now = await _intact(client)
        assert (now - stored) % 20 == 0
        stored = now
    assert stopped
    # By then none is on its way any more.
    await save(0)
    await _still_writes(client, await _intact(client))


async def _cancel_an_index() -> None:
    client, manager = await _empty_graph()
    tables = await client.execute_query("INFO FOR TABLE entity;")
    [definition] = [index for index in tables["indexes"].values() if "HNSW" in index]
    name = definition.split()[2]
    await client.execute_query(f"REMOVE INDEX {name} ON entity;")
    await _save_in_bulk(manager, *(_entry("first", _vector(ENTRY_DIM), str(n)) for n in range(40)))
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(None) as limit:
            _once_running(b"DEFINE INDEX", lambda: limit.reschedule(0))
            await client.execute_query(definition)
    # As the next start does it.
    await client.execute_query(definition.replace("INDEX", "INDEX IF NOT EXISTS", 1))
    await _still_writes(client, 40)


_unfinished: set[asyncio.Task[list[str]]] = set()


async def _leave_during_a_save(url: str, group: str) -> None:
    _, manager = await _empty_graph(url, group)
    entries = [_entry("first", _vector(ENTRY_DIM), str(n)) for n in range(40)]
    started = asyncio.Event()
    _once_running(b"INSERT", started.set)
    _unfinished.add(asyncio.create_task(manager.create_direct_bulk(entries)))
    await started.wait()


async def _refuse_a_projection() -> None:
    client, manager = await _empty_graph()
    group = client.group_id
    await _save_one(manager, *(_entry("text", entity_id=name) for name in ("parent", "passage")))
    [state] = await client.execute_query("SELECT * FROM source_states WHERE source_id = 'parent';")

    def association(target: str, source: str) -> dict:
        observation = SourceObservation(
            SourceIdentity(group, SourceKind.GRAPH_ENTITY, source),
            generation=state["generation"],
            content_sha256="0" * 64,
            revision=state["revision"],
            durable=True,
            incarnation=state["incarnation"],
        )
        return {
            "organization_id": group,
            "target_kind": "graph_entity",
            "target_id": target,
            "body_sha256": "0" * 64,
            "principal_id": "alice",
            "authority_ceiling": {},
            "observations": [asdict(observation)],
            "active": True,
        }

    parent = association("parent", "grandparent")
    for row in (parent, association("passage", "another")):
        await client.execute_query("CREATE memory_derivations CONTENT $row;", row=row)
    await client.execute_query("DELETE entity WHERE uuid = 'passage';")
    [observation] = association("passage", "parent")["observations"]
    source = SourceIdentity(**observation.pop("source"))
    passage = _entry("passage", _vector(ENTRY_DIM), "passage").model_copy(
        update={"entity_type": EntityType.PASSAGE, "metadata": {"source_entity_id": "parent"}}
    )
    with pytest.raises(Exception, match="projection association belongs to another source"):
        await manager.create_direct_bulk(
            [passage],
            projection_source=(
                SimpleNamespace(observation=SourceObservation(source, **observation)),
                parent,
            ),
        )
    await _still_writes(client, 1)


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


@pytest.mark.parametrize("way", ["task", "scope"])
def test_a_save_that_is_cancelled_is_there_or_not(way: str) -> None:
    _runs_to_its_end("cancelled", way)


def test_an_index_whose_caller_gave_up_can_be_built_again() -> None:
    _runs_to_its_end("index")


async def test_a_process_that_ends_during_a_save_leaves_it_there_or_not(tmp_path: Path) -> None:
    url, group = f"surrealkv://{tmp_path / 'graph'}", str(uuid4())
    await asyncio.to_thread(_runs_to_its_end, "leaving", url, group)

    client = SurrealGraphClient(group_id=group, url=url)
    stored = await _intact(client)
    assert stored in (0, 40)
    await _still_writes(client, stored)


def test_a_refused_projection_has_not_written_a_vector() -> None:
    _runs_to_its_end("projection")


async def test_a_query_that_never_ends_holds_nobody_up() -> None:
    client, _ = await _empty_graph()
    began = time.monotonic()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await client.execute_query("RETURN sleep(20s);")
    assert await client.execute_query("RETURN 1;") == 1
    await client.close()
    assert time.monotonic() - began < 5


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
        case ["cancelled", chosen]:
            asyncio.run(_cancel_saves(chosen))
        case ["index"]:
            asyncio.run(_cancel_an_index())
        case ["leaving", url, group]:
            asyncio.run(_leave_during_a_save(url, group))
        case ["projection"]:
            asyncio.run(_refuse_a_projection())
        case ["memory"]:
            asyncio.run(_save_a_memory_again())
