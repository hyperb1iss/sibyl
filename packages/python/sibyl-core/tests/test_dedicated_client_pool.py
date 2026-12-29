from __future__ import annotations

import asyncio
import time
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from surrealdb.connections.async_ws import AsyncWsSurrealConnection
from surrealdb.data import cbor as sdk_cbor
from surrealdb.data.types.duration import Duration
from surrealdb.errors import UnexpectedResponseError

from sibyl_core.backends.surreal import dedicated_client as dedicated_client_module
from sibyl_core.backends.surreal.dedicated_client import DedicatedSurrealClient, PoolHealth


class _ConcurrencyTracker:
    def __init__(self) -> None:
        self.in_flight = 0
        self.peak = 0
        self.release = asyncio.Event()


def _install_overlap_surreal(monkeypatch, tracker: _ConcurrencyTracker) -> list[Any]:
    clients: list[Any] = []

    class FakeAsyncSurreal:
        def __init__(self, url: str, **_options: object) -> None:
            self.url = url
            self.closed = False
            clients.append(self)

        async def signin(self, credentials: dict[str, str]) -> None:
            self.credentials = credentials

        async def use(self, namespace: str, database: str) -> None:
            self.namespace = namespace
            self.database = database

        async def query_raw(self, query: str, params: object | None = None) -> dict[str, object]:
            tracker.in_flight += 1
            tracker.peak = max(tracker.peak, tracker.in_flight)
            try:
                await tracker.release.wait()
                return {"result": [{"status": "OK", "result": [{"ok": "yes"}]}]}
            finally:
                tracker.in_flight -= 1

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    return clients


def _install_live_surreal(monkeypatch) -> list[Any]:
    clients: list[Any] = []

    class FakeAsyncSurreal:
        def __init__(self, url: str, **_options: object) -> None:
            self.url = url
            self.closed = False
            self.killed: object | None = None
            self.live_args: tuple[str, bool] | None = None
            clients.append(self)

        async def signin(self, credentials: dict[str, str]) -> None:
            self.credentials = credentials

        async def use(self, namespace: str, database: str) -> None:
            self.namespace = namespace
            self.database = database

        async def live(self, table: str, *, diff: bool = False) -> str:
            self.live_args = (table, diff)
            return "live-query-id"

        async def subscribe_live(self, query_uuid: object):
            async def notifications():
                yield {
                    "uuid": "raw-a",
                    "organization_id": "org-1",
                    "query_uuid": query_uuid,
                }

            return notifications()

        async def kill(self, query_uuid: object) -> None:
            self.killed = query_uuid

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    return clients


@pytest.mark.asyncio
async def test_two_reads_on_one_client_overlap_in_flight(monkeypatch) -> None:
    tracker = _ConcurrencyTracker()
    clients = _install_overlap_surreal(monkeypatch, tracker)

    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_overlap",
        database="graph",
        pool_size=4,
    )

    first = asyncio.create_task(client.execute_query("SELECT * FROM entity;"))
    second = asyncio.create_task(client.execute_query("SELECT * FROM entity;"))

    async def _both_in_flight() -> bool:
        return tracker.in_flight >= 2

    for _ in range(200):
        if await _both_in_flight():
            break
        await asyncio.sleep(0.005)

    assert tracker.in_flight >= 2, "two queries on one client must be in flight at once"

    tracker.release.set()
    results = await asyncio.gather(first, second)

    assert tracker.peak >= 2
    assert results == [[{"ok": "yes"}], [{"ok": "yes"}]]
    assert len(clients) >= 2


@pytest.mark.asyncio
async def test_embedded_url_collapses_to_single_connection(monkeypatch) -> None:
    tracker = _ConcurrencyTracker()
    tracker.release.set()
    clients = _install_overlap_surreal(monkeypatch, tracker)

    client = DedicatedSurrealClient(
        url="memory://",
        namespace="sibyl_content",
        database="content",
    )

    await asyncio.gather(*(client.execute_query("SELECT * FROM crawl_sources;") for _ in range(6)))

    assert len(clients) == 1


@pytest.mark.asyncio
async def test_live_table_subscribes_kills_and_closes_connection(monkeypatch) -> None:
    clients = _install_live_surreal(monkeypatch)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="sibyl_content",
        database="content",
    )

    async with client.live_table("raw_captures", diff=True) as notifications:
        seen = [notification async for notification in notifications]

    assert seen == [
        {
            "uuid": "raw-a",
            "organization_id": "org-1",
            "query_uuid": "live-query-id",
        }
    ]
    assert len(clients) == 1
    assert clients[0].live_args == ("raw_captures", True)
    assert clients[0].killed == "live-query-id"
    assert clients[0].closed is True


@pytest.mark.asyncio
async def test_live_table_rejects_non_websocket_urls() -> None:
    client = DedicatedSurrealClient(
        url="memory://",
        namespace="sibyl_content",
        database="content",
    )

    with pytest.raises(RuntimeError, match="WebSocket URL"):
        async with client.live_table("raw_captures"):
            pass


@pytest.mark.asyncio
async def test_close_closes_every_pooled_connection(monkeypatch) -> None:
    tracker = _ConcurrencyTracker()
    clients = _install_overlap_surreal(monkeypatch, tracker)

    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_close",
        database="graph",
        pool_size=3,
    )

    # Three queries in flight at once open all three slots.
    reads = [asyncio.create_task(client.execute_query("SELECT * FROM entity;")) for _ in range(3)]
    for _ in range(200):
        if tracker.in_flight >= 3:
            break
        await asyncio.sleep(0.005)
    tracker.release.set()
    await asyncio.gather(*reads)
    assert len(clients) == 3

    await client.close()

    assert all(fake.closed for fake in clients)


@pytest.mark.asyncio
async def test_close_waits_for_in_flight_query(monkeypatch) -> None:
    tracker = _ConcurrencyTracker()
    clients = _install_overlap_surreal(monkeypatch, tracker)

    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_close_race",
        database="graph",
        pool_size=3,
    )

    query = asyncio.create_task(client.execute_query("SELECT * FROM entity;"))
    for _ in range(200):
        if tracker.in_flight >= 1:
            break
        await asyncio.sleep(0.005)
    assert tracker.in_flight >= 1

    # close() must not finish, nor close the busy connection, while a query runs.
    close_task = asyncio.create_task(client.close())
    await asyncio.sleep(0.02)
    assert not close_task.done(), "close() must wait for the in-flight query"
    assert not any(fake.closed for fake in clients), "no socket closed mid-query"

    tracker.release.set()
    await query
    await close_task
    assert all(fake.closed for fake in clients)


@pytest.mark.asyncio
async def test_close_cancelled_while_draining_keeps_every_connection(monkeypatch) -> None:
    tracker = _ConcurrencyTracker()
    clients = _install_overlap_surreal(monkeypatch, tracker)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_close_cancel",
        database="graph",
        pool_size=3,
    )

    query = asyncio.create_task(client.execute_query("SELECT * FROM entity;"))
    for _ in range(200):
        if tracker.in_flight >= 1:
            break
        await asyncio.sleep(0.005)
    assert tracker.in_flight >= 1

    # close() drains the idle slots, then waits on the busy one; cancel it there.
    close_task = asyncio.create_task(client.close())
    await asyncio.sleep(0.02)
    close_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await close_task

    tracker.release.set()
    await query
    # The slots a cancelled drain had taken are back, so a later close
    # still finds all three instead of waiting forever for the missing ones.
    await asyncio.wait_for(client.close(), timeout=1)
    assert all(fake.closed for fake in clients)


@pytest.mark.asyncio
async def test_warm_pool_cancelled_while_draining_keeps_every_connection(monkeypatch) -> None:
    tracker = _ConcurrencyTracker()
    clients = _install_overlap_surreal(monkeypatch, tracker)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_warm_cancel",
        database="graph",
        pool_size=3,
    )

    query = asyncio.create_task(client.execute_query("SELECT * FROM entity;"))
    for _ in range(200):
        if tracker.in_flight >= 1:
            break
        await asyncio.sleep(0.005)
    assert tracker.in_flight >= 1

    # warm_pool() drains the idle slots, then waits on the busy one; cancel it there.
    warming = asyncio.create_task(client.warm_pool())
    await asyncio.sleep(0.02)
    warming.cancel()
    with pytest.raises(asyncio.CancelledError):
        await warming

    tracker.release.set()
    await query
    # The slots the cancelled drain had taken are back, so close() still
    # finds all three instead of waiting forever for the missing ones.
    await asyncio.wait_for(client.close(), timeout=1)
    assert all(fake.closed for fake in clients)


@pytest.mark.asyncio
async def test_cancelled_handshake_closes_the_half_open_client(monkeypatch) -> None:
    opened: list[Any] = []
    stalled = asyncio.Event()

    class FakeAsyncSurreal:
        def __init__(self, _url: str, **_options: object) -> None:
            self.index = len(opened)
            self.closed = False
            opened.append(self)

        async def signin(self, _credentials: dict[str, str]) -> None:
            if self.index == 2:
                # The third socket stalls in its handshake.
                stalled.set()
                await asyncio.Event().wait()

        async def use(self, _namespace: str, _database: str) -> None:
            return None

        async def query_raw(self, _query: str, _params: object | None = None) -> object:
            return {"result": [{"status": "OK", "result": True}]}

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_handshake_cancel",
        database="graph",
        pool_size=3,
    )

    warming = asyncio.create_task(client.warm_pool())
    await asyncio.wait_for(stalled.wait(), timeout=1)
    warming.cancel()
    with pytest.raises(asyncio.CancelledError):
        await warming

    # The stalled client never reached its slot, so only the handshake's own
    # cleanup can close it.
    assert len(opened) == 3
    assert [fake.closed for fake in opened] == [True, True, True]
    await asyncio.wait_for(client.close(), timeout=1)


@pytest.mark.asyncio
async def test_embedded_url_hard_clamps_explicit_pool_size(monkeypatch) -> None:
    tracker = _ConcurrencyTracker()
    tracker.release.set()
    clients = _install_overlap_surreal(monkeypatch, tracker)

    client = DedicatedSurrealClient(
        url="memory://",
        namespace="sibyl_content",
        database="content",
        pool_size=8,
    )

    await asyncio.gather(*(client.execute_query("SELECT * FROM crawl_sources;") for _ in range(6)))

    assert len(clients) == 1


@pytest.mark.asyncio
async def test_execute_query_logs_label_origin_and_param_keys(monkeypatch) -> None:
    tracker = _ConcurrencyTracker()
    tracker.release.set()
    _install_overlap_surreal(monkeypatch, tracker)
    log_calls: list[dict[str, object]] = []

    def fake_log_query(_query: str, **fields: object) -> None:
        log_calls.append(fields)

    monkeypatch.setattr(dedicated_client_module, "log_query", fake_log_query)

    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_log_context",
        database="graph",
        pool_size=1,
    )

    await client.execute_query(
        "SELECT * FROM entity WHERE group_id = $group_id;",
        group_id="org_log_context",
        _query_label="entity.search.fulltext",
    )

    assert log_calls
    assert log_calls[0]["param_keys"] == ["group_id"]
    assert log_calls[0]["query_label"] == "entity.search.fulltext"
    assert str(log_calls[0]["query_origin"]).startswith(__name__ + ":")


@pytest.mark.asyncio
async def test_warm_pool_connects_every_pooled_connection(monkeypatch) -> None:
    tracker = _ConcurrencyTracker()
    tracker.release.set()
    clients = _install_overlap_surreal(monkeypatch, tracker)

    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_warm",
        database="graph",
        pool_size=3,
    )

    await client.warm_pool()

    assert len(clients) == 3
    assert all(fake.namespace == "org_warm" for fake in clients)


@pytest.mark.asyncio
async def test_ping_drops_transient_failed_connection(monkeypatch) -> None:
    class FakeAsyncSurreal:
        def __init__(self, _url: str, **_options: object) -> None:
            self.closed = False

        async def signin(self, _credentials: dict[str, str]) -> None:
            return None

        async def use(self, _namespace: str, _database: str) -> None:
            return None

        async def query_raw(self, _query: str, _params: object | None = None) -> object:
            raise TimeoutError("timed out during opening handshake")

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)

    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_ping",
        database="graph",
        pool_size=1,
    )
    await client.warm_pool()

    health = await client.ping_pool()

    assert health.checked == 1
    assert health.reaped == 1
    pooled = await client._available.get()
    assert pooled._client is None
    client._available.put_nowait(pooled)


@pytest.mark.asyncio
async def test_execute_query_retries_server_declared_transaction_conflicts(monkeypatch) -> None:
    calls = 0
    sleeps: list[float] = []

    class FakeAsyncSurreal:
        def __init__(self, _url: str, **_options: object) -> None:
            pass

        async def signin(self, _credentials: dict[str, str]) -> None:
            return None

        async def use(self, _namespace: str, _database: str) -> None:
            return None

        async def query_raw(self, query: str, _params: object | None = None) -> object:
            nonlocal calls
            if query == "RETURN true;":
                return {"result": [{"status": "OK", "result": True}]}
            calls += 1
            if calls == 1:
                raise RuntimeError(
                    "Transaction conflict: Resource busy. This transaction can be retried"
                )
            return {"result": [{"status": "OK", "result": [{"ok": True}]}]}

        async def close(self) -> None:
            return None

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    monkeypatch.setattr(dedicated_client_module.random, "uniform", lambda _low, high: high)
    monkeypatch.setattr(dedicated_client_module.asyncio, "sleep", fake_sleep)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_conflict",
        database="graph",
        pool_size=1,
    )

    result = await client.execute_query("UPDATE entity SET updated_at = time::now();")

    assert result == [{"ok": True}]
    assert calls == 2
    assert sleeps == [dedicated_client_module._TRANSACTION_CONFLICT_RETRY_BASE_SECONDS]


@pytest.mark.asyncio
@pytest.mark.parametrize("ends_after", [12.0, None], ids=["it ends", "it never ends"])
async def test_a_write_waits_until_a_slow_commit_is_through(monkeypatch, ends_after) -> None:
    """A commit that waits for its disk refuses every other write to the row until then."""
    clock = 1000.0

    class FakeAsyncSurreal:
        def __init__(self, _url: str, **_options: object) -> None:
            pass

        async def signin(self, _credentials: dict[str, str]) -> None:
            return None

        async def use(self, _namespace: str, _database: str) -> None:
            return None

        async def query_raw(self, query: str, _params: object | None = None) -> object:
            if query != "RETURN true;" and (ends_after is None or clock < 1000.0 + ends_after):
                raise RuntimeError(
                    "Cannot COMMIT: Transaction conflict: Transaction write conflict. "
                    "This transaction can be retried"
                )
            return {"result": [{"status": "OK", "result": True}]}

        async def close(self) -> None:
            return None

    async def fake_sleep(seconds: float) -> None:
        nonlocal clock
        clock += seconds

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    monkeypatch.setattr(dedicated_client_module.time, "monotonic", lambda: clock)
    monkeypatch.setattr(dedicated_client_module.asyncio, "sleep", fake_sleep)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_slow_commit",
        database="graph",
        pool_size=1,
    )

    write = client.execute_query("UPDATE entity SET updated_at = time::now();")
    if ends_after is not None:
        assert await write is True
        assert ends_after <= clock - 1000.0 < ends_after + 1
    else:
        with pytest.raises(RuntimeError, match="write conflict"):
            await write
        assert 15.0 <= clock - 1000.0 < 16.0


@pytest.mark.asyncio
async def test_execute_query_does_not_retry_unmarked_transaction_conflicts(monkeypatch) -> None:
    calls = 0

    class FakeAsyncSurreal:
        def __init__(self, _url: str, **_options: object) -> None:
            pass

        async def signin(self, _credentials: dict[str, str]) -> None:
            return None

        async def use(self, _namespace: str, _database: str) -> None:
            return None

        async def query_raw(self, query: str, _params: object | None = None) -> object:
            nonlocal calls
            if query == "RETURN true;":
                return {"result": [{"status": "OK", "result": True}]}
            calls += 1
            raise RuntimeError("Transaction conflict: retry safety is unknown")

        async def close(self) -> None:
            return None

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_conflict",
        database="graph",
        pool_size=1,
    )

    with pytest.raises(RuntimeError, match="retry safety is unknown"):
        await client.execute_query("UPDATE entity SET updated_at = time::now();")

    assert calls == 1


_SERVER_CONFLICT = "Transaction conflict: Resource busy. This transaction can be retried"
_EMBEDDED_CONFLICT = (
    "Failed to commit transaction due to a read or write conflict. This transaction can be retried"
)


@pytest.mark.parametrize(
    "message",
    [
        _SERVER_CONFLICT,
        "Transaction conflict: Write conflict. This transaction can be retried",
        "Cannot COMMIT: Transaction conflict: Write conflict, retry the transaction. "
        "This transaction can be retried",
        # The engine the Python SDK embeds, bare and as a statement envelope
        # reports it once its implicit transaction fails.
        _EMBEDDED_CONFLICT,
        f"The query was not executed due to a failed transaction. {_EMBEDDED_CONFLICT}",
    ],
)
def test_retryable_conflict_matches_server_and_embedded_wordings(message: str) -> None:
    assert dedicated_client_module.is_retryable_transaction_conflict(message)
    assert dedicated_client_module.is_retryable_transaction_conflict(RuntimeError(message))


@pytest.mark.parametrize(
    "message",
    [
        "Transaction conflict: retry safety is unknown",
        "Failed to commit transaction due to a read or write conflict",
        "This transaction can be retried",
        "The query was not executed due to a failed transaction",
        "Database record `entity:one` already exists",
        "Resource busy",
        "An error occurred: source changed during the conflict check",
    ],
)
def test_retryable_conflict_rejects_everything_else(message: str) -> None:
    assert not dedicated_client_module.is_retryable_transaction_conflict(message)


@pytest.mark.parametrize("wording", [_SERVER_CONFLICT, _EMBEDDED_CONFLICT])
async def test_statement_level_conflicts_retry_in_either_wording(monkeypatch, wording) -> None:
    calls = 0

    class FakeAsyncSurreal:
        def __init__(self, _url: str, **_options: object) -> None:
            pass

        async def use(self, _namespace: str, _database: str) -> None:
            return None

        async def query_raw(self, query: str, _params: object | None = None) -> object:
            nonlocal calls
            if query == "RETURN true;":
                return {"result": [{"status": "OK", "result": True}]}
            calls += 1
            if calls == 1:
                return {"result": [{"status": "ERR", "result": wording}]}
            return {"result": [{"status": "OK", "result": [{"n": 2}]}]}

        async def close(self) -> None:
            return None

    async def fake_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    monkeypatch.setattr(dedicated_client_module.asyncio, "sleep", fake_sleep)
    client = DedicatedSurrealClient(url="memory://", namespace="org_conflict", database="graph")

    assert await client.execute_query("UPSERT counter:c SET n += 1;") == [{"n": 2}]
    assert calls == 2


async def test_schema_renewal_has_capacity_when_graph_pool_is_occupied(monkeypatch):
    tracker = _ConcurrencyTracker()
    clients = _install_overlap_surreal(monkeypatch, tracker)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="qualification",
        password="synthetic",
        namespace="org_renewal",
        database="graph",
        pool_size=1,
    )
    try:
        async with client.schema_lease_executor() as execute_lease:
            work = asyncio.create_task(client.execute_query("RETURN 'long mutation';"))
            renewal = asyncio.create_task(execute_lease("RETURN 'renewal';"))
            try:
                for _ in range(200):
                    if tracker.in_flight == 2:
                        break
                    await asyncio.sleep(0.005)
                assert tracker.in_flight == 2
                assert all(c.namespace == "org_renewal" and c.database == "graph" for c in clients)
            finally:
                tracker.release.set()
                await asyncio.gather(work, renewal)
        assert sum(c.closed for c in clients) == 1
        await client.execute_query("RETURN 'graph still usable';")
    finally:
        tracker.release.set()
        await client.close()
    assert all(c.closed for c in clients)


async def test_embedded_schema_renewal_preserves_the_original_store(monkeypatch):
    tracker = _ConcurrencyTracker()
    tracker.release.set()
    clients = _install_overlap_surreal(monkeypatch, tracker)
    client = DedicatedSurrealClient(url="memory://", namespace="org_embedded", database="graph")
    try:
        async with client.schema_lease_executor() as execute_lease:
            await execute_lease("RETURN 'renewal';")
        await client.execute_query("RETURN 'same store';")
        assert len(clients) == 1 and not clients[0].closed
    finally:
        await client.close()


@pytest.mark.parametrize(
    ("query", "first", "expected_calls"),
    [
        ("RETURN { UPDATE item SET value = 1; RETURN true; };", "atomic", 2),
        ("BEGIN; UPDATE item SET value = 1; COMMIT;", "transaction", 2),
        ("UPDATE item SET value = 1; UPDATE other SET value = 2;", "mixed", 1),
        ("RETURN true;", "domain_error", 1),
        ("RETURN true;", "unmarked", 1),
        ("RETURN true;", "data", 1),
    ],
)
async def test_raw_query_preserves_envelopes_and_retries_only_atomic_conflicts(
    monkeypatch, query, first, expected_calls
):
    conflict = "Transaction conflict: Write conflict. This transaction can be retried"
    error = {"status": "ERR", "result": conflict}
    ok = {"status": "OK", "result": [{"uuid": "retained"}]}
    envelopes = {
        "atomic": {"result": [error]},
        "transaction": {
            "result": [
                {
                    "status": "ERR",
                    "result": "The query was not executed due to a failed transaction",
                },
                error,
            ]
        },
        "mixed": {"result": [ok, error]},
        "domain_error": {"result": [{"status": "ERR", "result": "source changed"}]},
        "unmarked": {"result": [{"status": "ERR", "result": "Transaction conflict: unknown"}]},
        "data": {"result": [{"status": "OK", "result": conflict}]},
    }
    original = envelopes[first]
    success = {"result": [ok], "id": "response-2"}
    calls = []

    async def send(_client, statement, *, params, raw):
        if statement == "RETURN true;" and statement != query:
            return {"result": [{"status": "OK", "result": True}]}
        calls.append((statement, params))
        return original if len(calls) == 1 else success

    async def connect(_self, *, attempt: int = 1):
        return object()

    async def sleep(_seconds):
        return None

    monkeypatch.setattr(dedicated_client_module._PooledConnection, "connect", connect)
    monkeypatch.setattr(dedicated_client_module.asyncio, "sleep", sleep)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="",
        password="",
        namespace="raw_conflict",
        database="content",
        pool_size=1,
    )
    monkeypatch.setattr(client, "_send_query", send)
    result = await client.execute_query_raw(query, expected_revision=7)
    assert result is (success if expected_calls == 2 else original)
    assert len(calls) == expected_calls
    assert all(params == {"expected_revision": 7} for _, params in calls)


def _install_flaky_surreal(monkeypatch, *, fail_pings: bool) -> list[Any]:
    clients: list[Any] = []

    class FakeAsyncSurreal:
        def __init__(self, url: str, **_options: object) -> None:
            self.url = url
            self.closed = False
            self.queries: list[str] = []
            clients.append(self)

        async def signin(self, credentials: dict[str, str]) -> None:
            self.credentials = credentials

        async def use(self, namespace: str, database: str) -> None:
            self.namespace = namespace
            self.database = database

        async def query_raw(self, query: str, params: object | None = None) -> dict[str, object]:
            self.queries.append(query)
            if fail_pings and query == "RETURN true;":
                raise RuntimeError("keepalive ping timeout")
            return {"result": [{"status": "OK", "result": [{"ok": "yes"}]}]}

        async def close(self) -> None:
            self.closed = True

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    return clients


@pytest.mark.asyncio
async def test_ping_pool_checks_every_idle_slot(monkeypatch) -> None:
    clients = _install_flaky_surreal(monkeypatch, fail_pings=False)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_sweep",
        database="graph",
        pool_size=4,
    )

    # A slot that never connected has no socket to lose, so a sweep spends
    # no handshake on it.
    cold = await client.ping_pool()
    assert cold == PoolHealth(checked=0, reaped=0, failures=())
    assert clients == []

    await client.warm_pool()
    health = await client.ping_pool()

    assert health.checked == 4
    assert health.reaped == 0
    assert health.failures == ()
    assert len(clients) == 4


@pytest.mark.asyncio
async def test_ping_pool_reaps_dead_slots_and_reconnects_them_later(monkeypatch) -> None:
    clients = _install_flaky_surreal(monkeypatch, fail_pings=True)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_sweep",
        database="graph",
        pool_size=2,
    )
    await client.warm_pool()
    assert len(clients) == 2

    health = await client.ping_pool()

    assert health.checked == 2
    assert health.reaped == 2
    assert set(health.failures) == {"RuntimeError"}
    assert all(fake.closed for fake in clients)

    # A reaped slot reconnects on its next query, off any request path that
    # the sweep already absorbed.
    await client.execute_query("SELECT * FROM entity;")
    assert len(clients) == 3


@pytest.mark.asyncio
async def test_ping_pool_skips_busy_slots_instead_of_waiting(monkeypatch) -> None:
    tracker = _ConcurrencyTracker()
    _install_overlap_surreal(monkeypatch, tracker)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_busy",
        database="graph",
        pool_size=1,
    )

    query = asyncio.create_task(client.execute_query("SELECT * FROM entity;"))
    for _ in range(200):
        if tracker.in_flight >= 1:
            break
        await asyncio.sleep(0.005)
    assert tracker.in_flight >= 1

    # The only slot is busy. A sweep that waited for it would be parked behind
    # the query for as long as the query runs.
    health = await asyncio.wait_for(client.ping_pool(), timeout=1.0)

    assert health.checked == 0
    assert health.reaped == 0

    tracker.release.set()
    await query


def _install_recording_surreal(monkeypatch):
    clients: list[object] = []

    class FakeAsyncSurreal:
        def __init__(self, url: str, **_options: object) -> None:
            self.queries: list[str] = []
            clients.append(self)

        async def signin(self, credentials: dict[str, str]) -> None:
            return None

        async def use(self, namespace: str, database: str) -> None:
            return None

        async def query_raw(self, query: str, _params: object | None = None) -> object:
            self.queries.append(query)
            return {"result": [{"status": "OK", "result": [{"ok": True}]}]}

        async def close(self) -> None:
            return None

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    return clients


def _remote_pool_client(pool_size: int = 1) -> DedicatedSurrealClient:
    return DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_preflight",
        database="graph",
        pool_size=pool_size,
    )


async def test_write_on_a_fresh_socket_skips_the_preflight(monkeypatch):
    # The handshake just signed in and selected a namespace; a liveness probe
    # right after it would only repeat that proof.
    clients = _install_recording_surreal(monkeypatch)
    client = _remote_pool_client()

    await client.execute_query("UPDATE entity SET updated_at = time::now();")

    assert clients[0].queries == ["UPDATE entity SET updated_at = time::now();"]


async def test_write_after_a_recent_answer_skips_the_preflight(monkeypatch):
    # A busy socket proves itself with every answered query, so back-to-back
    # traffic never pays the extra round trip.
    clients = _install_recording_surreal(monkeypatch)
    client = _remote_pool_client()

    await client.execute_query("SELECT * FROM entity LIMIT 1;")
    await client.execute_query("UPDATE entity SET updated_at = time::now();")

    assert clients[0].queries == [
        "SELECT * FROM entity LIMIT 1;",
        "UPDATE entity SET updated_at = time::now();",
    ]


async def test_write_after_an_idle_gap_is_preflighted(monkeypatch):
    # Once the socket has been quiet past the window, a keepalive or proxy may
    # have closed it, so the write is preceded by a probe again.
    clients = _install_recording_surreal(monkeypatch)
    client = _remote_pool_client()
    await client.execute_query("SELECT * FROM entity LIMIT 1;")

    idle_until = time.monotonic() + dedicated_client_module._WRITE_PREFLIGHT_IDLE_SECONDS + 1.0
    # Replace the module's clock only; asyncio keeps the real one.
    monkeypatch.setattr(
        dedicated_client_module, "time", SimpleNamespace(monotonic=lambda: idle_until)
    )

    await client.execute_query("UPDATE entity SET updated_at = time::now();")

    assert clients[0].queries == [
        "SELECT * FROM entity LIMIT 1;",
        "RETURN true;",
        "UPDATE entity SET updated_at = time::now();",
    ]


async def test_pool_wait_is_reported_apart_from_query_time(monkeypatch):
    # The second query parks on the single slot for the first query's whole
    # duration; that wait is pool pressure and must not read as a slow query.
    receipts: list[dict[str, object]] = []

    def fake_log_query(query: str, **fields: object) -> None:
        receipts.append({"query": query, **fields})

    monkeypatch.setattr(dedicated_client_module, "log_query", fake_log_query)

    class FakeAsyncSurreal:
        def __init__(self, url: str, **_options: object) -> None:
            return None

        async def signin(self, credentials: dict[str, str]) -> None:
            return None

        async def use(self, namespace: str, database: str) -> None:
            return None

        async def query_raw(self, query: str, _params: object | None = None) -> object:
            await asyncio.sleep(0.05)
            return {"result": [{"status": "OK", "result": []}]}

        async def close(self) -> None:
            return None

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    client = _remote_pool_client(pool_size=1)

    await asyncio.gather(
        client.execute_query("SELECT * FROM entity LIMIT 1;"),
        client.execute_query("SELECT * FROM entity LIMIT 2;"),
    )

    waits = sorted(float(receipt["pool_wait_ms"]) for receipt in receipts)
    elapsed = [float(receipt["elapsed"]) for receipt in receipts]
    assert waits[0] < 20.0
    assert waits[1] >= 40.0
    assert all(40.0 <= value < 100.0 for value in elapsed)


async def test_conflict_backoff_hands_the_slot_back(monkeypatch):
    # While a conflicting write sleeps before its retry, another query on the
    # same single-slot pool must be able to run.
    queries: list[str] = []
    other_done = asyncio.Event()
    conflicts = {"left": 1}

    class FakeAsyncSurreal:
        def __init__(self, url: str, **_options: object) -> None:
            return None

        async def signin(self, credentials: dict[str, str]) -> None:
            return None

        async def use(self, namespace: str, database: str) -> None:
            return None

        async def query_raw(self, query: str, _params: object | None = None) -> object:
            queries.append(query)
            if query.startswith("UPDATE") and conflicts["left"]:
                conflicts["left"] -= 1
                raise RuntimeError(
                    "Transaction conflict: Resource busy. This transaction can be retried"
                )
            return {"result": [{"status": "OK", "result": [{"ok": True}]}]}

        async def close(self) -> None:
            return None

    async def backoff_until_other_finishes(_seconds: float) -> None:
        await other_done.wait()

    # The pool calls the stdlib sleep directly, so the patch is global for the
    # test; keep the real one for this test's own yield.
    real_sleep = asyncio.sleep
    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    monkeypatch.setattr(dedicated_client_module.asyncio, "sleep", backoff_until_other_finishes)
    client = _remote_pool_client(pool_size=1)

    async def other_query() -> None:
        await client.execute_query("SELECT * FROM entity LIMIT 1;")
        other_done.set()

    write = asyncio.create_task(client.execute_query("UPDATE entity SET n = 1;"))
    await real_sleep(0)
    await asyncio.wait_for(other_query(), timeout=2.0)
    assert await asyncio.wait_for(write, timeout=2.0) == [{"ok": True}]
    assert queries == [
        "UPDATE entity SET n = 1;",
        "SELECT * FROM entity LIMIT 1;",
        "UPDATE entity SET n = 1;",
    ]


@pytest.mark.parametrize(
    ("query", "retried"),
    [
        ("RETURN { UPDATE item SET value = 1; RETURN true; };", True),
        ("UPDATE item SET value = 1; UPDATE other SET value = 2;", False),
    ],
)
async def test_conflict_raised_as_exception_is_retried_only_for_one_statement(
    monkeypatch, query, retried
):
    """A conflict that surfaces as an exception has no envelope to count.

    The response-shape shortcut cannot fire, so the decision rests on the
    query text alone: a lone RETURN block is one statement and is sent again,
    two top-level statements are not.
    """
    from surrealdb.errors import SurrealError

    conflict = "Transaction conflict: Write conflict. This transaction can be retried"
    calls: list[str] = []

    async def send(_client, statement, *, params, raw):
        if statement == "RETURN true;" and statement != query:
            return {"result": [{"status": "OK", "result": True}]}
        calls.append(statement)
        if len(calls) == 1:
            raise SurrealError(conflict)
        return {"result": [{"status": "OK", "result": [{"uuid": "retained"}]}]}

    async def connect(_self, *, attempt: int = 1):
        return object()

    async def sleep(_seconds):
        return None

    monkeypatch.setattr(dedicated_client_module._PooledConnection, "connect", connect)
    monkeypatch.setattr(dedicated_client_module.asyncio, "sleep", sleep)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="",
        password="",
        namespace="exception_conflict",
        database="content",
        pool_size=1,
    )
    monkeypatch.setattr(client, "_send_query", send)
    if retried:
        assert await client.execute_query(query) == [{"uuid": "retained"}]
        assert len(calls) == 2, "one retry after the exception"
    else:
        with pytest.raises(SurrealError, match="can be retried"):
            await client.execute_query(query)
        assert len(calls) == 1, "a non-atomic query is never re-sent"


@pytest.mark.asyncio
async def test_sequential_queries_reuse_the_socket_they_warmed(monkeypatch) -> None:
    """A pool opens sockets for concurrency, not for each query in a row."""
    clients: list[Any] = []

    class FakeAsyncSurreal:
        def __init__(self, url: str, **_options: object) -> None:
            self.url = url
            clients.append(self)

        async def signin(self, credentials: dict[str, str]) -> None:
            self.credentials = credentials

        async def use(self, namespace: str, database: str) -> None:
            self.namespace = namespace

        async def query_raw(self, query: str, params: object | None = None) -> dict[str, object]:
            await asyncio.sleep(0)
            return {"result": [{"status": "OK", "result": [{"ok": True}]}]}

        async def close(self) -> None:
            pass

    monkeypatch.setattr("surrealdb.AsyncSurreal", FakeAsyncSurreal)
    client = DedicatedSurrealClient(
        url="ws://localhost:8000/rpc",
        username="root",
        password="root",
        namespace="org_sequential",
        database="graph",
        pool_size=4,
    )
    try:
        for _ in range(6):
            await client.execute_query("SELECT * FROM entity;")
        assert len(clients) == 1, "six sequential queries must ride one socket"
        burst = await asyncio.gather(*(client.execute_query("RETURN 1;") for _ in range(4)))
        assert len(burst) == 4
        assert len(clients) == 4, "a burst still gets every slot"
    finally:
        await client.close()


class _RecordingConnection(AsyncWsSurrealConnection):
    """The SDK's WebSocket connection with its socket send replaced by a recorder."""

    def __init__(self, result: object) -> None:
        super().__init__("ws://127.0.0.1:9")
        self.result = result
        self.sent: list[dict[str, Any]] = []

    async def _send(self, message: Any, process: str, bypass: bool = False) -> dict[str, Any]:
        request = sdk_cbor.decode(message.WS_CBOR_DESCRIPTOR)
        self.sent.append(request)
        return {"id": request["id"], "result": self.result}


TXN = uuid.UUID("01a1aa8d-7d6f-700f-9293-4564f1350f32")


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(TXN, id="3.x-bare-id"),
        pytest.param(str(TXN), id="bare-id-text"),
        pytest.param(
            {
                "id": TXN,
                "isolation": "snapshot",
                "snapshot": {"age": Duration(0), "position": None, "stale": False},
            },
            id="4-options-answer",
        ),
    ],
)
async def test_snapshot_transactions_begin_read_only(answer: object) -> None:
    connection = _RecordingConnection(answer)

    assert await dedicated_client_module._begin_read_only(connection) == TXN

    [request] = connection.sent
    assert request["method"] == "begin"
    assert request["params"] == [{"read_only": True}]


async def test_a_read_only_begin_without_a_transaction_id_fails() -> None:
    connection = _RecordingConnection({"isolation": "snapshot"})

    with pytest.raises(UnexpectedResponseError):
        await dedicated_client_module._begin_read_only(connection)
