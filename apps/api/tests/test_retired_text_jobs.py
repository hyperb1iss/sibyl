"""A job queued before a note was retired finishes without sending the note's text."""

from types import SimpleNamespace

import pytest

from sibyl.jobs import entities as jobs, memory_extraction
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.models.memory_extraction import ExtractedMemoryEntity, SourceMemoryExtraction
from sibyl_core.projection.passages import project_entity_passages
from sibyl_core.services.graph_embedding_sweep import sweep_graph_embeddings
from sibyl_core.services.graph_relationships import RelationshipManager
from tests.test_edited_entity_embeddings import edit, graph as graph  # noqa: PLC0414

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


def _links(graph) -> RelationshipManager:
    provider = graph.manager._embedding_provider
    return RelationshipManager(
        graph.manager._client, group_id=graph.org, embedding_provider=provider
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
    await _links(graph).create_direct_bulk([edge])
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
    await _links(graph).create_direct_bulk([edge])

    result = await jobs.backfill_entity_embeddings(
        {},
        [note.model_dump(mode="json"), other.model_dump(mode="json")],
        graph.org,
        relationships=[edge.model_dump(mode="json")],
    )

    assert result["entity_ids"] == ["other"]
    assert result["relationship_ids"] == ["edge"]
    assert not any(SECRET in text for text in sent)


async def test_a_queued_backfill_takes_each_link_as_it_is_stored(graph, sent) -> None:
    """The job holds the link of when it was queued. One was revised since, and one deleted."""
    other = Entity(id="other", entity_type=EntityType.TOPIC, name="Other")
    await graph.manager.create_direct_bulk([_note(), other], generate_embeddings=False)
    links = _links(graph)

    def link(link_id: str, fact: str) -> Relationship:
        return Relationship(
            id=link_id,
            relationship_type=RelationshipType.MENTIONS,
            source_id="note",
            target_id="other",
            metadata={"fact": fact},
        )

    queued = [link("revised", SECRET), link("deleted", SECRET)]
    await links.create_direct_bulk(queued)
    await links.create_direct_bulk([link("revised", "The code has changed.")])
    await links.delete("deleted")

    async def job() -> dict:
        return await jobs.backfill_entity_embeddings(
            {}, [], graph.org, relationships=[edge.model_dump(mode="json") for edge in queued]
        )

    assert (await job())["relationship_ids"] == ["revised"]
    assert sent == ["The code has changed."]
    client = graph.manager._client
    rows = "SELECT uuid, fact, array::len(fact_embedding ?? []) AS vector FROM relates_to;"
    [stored] = normalize_records(await client.execute_query(rows))
    assert (stored["uuid"], stored["fact"]) == ("revised", "The code has changed.")
    assert stored["vector"] > 0

    # A second run finds nothing to do.
    assert (await job())["relationship_ids"] == ["revised"]
    assert len(sent) == 1


async def test_a_link_revised_while_it_is_embedded_does_not_get_the_old_vector(
    graph, monkeypatch
) -> None:
    other = Entity(id="other", entity_type=EntityType.TOPIC, name="Other")
    await graph.manager.create_direct_bulk([_note(), other], generate_embeddings=False)
    links = _links(graph)
    edge = Relationship(
        id="edge",
        relationship_type=RelationshipType.MENTIONS,
        source_id="note",
        target_id="other",
        metadata={"fact": SECRET},
    )
    await links.create_direct_bulk([edge])
    provider = graph.manager._embedding_provider
    embed = provider.embed_texts

    async def revised_meanwhile(batch, *, input_kind="document"):
        changed = edge.model_copy(update={"metadata": {"fact": "The code has changed."}})
        await links.create_direct_bulk([changed])
        return await embed(batch, input_kind=input_kind)

    monkeypatch.setattr(provider, "embed_texts", revised_meanwhile)
    await jobs.backfill_entity_embeddings(
        {}, [], graph.org, relationships=[edge.model_dump(mode="json")]
    )

    client = graph.manager._client
    query = "SELECT fact, fact_embedding, attributes.embedding_metadata AS owed FROM relates_to;"
    [stored] = normalize_records(await client.execute_query(query))
    assert (stored["fact"], stored["fact_embedding"]) == ("The code has changed.", None)
    assert stored["owed"]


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


async def test_a_queued_extraction_prompts_with_the_text_as_it_is_stored(
    graph, monkeypatch
) -> None:
    await graph.manager.create_direct_bulk([_note(), _note("short")], generate_embeddings=False)
    queued = [_note().model_dump(mode="json"), _note("short").model_dump(mode="json")]
    await graph.manager.update("note", {"content": "The vault moved to Porto in the spring."})
    await graph.manager.update("short", {"content": "Gone."})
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

    result = await memory_extraction.extract_memory_entities({}, queued, graph.org)

    [prompt] = prompts
    assert "The vault moved to Porto in the spring." in prompt
    assert "Lisbon" not in prompt
    assert result["low_signal_sources"] == [{"source_id": "short", "reason": "low_signal"}]


@pytest.mark.parametrize("memory", ["stored", "gone", "superseded"])
async def test_a_queued_extraction_reads_an_imported_document_from_its_memory(
    graph, monkeypatch, memory: str
) -> None:
    """Its entry holds only the address, and the job the text of when it was queued."""
    address = "https://docs.example.com/guide/vault"
    entry = Entity(
        id="imported",
        entity_type=EntityType.DOCUMENT,
        name="Vault guide",
        description="Where the vault of Lisbon went",
        content=address,
        metadata={"project_id": "project_1", "document_id": "doc", "raw_memory_id": "raw"},
    )
    await graph.manager.create_direct(entry, generate_embedding=False)
    asked: list[dict] = []

    async def get_raw_memory(**wanted):
        asked.append(wanted)
        if memory == "gone":
            return None
        fields = {"valid_from": "2026-03-20T00:00:00Z", "memory_scope": "private"}
        if memory == "superseded":
            fields["lifecycle_state"] = memory
        text = "The vault moved to Porto in the spring."
        return SimpleNamespace(
            id="raw", source_id="doc", review_state="pending", raw_content=text, metadata=fields
        )

    monkeypatch.setattr(memory_extraction, "get_raw_memory", get_raw_memory)
    monkeypatch.setattr(
        memory_extraction, "get_surreal_graph_runtime", jobs.get_surreal_graph_runtime
    )

    [source] = await memory_extraction._as_stored(
        [{**entry.model_dump(mode="json"), "content": SECRET, "principal_id": "user-1"}],
        group_id=graph.org,
        created_source_ids=["imported"],
    )

    assert asked == [{"organization_id": graph.org, "memory_id": "raw"}]
    assert source["principal_id"] == "user-1"
    assert "memory_scope" not in source["metadata"]
    payloads = memory_extraction._source_payloads(
        [source], created_source_ids=["imported"], max_source_chars=100
    )
    if memory != "stored":
        # Its description isn't sent in place of the text either.
        assert payloads == []
    else:
        assert payloads[0].source["content"] == source["content"]
        assert source["content"] == "The vault moved to Porto in the spring."
        assert source["metadata"]["valid_from"] == "2026-03-20T00:00:00Z"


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

    await edit(graph, {"name": "New name"}, "note")

    assert (await graph.manager.get("note")).name == "New name"
    graph.enqueue.assert_not_awaited()
