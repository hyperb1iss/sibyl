"""File-backed embedded stores run every client through one engine.

Two engines opened on one SurrealKV path in one process each keep a private
index over the same log files, so each reads the other's bytes back as corrupt
values ("Invalid revision `N` for type `Value`") and neither sees the other's
writes. The embedded daemon opens separate auth, content, and graph clients on
one data directory, which is how a fresh signup followed by /auth/me failed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import pytest

from sibyl_core.backends.surreal import dedicated_client as dedicated_client_module
from sibyl_core.backends.surreal.dedicated_client import DedicatedSurrealClient
from sibyl_core.backends.surreal.schema import EMBEDDING_DIM
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.pytest_stores import ask
from sibyl_core.services.graph import EntityManager, SurrealGraphClient
from sibyl_core.services.graph_runtime import prepare_graph_schema

pytest.importorskip("surrealdb")

# Past SurrealKV's inline-value threshold, so reads go through the log offsets
# that a second engine on the same files corrupts.
_PAD = "x" * 300


def _client(url: str, namespace: str, database: str = "db") -> DedicatedSurrealClient:
    return DedicatedSurrealClient(url=url, namespace=namespace, database=database)


@asynccontextmanager
async def _closed_after(client: Any) -> AsyncGenerator[Any]:
    try:
        yield client
    finally:
        await client.close()


@pytest.fixture(autouse=True)
def no_leaked_engines():
    yield
    assert dedicated_client_module._shared_embedded_engines == {}


async def test_clients_in_different_namespaces_read_back_what_they_wrote(tmp_path) -> None:
    url = f"surrealkv://{tmp_path / 'store'}"
    auth = _client(url, "sibyl_auth", "auth")
    content = _client(url, "sibyl_content", "content")
    try:
        # The order the daemon writes in: content bootstraps, auth signs a
        # user up, content persists telemetry, auth opens a session.
        await content.execute_query("DEFINE TABLE users; CREATE settings SET pad = $pad;", pad=_PAD)
        await auth.execute_query("CREATE users:nova SET name = 'Nova', bio = $pad;", pad=_PAD)
        await content.execute_query("CREATE telemetry SET pad = $pad;", pad=_PAD)
        await auth.execute_query("CREATE sessions:one SET token = $pad;", pad=_PAD)

        assert await auth.execute_query("SELECT VALUE name FROM users;") == ["Nova"]
        assert await auth.execute_query("SELECT VALUE string::len(token) FROM sessions;") == [300]
        assert await content.execute_query("SELECT VALUE string::len(pad) FROM telemetry;") == [300]
        # Namespaces stay separate on the shared engine.
        assert await content.execute_query("SELECT VALUE name FROM users;") == []
    finally:
        await asyncio.gather(auth.close(), content.close())


async def test_a_second_client_sees_the_first_clients_writes(tmp_path) -> None:
    url = f"surrealkv://{tmp_path / 'store'}"
    shared = _client(url, "sibyl_auth", "auth")
    # A short-lived client on the same namespace, as a readiness probe builds.
    probe = _client(url, "sibyl_auth", "auth")
    try:
        # Both are open before the write, so a private engine behind the probe
        # would hold a snapshot that never learns about it.
        await asyncio.gather(
            shared.execute_query("RETURN true;"), probe.execute_query("RETURN true;")
        )
        await shared.execute_query("CREATE users:nova SET name = 'Nova', bio = $pad;", pad=_PAD)
        assert await probe.execute_query("SELECT VALUE name FROM users;") == ["Nova"]
        await probe.close()
        # Closing one client leaves the engine open for the others.
        assert await shared.execute_query("SELECT VALUE name FROM users;") == ["Nova"]
    finally:
        await asyncio.gather(shared.close(), probe.close())


async def test_the_store_reopens_with_its_data_after_every_client_closes(tmp_path) -> None:
    url = f"surrealkv://{tmp_path / 'store'}"
    writer = _client(url, "sibyl_auth", "auth")
    await writer.execute_query("CREATE users:nova SET name = 'Nova', bio = $pad;", pad=_PAD)
    await writer.close()
    assert dedicated_client_module._shared_embedded_engines == {}

    # A different spelling of the same directory still maps to one engine.
    reader = _client(f"surrealkv://{tmp_path / 'store'}/", "sibyl_auth", "auth")
    other = _client(url, "sibyl_content", "content")
    try:
        assert await reader.execute_query("SELECT VALUE name FROM users;") == ["Nova"]
        await other.execute_query("RETURN true;")
        assert len(dedicated_client_module._shared_embedded_engines) == 1
    finally:
        await asyncio.gather(reader.close(), other.close())


@pytest.mark.parametrize("scheme", ["surrealkv", "surrealkv+versioned", "file"])
async def test_an_edit_is_whole_after_the_store_opens_again(tmp_path, scheme) -> None:
    """An edit writes its row twice, and an event upserts another row in between."""
    store = {"group_id": str(uuid4()), "url": f"{scheme}://{tmp_path / 'store'}"}
    vector = [1.0, *[0.0] * (EMBEDDING_DIM - 1)]
    entry = Entity(
        id="entry", entity_type=EntityType.PATTERN, name="Entry", content="old", embedding=vector
    )
    async with _closed_after(SurrealGraphClient(**store)) as client:
        await prepare_graph_schema(client)
        manager = EntityManager(client, group_id=client.group_id)
        await manager.create_direct(entry, generate_embedding=False)
        for text in ("newer", "newest"):
            await manager.update("entry", {"content": text})

    async with _closed_after(SurrealGraphClient(**store)) as client:
        [row] = await client.execute_query("SELECT * FROM entity;")

    assert (row["content"], row["revision"], row.get("name_embedding")) == ("newest", 3, None)


async def test_a_store_that_was_opened_without_versions_is_read_whole(tmp_path) -> None:
    """As Sibyl did up to 1.9.0. Both writes are in the files, so none is lost."""
    from surrealdb import AsyncSurreal

    store = tmp_path / "store"
    async with AsyncSurreal(f"surrealkv://{store}") as earlier:
        await earlier.use("sibyl_auth", "auth")
        await ask(earlier, "CREATE users:nova SET name = 'old', bio = 'old';")
        await ask(
            earlier,
            "BEGIN; UPDATE users:nova SET name = 'new'; UPSERT log:one SET n += 1; "
            "UPDATE users:nova SET bio = 'new'; COMMIT;",
        )

    async with _closed_after(_client(f"surrealkv://{store}", "sibyl_auth", "auth")) as client:
        [row] = await client.execute_query("SELECT name, bio FROM users;")

    assert row == {"name": "new", "bio": "new"}


async def test_statement_results_exclude_the_namespace_scope(tmp_path) -> None:
    url = f"surrealkv://{tmp_path / 'store'}"
    client = _client(url, "sibyl_auth", "auth")
    try:
        results = await client.execute_query_batch("RETURN 1; RETURN 2;")
        assert results == [1, 2]
        raw = await client.execute_query_raw("RETURN session::ns();")
        assert isinstance(raw, dict)
        assert [statement["result"] for statement in raw["result"]] == ["sibyl_auth"]
        # A transaction answers with its one write. Newer engines answer to its
        # BEGIN and COMMIT too, with nothing.
        answers = await client.execute_query_batch(
            "BEGIN; CREATE users:one SET name = 'Nova'; COMMIT;"
        )
        assert [record["name"] for answer in answers for record in answer or ()] == ["Nova"]
    finally:
        await client.close()


async def test_namespaces_stay_isolated_under_concurrent_mixed_traffic(tmp_path) -> None:
    """The multi-tenant guarantee: on one shared engine, no row crosses namespaces.

    Every row records the namespace its writer believed it was in. Writers run
    single statements, multi-statement batches, and transactions concurrently,
    with sleeps inside so the executions interleave on the engine. Each read
    must see only its own namespace, and a fresh engine must find each
    namespace holding exactly the rows its writer was told succeeded.
    """
    url = f"surrealkv://{tmp_path / 'store'}"
    namespaces = [f"org_{index:02d}" for index in range(6)] + ["sibyl_auth", "sibyl_content"]
    clients = {namespace: _client(url, namespace, "graph") for namespace in namespaces}
    rounds = 20

    async def tenant(namespace: str, client: DedicatedSurrealClient) -> int:
        written = 0
        for step in range(rounds):
            tag = f"{namespace}:{step}"
            await client.execute_query(
                "CREATE probe SET ns = $ns, tag = $tag, pad = $pad;",
                ns=namespace,
                tag=tag,
                pad=_PAD,
            )
            seen = await client.execute_query("SELECT VALUE ns FROM probe;")
            assert set(seen) == {namespace}
            batch = await client.execute_query_batch(
                "CREATE probe SET ns = $ns, tag = $tag, pad = $pad;"
                " RETURN sleep(2ms);"
                " RETURN [session::ns(), session::db()];"
                " SELECT VALUE ns FROM probe WHERE tag = $tag;",
                ns=namespace,
                tag=tag,
                pad=_PAD,
            )
            assert len(batch) == 4
            assert batch[2] == [namespace, "graph"]
            assert batch[3] == [namespace, namespace]
            committed = await client.execute_query_batch(
                "BEGIN;"
                " CREATE probe SET ns = $ns, tag = $tag, phase = 'tx1';"
                " LET $pause = sleep(1ms);"
                " CREATE probe SET ns = $ns, tag = $tag, phase = 'tx2';"
                " COMMIT;",
                ns=namespace,
                tag=tag,
            )
            assert [row["ns"] for answer in committed for row in answer or ()] == [namespace] * 2
            written += 4
        return written

    try:
        written = await asyncio.gather(
            *(tenant(namespace, client) for namespace, client in clients.items())
        )
    finally:
        await asyncio.gather(*(client.close() for client in clients.values()))
    assert dedicated_client_module._shared_embedded_engines == {}

    from surrealdb import AsyncSurreal

    reader = AsyncSurreal(url)
    await reader.connect()
    try:
        for namespace, expected in zip(clients, written, strict=True):
            await reader.use(namespace, "graph")
            rows = await ask(reader, "SELECT ns, count() AS n FROM probe GROUP BY ns;")
            assert rows == [{"ns": namespace, "n": expected}]
    finally:
        await reader.close()


async def test_same_namespace_writers_survive_commit_conflicts(monkeypatch, tmp_path) -> None:
    """Writers racing on one record retry the engine's conflict instead of failing.

    The embedded engine words a lost commit race differently from a server
    ("read or write conflict"), and the retry used to miss it, so the losing
    write surfaced as an InternalError.
    """
    retries = 0
    retry_delay = dedicated_client_module._transaction_conflict_retry_delay

    def counted_delay(retry_count: int) -> float:
        nonlocal retries
        retries += 1
        return retry_delay(retry_count)

    monkeypatch.setattr(dedicated_client_module, "_transaction_conflict_retry_delay", counted_delay)
    url = f"surrealkv://{tmp_path / 'store'}"
    writers = [_client(url, "org_shared", "graph") for _ in range(4)]
    rounds = 60
    attempts = 0

    async def write(worker: int, offset: int) -> None:
        for step in range(offset, offset + rounds):
            await writers[worker].execute_query(
                "BEGIN; CREATE probe SET worker = $worker, step = $step;"
                " UPSERT counter:hot SET n += 1; COMMIT;",
                worker=worker,
                step=step,
            )

    try:
        # Conflicts are a race, so keep writing until one has been retried.
        while retries == 0 and attempts < 10:
            await asyncio.gather(
                *(write(worker, attempts * rounds) for worker in range(len(writers)))
            )
            attempts += 1
        assert retries > 0, "no commit conflict occurred to exercise the retry"
        rows = await writers[0].execute_query(
            "SELECT worker, step, count() AS n FROM probe GROUP BY worker, step;"
        )
        # Every write landed exactly once: none surfaced, none was doubled.
        # counter:hot.n is not asserted: the engine loses concurrent increments (strict xfail below).
        assert len(rows) == len(writers) * rounds * attempts
        assert {row["n"] for row in rows} == {1}
    finally:
        await asyncio.gather(*(writer.close() for writer in writers))


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason=(
        "The engine the surrealdb Python SDK embeds (surrealdb-core 2.3) misses "
        "write-write conflicts, so concurrent read-modify-writes on one record "
        "lose increments that reported success. If an SDK bump makes this pass, "
        "revisit the one-connection clamp in DedicatedSurrealClient."
    ),
)
@pytest.mark.parametrize("store", ["surrealkv", "memory"])
async def test_embedded_engine_keeps_every_concurrent_increment(tmp_path, store) -> None:
    from surrealdb import AsyncSurreal

    url = f"surrealkv://{tmp_path / 'store'}" if store == "surrealkv" else "memory://"
    engine = AsyncSurreal(url)
    await engine.connect()
    await engine.use("probe", "probe")
    try:
        await ask(engine, "CREATE counter:c SET n = 0;")
        reported = 0

        async def increment() -> None:
            nonlocal reported
            for _ in range(200):
                response = await engine.query_raw("UPSERT counter:c SET n += 1;")
                if response["result"][0]["status"] == "OK":
                    reported += 1

        # The first round that loses an increment fails the assertion and ends
        # the test, so extra rounds cost nothing while the engine is broken.
        # They keep a lucky run with no loss (seen in up to 3 of 5 rounds on
        # memory:// under heavy contention) from passing as a fixed engine.
        # raises=AssertionError keeps an unrelated SDK error from posing as
        # the expected failure.
        for _ in range(20):
            await asyncio.gather(*(increment() for _ in range(4)))
            stored = await ask(engine, "SELECT VALUE n FROM ONLY counter:c;")
            assert stored == reported, f"{reported - stored} increments reported OK were lost"
    finally:
        await engine.close()


@pytest.mark.parametrize(
    "url",
    ["memory://", "mem://", "surrealkv://{dir}", "surrealkv+versioned://{dir}", "file://{dir}"],
)
@pytest.mark.parametrize("pool_size", [None, 1, 4, 64])
async def test_embedded_clients_hold_one_connection_however_configured(
    monkeypatch, tmp_path, url, pool_size
) -> None:
    """The single-connection clamp the lost-update fences depend on."""
    _install_counting_surreal(monkeypatch)
    in_flight = 0
    peak = 0
    import surrealdb

    original_query_raw = surrealdb.AsyncSurreal.query_raw

    async def tracked_query_raw(self, query: str, params: object | None = None):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        try:
            await asyncio.sleep(0.01)
            return await original_query_raw(self, query, params)
        finally:
            in_flight -= 1

    monkeypatch.setattr(surrealdb.AsyncSurreal, "query_raw", tracked_query_raw)
    client = DedicatedSurrealClient(
        url=url.format(dir=tmp_path / "store"),
        namespace="org_clamp",
        database="graph",
        pool_size=pool_size,
    )
    try:
        assert client.pool_size == 1
        await asyncio.gather(*(client.execute_query("RETURN 1") for _ in range(8)))
        assert peak == 1, "an embedded client ran two queries at once"
    finally:
        await client.close()


async def test_configured_pool_sizes_never_widen_embedded_clients(monkeypatch, tmp_path) -> None:
    from sibyl_core.config import core_config
    from sibyl_core.services import content_client, graph_client

    monkeypatch.setattr(core_config, "surreal_url", f"surrealkv://{tmp_path / 'store'}")
    for field in (
        "surreal_pool_size",
        "surreal_auth_pool_size",
        "surreal_content_pool_size",
        "surreal_graph_pool_size",
    ):
        monkeypatch.setattr(core_config, field, 16)

    assert content_client.build_surreal_content_client().pool_size == 1
    assert graph_client._new_graph_client("org_clamp").pool_size == 1


def _install_counting_surreal(monkeypatch) -> list[Any]:
    engines: list[Any] = []

    class FakeAsyncSurreal:
        def __init__(self, url: str, **_options: object) -> None:
            self.url = url
            self.connects = 0
            self.closed = False
            self.used: list[tuple[str, str]] = []
            self.queries: list[str] = []
            engines.append(self)

        async def connect(self) -> None:
            self.connects += 1
            await asyncio.sleep(0)

        async def use(self, namespace: str, database: str) -> None:
            self.used.append((namespace, database))

        async def query_raw(self, query: str, params: object | None = None) -> dict[str, Any]:
            self.queries.append(query)
            statements = [part for part in query.split(";") if part.strip()]
            return {
                "result": [{"status": "OK", "result": None}]
                + [{"status": "OK", "result": [part.strip()]} for part in statements[1:]]
            }

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    return engines


async def test_concurrent_clients_open_one_engine_per_path(monkeypatch, tmp_path) -> None:
    engines = _install_counting_surreal(monkeypatch)
    url = f"surrealkv://{tmp_path / 'store'}"
    clients = [_client(url, f"org_{index}") for index in range(5)]
    try:
        results = await asyncio.gather(
            *(client.execute_query("SELECT * FROM entity") for client in clients)
        )
        assert results == [["SELECT * FROM entity"]] * 5
        assert len(engines) == 1
        engine = engines[0]
        assert engine.connects == 1
        # The engine's own session never selects a namespace; every query
        # carries its client's scope instead.
        assert engine.used == []
        assert sorted(query.split(";")[0] for query in engine.queries if "entity" in query) == [
            f"USE NS `org_{index}` DB `db`" for index in range(5)
        ]
    finally:
        await asyncio.gather(*(client.close() for client in clients))
    assert engines[0].closed


async def test_a_cancelled_last_close_still_finishes_before_a_reopen(monkeypatch, tmp_path) -> None:
    engines = _install_counting_surreal(monkeypatch)
    import surrealdb

    closing_started = asyncio.Event()
    finish_close = asyncio.Event()

    async def slow_close(self) -> None:
        closing_started.set()
        await finish_close.wait()
        self.closed = True

    monkeypatch.setattr(surrealdb.AsyncSurreal, "close", slow_close)
    url = f"surrealkv://{tmp_path / 'store'}"
    first = _client(url, "sibyl_auth")
    await first.execute_query("RETURN 1")
    releasing = asyncio.create_task(first.close())
    await closing_started.wait()
    releasing.cancel()
    await asyncio.sleep(0)

    second = _client(url, "sibyl_content")
    reopening = asyncio.create_task(second.execute_query("RETURN 2"))
    await asyncio.sleep(0.05)
    # The old engine is still closing, so the new lease waits instead of
    # opening a second engine beside it.
    assert len(engines) == 1
    assert not reopening.done()

    finish_close.set()
    with pytest.raises(asyncio.CancelledError):
        await releasing
    assert await reopening == ["RETURN 2"]
    assert len(engines) == 2
    assert engines[0].closed
    await second.close()


async def test_a_cancelled_client_close_still_releases_its_lease(monkeypatch, tmp_path) -> None:
    engines = _install_counting_surreal(monkeypatch)
    client = _client(f"surrealkv://{tmp_path / 'store'}", "sibyl_auth")
    await client.execute_query("RETURN 1")
    closing = asyncio.create_task(client.close())
    # Let close() schedule the per-connection closes, then cancel it before
    # they get to run.
    await asyncio.sleep(0)
    closing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await closing
    assert engines[0].closed
    assert dedicated_client_module._shared_embedded_engines == {}


async def test_memory_urls_keep_one_store_per_connection(monkeypatch) -> None:
    engines = _install_counting_surreal(monkeypatch)
    first = _client("memory://", "one")
    second = _client("memory://", "two")
    try:
        await first.execute_query("RETURN 1")
        await second.execute_query("RETURN 2")
        assert len(engines) == 2
        assert [engine.used for engine in engines] == [[("one", "db")], [("two", "db")]]
    finally:
        await asyncio.gather(first.close(), second.close())


@pytest.mark.parametrize("url", ["memory://", "surrealkv://{dir}"])
async def test_the_engine_keeps_a_nul_it_cannot_return(tmp_path, url) -> None:
    # The API refuses such text because of this. When the last read here stops
    # failing, the refusal in sibyl.api.stored_text can go.
    client = _client(url.format(dir=tmp_path / "store"), "one")
    try:
        await client.execute_query(
            "CREATE note:one SET value = $value RETURN NONE;", value="a\x00b"
        )
        encoded = "RETURN encoding::base64::encode(<bytes>(SELECT VALUE value FROM ONLY note:one));"
        assert await client.execute_query(encoded) == "YQBi"
        with pytest.raises(RuntimeError, match="null byte"):
            await client.execute_query("SELECT * FROM note;")
    finally:
        await client.close()


async def test_a_failed_open_releases_its_lease(monkeypatch, tmp_path) -> None:
    engines = _install_counting_surreal(monkeypatch)
    import surrealdb

    async def refuse(self) -> None:
        raise OSError("store is unreadable")

    monkeypatch.setattr(surrealdb.AsyncSurreal, "connect", refuse)
    client = _client(f"surrealkv://{tmp_path / 'store'}", "sibyl_auth")
    # Surfaced as a redacted connect error: the SDK message quotes a piece of
    # the store path ("store"), so only the class survives.
    with pytest.raises(OSError, match=r"failed \(OSError\)"):
        await client.execute_query("RETURN 1")
    await client.close()
    assert [engine.closed for engine in engines] == [True]


def test_namespace_identifiers_are_escaped() -> None:
    assert dedicated_client_module._surreal_ident("org_ab12") == "`org_ab12`"
    assert dedicated_client_module._surreal_ident("we`ird") == "`we\\`ird`"
