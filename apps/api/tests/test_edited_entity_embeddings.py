"""An edit re-embeds the row it changed without another edit's revision moving."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl.jobs import entities as jobs
from sibyl_core.embeddings.providers import DeterministicEmbeddingProvider, EmbeddingMetadata
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import memory_embedding
from sibyl_core.services.graph import EntityManager, RelationshipManager
from sibyl_core.services.graph_client import SurrealGraphClient, prepare_graph_schema


@asynccontextmanager
async def unlocked(*_args, **_kwargs):
    yield "owned-test-lock"


@pytest.fixture
async def graph(monkeypatch):
    org = "edited-" + uuid4().hex
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="offline",
            dimensions=1024,
            cache_namespace=org,
            tokenizer_estimate_method="utf8-byte-length",
        )
    )
    client = SurrealGraphClient(group_id=org, url="memory://")
    runtime = SimpleNamespace(
        client=client,
        entity_manager=EntityManager(client, group_id=org, embedding_provider=provider),
        relationship_manager=RelationshipManager(client, group_id=org, embedding_provider=provider),
    )
    queue = AsyncMock()
    monkeypatch.setattr(jobs, "get_surreal_graph_runtime", AsyncMock(return_value=runtime))
    monkeypatch.setattr(jobs, "configured_embedding_provider", lambda: provider)
    monkeypatch.setattr(jobs, "_safe_broadcast", AsyncMock())
    monkeypatch.setattr(memory_embedding, "get_queue_port", lambda: queue)
    monkeypatch.setattr("sibyl.locks.entity_lock", unlocked)
    try:
        await prepare_graph_schema(client)
        yield SimpleNamespace(
            org=org,
            manager=runtime.entity_manager,
            enqueue=queue.enqueue_entity_embedding_backfill,
        )
    finally:
        await client.close()


async def edit(graph, kind: str, updates: dict[str, object]) -> None:
    if kind == "task":
        await jobs.update_task({}, "row", updates, graph.org)
    else:
        await jobs.update_entity({}, "row", updates, kind, graph.org)


@pytest.mark.parametrize("kind", ["task", "topic"])
async def test_an_edit_queues_the_vector_of_its_new_text(graph, kind):
    await graph.manager.create(Entity(id="row", entity_type=EntityType(kind), name="Old name"))
    before = await graph.manager.get("row")

    await edit(graph, kind, {"name": "the kiln fires at cone six"})

    graph.enqueue.assert_awaited_once()
    edited = await graph.manager.get("row")
    assert edited.embedding is None
    result = await jobs.backfill_entity_embeddings({}, **graph.enqueue.await_args.kwargs)
    after = await graph.manager.get("row")
    assert result["entity_ids"] == ["row"]
    assert after.embedding
    assert after.embedding != before.embedding
    # The next guarded edit names the revision the last one returned.
    assert after.revision == edited.revision
    assert after.updated_at == edited.updated_at


async def test_an_edit_that_keeps_the_text_queues_nothing(graph):
    await graph.manager.create(Entity(id="row", entity_type=EntityType.TASK, name="Same name"))

    await edit(graph, "task", {"priority": "high"})

    graph.enqueue.assert_not_awaited()
    assert (await graph.manager.get("row")).embedding


async def test_a_lost_queue_does_not_fail_the_edit(graph):
    await graph.manager.create(Entity(id="row", entity_type=EntityType.TOPIC, name="Old name"))
    graph.enqueue.side_effect = RuntimeError("queue is down")

    await edit(graph, "topic", {"name": "New name"})

    edited = await graph.manager.get("row")
    assert edited.name == "New name"
    assert edited.metadata["embedding_metadata"]
