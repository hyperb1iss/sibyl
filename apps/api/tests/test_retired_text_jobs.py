"""A job queued before a note was retired finishes without sending the note's text."""

from types import SimpleNamespace

import pytest

from sibyl.jobs import entities as jobs, memory_extraction
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.models.memory_extraction import ExtractedMemoryEntity, SourceMemoryExtraction
from sibyl_core.projection.passages import project_entity_passages
from sibyl_core.services.graph_embedding_sweep import sweep_graph_embeddings
from tests.test_edited_entity_embeddings import graph as graph  # noqa: PLC0414

SECRET = "Our vault code is 9911 and the backup sits in Lisbon."
RETIRED = {"correction_blockers": {"raw": {"revision": 2, "blocking": True}}}
RESTORED = {"correction_blockers": {"raw": {"revision": 3, "blocking": False}}}


@pytest.fixture
def sent(graph, monkeypatch):
    provider = graph.manager._embedding_provider
    embed = provider.embed_texts
    texts: list[str] = []

    async def recording(batch, *, input_kind="document"):
        texts.extend(batch)
        return await embed(batch, input_kind=input_kind)

    monkeypatch.setattr(provider, "embed_texts", recording)
    return texts


def _note(entity_id: str = "note") -> Entity:
    return Entity(
        id=entity_id,
        entity_type=EntityType.SESSION,
        name=entity_id,
        content=SECRET,
        metadata={"project_id": "project_1"},
    )


async def _set_lifecycle(graph, stamp) -> None:
    await graph.manager.update("note", {"metadata": stamp})


async def test_a_queued_backfill_skips_a_retired_note_and_embeds_the_rest(graph, sent) -> None:
    other = Entity(id="other", entity_type=EntityType.TOPIC, name="Other")
    await graph.manager.create_direct_bulk([_note(), other])
    edge = Relationship(
        id="edge",
        relationship_type=RelationshipType.RELATED_TO,
        source_id="note",
        target_id="other",
        metadata={"fact": SECRET},
    )
    await _set_lifecycle(graph, RETIRED)

    result = await jobs.backfill_entity_embeddings(
        {},
        [_note().model_dump(mode="json"), other.model_dump(mode="json")],
        graph.org,
        relationships=[edge.model_dump(mode="json")],
    )

    assert result["entity_ids"] == ["other"]
    assert result["relationship_ids"] == ["edge"]
    assert not any(SECRET in text for text in sent)

    # Both were owed a vector all along, so a restore is all it takes.
    await _set_lifecycle(graph, RESTORED)
    swept = await sweep_graph_embeddings(
        SimpleNamespace(client=graph.manager._client),
        embedding_provider=graph.manager._embedding_provider,
    )
    assert (swept.recovered, swept.pending) == (2, 0)
    assert (await graph.manager.get("note")).embedding


async def test_a_queued_backfill_skips_a_note_whose_capture_is_gone(graph, sent) -> None:
    """Nothing on the note says so; only the check that readers go through knows."""
    note = _note().model_copy(update={"metadata": {"raw_memory_id": "gone"}})
    other = Entity(id="other", entity_type=EntityType.TOPIC, name="Other")
    await graph.manager.create_direct_bulk([note, other])
    edge = Relationship(
        id="edge",
        relationship_type=RelationshipType.RELATED_TO,
        source_id="note",
        target_id="other",
    )

    result = await jobs.backfill_entity_embeddings(
        {},
        [note.model_dump(mode="json"), other.model_dump(mode="json")],
        graph.org,
        relationships=[edge.model_dump(mode="json")],
    )

    assert result["entity_ids"] == ["other"]
    assert result["relationship_ids"] == ["edge"]
    assert not any(SECRET in text for text in sent)


async def test_a_queued_projection_of_a_retired_note_sends_nothing(graph, sent) -> None:
    await graph.manager.create_direct(_note(), generate_embedding=False)
    await _set_lifecycle(graph, RETIRED)

    result = await jobs.project_memory_batch({}, [_note().model_dump(mode="json")], graph.org)

    assert result["projected_entities"] > 0
    assert not sent


async def test_a_queued_projection_does_not_bring_back_a_deleted_note(graph, sent) -> None:
    """The job holds a copy of the text, which must not outlive the row it came from."""
    await graph.manager.create_direct_bulk([_note(), _note("kept")], generate_embeddings=False)
    await graph.manager.delete("note")

    result = await jobs.project_memory_batch(
        {}, [_note().model_dump(mode="json"), _note("kept").model_dump(mode="json")], graph.org
    )

    assert (result["skipped"], result["errors"]) == (1, [])
    assert result["projected_entities"] > 0
    rows = normalize_records(
        await graph.manager._client.execute_query("SELECT source_id FROM relates_to;")
    )
    assert {row["source_id"] for row in rows} == {"kept"}


async def test_the_passages_of_a_deleted_note_are_not_cut(graph, sent) -> None:
    paragraphs = [f"Paragraph {index}. {SECRET} " + "word " * 80 for index in range(30)]
    long = _note().model_copy(update={"content": "\n\n".join(paragraphs)})
    runtime = await jobs.get_surreal_graph_runtime(graph.org)

    async def project():
        return await project_entity_passages(
            entity_manager=graph.manager,
            relationship_manager=runtime.relationship_manager,
            source=long,
            group_id=graph.org,
        )

    await graph.manager.create_direct(long, generate_embedding=False)
    assert (await project()).passages > 1
    await graph.manager.delete("note")
    sent.clear()

    projected = await project()

    assert (projected.passages, projected.reason, sent) == (0, "source_gone", [])


@pytest.mark.parametrize("gone", ["retired", "removed"])
async def test_a_queued_extraction_does_not_prompt_with_a_note_that_is_gone(
    graph, monkeypatch, gone
) -> None:
    await graph.manager.create_direct_bulk([_note(), _note("kept")])
    if gone == "retired":
        await _set_lifecycle(graph, RETIRED)
    else:
        await graph.manager.delete("note")
    prompts: list[str] = []

    async def extract_many(batch, **_options):
        prompts.extend(batch)
        return [SimpleNamespace(sources=[])]

    monkeypatch.setattr(
        memory_extraction,
        "memory_batch_entity_extractor",
        lambda **_: SimpleNamespace(extract_many=extract_many),
    )
    monkeypatch.setattr(
        memory_extraction, "get_surreal_graph_runtime", jobs.get_surreal_graph_runtime
    )
    monkeypatch.setattr(memory_extraction, "configured_embedding_provider", lambda: None)
    queued = [_note().model_dump(mode="json"), _note("kept").model_dump(mode="json")]

    result = await memory_extraction.extract_memory_entities({}, queued, graph.org)

    assert result["withheld_sources"] == [{"source_id": "note", "reason": "retired"}]
    [prompt] = prompts
    assert "source_id: kept" in prompt
    assert "source_id: note" not in prompt

    alone = await memory_extraction.extract_memory_entities({}, queued[:1], graph.org)
    assert alone["sources"] == 0
    assert len(prompts) == 1


async def test_a_note_deleted_while_the_model_answers_leaves_nothing_behind(
    graph, sent, monkeypatch
) -> None:
    """The answer quotes the note, and it arrives after the note is gone."""
    await graph.manager.create_direct_bulk([_note(), _note("kept")], generate_embeddings=False)

    async def extract_many(_batch, **_options):
        await graph.manager.delete("note")
        answers = {"note": "Backup in Lisbon", "kept": "Vault"}
        return [
            SimpleNamespace(
                sources=[
                    SourceMemoryExtraction(
                        source_id=source_id,
                        entities=[ExtractedMemoryEntity(name=name, summary=name, confidence=0.9)],
                    )
                    for source_id, name in answers.items()
                ]
            )
        ]

    monkeypatch.setattr(
        memory_extraction,
        "memory_batch_entity_extractor",
        lambda **_: SimpleNamespace(extract_many=extract_many),
    )
    monkeypatch.setattr(
        memory_extraction, "get_surreal_graph_runtime", jobs.get_surreal_graph_runtime
    )
    queued = [_note().model_dump(mode="json"), _note("kept").model_dump(mode="json")]

    result = await memory_extraction.extract_memory_entities({}, queued, graph.org)

    assert result["errors"] == []
    client = graph.manager._client
    names = normalize_records(await client.execute_query("SELECT name FROM entity;"))
    assert {row["name"] for row in names} == {"kept", "Vault"}
    edges = normalize_records(await client.execute_query("SELECT source_id FROM relates_to;"))
    assert {row["source_id"] for row in edges} == {"kept"}
    assert sent
    assert not any("Lisbon" in text for text in sent)


async def test_an_edit_to_a_retired_row_queues_nothing(graph) -> None:
    await graph.manager.create(_note())
    await _set_lifecycle(graph, RETIRED)

    await jobs.update_entity({}, "note", {"name": "New name"}, "session", graph.org)

    assert (await graph.manager.get("note")).name == "New name"
    graph.enqueue.assert_not_awaited()
