from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl.api.event_types import WSEvent
from sibyl.jobs import raw_changefeed
from sibyl_core.backends.surreal import SurrealContentClient


def rpc_error_envelope(message: str) -> dict[str, object]:
    """The reply a live server gives when it refuses the request itself."""
    return {
        "id": "ce271507-9e08-4870-857c-0cc8310a98b4",
        "error": {"code": -32000, "message": message},
    }


def rpc_envelope(rows: list[dict[str, object]]) -> dict[str, object]:
    """The reply ``execute_query_raw`` hands back from a live server, verbatim in shape."""
    return {
        "id": "ce271507-9e08-4870-857c-0cc8310a98b4",
        "result": [{"result": list(rows), "status": "OK", "time": "432.1µs", "type": "other"}],
    }


class FakeChangefeedClient:
    def __init__(
        self,
        *,
        cursor_rows: list[dict[str, object]] | None = None,
        change_rows: list[dict[str, object]] | None = None,
        cursor_table_rows: list[dict[str, object]] | None = None,
        update_returns_row: bool = False,
    ) -> None:
        self.cursor_rows = cursor_rows or []
        self.change_rows = change_rows or []
        self.cursor_table_rows = cursor_table_rows or []
        self.update_returns_row = update_returns_row
        self.raw_queries: list[tuple[str, dict[str, object]]] = []
        self.queries: list[tuple[str, dict[str, object]]] = []
        self.created_records: list[dict[str, object]] = []
        self.updated_records: list[dict[str, object]] = []

    async def execute_query_raw(self, query: str, **params: object) -> object:
        self.raw_queries.append((query, dict(params)))
        if params or not query.startswith("SHOW CHANGES FOR TABLE raw_captures SINCE "):
            # A 3.x server refuses a parameter in SINCE or LIMIT.
            return rpc_error_envelope(
                "Parse error: Unexpected token 'a parameter', expected an unsigned integer"
            )
        return rpc_envelope(self.change_rows)

    async def execute_query(self, query: str, **params: object) -> object:
        self.queries.append((query, dict(params)))
        stripped = query.strip()
        if stripped.startswith("SELECT versionstamp, metadata FROM content_changefeed_cursors"):
            return list(self.cursor_rows)
        if stripped.startswith(
            "SELECT organization_id, versionstamp FROM content_changefeed_cursors"
        ):
            return list(self.cursor_table_rows)
        if stripped.startswith("UPDATE content_changefeed_cursors"):
            self.updated_records.append(dict(params))
            return [{"uuid": "cursor-existing"}] if self.update_returns_row else []
        if stripped.startswith("CREATE content_changefeed_cursors"):
            record = dict(params["record"])  # type: ignore[index]
            self.created_records.append(record)
            return [record]
        raise AssertionError(f"unexpected query: {query}")


def _client_context(client: FakeChangefeedClient):
    @asynccontextmanager
    async def context():
        yield client

    return context


@pytest.mark.asyncio
async def test_poll_raw_capture_changefeed_queues_changes_and_saves_cursor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeChangefeedClient(
        change_rows=[
            {
                "versionstamp": 7,
                "changes": [
                    {
                        "update": {
                            "uuid": "raw-a",
                            "organization_id": "org-1",
                        }
                    },
                    {
                        "update": {
                            "uuid": "raw-other",
                            "organization_id": "org-2",
                        }
                    },
                ],
            },
            {
                "versionstamp": 9,
                "changes": [
                    {
                        "update": {
                            "uuid": "raw-b",
                            "organization_id": "org-1",
                        }
                    }
                ],
            },
        ]
    )
    enqueue_raw_promotion = AsyncMock(return_value="raw_promotion:queued")
    publish_event = AsyncMock()
    monkeypatch.setattr(raw_changefeed, "surreal_content_client", _client_context(client))
    monkeypatch.setattr(
        raw_changefeed.job_queue,
        "enqueue_raw_promotion",
        enqueue_raw_promotion,
    )
    monkeypatch.setattr("sibyl.api.pubsub.publish_event", publish_event)

    result = await raw_changefeed.poll_raw_capture_changefeed(
        {},
        "org-1",
        limit=25,
    )

    assert result["status"] == "queued"
    assert result["changed_raw_memory_ids"] == ["raw-a", "raw-b"]
    assert result["previous_versionstamp"] == 0
    assert result["next_versionstamp"] == 9
    assert client.raw_queries[0] == ("SHOW CHANGES FOR TABLE raw_captures SINCE 0 LIMIT 25;", {})
    enqueue_raw_promotion.assert_awaited_once_with(
        "org-1",
        raw_memory_ids=["raw-a", "raw-b"],
        limit=2,
    )
    assert client.created_records[0]["versionstamp"] == 9
    assert client.created_records[0]["metadata"] == {
        "rows_seen": 2,
        "raw_memory_count": 2,
        "promotion_job_id": "raw_promotion:queued",
        "pending_raw_memory_ids": [],
    }
    publish_event.assert_awaited_once_with(
        WSEvent.RAW_CAPTURE_CHANGED,
        {
            "organization_id": "org-1",
            "raw_memory_ids": ["raw-a", "raw-b"],
            "promotion_job_id": "raw_promotion:queued",
            "rows_seen": 2,
            "previous_versionstamp": 0,
            "next_versionstamp": 9,
        },
        org_id="org-1",
    )


@pytest.mark.asyncio
async def test_raw_capture_changefeed_broadcast_payload_uses_org_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    publish_event = AsyncMock()
    monkeypatch.setattr("sibyl.api.pubsub.publish_event", publish_event)

    await raw_changefeed._safe_broadcast_raw_capture_changed(
        {
            "organization_id": "org-1",
            "changed_raw_memory_ids": ["raw-a", "raw-b"],
            "promotion_job_id": "raw_promotion:queued",
            "rows_seen": 2,
            "previous_versionstamp": 3,
            "next_versionstamp": 9,
        }
    )

    publish_event.assert_awaited_once_with(
        WSEvent.RAW_CAPTURE_CHANGED,
        {
            "organization_id": "org-1",
            "raw_memory_ids": ["raw-a", "raw-b"],
            "promotion_job_id": "raw_promotion:queued",
            "rows_seen": 2,
            "previous_versionstamp": 3,
            "next_versionstamp": 9,
        },
        org_id="org-1",
    )


@pytest.mark.asyncio
async def test_queue_raw_capture_changes_enqueues_promotion_and_broadcasts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enqueue_raw_promotion = AsyncMock(return_value="raw_promotion:queued")
    publish_event = AsyncMock()
    monkeypatch.setattr(
        raw_changefeed.job_queue,
        "enqueue_raw_promotion",
        enqueue_raw_promotion,
    )
    monkeypatch.setattr("sibyl.api.pubsub.publish_event", publish_event)

    job_id = await raw_changefeed.queue_raw_capture_changes(
        "org-1",
        raw_memory_ids=["raw-a", "raw-b"],
        rows_seen=2,
    )

    assert job_id == "raw_promotion:queued"
    enqueue_raw_promotion.assert_awaited_once_with(
        "org-1",
        raw_memory_ids=["raw-a", "raw-b"],
        limit=2,
    )
    publish_event.assert_awaited_once_with(
        WSEvent.RAW_CAPTURE_CHANGED,
        {
            "organization_id": "org-1",
            "raw_memory_ids": ["raw-a", "raw-b"],
            "promotion_job_id": "raw_promotion:queued",
            "rows_seen": 2,
        },
        org_id="org-1",
    )


@pytest.mark.asyncio
async def test_poll_raw_capture_changefeed_advances_cursor_when_enqueue_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeChangefeedClient(
        cursor_rows=[{"versionstamp": 3}],
        change_rows=[
            {
                "versionstamp": 5,
                "changes": [
                    {
                        "update": {
                            "uuid": "raw-a",
                            "organization_id": "org-1",
                        }
                    }
                ],
            }
        ],
    )
    monkeypatch.setattr(raw_changefeed, "surreal_content_client", _client_context(client))
    monkeypatch.setattr(
        raw_changefeed.job_queue,
        "enqueue_raw_promotion",
        AsyncMock(side_effect=RuntimeError("queue down")),
    )

    result = await raw_changefeed.poll_raw_capture_changefeed({}, "org-1")

    # A dead queue used to strand the cursor, so every later poll replayed the
    # same oldest changes and the feed never moved.
    assert result["status"] == "enqueue_failed"
    assert result["enqueue_error"] == "RuntimeError"
    assert result["next_versionstamp"] == 5
    assert client.created_records != [] or client.updated_records != []
    saved = (client.created_records or client.updated_records)[0]
    assert saved["versionstamp"] == 5
    metadata = saved["metadata"]
    assert metadata["enqueue_error"] == "RuntimeError"
    assert metadata["pending_raw_memory_ids"] == ["raw-a"]
    assert result["pending_raw_memory_ids"] == ["raw-a"]


@pytest.mark.asyncio
async def test_poll_raw_capture_changefeed_never_hauls_embeddings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    embedding = [0.125] * 1536
    client = FakeChangefeedClient(
        change_rows=[
            {
                "versionstamp": 11,
                "changes": [
                    {
                        "update": {
                            "uuid": "raw-a",
                            "organization_id": "org-1",
                            "content": "hello",
                            "embedding": embedding,
                            "title_embedding": embedding,
                            "nested": {"vector": embedding, "keep": 1},
                        }
                    }
                ],
            }
        ],
    )
    monkeypatch.setattr(raw_changefeed, "surreal_content_client", _client_context(client))
    enqueue = AsyncMock(return_value="job-1")
    monkeypatch.setattr(raw_changefeed.job_queue, "enqueue_raw_promotion", enqueue)
    monkeypatch.setattr(raw_changefeed, "publish_raw_capture_changed", AsyncMock())

    result = await raw_changefeed.poll_raw_capture_changefeed({}, "org-1")

    assert result["changed_raw_memory_ids"] == ["raw-a"]
    # The vectors are gone at the point the rows enter the process, so nothing
    # downstream can hold or re-encode 1536 floats per change.
    rows = await raw_changefeed._show_raw_capture_changes(client, since=0, limit=100)
    payload = rows[0]["changes"][0]["update"]
    assert payload == {
        "uuid": "raw-a",
        "organization_id": "org-1",
        "content": "hello",
        "nested": {"keep": 1},
    }
    assert "0.125" not in repr(rows)


def test_strip_vector_fields_drops_vectors_and_keeps_everything_else() -> None:
    payload = {
        "uuid": "raw-a",
        "embedding": [0.1, 0.2],
        "Embeddings": [0.1],
        "summary_embedding": [0.3],
        "state_vector": [0.4],
        "changes": [{"current": {"vector": [0.5], "organization_id": "org-1"}}],
    }

    stripped = raw_changefeed.strip_vector_fields(payload)

    assert stripped == {
        "uuid": "raw-a",
        "changes": [{"current": {"organization_id": "org-1"}}],
    }


@pytest.mark.asyncio
async def test_show_changes_reads_the_rows_inside_the_rpc_envelope() -> None:
    """The live reply wraps the statement result; the rows and their versionstamp are inside."""
    client = FakeChangefeedClient(
        change_rows=[
            {
                "versionstamp": 117356782147600384,
                "changes": [
                    {
                        "update": {
                            "id": "raw_captures:bc2m4szsnf9onrd2fb8y",
                            "uuid": "raw-a",
                            "organization_id": "org-1",
                            "embedding": [0.1, 0.2],
                        }
                    }
                ],
            }
        ]
    )

    rows = await raw_changefeed._show_raw_capture_changes(client, since=0, limit=5)

    assert len(rows) == 1
    assert rows[0]["versionstamp"] == 117356782147600384
    assert raw_changefeed._last_versionstamp(rows, default=0) == 117356782147600384
    refs = raw_changefeed._raw_capture_refs_for_org(rows, organization_id="org-1")
    assert [ref.raw_memory_id for ref in refs] == ["raw-a"]
    assert "embedding" not in rows[0]["changes"][0]["update"]


async def test_show_changes_raises_on_an_error_envelope() -> None:
    class ErroringClient(FakeChangefeedClient):
        async def execute_query_raw(self, query: str, **params: object) -> object:
            return {"id": "x", "result": [{"result": "Changefeed is not enabled", "status": "ERR"}]}

    with pytest.raises(RuntimeError, match="Changefeed is not enabled"):
        await raw_changefeed._show_raw_capture_changes(ErroringClient(), since=0, limit=5)


async def test_show_changes_raises_on_an_rpc_error_envelope() -> None:
    """A refused statement answers with no result at all; that must not read as one row."""

    class RefusingClient(FakeChangefeedClient):
        async def execute_query_raw(self, query: str, **params: object) -> object:
            return rpc_error_envelope(
                "Parse error: Unexpected token 'a parameter', expected an unsigned integer"
            )

    with pytest.raises(RuntimeError, match="Parse error"):
        await raw_changefeed._show_raw_capture_changes(RefusingClient(), since=0, limit=5)


async def test_show_changes_inlines_validated_literals_and_never_binds_parameters() -> None:
    client = FakeChangefeedClient(change_rows=[{"versionstamp": 3, "changes": []}])

    rows = await raw_changefeed._show_raw_capture_changes(client, since=117, limit=50_000)

    assert rows == [{"versionstamp": 3, "changes": []}]
    assert client.raw_queries == [
        ("SHOW CHANGES FOR TABLE raw_captures SINCE 117 LIMIT 10000;", {})
    ]
    with pytest.raises(ValueError):
        await raw_changefeed._show_raw_capture_changes(client, since=-1, limit=5)


@pytest.mark.asyncio
async def test_poll_never_replays_the_change_at_its_own_cursor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """SINCE is inclusive: the change at the cursor comes back, and must not be enqueued again."""
    client = FakeChangefeedClient(
        cursor_rows=[{"versionstamp": 7, "metadata": {}}],
        change_rows=[
            {
                "versionstamp": 7,
                "changes": [{"update": {"uuid": "raw-a", "organization_id": "org-1"}}],
            },
            {
                "versionstamp": 9,
                "changes": [{"update": {"uuid": "raw-b", "organization_id": "org-1"}}],
            },
        ],
        update_returns_row=True,
    )
    enqueue_raw_promotion = AsyncMock(return_value="raw_promotion:queued")
    monkeypatch.setattr(raw_changefeed, "surreal_content_client", _client_context(client))
    monkeypatch.setattr(raw_changefeed.job_queue, "enqueue_raw_promotion", enqueue_raw_promotion)
    monkeypatch.setattr("sibyl.api.pubsub.publish_event", AsyncMock())

    result = await raw_changefeed.poll_raw_capture_changefeed({}, "org-1", limit=10)

    assert result["changed_raw_memory_ids"] == ["raw-b"]
    assert (result["rows_seen"], result["previous_versionstamp"], result["next_versionstamp"]) == (
        1,
        7,
        9,
    )
    enqueue_raw_promotion.assert_awaited_once_with("org-1", raw_memory_ids=["raw-b"], limit=1)
    assert client.updated_records[0]["versionstamp"] == 9

    # At the cursor, with nothing past it, a poll is idle and saves nothing.
    client.cursor_rows = [{"versionstamp": 9, "metadata": {}}]
    client.change_rows = client.change_rows[1:]
    client.updated_records.clear()
    quiet = await raw_changefeed.poll_raw_capture_changefeed({}, "org-1", limit=10)
    assert (quiet["status"], quiet["rows_seen"], quiet["next_versionstamp"]) == ("idle", 0, 9)
    assert client.updated_records == []
    enqueue_raw_promotion.assert_awaited_once()


@pytest.mark.asyncio
async def test_poll_all_polls_only_organizations_behind_the_feed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One table-wide read from the oldest cursor decides who is polled; no capture scan runs."""
    client = FakeChangefeedClient(
        cursor_table_rows=[
            {"organization_id": "org-a", "versionstamp": 5},
            {"organization_id": "org-b", "versionstamp": 9},
        ],
        change_rows=[
            {
                "versionstamp": 7,
                "changes": [{"update": {"uuid": "raw-c", "organization_id": "org-c"}}],
            },
            {
                "versionstamp": 9,
                "changes": [{"update": {"uuid": "raw-b", "organization_id": "org-b"}}],
            },
        ],
    )
    poll_one = AsyncMock(
        side_effect=[
            {"organization_id": "org-a", "status": "advanced"},
            {"organization_id": "org-c", "status": "queued"},
        ]
    )
    monkeypatch.setattr(raw_changefeed, "surreal_content_client", _client_context(client))
    monkeypatch.setattr(raw_changefeed, "poll_raw_capture_changefeed", poll_one)

    result = await raw_changefeed.poll_all_raw_capture_changefeeds({"worker": "test"}, limit=10)

    # org-a trails the newest change and org-c has no cursor yet; org-b is
    # already at the newest change and costs nothing.
    assert result == {
        "status": "ok",
        "organizations": 2,
        "results": [
            {"organization_id": "org-a", "status": "advanced"},
            {"organization_id": "org-c", "status": "queued"},
        ],
    }
    assert [call.args for call in poll_one.await_args_list] == [
        ({"worker": "test"}, "org-a"),
        ({"worker": "test"}, "org-c"),
    ]
    assert poll_one.await_args_list[0].kwargs == {
        "limit": 10,
        "consumer_name": raw_changefeed.RAW_CAPTURE_CHANGEFEED_CONSUMER,
    }
    assert client.raw_queries == [("SHOW CHANGES FOR TABLE raw_captures SINCE 5 LIMIT 10;", {})]
    assert not any("FROM raw_captures" in query for query, _ in client.queries)


@pytest.mark.asyncio
async def test_poll_all_on_a_quiet_feed_costs_two_statements_and_polls_nobody(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeChangefeedClient(
        cursor_table_rows=[
            {"organization_id": f"org-{index}", "versionstamp": 40} for index in range(250)
        ],
        change_rows=[],
    )
    poll_one = AsyncMock()
    monkeypatch.setattr(raw_changefeed, "surreal_content_client", _client_context(client))
    monkeypatch.setattr(raw_changefeed, "poll_raw_capture_changefeed", poll_one)

    result = await raw_changefeed.poll_all_raw_capture_changefeeds({})

    assert result == {"status": "ok", "organizations": 0, "results": []}
    poll_one.assert_not_awaited()
    assert len(client.queries) == 1
    assert len(client.raw_queries) == 1
    assert "SINCE 40 " in client.raw_queries[0][0]


def test_changefeed_parser_dedupes_current_raw_capture_payloads() -> None:
    rows: list[dict[str, Any]] = [
        {
            "changes": [
                {
                    "update": {
                        "id": "raw_captures:record-a",
                        "uuid": "raw-a",
                        "organization_id": "org-1",
                    }
                },
                {
                    "current": {
                        "id": "raw_captures:record-a",
                        "uuid": "raw-a",
                        "organization_id": "org-1",
                    }
                },
                {
                    "delete": {
                        "id": "raw_captures:record-deleted",
                        "organization_id": "org-1",
                    }
                },
            ]
        }
    ]

    refs = raw_changefeed._raw_capture_refs_for_org(rows, organization_id="org-1")

    assert refs == [raw_changefeed.RawCaptureChangeRef("raw-a", "org-1")]


@pytest.mark.asyncio
async def test_pending_ids_are_retried_on_the_next_poll_and_then_cleared(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A cursor left carrying an undelivered id, as an enqueue failure leaves it.
    client = FakeChangefeedClient(
        cursor_rows=[{"versionstamp": 5, "metadata": {"pending_raw_memory_ids": ["raw-old"]}}],
        change_rows=[
            {
                "versionstamp": 9,
                "changes": [
                    {
                        "update": {
                            "uuid": "raw-new",
                            "organization_id": "org-1",
                        }
                    }
                ],
            }
        ],
        update_returns_row=True,
    )
    monkeypatch.setattr(raw_changefeed, "surreal_content_client", _client_context(client))
    enqueue = AsyncMock(return_value="job-2")
    monkeypatch.setattr(raw_changefeed.job_queue, "enqueue_raw_promotion", enqueue)
    monkeypatch.setattr(raw_changefeed, "publish_raw_capture_changed", AsyncMock())

    result = await raw_changefeed.poll_raw_capture_changefeed({}, "org-1")

    # The carried id rides along with the new one rather than being lost.
    assert enqueue.await_args.kwargs["raw_memory_ids"] == ["raw-old", "raw-new"]
    assert result["attempted_raw_memory_ids"] == ["raw-old", "raw-new"]
    # A successful enqueue clears the carry, so it is not retried forever.
    assert result["pending_raw_memory_ids"] == []
    assert client.updated_records[0]["metadata"]["pending_raw_memory_ids"] == []


@pytest.mark.asyncio
async def test_a_quiet_poll_still_persists_a_cleared_carry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # No new changes, but a carry to drain: the cursor must still be written,
    # or the pending set would be replayed forever.
    client = FakeChangefeedClient(
        cursor_rows=[{"versionstamp": 5, "metadata": {"pending_raw_memory_ids": ["raw-old"]}}],
        change_rows=[],
        update_returns_row=True,
    )
    monkeypatch.setattr(raw_changefeed, "surreal_content_client", _client_context(client))
    enqueue = AsyncMock(return_value="job-3")
    monkeypatch.setattr(raw_changefeed.job_queue, "enqueue_raw_promotion", enqueue)
    monkeypatch.setattr(raw_changefeed, "publish_raw_capture_changed", AsyncMock())

    result = await raw_changefeed.poll_raw_capture_changefeed({}, "org-1")

    assert enqueue.await_args.kwargs["raw_memory_ids"] == ["raw-old"]
    assert result["next_versionstamp"] == 5
    assert client.updated_records != []
    assert client.updated_records[0]["metadata"]["pending_raw_memory_ids"] == []


@pytest.mark.asyncio
async def test_carry_is_capped_and_the_overflow_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    overflow = raw_changefeed._MAX_PENDING_RAW_MEMORY_IDS + 3
    client = FakeChangefeedClient(
        cursor_rows=[{"versionstamp": 1, "metadata": {}}],
        change_rows=[
            {
                "versionstamp": 2,
                "changes": [
                    {"update": {"uuid": f"raw-{index}", "organization_id": "org-1"}}
                    for index in range(overflow)
                ],
            }
        ],
        update_returns_row=True,
    )
    monkeypatch.setattr(raw_changefeed, "surreal_content_client", _client_context(client))
    monkeypatch.setattr(
        raw_changefeed.job_queue,
        "enqueue_raw_promotion",
        AsyncMock(side_effect=RuntimeError("queue down")),
    )

    result = await raw_changefeed.poll_raw_capture_changefeed({}, "org-1")

    assert len(result["pending_raw_memory_ids"]) == raw_changefeed._MAX_PENDING_RAW_MEMORY_IDS
    assert result["dropped_raw_memory_count"] == 3
    metadata = client.updated_records[0]["metadata"]
    assert metadata["dropped_raw_memory_count"] == 3


@pytest.mark.asyncio
async def test_an_embedded_database_is_read_on_from_the_saved_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The engine of releases up to 1.10.0 returned nothing after the first poll."""
    client = SurrealContentClient(
        url=f"surrealkv://{tmp_path / 'store'}", namespace="content", database="content"
    )

    async def capture(*names: str) -> None:
        for name in names:
            await client.execute_query(
                "CREATE raw_captures CONTENT $record;",
                record={"uuid": name, "organization_id": "org"},
            )

    async def changed() -> list[list[str]]:
        polled = await raw_changefeed.poll_all_raw_capture_changefeeds({}, limit=100)
        return [result["changed_raw_memory_ids"] for result in polled["results"]]

    @asynccontextmanager
    async def session() -> AsyncIterator[SurrealContentClient]:
        yield client

    monkeypatch.setattr(raw_changefeed, "surreal_content_client", session)
    monkeypatch.setattr(
        raw_changefeed.job_queue, "enqueue_raw_promotion", AsyncMock(return_value="job")
    )
    monkeypatch.setattr("sibyl.api.pubsub.publish_event", AsyncMock())
    try:
        await client.execute_query_batch(
            "DEFINE TABLE raw_captures SCHEMALESS CHANGEFEED 1h; "
            "DEFINE TABLE content_changefeed_cursors SCHEMALESS;"
        )
        await capture("raw-0", "raw-1")
        polls = [await changed(), await changed()]
        await capture("raw-2")
        polls += [await changed(), await changed()]
    finally:
        await client.close()

    assert polls == [[["raw-0", "raw-1"]], [], [["raw-2"]], []]
