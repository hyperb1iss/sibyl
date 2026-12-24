"""Every row stored without a vector is one the embedding sweep will find.

The sweep looks for a stamp that names the model. A row with neither a vector
nor a stamp is invisible to it, and to search by meaning, for good.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services.graph import EntityManager, RelationshipManager
from sibyl_core.services.graph_embedding_sweep import sweep_graph_embeddings
from sibyl_core.tools import manage
from tests.test_embedding_sweep import CountingProvider, _rows
from tests.test_embedding_sweep import runtime as runtime


@pytest.fixture
def writers(runtime):
    provider = CountingProvider("current")
    group = runtime.client.group_id
    return SimpleNamespace(
        provider=provider,
        entities=EntityManager(runtime.client, group_id=group, embedding_provider=provider),
        relationships=RelationshipManager(
            runtime.client, group_id=group, embedding_provider=provider
        ),
        sweep=lambda: sweep_graph_embeddings(runtime, embedding_provider=provider),
    )


def _topic(entity_id: str = "row", **fields) -> Entity:
    return Entity(id=entity_id, entity_type=EntityType.TOPIC, name=f"Topic {entity_id}", **fields)


async def _store_for_later(writers, entity: Entity, writer: str) -> None:
    if writer == "bulk":
        await writers.entities.create_direct_bulk([entity], generate_embeddings=False)
    elif writer == "authorized":
        await writers.entities.create_direct_authorized(
            entity,
            principal_id="alice",
            project_id=None,
            can_read=lambda _row: True,
            generate_embedding=False,
        )
    else:
        await writers.entities.create_direct(entity, generate_embedding=False)


@pytest.mark.parametrize("writer", ["single", "bulk", "authorized"])
async def test_a_row_whose_job_is_lost_is_embedded_by_the_sweep(runtime, writers, writer) -> None:
    await _store_for_later(writers, _topic(), writer)
    assert writers.provider.texts == []

    swept = await writers.sweep()

    assert (swept.recovered, swept.pending) == (1, 0)
    assert (await _rows(runtime, "entity"))["row"]["vector"] is not None


async def test_an_edit_before_the_job_runs_still_ends_with_a_vector(runtime, writers) -> None:
    queued = _topic(content="The first draft.")
    await _store_for_later(writers, queued, "single")
    await writers.entities.update("row", {"content": "What it says now."})

    assert await writers.entities.backfill_embeddings_if_current([queued]) == []
    swept = await writers.sweep()

    assert (swept.recovered, swept.pending) == (1, 0)
    [text] = writers.provider.texts
    assert "What it says now." in text


@pytest.mark.parametrize("kind", ["document", "manifest", "operational"])
async def test_rows_that_are_owed_nothing_are_left_alone(runtime, writers, kind) -> None:
    row = {
        "document": _topic().model_copy(update={"entity_type": EntityType.DOCUMENT}),
        "manifest": _topic().model_copy(update={"entity_type": EntityType.ARTIFACT}),
        # Its manifest counts the vectors that are missing.
        "operational": _topic(metadata={"operational_source_id": "session-1"}),
    }[kind]
    await _store_for_later(writers, row, "bulk")

    assert (await writers.sweep()).recovered == 0
    assert writers.provider.texts == []


async def test_a_fact_whose_job_is_lost_is_embedded_by_the_sweep(runtime, writers) -> None:
    await writers.entities.create_direct_bulk(
        [_topic("a"), _topic("b"), _topic("c")], generate_embeddings=True
    )
    writers.provider.texts.clear()

    def edge(target: str, metadata: dict[str, object]) -> Relationship:
        return Relationship(
            id=f"a-{target}",
            relationship_type=RelationshipType.RELATED_TO,
            source_id="a",
            target_id=target,
            metadata=metadata,
        )

    await writers.relationships.create_direct_bulk(
        [edge("b", {"fact": "a feeds b"}), edge("c", {})], generate_embeddings=False
    )
    swept = await writers.sweep()

    assert (swept.recovered, swept.pending) == (1, 0)
    assert writers.provider.texts == ["a feeds b"]


async def test_a_note_added_over_mcp_gets_a_vector(runtime, writers, monkeypatch) -> None:
    group = runtime.client.group_id
    await writers.entities.create_direct(
        Entity(id="task", entity_type=EntityType.TASK, name="Ship it")
    )

    async def bound(organization_id, *, embedding_provider=None, **_options):
        assert organization_id == group
        return SimpleNamespace(
            client=runtime.client,
            entity_manager=EntityManager(
                runtime.client, group_id=group, embedding_provider=embedding_provider
            ),
            relationship_manager=RelationshipManager(
                runtime.client, group_id=group, embedding_provider=embedding_provider
            ),
        )

    monkeypatch.setattr("sibyl_core.services.graph_runtime.get_surreal_graph_runtime", bound)
    monkeypatch.setattr(
        "sibyl_core.services.graph_runtime.configured_embedding_provider",
        lambda: writers.provider,
    )

    added = await manage.manage(
        "add_note", "task", {"content": "Ship on Friday."}, organization_id=group
    )

    assert added.success, added.message
    assert (await _rows(runtime, "entity"))[added.data["note_id"]]["vector"] is not None
