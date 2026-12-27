"""The window between correcting a capture and projecting it into the graph.

`remember` writes the capture and the graph row, queues the work that follows
from the row, and hands back an id the caller can correct immediately. The
queued payload was serialized before the correction existed, so a worker that
trusted it would cut passages from a memory that has since been retired.

These tests save, correct and run the real `create_entity` job against a real
embedded graph, and read the result back through `compile_context`, because the
claim being made is about what an agent can recall, not about which keys a dict
carries.
"""

from __future__ import annotations

import uuid as uuid_module
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio

import sibyl_core.tools.add as add_module
from sibyl.jobs.entities import create_entity
from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema
from sibyl_core.embeddings.providers import DeterministicEmbeddingProvider, EmbeddingMetadata
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import content_client
from sibyl_core.services.content_raw_persistence import save_raw_memory
from sibyl_core.services.graph import (
    EntityManager,
    RelationshipManager,
    SurrealGraphClient,
    prepare_graph_schema,
)
from sibyl_core.services.memory_correction import apply_memory_correction
from sibyl_core.services.surreal_content import MemoryScope, RawMemory
from sibyl_core.tools import context as context_module

PROJECT_ID = "proj-correction-race"
PRINCIPAL = "user-correction-race"
RAW_MEMORY_ID = "raw-corrected-capture"


class _Runtime:
    def __init__(self, client: Any, entities: Any, relationships: Any, group_id: str) -> None:
        self.client = client
        self.entity_manager = entities
        self.relationship_manager = relationships
        self.group_id = group_id


@pytest_asyncio.fixture
async def graph(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Runtime]:
    group_id = f"correction-race-{uuid_module.uuid4().hex[:12]}"
    client = SurrealGraphClient(group_id=group_id, url="memory://")
    await client.connect()
    await prepare_graph_schema(client)
    content = SurrealContentClient(
        url="memory://", namespace=f"correction_race_{uuid_module.uuid4().hex}"
    )
    await bootstrap_content_schema(content, reset=True)

    @asynccontextmanager
    async def content_session():
        yield content

    monkeypatch.setattr(content_client, "surreal_content_client", content_session)
    await save_raw_memory(_capture(group_id), embedding_provider=None)
    runtime = _Runtime(
        client,
        EntityManager(client, group_id=group_id),
        RelationshipManager(client, group_id=group_id),
        group_id,
    )

    async def runtime_factory(requested_group_id: str, **_kwargs: object) -> _Runtime:
        assert str(requested_group_id) == group_id
        return runtime

    import sibyl.jobs.entities as jobs_entities
    from sibyl_core.retrieval import _search_database as search_database
    from sibyl_core.services import memory_lifecycle

    monkeypatch.setattr(jobs_entities, "get_surreal_graph_runtime", runtime_factory)
    monkeypatch.setattr(add_module, "get_surreal_graph_runtime", runtime_factory)
    monkeypatch.setattr(memory_lifecycle, "get_surreal_graph_runtime", runtime_factory)
    monkeypatch.setattr(search_database, "get_surreal_graph_runtime", runtime_factory)
    monkeypatch.setattr(context_module, "get_surreal_graph_runtime", runtime_factory)
    monkeypatch.setattr(context_module, "get_graph_runtime", runtime_factory, raising=False)
    monkeypatch.setattr(context_module, "configured_embedding_provider", lambda: None)
    yield runtime
    await client.close()
    await content.close()


def _capture(organization_id: str) -> RawMemory:
    return RawMemory(
        id=RAW_MEMORY_ID,
        observed_revision=1,
        organization_id=organization_id,
        memory_scope=MemoryScope.PROJECT,
        scope_key=PROJECT_ID,
        project_id=PROJECT_ID,
        source_id="source-corrected-capture",
        principal_id=PRINCIPAL,
        review_state="pending",
        entity_type="pattern",
        title="Deploy to Fly",
        raw_content="We deploy to fly.io.",
        metadata={},
    )


async def _correct(runtime: _Runtime) -> None:
    """What `sibyl correct` does, down to the graph rows that carry the capture."""
    corrected = await apply_memory_correction(
        organization_id=runtime.group_id,
        source_id=RAW_MEMORY_ID,
        principal_id=PRINCIPAL,
        action="mark_wrong",
        reason="we moved",
        accessible_projects={PROJECT_ID},
        writable_projects={PROJECT_ID},
        maintained_projects={PROJECT_ID},
    )
    assert corrected.applied, corrected


async def _is_blocked(runtime: _Runtime, entity_id: str) -> bool:
    row = await runtime.entity_manager.get(entity_id)
    assert row is not None, "the row is still there; it is there retired"
    assert "excluded_from_recall" not in row.metadata
    return bool(
        (row.metadata.get("correction_blockers") or {}).get(RAW_MEMORY_ID, {}).get("blocking")
    )


class _RecordingQueue:
    """Stands in for arq, keeping the payload `add()` actually serialized."""

    def __init__(self) -> None:
        self.payloads: list[dict[str, Any]] = []

    async def enqueue_create_entity(
        self,
        *,
        entity_id: str,
        entity_data: Mapping[str, Any],
        entity_type: str,
        group_id: str,
        relationships: Any = None,
        auto_link_params: Mapping[str, Any] | None = None,
        generate_embeddings: bool = True,
    ) -> str:
        self.payloads.append(dict(entity_data))
        return f"job-{entity_id}"

    async def enqueue_entity_embedding_backfill(self, **_kwargs: object) -> str:
        return "job-backfill"


async def _queued_payload(monkeypatch: pytest.MonkeyPatch, group_id: str) -> dict[str, Any]:
    """The payload the real `add()` puts on the queue, not one built by hand.

    Building it by hand is how the first version of this test hid a defect that
    made the whole reconciliation inert: `add()` strips server-owned keys from
    caller metadata, and the capture pipeline stamps provenance before calling
    it, so the queued payload named no capture at all. A test that supplies
    provenance itself proves nothing about the path that has to supply it.
    """

    body = "\n\n".join(
        f"## Fly section {index}\n\n" + f"fly hosting rollout body line {index} " * 40
        for index in range(4)
    )
    queue = _RecordingQueue()
    monkeypatch.setattr(add_module, "get_queue_port", lambda: queue)

    response = await add_module.add(
        title="Deploy to Fly",
        content=body,
        entity_type="pattern",
        project=PROJECT_ID,
        memory_scope="project",
        scope_key=PROJECT_ID,
        principal_id=PRINCIPAL,
        check_conflicts=False,
        # Exactly what the capture pipeline hands the graph writer: the raw
        # ids on the dedicated argument, and a metadata bag that also carries
        # them and gets them stripped.
        metadata={
            "organization_id": group_id,
            "raw_memory_id": RAW_MEMORY_ID,
            "raw_source_id": "source-corrected-capture",
        },
        capture_provenance={
            "raw_memory_id": RAW_MEMORY_ID,
            "raw_source_id": "source-corrected-capture",
        },
    )

    assert response.success
    assert len(queue.payloads) == 1, "the write has to have gone through the queue"
    return queue.payloads[0]


async def _no_raw_memories(**_kwargs: object) -> list[Any]:
    return []


async def _no_active_work(**_kwargs: object) -> list[Any]:
    return []


async def _no_fallback(**_kwargs: object) -> list[Any]:
    raise AssertionError("compile_context fell back to the non-native search path")


async def _served_ids(runtime: _Runtime, goal: str) -> set[str]:
    pack = await context_module.compile_context(
        goal,
        intent="build",
        project=PROJECT_ID,
        accessible_projects={PROJECT_ID},
        principal_id=PRINCIPAL,
        organization_id=runtime.group_id,
        search_fn=_no_fallback,
        raw_memory_recall_fn=_no_raw_memories,
        active_work_fn=_no_active_work,
        record_exposure=False,
        allowed_memory_scope_keys=None,
    )
    return {item.id for section in pack.sections for item in section.items}


async def _nothing_similar(**_kwargs: object) -> list[Any]:
    return []


async def _run_create_entity(
    runtime: _Runtime,
    monkeypatch: pytest.MonkeyPatch,
    *,
    find_similar: Any = _nothing_similar,
    auto_link_params: dict[str, Any] | None = None,
    corrected_while_queued: bool = False,
) -> dict[str, Any]:
    payload = await _queued_payload(monkeypatch, runtime.group_id)
    if corrected_while_queued:
        await _correct(runtime)
    assert payload["metadata"].get("raw_memory_id") == RAW_MEMORY_ID, (
        "the queued payload has to name the capture, or the worker has nothing to read"
    )
    with (
        patch("sibyl.jobs.entities._safe_broadcast", AsyncMock()),
        patch("sibyl_core.tools.conflicts.find_similar_entities", find_similar),
        patch(
            "sibyl.jobs.memory_extraction.enqueue_memory_extraction_batches",
            AsyncMock(
                return_value=type(
                    "_Enqueue",
                    (),
                    {
                        "status": "skipped",
                        "reason": "disabled",
                        "job_ids": [],
                        "queued_sources": 0,
                        "skipped_sources": 1,
                    },
                )()
            ),
        ),
    ):
        return await create_entity(
            {},
            payload,
            "pattern",
            runtime.group_id,
            auto_link_params=auto_link_params,
            generate_embeddings=True,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("corrected", "lookups"), [("before", 0), ("as_the_row_is_sent", 1), ("never", 2)]
)
async def test_a_corrected_capture_is_not_sent_to_the_embedding_provider(
    graph: _Runtime,
    monkeypatch: pytest.MonkeyPatch,
    corrected: str,
    lookups: int,
) -> None:
    """The lookup for duplicates, the row, its spans and its links all embed the body."""

    from sibyl_core.tools import conflicts

    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="offline",
            dimensions=1024,
            cache_namespace=graph.group_id,
            tokenizer_estimate_method="utf8-byte-length",
        )
    )
    embed = provider.embed_texts
    sent: list[tuple[str, str]] = []

    async def recording(texts, *, input_kind="document"):
        quoting = [(input_kind, text) for text in texts if "fly hosting rollout body" in text]
        sent.extend(quoting)
        if corrected == "as_the_row_is_sent" and quoting and input_kind == "document":
            await _correct(graph)
        return await embed(texts, input_kind=input_kind)

    monkeypatch.setattr(provider, "embed_texts", recording)
    graph.entity_manager = EntityManager(
        graph.client, group_id=graph.group_id, embedding_provider=provider
    )
    graph.relationship_manager = RelationshipManager(
        graph.client, group_id=graph.group_id, embedding_provider=provider
    )
    monkeypatch.setattr(conflicts, "get_graph_runtime", AsyncMock(return_value=graph))
    # Both searches skip the provider when there is nothing of the type to find.
    await graph.entity_manager.create_direct(
        Entity(id="other-pattern", name="Other pattern", entity_type=EntityType.PATTERN)
    )
    await _run_create_entity(
        graph,
        monkeypatch,
        find_similar=conflicts.find_similar_entities,
        auto_link_params={"title": "Deploy to Fly", "content": "fly hosting rollout body"},
        corrected_while_queued=corrected == "before",
    )

    kinds = [kind for kind, _ in sent]
    assert kinds.count("query") == lookups
    # The row went out before the correction, and none of its spans after it.
    assert min(kinds.count("document"), 2) == lookups


@pytest.mark.asyncio
async def test_a_capture_corrected_while_its_job_waits_is_not_recallable(
    graph: _Runtime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Correction lands first, the worker runs second, and nothing recallable appears.

    The payload the worker holds describes a live memory, because it was
    written before the correction. The stored row carries the verdict.
    """
    result = await _run_create_entity(graph, monkeypatch, corrected_while_queued=True)

    assert await _is_blocked(graph, result["entity_id"])
    served = await _served_ids(graph, "fly hosting rollout body")
    assert result["entity_id"] not in served
    assert not {item_id for item_id in served if item_id.startswith("passage")}


@pytest.mark.asyncio
async def test_an_uncorrected_capture_still_projects_a_recallable_row(
    graph: _Runtime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The control: without a correction the same job produces a servable memory.

    Without this, a projection boundary that retired everything, or one that
    silently failed to project at all, would pass the test above.
    """

    await _run_create_entity(graph, monkeypatch)

    served = await _served_ids(graph, "fly hosting rollout body")
    # The spans are the memory's presence in the pack: a projection whose spans
    # cover the whole body suppresses the fat parent on purpose, so their
    # presence is what says this content is recallable.
    assert {item_id for item_id in served if item_id.startswith("passage")}


@pytest.mark.asyncio
async def test_a_correction_landing_inside_the_write_still_retires_the_row(
    graph: _Runtime,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The interval a pre-write read can never cover.

    The insert is an await. A correction can retire the capture and run its
    cascade while that insert is in flight: the cascade finds no row, the
    pre-write read already returned the old verdict, and the stale row commits
    behind both. Only a pass that runs after the row exists can see it, which
    is why the write is bracketed rather than preceded.
    """
    write = EntityManager.create_direct_bulk_authorized
    corrected: list[bool] = []

    async def corrected_first(self: EntityManager, *args: Any, **kwargs: Any) -> Any:
        if not corrected:
            corrected.append(True)
            await _correct(graph)
        return await write(self, *args, **kwargs)

    monkeypatch.setattr(EntityManager, "create_direct_bulk_authorized", corrected_first)
    result = await _run_create_entity(graph, monkeypatch)

    assert corrected, "the correction has to have landed inside the write"
    assert await _is_blocked(graph, result["entity_id"])
    assert result["entity_id"] not in await _served_ids(graph, "fly hosting rollout body")
