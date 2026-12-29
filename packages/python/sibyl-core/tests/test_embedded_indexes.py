# ruff: noqa: E402
"""What an earlier Sibyl left in an embedded database is put right once, before a server starts."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
from collections.abc import AsyncGenerator, Callable, Generator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

pytest.skip("the old engine wrote these files", allow_module_level=True)
from structlog.testing import capture_logs
from surrealdb.errors import SurrealError

from sibyl_core.backends.surreal import dedicated_client, embedded_indexes
from sibyl_core.backends.surreal.connection import SurrealQueryError, SurrealTransportError
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema
from sibyl_core.backends.surreal.dedicated_client import DedicatedSurrealClient
from sibyl_core.backends.surreal.embedded_indexes import (
    Outcome,
    rebuild_command,
    repair_embedded_database,
)
from sibyl_core.backends.surreal.schema import EMBEDDING_DIM
from sibyl_core.backends.surreal.schema_invariants import fetch_table_indexes
from sibyl_core.backends.surreal.url_schemes import normalize_surreal_url
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services import content_client, memory_lifecycle, usage
from sibyl_core.services.content_raw_persistence import save_raw_memory
from sibyl_core.services.graph import EntityManager, SurrealGraphClient
from sibyl_core.services.graph_client import mark_graph_schema_dirty
from sibyl_core.services.graph_link_writes import (
    add_entity_links_if_revision,
    load_entity_link_snapshot,
)
from sibyl_core.services.graph_relationships import RelationshipManager
from sibyl_core.services.graph_runtime import GraphRuntime, prepare_graph_schema
from sibyl_core.services.memory_correction import apply_memory_correction
from sibyl_core.services.surreal_content import (
    get_raw_memory,
    raw_memory_recallable,
    remember_raw_memory,
)
from sibyl_core.tools import admin

pytest.importorskip("surrealdb")


@pytest.fixture(autouse=True)
def no_leaked_engines() -> Generator[None]:
    yield
    assert dedicated_client._shared_embedded_engines == {}


@pytest.fixture
def store(tmp_path: Path) -> Path:
    return tmp_path / "store"


@pytest.fixture
def organization() -> str:
    """One of its own for every test: a process remembers whose schema is ready."""
    return str(uuid4())


@pytest.fixture
def earlier(monkeypatch: pytest.MonkeyPatch) -> Callable[[], Any]:
    """Opens databases as Sibyl did up to 1.9.0."""

    @contextmanager
    def opened() -> Generator[None]:
        with monkeypatch.context() as patch:
            patch.setattr(dedicated_client, "surreal_engine_url", normalize_surreal_url)
            yield

    return opened


@asynccontextmanager
async def graph(store: Path, organization: str) -> AsyncGenerator[EntityManager]:
    client = SurrealGraphClient(group_id=organization, url=f"surrealkv://{store}")
    try:
        await prepare_graph_schema(client)
        yield EntityManager(client, group_id=organization)
    finally:
        await client.close()


class Repair(NamedTuple):
    outcome: Outcome
    said: list[str]
    logs: list[Any]

    @property
    def events(self) -> list[str]:
        return [entry["event"].removeprefix("embedded_") for entry in self.logs]

    @property
    def counted(self) -> list[str]:
        """The numbers of the indexes that it built."""
        return [line.partition(":")[0] for line in self.said if line[0].isdigit()]


ALL = [f"{number} of 8" for number in range(1, 9)]


async def repair(store: Path, up_to: int | None = None) -> Repair:
    said: list[str] = []
    with capture_logs() as logs:
        outcome = await asyncio.to_thread(
            repair_embedded_database, f"surrealkv://{store}", store, say=said.append, up_to=up_to
        )
    return Repair(outcome, said, [log for log in logs if log["event"].startswith("embedded_")])


def entry(number: int, text: str = "word") -> Entity:
    vector = [0.0] * EMBEDDING_DIM
    vector[number] = 1.0
    return Entity(
        id=f"entry-{number}",
        entity_type=EntityType.PATTERN,
        name=f"Entry {number}",
        content=f"{text}{chr(97 + number)} everywhere",
        embedding=vector,
    )


async def bulk_save(store: Path, organization: str, *numbers: int) -> None:
    async with graph(store, organization) as entries:
        await entries.create_direct_bulk([entry(number) for number in numbers])


async def found_in(store: Path, organization: str) -> dict[str, int]:
    """How many entries a search finds, by a word, by a common word, and by vector."""
    async with graph(store, organization) as entries:
        query: Any = entries._client.execute_query
        rows = await query("SELECT uuid, content, name_embedding FROM entity;")
        own_word = own_vector = 0
        for row in rows:
            word = row["content"].split()[0]
            words = await query("SELECT VALUE uuid FROM entity WHERE content @@ $word;", word=word)
            own_word += words == [row["uuid"]]
            near = await query(
                "SELECT VALUE uuid FROM entity WHERE name_embedding <|1, 100|> $vector;",
                vector=row["name_embedding"],
            )
            own_vector += near == [row["uuid"]]
        common = await query("SELECT VALUE uuid FROM entity WHERE content @@ 'everywhere';")
    return {
        "rows": len(rows),
        "by word": own_word,
        "by common word": len(common),
        "by vector": own_vector,
    }


async def everything_in(store: Path, organization: str) -> dict[str, Any]:
    """Every row and index definition of the graph."""
    async with graph(store, organization) as entries:
        query: Any = entries._client.execute_query
        info = await query("INFO FOR DB;")
        rows = {table: await query(f"SELECT * FROM {table};") for table in info["tables"]}
        defined = {table: await query(f"INFO FOR TABLE {table};") for table in info["tables"]}
    return {**rows, "definitions": defined}


# -- Search indexes


@pytest.mark.parametrize("saves", [1, 2])
async def test_a_search_finds_every_row_of_bulk_saves(
    store: Path, organization: str, earlier: Any, saves: int
) -> None:
    """The second save builds on indexes that were read back incomplete."""
    with earlier():
        for save in range(saves):
            await bulk_save(store, organization, *range(4 * save, 4 * save + 8))
        before = await everything_in(store, organization)
    # Reading the database with versions is not enough.
    damaged = await found_in(store, organization)
    assert damaged["rows"] == 4 + 4 * saves
    if saves == 2:
        assert damaged["by common word"] < damaged["rows"]
        assert damaged["by vector"] < damaged["rows"]

    first = await repair(store, up_to=4 + 4 * saves)
    found = await found_in(store, organization)
    second = await repair(store)

    assert set(found.values()) == {4 + 4 * saves}
    assert (first.outcome, first.counted, first.logs) == ("done", ALL, [])
    assert f"for {4 + 4 * saves} rows" in first.said[0]
    assert "text of entity.content" in " ".join(first.said)
    assert "vectors of entity.name_embedding" in " ".join(first.said)
    assert second == ("nothing", [], [])
    after = await everything_in(store, organization)
    assert after["definitions"] == before["definitions"]


async def test_a_database_that_always_had_versions_is_left_alone(
    store: Path, organization: str
) -> None:
    assert await repair(store) == ("nothing", [], [])
    await bulk_save(store, organization, *range(8))
    files = {file.name for file in store.iterdir()}

    assert await repair(store) == ("nothing", [], [])
    assert {file.name for file in store.iterdir()} == files
    assert set((await found_in(store, organization)).values()) == {8}


async def test_only_a_repair_stops_the_next_start_from_repairing(
    store: Path, organization: str, earlier: Any
) -> None:
    """Short commands open the database, too, and going back to 1.9.0 leaves new gaps."""
    with earlier():
        await bulk_save(store, organization, *range(4))
    await bulk_save(store, organization, 4)
    assert (await repair(store)).counted == ALL

    with earlier():
        await bulk_save(store, organization, *range(5, 9))
    await bulk_save(store, organization, 9)
    assert (await repair(store)).counted == ALL

    assert set((await found_in(store, organization)).values()) == {10}
    assert (await repair(store)).outcome == "nothing"


async def test_a_large_database_starts_without_the_repair_until_somebody_runs_it(
    store: Path, organization: str, earlier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with earlier():
        for save in range(2):
            await bulk_save(store, organization, *range(4 * save, 4 * save + 8))
    before = await everything_in(store, organization)

    start = await repair(store, up_to=11)

    assert (start.outcome, start.said, start.events) == ("waits", [], ["search_incomplete"])
    [warning] = start.logs
    assert (warning["log_level"], warning["rows"]) == ("warning", 12)
    folder = f"SIBYL_SURREAL_URL= SIBYL_SURREAL_DATA_DIR={store}"
    assert warning["command"] == f"{folder} sibyld db rebuild-search"
    assert await everything_in(store, organization) == before

    await bulk_save(store, organization, 12, 13)
    async with graph(store, organization) as entries:
        for number in (0, 12):
            await entries.update(f"entry-{number}", {"content": f"changed everywhere {number}"})
        await entries.delete("entry-1")
        search: Any = entries._client.execute_query
        changed = await search("SELECT VALUE uuid FROM entity WHERE content @@ 'changed';")
        common = await search("SELECT VALUE uuid FROM entity WHERE content @@ 'everywhere';")
    # Such an index can also give entries that don't match, and did before.
    assert {"entry-0", "entry-12"} <= set(changed)
    assert {"entry-0", "entry-12", "entry-13"} <= set(common)
    assert "entry-1" not in common

    with monkeypatch.context() as patch:
        # The first start read the rows, so the next one doesn't.
        patch.setattr(embedded_indexes, "_finish_rows", None)
        assert (await repair(store, up_to=11)).events == ["search_incomplete"]
    assert (await repair(store)).outcome == "done"
    assert (await repair(store, up_to=11)).outcome == "nothing"
    async with graph(store, organization) as entries:
        search = entries._client.execute_query
        common = await search("SELECT VALUE uuid FROM entity WHERE content @@ 'everywhere';")
    assert sorted(common) == sorted(f"entry-{number}" for number in range(14) if number != 1)


async def test_the_column_says_how_long_the_vectors_of_an_index_are(
    store: Path, organization: str, earlier: Any
) -> None:
    """An embedded database keeps its size when the setting changes. An index of somebody
    else is not the schema's to build."""
    with earlier():
        async with graph(store, organization) as entries:
            await entries._client.execute_query(
                "DEFINE FIELD OVERWRITE name_embedding ON entity TYPE option<array<float, 3>>;"
                "DEFINE INDEX OVERWRITE idx_entity_embedding ON entity FIELDS name_embedding"
                " HNSW DIMENSION 3 DIST COSINE TYPE F32;"
                "DEFINE INDEX mine ON entity FIELDS summary SEARCH ANALYZER content_analyzer BM25;"
            )
            await entries.create_direct_bulk([entry(0).model_copy(update={"embedding": None})])
            await entries._client.execute_query(
                "UPDATE entity SET name_embedding = [0, 1, 0], summary = 'kept';"
            )

    done = await repair(store)

    assert (done.outcome, done.events) == ("done", ["index_left_alone"])
    assert (done.logs[0]["table"], done.logs[0]["index"]) == ("entity", "mine")
    async with graph(store, organization) as entries:
        near = await entries._client.execute_query(
            "SELECT VALUE uuid FROM entity WHERE name_embedding <|1, 10|> [0, 1, 0];"
        )
        mine = await entries._client.execute_query(
            "SELECT VALUE uuid FROM entity WHERE summary @@ 'kept';"
        )
    assert near == mine == ["entry-0"]


async def save_over_and_over(store: Path, organization: str) -> list[str]:
    """Save entries as 1.9.0 did, and name those that an edit was read back half of."""
    numbers = iter(range(10_000))

    def text() -> str:
        return " ".join(f"word{next(numbers)}" for _ in range(80))

    def tasks(names: list[str]) -> list[Entity]:
        return [task(name, text()) for name in names]

    names = [f"task-{number}" for number in range(10)]
    async with graph(store, organization) as entries:
        await entries.create_direct_bulk(tasks(names))
        for name in names:
            await entries.update(name, {"description": text()})
    async with graph(store, organization) as entries:
        await recall(entries, *names)
    for _ in range(2):
        async with graph(store, organization) as entries:
            await entries.create_direct_bulk(tasks(names[:5]))
    return names[5:]


async def break_an_index(folder: Path, earlier: Any) -> tuple[Path, str, list[str]]:
    """A store where an index refuses edits. The engine draws lots, so not every one breaks."""
    refused = (SurrealError, SurrealQueryError, SurrealTransportError)
    for number in range(20):
        store, organization = folder / f"store-{number}", str(uuid4())
        try:
            with earlier():
                half = await save_over_and_over(store, organization)
        except refused:
            continue  # It broke before all entries were saved.
        copy = shutil.copytree(store, folder / f"copy-{number}")
        async with graph(copy, organization) as entries:
            try:
                for name in half:
                    await entries.update(name, {"description": "another"})
            except refused:
                return store, organization, half
    raise AssertionError("no index broke")


async def test_a_broken_index_does_not_stop_its_own_repair(tmp_path: Path, earlier: Any) -> None:
    store, organization, half = await break_an_index(tmp_path, earlier)
    assert await behind(store, organization) == half

    # A large database starts without the repair, and names the command every time.
    for _ in range(2):
        start = await repair(store, up_to=1)
        finishing = f"Finishing {len(half)} edits that were saved only in part"
        assert (start.outcome, start.said) == ("waits", [finishing])
        assert start.events == ["search_incomplete", "rows_not_finished"]
        assert start.logs[0]["command"] == rebuild_command(store)
        assert "word" not in str(start.logs[1])
    assert await behind(store, organization) == half

    done = await repair(store)

    assert (done.outcome, done.counted, done.logs) == ("done", ALL, [])
    assert await behind(store, organization) == []
    async with graph(store, organization) as entries:
        query: Any = entries._client.execute_query
        rows = await query("SELECT uuid, description, content FROM entity;")
        assert len(rows) == 10
        for row in rows:
            assert row["content"] == row["description"]
            # The index is whole after the rows were written, too.
            for field in ("content", "description", "summary"):
                word = row["description"].split()[0]
                found = await query(
                    f"SELECT VALUE uuid FROM entity WHERE {field} @@ $word;", word=word
                )
                assert found == [row["uuid"]]
    assert await repair(store) == ("nothing", [], [])


async def test_a_new_index_has_no_gaps_where_a_removal_was_written_in_part(
    store: Path, organization: str, earlier: Any
) -> None:
    """A full disk or a power cut can end the write anywhere. The definition goes first."""
    with earlier():
        await bulk_save(store, organization, *range(14))
    [log] = (store / "clog").iterdir()
    before = log.stat().st_size
    async with graph(store, organization) as entries:
        await entries._client.execute_query("REMOVE INDEX idx_entity_embedding ON entity;")
    os.truncate(log, (before + log.stat().st_size) // 2)
    left = await everything_in(store, organization)
    assert "idx_entity_embedding" not in str(left["definitions"]["entity"])

    assert (await repair(store)).outcome == "done"

    assert set((await found_in(store, organization)).values()) == {14}


async def test_a_stop_after_such_a_removal_leaves_no_other_index_under_its_name(
    store: Path, organization: str, earlier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine would look entries up in it, and find none while it is half built."""
    with earlier():
        await bulk_save(store, organization, *range(8))
    async with graph(store, organization) as entries:
        await entries._client.execute_query("REMOVE INDEX idx_entity_embedding ON entity;")

    with monkeypatch.context() as patch:
        patch.setattr(
            embedded_indexes, "get_index_build_status", AsyncMock(side_effect=RuntimeError("stop"))
        )
        assert (await repair(store)).outcome == "failed"

    async with graph(store, organization) as entries:
        indexes = await fetch_table_indexes(entries._client.execute_query, "entity")
    assert "HNSW" in indexes["idx_entity_embedding"]
    assert (await repair(store)).outcome == "done"
    assert set((await found_in(store, organization)).values()) == {8}


async def test_a_log_that_lost_its_end_is_repaired_again(
    store: Path, organization: str, earlier: Any
) -> None:
    """The engine drops what follows a write that was cut short, and says nothing."""
    with earlier():
        await bulk_save(store, organization, *range(8))
    assert (await repair(store)).outcome == "done"
    assert (await repair(store)).outcome == "nothing"
    [log] = (store / "clog").iterdir()
    os.truncate(log, log.stat().st_size * 9 // 10)

    assert (await repair(store)).outcome == "done"

    assert set((await found_in(store, organization)).values()) == {8}


@pytest.mark.parametrize("content", [b"", b"\0\0\0\0", b"\xff", b'{"openings": 1', b"null", b"[1]"])
async def test_a_damaged_note_of_the_progress_starts_the_repair_again(
    store: Path, organization: str, earlier: Any, content: bytes
) -> None:
    with earlier():
        await bulk_save(store, organization, *range(8))
    (store / "sibyl-indexes-built").write_bytes(content)

    done = await repair(store)

    assert (done.outcome, done.counted, done.logs) == ("done", ALL, [])
    assert set((await found_in(store, organization)).values()) == {8}


@pytest.mark.parametrize("ending", ["error", "too few rows", "refused"])
async def test_an_index_that_is_not_built_is_left_for_the_next_run(
    store: Path, organization: str, earlier: Any, monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    with earlier():
        await bulk_save(store, organization, *range(8))
    ask, state = DedicatedSurrealClient.execute_query, embedded_indexes.get_index_build_status

    async def ended(*args: Any, name: str, **params: Any) -> Any:
        found: Any = await state(*args, name=name, **params)
        if name != "idx_entity_content_text_ft" or found.status != "ready":
            return found
        return {"error": type(found)("error"), "too few rows": type(found)("ready", 7)}[ending]

    async def refused(self: Any, query: str, **params: Any) -> Any:
        if "DEFINE INDEX idx_entity_content_text_ft" in query:
            raise RuntimeError("the text of a row")
        return await ask(self, query, **params)

    with monkeypatch.context() as patch:
        if ending == "refused":
            patch.setattr(DedicatedSurrealClient, "execute_query", refused)
        else:
            patch.setattr(embedded_indexes, "get_index_build_status", ended)
        first = await repair(store)

    assert "the text of a row" not in str(first)
    assert first.counted == ALL
    assert (first.outcome, first.events) == (
        "failed",
        ["index_not_built", "database_repair_incomplete"],
    )
    assert first.logs[0]["index"] == "idx_entity_content_text_ft"
    assert (await repair(store)).counted == ["8 of 8"]
    assert set((await found_in(store, organization)).values()) == {8}


async def test_rows_that_are_refused_are_left_for_the_next_run(
    store: Path, organization: str, earlier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with earlier():
        await bulk_save(store, organization, *range(8))
        for entry_id in ("entry-0", "entry-1"):
            await half_edit(store, organization, entry_id, {"name": "changed"})
    assert await behind(store, organization) == ["entry-0", "entry-1"]
    ask, asked = DedicatedSurrealClient.execute_query, []

    async def refused(self: Any, query: str, **params: Any) -> Any:
        if "UPDATE $record" in query:
            asked.append(query)
            if len(asked) == 2:
                raise RuntimeError("the text of a row")
        return await ask(self, query, **params)

    with monkeypatch.context() as patch:
        patch.setattr(DedicatedSurrealClient, "execute_query", refused)
        first = await repair(store)
    assert (first.outcome, first.counted) == ("failed", ALL)
    assert first.events == ["rows_not_finished", "database_repair_incomplete"]
    assert "the text of a row" not in str(first)

    # What is finished stays, and the indexes are built, so one row is left.
    assert len(await behind(store, organization)) == 1
    rest = await repair(store, up_to=0)
    assert (rest.outcome, rest.counted, rest.logs) == ("done", [], [])
    assert await behind(store, organization) == []


async def test_a_repair_that_cannot_begin_does_not_stop_the_server(
    store: Path, organization: str, earlier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    with earlier():
        await bulk_save(store, organization, *range(8))

    with monkeypatch.context() as patch:
        patch.setattr(embedded_indexes, "NODE_DEFINITIONS", None)
        first = await repair(store)
    assert (first.outcome, first.events) == ("failed", ["database_repair_failed"])
    assert (await repair(store)).counted == ALL


KILLED = """
import os
from pathlib import Path
from sibyl_core.backends.surreal import embedded_indexes
from sibyl_core.backends.surreal.dedicated_client import DedicatedSurrealClient
ask = DedicatedSurrealClient.execute_query
async def ask_or_die(self, query, **params):
    if {word!r} in query and not {after}:
        os.kill(os.getpid(), 9)
    answer = await ask(self, query, **params)
    if {word!r} in query:
        os.kill(os.getpid(), 9)
    return answer
DedicatedSurrealClient.execute_query = ask_or_die
embedded_indexes.repair_embedded_database(
    "surrealkv://{store}", Path({store!r}), say=print, up_to=None
)
"""


async def killed_repair(store: Path, word: str, *, after: bool) -> None:
    """A repair whose process is killed before or after the query with this word."""
    script = KILLED.format(word=word, after=after, store=str(store))
    ended = await asyncio.to_thread(subprocess.run, [sys.executable, "-c", script], check=False)
    assert ended.returncode == -9


@pytest.mark.parametrize(
    ("word", "after", "left"),
    [
        ("DEFINE INDEX idx_entity_content_text_ft", True, 5),
        ("REMOVE INDEX IF EXISTS idx_entity_embedding", False, 4),
        ("UPDATE $record", False, 0),
    ],
    ids=["within a build", "between two builds", "between the indexes and the rows"],
)
async def test_a_repair_that_was_killed_goes_on_with_the_rest(
    store: Path, organization: str, earlier: Any, word: str, after: bool, left: int
) -> None:
    with earlier():
        await bulk_save(store, organization, *range(8))
        await half_edit(store, organization, "entry-0", {"name": "changed"})
        before = await everything_in(store, organization)
    await killed_repair(store, word, after=after)

    rest = await repair(store)

    assert (rest.outcome, rest.counted, rest.logs) == ("done", ALL[8 - left :], [])
    assert await behind(store, organization) == []
    assert set((await found_in(store, organization)).values()) == {8}
    after_all = await everything_in(store, organization)
    assert after_all["definitions"] == before["definitions"]
    assert (await repair(store)).outcome == "nothing"


async def test_an_index_that_a_killed_repair_removed_is_defined_again(
    store: Path, organization: str, earlier: Any
) -> None:
    with earlier():
        await bulk_save(store, organization, *range(8))
        before = await everything_in(store, organization)
    await killed_repair(store, "REMOVE INDEX IF EXISTS idx_entity_embedding", after=False)
    async with graph(store, organization) as entries:
        await entries._client.execute_query("REMOVE INDEX idx_entity_embedding ON entity;")

    assert (await repair(store)).counted == ALL[4:]

    assert set((await found_in(store, organization)).values()) == {8}
    assert (await everything_in(store, organization))["definitions"] == before["definitions"]


async def test_what_a_killed_repair_built_is_void_after_going_back(
    store: Path, organization: str, earlier: Any
) -> None:
    with earlier():
        await bulk_save(store, organization, *range(8))
    await killed_repair(store, "REMOVE INDEX IF EXISTS idx_entity_embedding", after=False)
    with earlier():
        await bulk_save(store, organization, *range(8, 12))

    assert (await repair(store)).counted == ALL
    assert set((await found_in(store, organization)).values()) == {12}


# -- Rows


async def behind(store: Path, organization: str) -> list[str]:
    """The entries whose number is not that of their ledger, so that no backup is made."""
    async with graph(store, organization) as entries:
        query: Any = entries._client.execute_query
        rows = await query("SELECT uuid, revision FROM entity ORDER BY uuid;")
        states = await query("SELECT source_id, revision FROM source_states;")
    ledger = {state["source_id"]: state["revision"] for state in states}
    return [row["uuid"] for row in rows if row["revision"] != ledger[row["uuid"]]]


async def half_edit(store: Path, organization: str, item: str, edit: dict[str, Any]) -> None:
    async with graph(store, organization) as entries:
        await entries.update(item, edit)
    async with graph(store, organization) as entries:
        await recall(entries, item)


async def recall(entries: EntityManager, *ids: str) -> None:
    """Save the rows as they were read, which leaves their ledgers alone."""
    for item in ids:
        stamp = usage.MemoryUsageStamp(
            item_kind=usage.MemoryUsageItemKind.GRAPH_ENTITY,
            item_id=item,
            retrieval_count=1,
            citation_count=0,
            last_recalled_at=datetime(2026, 1, 1, tzinfo=UTC),
            last_used_at=None,
        )
        client: Any = entries._client
        await usage._stamp_graph_entity(client, organization_id=client.group_id, stamp=stamp)


def task(name: str, description: str = "first", **fields: Any) -> Entity:
    stamp = {"embedding_metadata": {"provider": "somebody", "model": "one"}}
    fields = {"entity_type": EntityType.TASK, "metadata": stamp, "content": description, **fields}
    vector = entry(0).embedding
    return Entity(id=name, name=name, description=description, embedding=vector, **fields)


async def test_an_edit_that_was_read_back_half_is_finished(
    store: Path, organization: str, earlier: Any, tmp_path: Path
) -> None:
    """The rows are then as they are in a database that never lost anything."""
    old, new = "old" * 200, "new" * 200
    entities = [
        task("task", old),
        task("without a text", content=""),
        task("without a stamp", metadata={}),
        task("with its own text", content="mine"),
        task("without a description", "", content="without a description"),
        task("not described again", content=""),
        task("pattern", entity_type=EntityType.PATTERN),
        task("not recalled"),
        task("not edited"),
    ]
    edits: dict[str, dict[str, Any]] = {
        entity.id: {"description": new} for entity in entities if entity.id != "not edited"
    }
    for renamed in ("without a description", "not described again"):
        edits[renamed] = {"name": "renamed"}

    async def edit(place: Path) -> None:
        async with graph(place, organization) as entries:
            for entity in entities:
                await entries.create_direct(entity, generate_embedding=False)
            query: Any = entries._client.execute_query
            # As no edit leaves it, to see that nobody touches the row.
            await query("UPDATE entity SET summary = 'odd' WHERE uuid = 'not edited';")
            for entity_id, edited in edits.items():
                await entries.update(entity_id, edited)

    async def rows(place: Path) -> dict[str, dict[str, Any]]:
        fields = "uuid, name, summary, description, content, revision, name_embedding"
        async with graph(place, organization) as entries:
            query: Any = entries._client.execute_query
            found = await query(f"SELECT {fields} FROM entity;")
            states = await query("SELECT source_id, revision FROM source_states;")
        assert {row["uuid"]: row["revision"] for row in found} == {
            state["source_id"]: state["revision"] for state in states
        }
        return {row["uuid"]: row for row in found}

    with earlier():
        await edit(store)
        async with graph(store, organization) as entries:
            await recall(entries, *(key for key in edits if key != "not recalled"))
    async with graph(store, organization) as entries:
        half = {key: await entries.get(key) for key in edits}
    assert (half["task"].description, half["task"].content) == (new, old)
    assert half["task"].revision < half["not recalled"].revision

    assert (await repair(store)).outcome == "done"

    whole = tmp_path / "whole"
    await repair(whole)
    mark_graph_schema_dirty(organization)
    await edit(whole)
    expected, found = await rows(whole), await rows(store)
    # Somebody set it, so it isn't taken for the text from before the edit.
    assert expected["with its own text"]["content"] == new
    expected["with its own text"]["content"] = "mine"
    # Nothing would make this one a new vector.
    assert expected["without a stamp"]["name_embedding"] is None
    expected["without a stamp"]["name_embedding"] = entry(0).embedding
    assert found == expected


async def test_a_ledger_that_was_read_back_half_gets_the_number_of_its_row(
    store: Path, organization: str, earlier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A link or a published memory writes the ledgers of its sources twice, and the
    next one that names the same source saves its ledger as it was read."""
    monkeypatch.setattr(
        content_client.settings, "surreal_url", f"surrealkv://{store}", raising=False
    )

    @asynccontextmanager
    async def opened() -> AsyncGenerator[tuple[Any, EntityManager]]:
        client = await content_client.get_shared_surreal_content_client()
        try:
            await bootstrap_content_schema(client)
            async with graph(store, organization) as entries:
                yield client, entries
        finally:
            await content_client.close_shared_surreal_content_client()

    async def link(entries: EntityManager, source: str, target: str) -> None:
        client: Any = entries._client
        ends = [
            await load_entity_link_snapshot(client, end, group_id=organization)
            for end in (source, target)
        ]
        assert ends[0] and ends[1]
        await add_entity_links_if_revision(
            client,
            group_id=organization,
            source=ends[0],
            targets=[ends[1]],
            expected_revision=1,
            relationships=[
                Relationship(
                    id=f"{source}-{target}",
                    source_id=source,
                    target_id=target,
                    relationship_type=RelationshipType.RELATED_TO,
                )
            ],
        )

    async def publish(source: str, memory_id: str) -> None:
        memories = [
            await get_raw_memory(organization_id=organization, memory_id=key)
            for key in (memory_id, source)
        ]
        assert memories[0] and memories[1]
        await save_raw_memory(
            memories[0],
            embedding_provider=None,
            expected_revision=memories[0].revision,
            source_observations=[memories[1]],
        )

    async def numbers() -> list[dict[str, int]]:
        async with opened() as (content, entries):
            found = []
            for client, table in ((content, "raw_captures"), (entries._client, "entity")):
                query: Any = client.execute_query
                for asked in (
                    f"SELECT uuid, revision FROM {table};",
                    "SELECT source_id AS uuid, revision FROM source_states;",
                ):
                    found.append({row["uuid"]: row["revision"] for row in await query(asked)})
        return found

    with earlier():
        async with opened() as (_, entries):
            await entries.create_direct_bulk([entry(number) for number in range(3)])
            await link(entries, "entry-0", "entry-1")
            first, second = [
                await remember_raw_memory(
                    organization_id=organization,
                    principal_id="me",
                    source_id=text,
                    raw_content=text,
                    embedding_provider=None,
                )
                for text in ("first", "second")
            ]
            await publish(first.id, first.id)
        async with opened() as (_, entries):
            await link(entries, "entry-2", "entry-0")
            await publish(first.id, second.id)
    memories, their_ledger, rows, ledger = await numbers()
    assert (memories[first.id], their_ledger[first.id]) == (2, 1)
    assert (rows["entry-0"], ledger["entry-0"]) == (2, 1)

    assert (await repair(store)).outcome == "done"

    assert await numbers() == [memories, memories, rows, rows]


async def test_a_ledger_of_another_organization_says_nothing_about_a_row(
    store: Path, organization: str, earlier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        content_client.settings, "surreal_url", f"surrealkv://{store}", raising=False
    )

    async def asked(query: str) -> Any:
        client = await content_client.get_shared_surreal_content_client()
        try:
            await bootstrap_content_schema(client)
            return await client.execute_query(query)
        finally:
            await content_client.close_shared_surreal_content_client()

    numbers = "SELECT organization_id, revision FROM source_states ORDER BY revision;"
    with earlier():
        await remember_raw_memory(
            organization_id=organization,
            principal_id="me",
            source_id="mine",
            raw_content="mine",
            embedding_provider=None,
        )
        # A number sorts before every other record ID, and an object after them.
        for record, other in (("0", "another"), ("{ last: true }", "third")):
            await asked(
                f"CREATE source_states:{record} CONTENT object::from_entries(array::concat("
                "object::entries((SELECT * OMIT id FROM ONLY source_states LIMIT 1)),"
                f" [['organization_id', '{other}'], ['revision', 0]]));"
            )
        before = await asked(numbers)
    assert [row["revision"] for row in before] == [0, 0, 1]

    assert (await repair(store)).outcome == "done"

    assert await asked(numbers) == before
    assert await asked("SELECT VALUE revision FROM raw_captures;") == [1]


def test_the_command_can_be_pasted_whatever_the_folder_and_the_address(tmp_path: Path) -> None:
    folder = tmp_path / "Ada's data"
    command = rebuild_command(folder).replace("sibyld db rebuild-search", "/usr/bin/env")

    seen = subprocess.run(
        ["/bin/sh", "-c", command],
        env={"SIBYL_SURREAL_URL": f"surrealkv://{folder}"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()

    assert {"SIBYL_SURREAL_URL=", f"SIBYL_SURREAL_DATA_DIR={folder}"} <= set(seen)


@pytest.mark.parametrize(("up_to", "outcome"), [(2, "done"), (1, "waits")])
async def test_a_backup_works_again_after_an_edit_that_was_read_back_half(
    store: Path,
    organization: str,
    earlier: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    up_to: int,
    outcome: str,
) -> None:
    """The stamp of a recall saves the row as it was read, and leaves its ledger alone."""

    @asynccontextmanager
    async def runtime(place: Path) -> AsyncGenerator[None]:
        # A process remembers whose schema is ready, whichever database it saw.
        mark_graph_schema_dirty(organization)
        async with graph(place, organization) as entries:
            client: Any = entries._client
            links = RelationshipManager(client, group_id=organization)
            opened = GraphRuntime(client=client, entity_manager=entries, relationship_manager=links)

            async def get(_group_id: str) -> GraphRuntime:
                return opened

            monkeypatch.setattr(admin, "get_graph_runtime", get)
            yield

    async def back_up() -> Any:
        async with runtime(store):
            return await admin.create_backup(organization_id=organization)

    with earlier():
        async with graph(store, organization) as entries:
            await entries.create_direct_bulk([entry(0), entry(1)])
            await entries.update("entry-0", {"content": "changed"})
        async with graph(store, organization) as entries:
            await recall(entries, "entry-0")
    assert "revision does not match" in (await back_up()).message

    assert (await repair(store, up_to)).outcome == outcome

    backup = await back_up()
    assert backup.success, backup.message
    async with runtime(tmp_path / "new"):
        restored = await admin.restore_backup(backup.backup_data, organization_id=organization)
        assert restored.success
    there = await everything_in(tmp_path / "new", organization)
    assert {row["uuid"]: (row["content"], row["revision"]) for row in there["entity"]} == {
        "entry-0": ("changed", 2),
        "entry-1": ("wordb everywhere", 1),
    }


async def test_what_was_deleted_hidden_or_purged_stays_away(
    store: Path, organization: str, earlier: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_graph(*_: object, **__: object) -> None:
        raise RuntimeError("off")

    monkeypatch.setattr(memory_lifecycle, "get_surreal_graph_runtime", no_graph)
    monkeypatch.setattr(
        content_client.settings, "surreal_url", f"surrealkv://{store}", raising=False
    )

    @asynccontextmanager
    async def content() -> AsyncGenerator[Any]:
        client = await content_client.get_shared_surreal_content_client()
        try:
            await bootstrap_content_schema(client)
            yield client
        finally:
            await content_client.close_shared_surreal_content_client()

    async def correct(memory_id: str, action: str, **values: str) -> None:
        result = await apply_memory_correction(
            organization_id=organization,
            source_id=memory_id,
            principal_id="me",
            action=action,
            **values,
        )
        assert result.applied

    with earlier():
        async with content(), graph(store, organization) as entries:
            await entries.create_direct_bulk([entry(number, "first") for number in range(3)])
            memories = {
                action: await remember_raw_memory(
                    organization_id=organization,
                    principal_id="me",
                    source_id=action,
                    raw_content=f"{action} first",
                    embedding_provider=None,
                )
                for action in ("hide", "redact", "delete", "purge", "keep")
            }
            for number in range(3):
                await entries.update(f"entry-{number}", {"content": "second"})
            for memory in memories.values():
                await correct(memory.id, "revise", revised_content="second")
        async with content() as client, graph(store, organization) as entries:
            await entries.delete("entry-1")
            for action in ("hide", "redact", "delete"):
                await correct(memories[action].id, action)
            purged = memories["purge"].id
            await client.execute_query("DELETE raw_captures WHERE uuid = $id;", id=purged)

    assert (await repair(store)).outcome == "done"

    async with content(), graph(store, organization) as entries:
        query = entries._client.execute_query
        left = await query("SELECT VALUE uuid FROM entity ORDER BY uuid;")
        found: Any = await query("SELECT VALUE uuid FROM entity WHERE content @@ 'second';")
        recalled = {}
        for action, memory in memories.items():
            stored = await get_raw_memory(organization_id=organization, memory_id=memory.id)
            recalled[action] = stored and raw_memory_recallable(stored)

    assert left == sorted(found) == ["entry-0", "entry-2"]
    assert recalled == {
        "hide": False,
        "redact": False,
        "delete": False,
        "purge": None,
        "keep": True,
    }
