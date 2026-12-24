"""The text of a deleted, redacted or hidden memory stays out of provider requests.

A correction hides a graph row and leaves its text on it, so every path that
sends stored text to the embedding provider has to look at the row again
right before it does.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import sibyl_core.tools.add as add_module
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services.embedding_sweep import SWEEP_COMPLETED, SWEEP_CURRENT, MissingVectors
from sibyl_core.services.graph import EntityManager, RelationshipManager
from sibyl_core.services.graph_embedding_sweep import (
    mark_graph_embeddings_for_reembed,
    repair_missing_graph_embeddings,
    sweep_graph_embeddings,
)
from sibyl_core.services.graph_embeddings import withheld_entity_ids
from sibyl_core.services.memory_correction import apply_memory_correction
from sibyl_core.services.memory_embedding import enqueue_owed_embedding
from sibyl_core.services.surreal_content import get_raw_memory, remember_raw_memory
from sibyl_core.tools.manage import manage
from tests.test_embedding_sweep import CountingProvider, ThrottleError
from tests.test_reflection_identity import content_store as content_store
from tests.test_reflection_identity import runtime as runtime

SECRET = "the vault code is 9911"
RETIRING = ["delete", "redact", "hide"]


@pytest.fixture
async def memory(runtime, content_store, monkeypatch):
    """One private note, the capture behind it, and a provider that records its texts."""
    monkeypatch.setattr(
        "sibyl_core.services.memory_lifecycle.get_surreal_graph_runtime",
        AsyncMock(return_value=runtime),
    )
    group = runtime.client.group_id
    provider = CountingProvider("current")
    raw = await remember_raw_memory(
        organization_id=group,
        principal_id="alice",
        source_id="s",
        raw_content="harmless",
        embedding_provider=None,
    )

    def note(content: str) -> Entity:
        return Entity(
            id="note",
            name="Note",
            content=content,
            entity_type=EntityType.NOTE,
            metadata={
                "raw_memory_id": raw.id,
                "raw_source_id": raw.source_id,
                "memory_scope": "private",
                "principal_id": "alice",
            },
        )

    async def correct(action: str) -> None:
        current = await get_raw_memory(organization_id=group, memory_id=raw.id)
        assert current is not None
        result = await apply_memory_correction(
            organization_id=group,
            source_id=raw.id,
            principal_id="alice",
            action=action,
            reason="asked for",
            expected_revision=current.observed_revision,
        )
        assert result.applied

    async def sweep(**options):
        return await sweep_graph_embeddings(
            runtime, embedding_provider=provider, verify_interval_seconds=0, **options
        )

    return SimpleNamespace(
        runtime=runtime,
        provider=provider,
        entities=EntityManager(runtime.client, group_id=group, embedding_provider=provider),
        relationships=RelationshipManager(
            runtime.client, group_id=group, embedding_provider=provider
        ),
        raw_id=raw.id,
        note=note,
        correct=correct,
        sweep=sweep,
        sent=lambda: [text for text in provider.texts if SECRET in text],
    )


async def _store_owed_note(memory, how: str) -> None:
    """Leave the note's row holding the secret and owed a vector, without sending it."""
    if how == "outage":
        healthy = memory.provider.embed_texts

        async def refuse(texts, *, input_kind="document"):
            raise ThrottleError("no quota")

        memory.provider.embed_texts = refuse
        await memory.entities.create(memory.note(SECRET))
        memory.provider.embed_texts = healthy
    elif how == "edit":
        await memory.entities.create(memory.note("harmless"))
        await memory.entities.update("note", {"content": SECRET})
    elif how == "repair":
        # What the previous release left of a refused call: no vector, no stamp.
        await memory.runtime.entity_manager.create_direct(memory.note(SECRET))
    else:
        # What the previous release left: a retired row that still has a vector.
        stored = memory.note(SECRET).model_copy(update={"embedding": [0.5] + [0.0] * 1023})
        stored.metadata["embedding_metadata"] = memory.provider.metadata.to_dict()
        await memory.entities.create_direct(stored)
    assert memory.sent() == []


@pytest.mark.parametrize("action", RETIRING)
@pytest.mark.parametrize("how", ["outage", "edit", "reembed", "repair"])
async def test_the_sweep_keeps_retired_text_here_until_a_restore(memory, how, action) -> None:
    # The store's own projects have no vector yet; nothing below is about them.
    await repair_missing_graph_embeddings(memory.runtime.client)
    await memory.sweep()
    await _store_owed_note(memory, how)
    await memory.correct(action)
    if how == "reembed":
        await mark_graph_embeddings_for_reembed(memory.runtime.client)
    elif how == "repair":
        # A dry run promises no vector for it, and the repair makes the same count.
        for dry_run in (True, False):
            found = await repair_missing_graph_embeddings(memory.runtime.client, dry_run=dry_run)
            assert found == MissingVectors(owed=0, withheld=1)
    assert SECRET in (await memory.entities.get("note")).content

    swept = await memory.sweep()

    assert memory.sent() == []
    # The row is not owed anything while it is hidden: the plane finishes, and
    # the next pass has nothing to do.
    assert (swept.status, swept.pending, swept.withheld) == (SWEEP_COMPLETED, 0, 1)
    settled = await sweep_graph_embeddings(
        memory.runtime, embedding_provider=memory.provider, verify_interval_seconds=3600
    )
    assert settled.status == SWEEP_CURRENT

    await memory.correct("restore")
    restored = await memory.sweep()

    assert (restored.recovered, restored.pending, restored.withheld) == (1, 0, 0)
    assert len(memory.sent()) == 1
    assert (await memory.entities.get("note")).embedding


async def test_a_fact_quoted_on_an_edge_is_kept_with_the_note_it_quotes(memory) -> None:
    await memory.runtime.entity_manager.create_direct_bulk(
        [memory.note(SECRET), Entity(id="vault", name="Vault", entity_type=EntityType.TOPIC)]
    )
    edge = Relationship(
        id="edge",
        relationship_type=RelationshipType.RELATED_TO,
        source_id="note",
        target_id="vault",
        metadata={"fact": SECRET, "embedding_metadata": memory.provider.metadata.to_dict()},
    )
    await memory.relationships.create_direct_bulk([edge])
    await memory.correct("redact")

    # The correction reached the note and left the edge alone.
    swept = await memory.sweep()
    assert memory.sent() == []
    assert (swept.status, swept.withheld) == (SWEEP_COMPLETED, 1)

    # A job queued before the correction writes the same edge again.
    assert await memory.relationships.create_direct_bulk([edge], generate_embeddings=True) == [
        "edge"
    ]
    await memory.relationships.create(edge)
    assert memory.sent() == []

    await memory.correct("restore")
    assert (await memory.sweep()).recovered == 1
    assert memory.sent() == [SECRET]


async def test_a_repair_does_not_count_a_fact_quoted_from_a_redacted_note(memory) -> None:
    client = memory.runtime.client
    await repair_missing_graph_embeddings(client)
    await memory.sweep()
    await memory.runtime.entity_manager.create_direct_bulk(
        [
            memory.note(SECRET),
            Entity(id="vault", name="Vault", entity_type=EntityType.TOPIC),
            Entity(id="door", name="Door", entity_type=EntityType.TOPIC),
        ]
    )
    await memory.runtime.relationship_manager.create_direct_bulk(
        [
            Relationship(
                id=f"{source}-vault",
                relationship_type=RelationshipType.RELATED_TO,
                source_id=source,
                target_id="vault",
                metadata={"fact": fact},
            )
            for source, fact in (("note", SECRET), ("door", "the door leads to the vault"))
        ]
    )
    await memory.correct("redact")

    # The note and the edge that quotes it, against two topics and their edge.
    expected = MissingVectors(owed=3, withheld=2)
    assert await repair_missing_graph_embeddings(client, dry_run=True) == expected
    assert await repair_missing_graph_embeddings(client) == expected
    swept = await memory.sweep()

    assert memory.sent() == []
    assert (swept.recovered, swept.withheld, swept.pending) == (3, 2, 0)


@pytest.mark.parametrize("action", RETIRING)
async def test_a_job_queued_before_the_correction_does_not_send_the_text(memory, action) -> None:
    await memory.entities.create(memory.note("harmless"))
    queued = await memory.entities.update("note", {"content": SECRET})
    await memory.correct(action)

    assert await memory.entities.backfill_embeddings_if_current([queued]) == []
    assert memory.sent() == []

    await memory.correct("restore")
    assert (await memory.sweep()).recovered == 1


async def _while_the_note_waits(memory, change) -> None:
    """Run ``change`` during the call for a row walked before the note, one row to a call."""
    first = Entity(
        id="a-first",
        name="Walked first",
        entity_type=EntityType.TOPIC,
        metadata={"embedding_metadata": memory.provider.metadata.to_dict()},
    )
    await memory.entities.create_direct(first, generate_embedding=False)
    embed = memory.provider.embed_texts

    async def embed_then_change(texts, *, input_kind="document"):
        if any("Walked first" in text for text in texts):
            await change()
        return await embed(texts, input_kind=input_kind)

    memory.provider.embed_texts = embed_then_change


async def test_a_note_retired_while_its_batch_waits_is_not_sent(memory) -> None:
    """The page was read before the correction; the call that would carry it comes after."""
    await _store_owed_note(memory, "edit")
    await _while_the_note_waits(memory, lambda: memory.correct("redact"))

    swept = await memory.sweep(page_size=8, batch_size=1, concurrency=1)

    assert (swept.recovered, swept.withheld) == (1, 1)
    assert memory.sent() == []


async def test_a_note_retired_between_a_jobs_batches_is_not_sent(memory) -> None:
    await _store_owed_note(memory, "edit")
    await _while_the_note_waits(memory, lambda: memory.correct("redact"))
    queued = await memory.entities.get_many(["a-first", "note"])

    written = await memory.entities.backfill_embeddings_if_current(queued, embedding_batch_size=1)

    assert written == ["a-first"]
    assert memory.sent() == []


async def test_an_edit_that_lands_while_a_batch_waits_sends_only_the_new_text(memory) -> None:
    await _store_owed_note(memory, "edit")
    await _while_the_note_waits(
        memory, lambda: memory.entities.update("note", {"content": "nothing to see"})
    )

    await memory.sweep(page_size=8, batch_size=1, concurrency=1)
    await memory.sweep()

    assert memory.sent() == []
    assert (await memory.entities.get("note")).embedding


@pytest.mark.parametrize("bulk", [True, False], ids=["bulk", "single"])
async def test_a_row_written_already_retired_is_stored_without_a_call(memory, bulk) -> None:
    """A write that waited in a queue learns the verdict before it writes the row."""
    await memory.correct("delete")
    retired = memory.note(SECRET)
    retired.metadata.update({"lifecycle_state": "deleted", "excluded_from_recall": True})
    if bulk:
        await memory.entities.create_direct_bulk([retired], generate_embeddings=True)
    else:
        await memory.entities.create(retired)

    assert memory.sent() == []
    stored = await memory.entities.get("note")
    assert stored.embedding is None
    assert stored.metadata["embedding_metadata"] == memory.provider.metadata.to_dict()


# The row and the link search each carry the text.
@pytest.mark.parametrize(("retired", "requests"), [("before", 0), ("meanwhile", 1), ("never", 2)])
async def test_an_add_does_not_look_up_links_for_a_retired_note(
    memory, monkeypatch, retired, requests
) -> None:
    monkeypatch.setattr(
        add_module,
        "get_graph_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                client=memory.runtime.client,
                entity_manager=memory.entities,
                relationship_manager=memory.relationships,
            )
        ),
    )
    # The link search calls the provider only when there is something to find.
    await memory.entities.create_direct(
        Entity(id="other", name="Other pattern", entity_type=EntityType.PATTERN)
    )
    embed = memory.provider.embed_texts

    async def retiring(texts, *, input_kind="document"):
        vectors = await embed(texts, input_kind=input_kind)
        if len(memory.sent()) == 1:
            await memory.correct("delete")
        return vectors

    if retired == "before":
        await memory.correct("delete")
    elif retired == "meanwhile":
        memory.provider.embed_texts = retiring

    response = await add_module.add(
        "Vault",
        SECRET,
        entity_type="pattern",
        metadata={"organization_id": memory.runtime.client.group_id},
        principal_id="alice",
        memory_scope="private",
        capture_provenance={"raw_memory_id": memory.raw_id, "raw_source_id": "s"},
        check_conflicts=False,
        sync=True,
    )

    assert response.success
    assert len(memory.sent()) == requests


async def test_a_held_row_is_still_embedded_by_its_own_projection(memory) -> None:
    held = memory.note("harmless")
    held.metadata["lifecycle_reconciliation_pending"] = {"parent:note": True}

    await memory.entities.create_direct_bulk([held], generate_embeddings=True)

    assert (await memory.entities.get("note")).embedding


async def test_no_job_is_queued_for_an_edited_row_that_is_retired(memory, monkeypatch) -> None:
    queue = AsyncMock()
    monkeypatch.setattr("sibyl_core.services.memory_embedding.get_queue_port", lambda: queue)
    await memory.entities.create(memory.note("harmless"))
    await memory.correct("hide")

    edited = await memory.entities.update("note", {"content": SECRET})
    await enqueue_owed_embedding(edited, memory.runtime.client.group_id)

    queue.enqueue_entity_embedding_backfill.assert_not_awaited()


@pytest.mark.parametrize("action", ["estimate", "suggest"])
async def test_an_analysis_of_a_retired_row_does_not_search_with_its_text(
    memory, monkeypatch, action
) -> None:
    """Both actions quote the row they are given, and accept the id of any row."""
    monkeypatch.setattr(
        "sibyl_core.tools.manage.get_graph_runtime",
        AsyncMock(
            return_value=SimpleNamespace(
                client=memory.runtime.client,
                entity_manager=memory.entities,
                relationship_manager=memory.relationships,
            )
        ),
    )
    titled = memory.note("harmless").model_copy(update={"name": SECRET})
    await memory.entities.create_direct(titled, generate_embedding=False)
    # A search calls the provider only when there is something to find.
    for kind in (EntityType.TASK, EntityType.PATTERN):
        await memory.entities.create_direct(
            Entity(id=f"other-{kind.value}", name="Other", entity_type=kind)
        )

    async def analyze():
        return await manage(
            action, "note", organization_id=memory.runtime.client.group_id, principal_id="alice"
        )

    assert (await analyze()).success
    assert memory.sent() != []
    memory.provider.texts.clear()
    await memory.correct("redact")

    refused = await analyze()

    assert memory.sent() == []
    assert (refused.success, refused.message) == (False, "Task not found: note")


# Values a write stores and the entity's own type then refuses to load.
UNLOADABLE = {
    "long title": (EntityType.TASK, "t" * 240, {}),
    "step without an order": (EntityType.PROCEDURE, "Procedure", {"steps": [{"text": "do it"}]}),
}


@pytest.mark.parametrize("kind", UNLOADABLE)
async def test_a_row_its_type_refuses_does_not_hold_up_its_batch(memory, kind) -> None:
    entity_type, name, extra = UNLOADABLE[kind]
    owed = {"embedding_metadata": memory.provider.metadata.to_dict()}
    good = [
        Entity(id=f"topic-{index}", name=f"Topic {index}", entity_type=EntityType.TOPIC)
        for index in range(5)
    ]
    bad = Entity(id="bad", name=name, entity_type=entity_type, metadata=extra)
    await memory.entities.create_direct_bulk(
        [row.model_copy(update={"metadata": {**row.metadata, **owed}}) for row in [*good, bad]],
        generate_embeddings=False,
    )
    with pytest.raises(ValueError):
        await memory.entities.get("bad")

    swept = await memory.sweep()

    assert swept.status == SWEEP_COMPLETED
    for row in good:
        stored = await memory.entities.get(row.id)
        assert stored.embedding


async def test_an_edge_to_a_row_its_type_refuses_is_still_written(memory) -> None:
    await memory.entities.create_direct_bulk(
        [
            Entity(id="topic", name="Topic", entity_type=EntityType.TOPIC),
            Entity(id="bad", name="t" * 240, entity_type=EntityType.TASK),
        ],
        generate_embeddings=False,
    )

    written = await memory.relationships.create_direct_bulk(
        [
            Relationship(
                id="edge",
                relationship_type=RelationshipType.RELATED_TO,
                source_id="topic",
                target_id="bad",
                metadata={"fact": "topic relates to it"},
            )
        ],
        generate_embeddings=True,
    )

    assert written == ["edge"]
    assert memory.provider.texts != []


async def test_a_retired_row_its_type_refuses_is_still_withheld(memory) -> None:
    owed = {"embedding_metadata": memory.provider.metadata.to_dict()}
    note = memory.note(SECRET)
    unloadable = note.model_copy(
        update={
            "name": "t" * 240,
            "entity_type": EntityType.TASK,
            "metadata": {**note.metadata, **owed, "lifecycle_flags": ["redacted"]},
        }
    )
    await memory.entities.create_direct_bulk([unloadable], generate_embeddings=False)

    assert await withheld_entity_ids(
        memory.runtime.client, ["note"], group_id=memory.runtime.client.group_id
    ) == {"note"}
