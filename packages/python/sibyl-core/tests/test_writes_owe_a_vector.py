"""Every row stored without a vector is one the embedding sweep will find.

The sweep looks for a stamp that names the model. A row with neither a vector
nor a stamp is invisible to it, and to search by meaning, for good.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from sibyl_core.backends.surreal.schema import EMBEDDING_DIM
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.projection.memory import project_memory_entities
from sibyl_core.services.embedding_sweep import OwedVectors
from sibyl_core.services.graph import EntityManager, RelationshipManager
from sibyl_core.services.graph_embedding_sweep import (
    repair_missing_graph_embeddings,
    sweep_graph_embeddings,
)
from sibyl_core.tools import manage
from tests.conftest import reading
from tests.test_embedding_sweep import CountingProvider, _rows
from tests.test_embedding_sweep import runtime as runtime


@pytest.fixture
def writers(runtime):
    provider = CountingProvider("current")
    group = runtime.client.group_id
    return SimpleNamespace(
        provider=provider,
        group=group,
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
        await writers.entities.create_direct_bulk_authorized([entity], own_ids=reading(entity.id))
    else:
        await writers.entities.create_direct(entity, generate_embedding=False)


@pytest.mark.parametrize("writer", ["single", "bulk", "authorized"])
async def test_a_row_whose_job_is_lost_is_embedded_by_the_sweep(runtime, writers, writer) -> None:
    await _store_for_later(writers, _topic(), writer)
    assert writers.provider.texts == []

    swept = await writers.sweep()

    assert (swept.recovered, swept.pending) == (1, 0)
    assert (await _rows(runtime, "entity"))["row"]["vector"] is not None


async def _draw(writers) -> list[str]:
    """Names and links drawn from an entry, as the queued job and the backfill draw them."""
    text = "Ada bought a lamp from Zephyr Hardware. Ada works at Lantern Labs."
    readers = {"memory_scope": "project", "scope_key": "shed", "project_id": "shed"}
    entry = Entity(
        id="entry", entity_type=EntityType.EPISODE, name="A trip", content=text, metadata=readers
    )
    await writers.entities.create_direct(entry)
    drawn = await project_memory_entities(
        entity_manager=writers.entities,
        relationship_manager=writers.relationships,
        sources=[entry],
        group_id=writers.group,
    )
    links = [link.id for link in drawn.created_projection_relationships]
    assert len(links) >= 3
    return links


async def test_links_that_were_drawn_without_a_provider_get_their_vector_later(
    runtime, writers, monkeypatch
) -> None:
    async def no_answer(*_: object, **_named: object) -> None:
        raise ConnectionError("the provider is down")

    with monkeypatch.context() as down:
        down.setattr(writers.provider, "embed_texts", no_answer)
        links = await _draw(writers)
    before = await _rows(runtime, "relates_to")
    assert [before[link]["vector"] for link in links] == [None] * len(links)

    await repair_missing_graph_embeddings(runtime.client)
    await writers.sweep()

    after = await _rows(runtime, "relates_to")
    assert all(after[link]["vector"] for link in links)
    assert await repair_missing_graph_embeddings(runtime.client) == OwedVectors()


async def test_drawn_links_follow_the_model(runtime, writers) -> None:
    links = await _draw(writers)
    newer = CountingProvider("newer")

    await sweep_graph_embeddings(runtime, embedding_provider=newer)

    after = await _rows(runtime, "relates_to")
    assert [after[link]["stamp"] for link in links] == [newer.metadata.to_dict()] * len(links)


async def test_a_vector_that_comes_with_an_authorized_save_is_made_again(runtime, writers) -> None:
    await _store_for_later(writers, _topic(embedding=[1.0] * EMBEDDING_DIM), "authorized")

    assert (await _rows(runtime, "entity"))["row"]["vector"] is None
    assert (await writers.sweep()).recovered == 1


@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
async def test_a_row_that_says_more_than_its_save_is_embedded_as_it_stands(
    runtime, writers, bulk
) -> None:
    async def store(content: str, **metadata: str) -> dict:
        entity = _topic(content=content, metadata=metadata)
        if bulk:
            await writers.entities.create_direct_bulk([entity], generate_embeddings=True)
        else:
            await writers.entities.create_direct(entity, generate_embedding=True)
        return (await _rows(runtime, "entity"))["row"]

    first = await store("First.", summary="In short.")
    assert (await store("First."))["vector"] == first["vector"] is not None
    assert (await store("Second."))["vector"] is None

    writers.provider.texts.clear()
    assert (await writers.sweep()).recovered == 1
    [text] = writers.provider.texts
    assert "Second." in text and "In short." in text

    # A save that brings its summary has said everything, and its vector stays.
    assert (await store("Third.", summary="In brief."))["vector"] is not None


async def test_a_second_save_that_nobody_embeds_leaves_no_old_vector(runtime, writers) -> None:
    async def save(**fields) -> dict:
        saved = await writers.entities.create_direct_bulk_authorized(
            [_topic(**fields)], own_ids=reading("row")
        )
        rows = await _rows(runtime, "entity")
        return {"saved": saved, **rows["row"]}

    first = await save(content="First.", metadata={"summary": "In short."})
    await writers.entities.embed_stored(first["saved"])
    embedded = (await _rows(runtime, "entity"))["row"]
    same = await save(content="First.")
    second = await save(content="Second.")

    assert first["vector"] is None and embedded["vector"] is not None
    assert (same["vector"], same["stamp"]) == (embedded["vector"], embedded["stamp"])
    assert (second["vector"], second["revision"]) == (None, 3)

    writers.provider.texts.clear()
    assert (await writers.sweep()).recovered == 1
    [text] = writers.provider.texts
    assert "Second." in text and "In short." in text and "First." not in text


async def test_a_vector_that_stays_keeps_the_name_of_its_model(runtime, writers) -> None:
    earlier = EntityManager(
        runtime.client,
        group_id=runtime.client.group_id,
        embedding_provider=CountingProvider("earlier"),
    )
    await earlier.create_direct(_topic(content="First.", metadata={"summary": "In short."}))
    before = (await _rows(runtime, "entity"))["row"]

    # This one's vector knows nothing of the summary, so the row doesn't take it.
    await writers.entities.create_direct(_topic(content="First."))
    after = (await _rows(runtime, "entity"))["row"]

    assert after["revision"] == 2
    assert (after["vector"], after["stamp"]) == (before["vector"], before["stamp"])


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
