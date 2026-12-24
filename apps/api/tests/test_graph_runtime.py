from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sibyl.persistence import graph_runtime
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType


class _ProjectDeleteDriver:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query_raw(self, query: str, **params: object) -> object:
        self.calls.append((query, params))
        return {
            "result": [
                {"status": "OK", "result": []},
                {"status": "OK", "result": []},
                {"status": "OK", "result": []},
            ]
        }


class _StatsDriver:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def execute_query(self, query: str, **params: object) -> object:
        self.queries.append(query)
        if "FROM episode" in query or "FROM mentions" in query:
            raise AssertionError("archive-only graph tables must not feed live stats")
        if "FROM community" in query or "FROM saga" in query:
            raise AssertionError("dead graph tables must not feed live stats")
        if "FROM entity" in query and "GROUP BY entity_type" in query:
            return [
                {"entity_type": "task", "cnt": 2},
                {"entity_type": "community", "cnt": 3},
            ]
        if "FROM relates_to" in query and "GROUP BY name" in query:
            return [{"relationship_type": "depends_on", "cnt": 1}]
        return []


class _StatsPayloadClient:
    def __init__(self) -> None:
        self.queries: list[str] = []

    async def execute_query(self, query: str, **params: object) -> object:
        self.queries.append(query)
        return [
            {
                "entity_types": [
                    {"entity_type": "task", "cnt": 2},
                    {"entity_type": "community", "cnt": 3},
                ],
            }
        ]


@pytest.mark.asyncio
async def test_graph_entity_store_get_many_delegates_large_inputs_once() -> None:
    entity_ids = [f"entity-{index}" for index in range(512)]
    entity = Entity(id="entity-0", entity_type=EntityType.NOTE, name="First")
    manager = SimpleNamespace(
        get=AsyncMock(),
        get_many=AsyncMock(return_value=[entity]),
    )
    store = graph_runtime.GraphEntityStore(manager, driver=object(), group_id="org-123")

    entities = await store.get_many(entity_ids)

    assert entities == [entity]
    manager.get_many.assert_awaited_once_with(entity_ids)
    manager.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_delete_project_graph_data_sweeps_project_scoped_graph(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    driver = _ProjectDeleteDriver()

    monkeypatch.setattr(
        graph_runtime,
        "_get_graph_runtime",
        AsyncMock(return_value=SimpleNamespace(client=driver)),
    )

    await graph_runtime.delete_project_graph_data("org-123", "project-alpha")

    assert len(driver.calls) == 1
    query, params = driver.calls[0]
    assert "BEGIN TRANSACTION;" in query
    assert "LET $project_entity_ids" in query
    assert "LET $project_episode_ids" in query
    assert "DELETE FROM relates_to" in query
    assert "DELETE FROM mentions" in query
    assert "DELETE FROM has_episode" not in query
    assert "DELETE FROM next_episode" not in query
    assert "DELETE FROM has_member" not in query
    assert "DELETE FROM entity" in query
    assert "DELETE FROM episode" in query
    assert "COMMIT TRANSACTION;" in query
    assert params == {"group_id": "org-123", "project_id": "project-alpha"}


@pytest.mark.asyncio
async def test_graph_search_index_stats_skips_archive_only_tables() -> None:
    driver = _StatsDriver()
    index = graph_runtime.GraphSearchIndex(
        driver,
        "org-123",
        SimpleNamespace(),
    )

    stats = await index.stats()

    assert stats.entities_by_type == {"task": 2, "community": 3}
    assert stats.relationships_by_type == {"depends_on": 1}
    assert all("FROM episode" not in query for query in driver.queries)
    assert all("FROM mentions" not in query for query in driver.queries)
    assert all("FROM community" not in query for query in driver.queries)
    assert all("FROM saga" not in query for query in driver.queries)


@pytest.mark.asyncio
async def test_graph_stats_payload_skips_archive_only_tables(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _StatsPayloadClient()
    monkeypatch.setattr(
        graph_runtime,
        "_get_graph_runtime",
        AsyncMock(return_value=SimpleNamespace(client=client)),
    )

    payload = await graph_runtime._graph_stats_payload("org-123")

    assert payload["entity_counts"]["task"] == 2
    assert payload["entity_counts"]["community"] == 3
    assert payload["entity_counts"]["episode"] == 0
    assert all("episode_count" not in query for query in client.queries)
    assert all("community_count" not in query for query in client.queries)
    assert all("saga_count" not in query for query in client.queries)


@pytest.mark.asyncio
async def test_graph_stats_payload_counts_once_per_org_until_a_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every entities page, dashboard and search render asks for the counts.

    The count is a full table scan, so a burst of those is served from one
    scan per organization and the write path's broadcast drops it.
    """
    from sibyl.persistence.read_memo import invalidate_org_read_memos, reset_org_read_memos

    reset_org_read_memos()
    client = _StatsPayloadClient()
    monkeypatch.setattr(
        graph_runtime,
        "_get_graph_runtime",
        AsyncMock(return_value=SimpleNamespace(client=client)),
    )
    try:
        first = await graph_runtime.get_graph_stats_payload("org-123")
        second = await graph_runtime.get_graph_stats_payload("org-123")
        assert first == second
        assert len(client.queries) == 1
        assert graph_runtime.peek_graph_stats_payload("org-123") == first
        assert graph_runtime.peek_graph_stats_payload("org-456") is None

        await graph_runtime.get_graph_stats_payload("org-456")
        assert len(client.queries) == 2

        invalidate_org_read_memos("org-123")
        assert graph_runtime.peek_graph_stats_payload("org-123") is None
        await graph_runtime.get_graph_stats_payload("org-123")
        assert len(client.queries) == 3
    finally:
        reset_org_read_memos()


def test_graph_runtime_contains_only_the_native_driver_construction_path() -> None:
    source = Path(graph_runtime.__file__).read_text()
    tree = ast.parse(source)
    function_names = {
        node.name
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    string_literals = {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }

    assert "from_client" not in function_names
    assert "_driver_for_client" not in function_names
    assert "_native_driver_for_client" not in function_names
    assert "_surreal_driver_for" not in function_names
    assert all("MATCH (" not in literal for literal in string_literals)


@pytest.mark.asyncio
async def test_graph_query_adapter_binds_the_native_runtime_directly() -> None:
    client = SimpleNamespace()
    entity_manager = SimpleNamespace()
    relationship_manager = SimpleNamespace()
    runtime = SimpleNamespace(
        client=client,
        entity_manager=entity_manager,
        relationship_manager=relationship_manager,
    )

    adapter = graph_runtime.GraphQueryAdapter(runtime, "org-123")

    assert adapter._client is client
    assert adapter._entities is entity_manager
    assert adapter._relationships is relationship_manager
    assert adapter._group_id == "org-123"


@pytest.mark.asyncio
async def test_graph_read_service_bundle_uses_native_related_pairs() -> None:
    entity = Entity(id="task-1", entity_type=EntityType.TASK, name="Task")
    related = Entity(id="topic-1", entity_type=EntityType.TOPIC, name="Topic")
    relationship = Relationship(
        id="rel-task-topic",
        relationship_type=RelationshipType.RELATED_TO,
        source_id="task-1",
        target_id="topic-1",
    )
    entity_store = SimpleNamespace(
        get=AsyncMock(return_value=entity),
        get_many=AsyncMock(return_value=[]),
    )
    relationship_store = SimpleNamespace(
        get_related_entities=AsyncMock(return_value=[(related, relationship)]),
        list_for_entity=AsyncMock(return_value=[]),
    )
    service = graph_runtime.GraphReadServiceAdapter(
        SimpleNamespace(entities=entity_store, relationships=relationship_store)
    )

    bundle = await service.get_entity_bundle("task-1")

    assert bundle is not None
    assert bundle.entity == entity
    assert bundle.related_entities == [related]
    assert bundle.relationships == [relationship]
    relationship_store.get_related_entities.assert_awaited_once_with(
        "task-1", limit=50, include_own_passages=False
    )
    relationship_store.list_for_entity.assert_not_awaited()
    entity_store.get_many.assert_not_awaited()
