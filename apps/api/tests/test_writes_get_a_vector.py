"""Every way of storing a memory gives it a vector, or leaves it owed one."""

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl.api.routes import tasks
from sibyl.crawler import graph_integration
from sibyl.crawler.pipeline import IngestionPipeline
from sibyl.jobs import entities as jobs, pending
from sibyl_core.auth.memory_policy import MemoryPolicyAction, MemoryPolicyDecision
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.models.tasks import Task, TaskStatus
from sibyl_core.services.graph import EntityManager, RelationshipManager
from sibyl_core.services.graph_embedding_sweep import sweep_graph_embeddings
from tests.test_edited_entity_embeddings import graph as graph  # noqa: PLC0414


@pytest.fixture
def bound(graph, monkeypatch):
    """A runtime that embeds only when its caller hands it a provider, like the real one."""
    client = graph.manager._client
    provider = graph.manager._embedding_provider

    async def bind(group_id, *, embedding_provider=None, **_options):
        return SimpleNamespace(
            client=client,
            entity_manager=EntityManager(
                client, group_id=group_id, embedding_provider=embedding_provider
            ),
            relationship_manager=RelationshipManager(
                client, group_id=group_id, embedding_provider=embedding_provider
            ),
        )

    monkeypatch.setattr(jobs, "get_surreal_graph_runtime", bind)
    monkeypatch.setattr("sibyl_core.services.graph.get_surreal_graph_runtime", bind)
    monkeypatch.setattr(
        "sibyl_core.embeddings.providers.configured_embedding_provider", lambda: provider
    )
    return SimpleNamespace(org=graph.org, client=client, manager=graph.manager, bind=bind)


async def _project(bound) -> None:
    await bound.manager.create_direct_bulk(
        [Entity(id="project", entity_type=EntityType.PROJECT, name="Project")]
    )


async def _by_type(bound, entity_type: EntityType) -> Entity:
    [found] = await bound.manager.list_by_type(entity_type)
    return await bound.manager.get(found.id)


async def test_a_task_made_over_http_gets_a_vector(bound) -> None:
    await _project(bound)
    runtime = await bound.bind(bound.org, embedding_provider=bound.manager._embedding_provider)
    request = tasks.CreateTaskRequest(title="Ship it", project_id="project")

    person = SimpleNamespace(id=uuid4())
    await tasks._create_task_under_epic(
        runtime, request, person, SimpleNamespace(), task_id="task", interrupted=False
    )

    assert (await bound.manager.get("task")).embedding


@pytest.mark.parametrize("kind", [EntityType.EPISODE, EntityType.PROCEDURE])
async def test_a_finished_tasks_learning_gets_a_vector(bound, monkeypatch, kind) -> None:
    allowed = MemoryPolicyDecision(
        action=MemoryPolicyAction.WRITE,
        allowed=True,
        reason="project_member",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project",
    )
    monkeypatch.setattr(
        jobs, "_authorize_learning_job_write", AsyncMock(return_value=(allowed, None))
    )
    task = Task(
        id="task",
        name="Ship it",
        title="Ship it",
        project_id="project",
        status=TaskStatus.DONE,
        learnings="1. Freeze the branch.\n2. Tag the release.",
    )
    await _project(bound)
    await bound.manager.create_direct(task)
    job = (
        jobs.create_learning_episode
        if kind is EntityType.EPISODE
        else jobs.create_learning_procedure
    )

    await job({}, task.model_dump(mode="json"), bound.org)

    assert (await _by_type(bound, kind)).embedding


async def test_a_note_held_until_its_task_existed_gets_a_vector(bound, monkeypatch) -> None:
    await bound.manager.create_direct(
        Entity(id="task", entity_type=EntityType.TASK, name="Ship it")
    )
    held = {
        "op_id": "op",
        "operation": "add_note",
        "payload": {"note_id": "note", "content": "Ship on Friday."},
    }
    monkeypatch.setattr(pending, "get_pending_operations", AsyncMock(return_value=[held]))
    monkeypatch.setattr(pending, "clear_pending_operations", AsyncMock())

    await pending.process_pending_operations("task", bound.org)

    assert (await bound.manager.get("note")).embedding


@pytest.mark.parametrize("source", ["extracted", "local file"])
async def test_what_a_crawl_adds_is_embedded_by_the_sweep(bound, source) -> None:
    manager = graph_integration._entity_manager(bound.client, bound.org)
    if source == "extracted":
        service = graph_integration.GraphIntegrationService(
            bound.client, bound.org, create_new_entities=True
        )
        _links, errors = await service._create_entities_for_unlinked(
            [
                graph_integration.ExtractedEntity(
                    name="Retry budget",
                    entity_type="pattern",
                    description="Cap the retries a client may spend.",
                    confidence=0.9,
                )
            ]
        )
        assert errors == 0
    else:
        pipeline = IngestionPipeline(bound.org)
        pipeline._entity_manager = manager
        assert await pipeline._create_guidance_entity(
            SimpleNamespace(
                id=uuid4(),
                source_id=uuid4(),
                url="file:///guides/release-steps.md",
                title="Release steps",
                content="Freeze the branch.",
                word_count=3,
                headings=[],
            )
        )

    swept = await sweep_graph_embeddings(
        SimpleNamespace(client=bound.client),
        embedding_provider=bound.manager._embedding_provider,
    )

    assert (swept.recovered, swept.pending) == (1, 0)
