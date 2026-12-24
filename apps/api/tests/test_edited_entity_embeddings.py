"""An edit re-embeds the row it changed without another edit's revision moving."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

import sibyl.mcp_tools.context as mcp_context
from sibyl.jobs import entities as jobs
from sibyl.mcp_tools.context import McpContext
from sibyl.mcp_tools.management import _manage_mcp_action
from sibyl.persistence.graph_runtime import get_entity_graph_runtime
from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema
from sibyl_core.embeddings.providers import DeterministicEmbeddingProvider, EmbeddingMetadata
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import content_client, memory_embedding
from sibyl_core.services.graph import EntityManager, RelationshipManager
from sibyl_core.services.graph_client import SurrealGraphClient, prepare_graph_schema
from tests.test_routes_entities_unfinished import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    world as world,  # noqa: PLC0414
)


@asynccontextmanager
async def unlocked(*_args, **_kwargs):
    yield "owned-test-lock"


def offline_provider() -> DeterministicEmbeddingProvider:
    return DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="offline",
            dimensions=1024,
            cache_namespace="edited-" + uuid4().hex,
            tokenizer_estimate_method="utf8-byte-length",
        )
    )


@pytest.fixture
async def graph(monkeypatch):
    org = "edited-" + uuid4().hex
    provider = offline_provider()
    client = SurrealGraphClient(group_id=org, url="memory://")
    # A row's text is embedded once the content store says that readers are served it.
    content = SurrealContentClient(url="memory://")
    monkeypatch.setattr(
        content_client, "get_shared_surreal_content_client", AsyncMock(return_value=content)
    )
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
        await bootstrap_content_schema(content)
        yield SimpleNamespace(
            org=org,
            manager=runtime.entity_manager,
            enqueue=queue.enqueue_entity_embedding_backfill,
        )
    finally:
        await content.close()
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


@pytest.mark.parametrize("through", ["http", "manage"])
@pytest.mark.parametrize("guarded", [False, True])
async def test_a_task_edited_while_its_caller_waits_queues_the_vector_too(
    world, monkeypatch, through, guarded
):
    client = (await get_entity_graph_runtime(world.id)).client
    manager = EntityManager(client, group_id=world.id, embedding_provider=offline_provider())
    await manager.create(
        Entity(
            id="row",
            entity_type=EntityType.TASK,
            name="Old name",
            metadata={"project_id": world.shared, "status": "todo"},
        )
    )
    queue = AsyncMock()
    monkeypatch.setattr(memory_embedding, "get_queue_port", lambda: queue)
    edits: dict[str, object] = {"title": "the kiln fires at cone six"}
    if guarded:
        edits["expected_revision"] = (await manager.get("row")).revision

    if through == "http":
        async with client_for(world, world.ada) as http:
            # A guarded update always runs inline, so it needs no ``sync``.
            answer = await http.patch(
                "/api/tasks/row", params={} if guarded else {"sync": "true"}, json=edits
            )
        assert answer.status_code == 200, answer.text
    else:
        caller = McpContext(org_id=world.id, user_id=world.ada, scopes=["mcp"])
        monkeypatch.setattr(mcp_context, "require_context", AsyncMock(return_value=caller))
        answer = await _manage_mcp_action(action="update_task", entity_id="row", data=edits)
        assert answer["success"], answer

    queue.enqueue_entity_embedding_backfill.assert_awaited_once()
    job = queue.enqueue_entity_embedding_backfill.await_args.kwargs
    assert job["group_id"] == world.id
    assert [row["name"] for row in job["entities_data"]] == [edits["title"]]
