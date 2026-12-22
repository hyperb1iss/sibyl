"""A small recall scope is scored exactly through its index; a large one walks the HNSW index.

A scope filter inside the HNSW bracket makes the walk visit captures until
enough of them pass. On SurrealDB 4.0.1 with 9,800 captures that took 1.8 s
for a range of 112 captures and 2.1 s to return nothing from an empty scope;
the exact read of the same ranges took 27 ms and 7 ms and returned the same
rows in the same order.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest

from sibyl_core.services import content_client, content_models, content_raw_recall
from sibyl_core.services.content_raw_recall import (
    RAW_CAPTURE_EXACT_SCAN_MAX_ROWS,
    _raw_scope_index_ranges,
    _raw_vector_exact_index,
    _recall_raw_memory_vector,
)

PRIVATE = {"organization_id": "org", "memory_scope": "private", "principal_id": "owner"}
PROJECT = {"organization_id": "org", "memory_scope": "project", "scope_key": "p1"}
DIARY = {**PRIVATE, "agent_id": "nova"}


class _CountingClient:
    """Answers scope counts by the range they name and records every statement."""

    def __init__(self, *, scope: object, project: object = None, agent: object = None) -> None:
        self.totals = {"scope": scope, "project": project, "agent": agent}
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> object:
        self.calls.append((query, params))
        if "count() AS total" not in query:
            return [{"status": "OK", "result": []}]
        if "agent_id" in params:
            total = self.totals["agent"]
        else:
            total = self.totals["project" if "project_id" in params else "scope"]
        if isinstance(total, BaseException):
            raise total
        return [{"status": "OK", "result": [{"total": total}]}]

    async def execute_query_raw(self, query: str, **params: object) -> object:
        self.calls.append((query, params))
        return {"id": "fake", "result": [{"status": "OK", "result": []}]}

    def counts(self) -> list[str]:
        return [query for query, _ in self.calls if "count() AS total" in query]


def _query_embedding() -> content_raw_recall.RawQueryEmbedding:
    space = content_models.RawEmbeddingSpace(
        provider="deterministic", model="unit-test", dimensions=2
    )
    return content_raw_recall.RawQueryEmbedding([1.0, 0.0], space)


def test_scope_ranges_follow_the_scope_parameters() -> None:
    assert [(r.index, r.fields) for r in _raw_scope_index_ranges(PRIVATE)] == [
        ("idx_raw_captures_private_recent", ("organization_id", "memory_scope", "principal_id"))
    ]
    assert [(r.index, r.fields) for r in _raw_scope_index_ranges(PROJECT)] == [
        ("idx_raw_captures_scope", ("organization_id", "memory_scope", "scope_key"))
    ]
    unkeyed = {"organization_id": "org", "memory_scope": "organization"}
    assert [(r.index, r.fields) for r in _raw_scope_index_ranges(unkeyed)] == [
        ("idx_raw_captures_scope", ("organization_id", "memory_scope"))
    ]
    narrowed = _raw_scope_index_ranges({**PRIVATE, "project_id": "p1"})
    assert [(r.index, r.fields) for r in narrowed] == [
        ("idx_raw_captures_private_recent", ("organization_id", "memory_scope", "principal_id")),
        ("idx_raw_captures_project", ("organization_id", "project_id")),
    ]
    assert [(r.index, r.fields) for r in _raw_scope_index_ranges(DIARY)] == [
        ("idx_raw_captures_agent", ("organization_id", "agent_id")),
        ("idx_raw_captures_private_recent", ("organization_id", "memory_scope", "principal_id")),
    ]


@pytest.mark.asyncio
async def test_a_scope_within_the_cap_is_read_through_its_own_index() -> None:
    client = _CountingClient(scope=RAW_CAPTURE_EXACT_SCAN_MAX_ROWS)

    assert await _raw_vector_exact_index(client, PROJECT) == "idx_raw_captures_scope"
    [count] = client.counts()
    assert "organization_id = $organization_id AND memory_scope = $memory_scope" in count
    assert "scope_key = $scope_key" in count
    assert client.calls[0][1] == PROJECT


@pytest.mark.asyncio
async def test_a_large_scope_narrowed_to_a_small_project_reads_the_project_index() -> None:
    client = _CountingClient(scope=RAW_CAPTURE_EXACT_SCAN_MAX_ROWS + 1, project=40)

    params = {**PRIVATE, "project_id": "p1"}
    assert await _raw_vector_exact_index(client, params) == "idx_raw_captures_project"
    assert len(client.counts()) == 2
    assert client.calls[1][1] == {"organization_id": "org", "project_id": "p1"}


@pytest.mark.asyncio
async def test_a_scope_past_the_cap_walks_the_vector_index() -> None:
    client = _CountingClient(
        scope=RAW_CAPTURE_EXACT_SCAN_MAX_ROWS + 1, project=RAW_CAPTURE_EXACT_SCAN_MAX_ROWS + 1
    )

    assert await _raw_vector_exact_index(client, {**PRIVATE, "project_id": "p1"}) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("unreadable", [None, "many", True, RuntimeError("count unavailable")])
async def test_an_unreadable_count_leaves_the_lane_on_the_walk(unreadable: object) -> None:
    client = _CountingClient(scope=unreadable)

    assert await _raw_vector_exact_index(client, PROJECT) is None


@pytest.mark.asyncio
async def test_a_small_scope_is_scored_exactly_with_the_walks_filters_and_order() -> None:
    client = _CountingClient(scope=3)

    rows = await _recall_raw_memory_vector(
        client,
        where_clause="organization_id = $organization_id AND memory_scope = $memory_scope "
        "AND scope_key = $scope_key",
        params=PROJECT,
        query_embedding=_query_embedding(),
        as_of=None,
        limit=2,
    )

    assert rows == []
    statement, params = client.calls[-1]
    assert "vector::similarity::cosine(embedding, $query_embedding) AS score" in statement
    assert "embedding <|" not in statement
    assert "idx_raw_captures_embedding" not in statement
    # Scope, then model, then the guards that keep an unusable vector out.
    assert (
        "scope_key = $scope_key AND metadata.embedding_metadata.provider = "
        "$query_embedding_provider" in statement
    )
    assert (
        "metadata.embedding_metadata.dimensions = $query_embedding_dimensions "
        "AND embedding != NONE AND array::len(embedding) = $query_embedding_length) "
        "ORDER BY score DESC, captured_at DESC LIMIT $candidate_limit;" in statement
    )
    assert params["query_embedding_length"] == 2
    assert params["candidate_limit"] == 8
    assert params["query_embedding"] == [1.0, 0.0]


@pytest.mark.asyncio
async def test_a_large_scope_keeps_the_filtered_hnsw_read() -> None:
    client = _CountingClient(scope=RAW_CAPTURE_EXACT_SCAN_MAX_ROWS + 1)

    await _recall_raw_memory_vector(
        client,
        where_clause="organization_id = $organization_id AND memory_scope = $memory_scope "
        "AND scope_key = $scope_key",
        params=PROJECT,
        query_embedding=_query_embedding(),
        as_of=None,
        limit=2,
    )

    statement, params = client.calls[-1]
    assert "FROM raw_captures WITH INDEX idx_raw_captures_embedding" in statement
    assert "embedding <|8, 40|> $query_embedding" in statement
    assert "vector::similarity::cosine" not in statement
    assert "query_embedding_length" not in params


@pytest.mark.asyncio
async def test_a_diary_in_a_large_private_scope_reads_the_agent_index_after_one_count() -> None:
    client = _CountingClient(scope=RAW_CAPTURE_EXACT_SCAN_MAX_ROWS + 1, agent=18)

    assert await _raw_vector_exact_index(client, DIARY) == "idx_raw_captures_agent"
    assert client.calls[0][1] == {"organization_id": "org", "agent_id": "nova"}
    assert len(client.counts()) == 1


async def _recall_diary(
    monkeypatch: pytest.MonkeyPatch, client: _CountingClient, *, lane_skip: str | None = None
) -> tuple[content_models.RawMemoryRecallResult, list[str]]:
    """Recall the diary with nothing matching, so every lane runs; returns the reads too."""

    @asynccontextmanager
    async def session():
        yield client

    async def embedding(_query: str) -> content_raw_recall.RawQueryEmbedding:
        return _query_embedding()

    async def lane_ready(*_args: object) -> str | None:
        return lane_skip

    monkeypatch.setattr(content_client, "surreal_content_client", session)
    monkeypatch.setattr(content_raw_recall, "raw_memory_query_embedding", embedding)
    monkeypatch.setattr(content_raw_recall, "_raw_vector_lane_skip", lane_ready)
    monkeypatch.setattr(content_raw_recall, "_raw_index_hint", lambda index: f" WITH INDEX {index}")

    result = await content_raw_recall.recall_raw_memory_with_sources(
        organization_id="org", principal_id="owner", query="handoff notes", agent_id="nova"
    )

    assert result.memories == ()
    return result, [query for query, _ in client.calls if "count() AS total" not in query]


@pytest.mark.asyncio
async def test_an_agent_that_wrote_nothing_costs_one_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _CountingClient(scope=RAW_CAPTURE_EXACT_SCAN_MAX_ROWS + 1, agent=0)

    result, reads = await _recall_diary(monkeypatch, client)

    assert reads == []
    assert not result.failures
    assert len(client.counts()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [0, 18])
async def test_diary_health_does_not_tell_whether_someone_else_wrote_one(
    monkeypatch: pytest.MonkeyPatch, rows: int
) -> None:
    """The count spans principals, so both cases have to report the same failure."""
    client = _CountingClient(scope=RAW_CAPTURE_EXACT_SCAN_MAX_ROWS + 1, agent=rows)

    result, _reads = await _recall_diary(monkeypatch, client, lane_skip="vector_lane_converting")

    assert [(f.source, f.error_type) for f in result.failures] == [
        ("raw_vector", "vector_lane_converting")
    ]


@pytest.mark.asyncio
async def test_every_capture_read_of_a_small_diary_goes_through_the_agent_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _CountingClient(scope=RAW_CAPTURE_EXACT_SCAN_MAX_ROWS + 1, agent=18)

    result, every_read = await _recall_diary(monkeypatch, client)
    reads = [
        query
        for query in every_read
        if "FROM raw_captures" in query and "agent_id = $agent_id" in query
    ]

    assert not result.failures

    # The vector read, both sides of the coverage probe, and the lexical fallback.
    assert len(reads) == 4
    assert all("FROM raw_captures WITH INDEX idx_raw_captures_agent " in read for read in reads)


@pytest.mark.asyncio
@pytest.mark.parametrize("rows", [RAW_CAPTURE_EXACT_SCAN_MAX_ROWS + 1, RuntimeError("no count")])
async def test_a_large_or_uncounted_diary_reads_as_any_other_scope(
    monkeypatch: pytest.MonkeyPatch, rows: object
) -> None:
    client = _CountingClient(scope=RAW_CAPTURE_EXACT_SCAN_MAX_ROWS + 1, agent=rows)

    _result, reads = await _recall_diary(monkeypatch, client)

    assert reads
    assert not any("idx_raw_captures_agent" in read for read in reads)
