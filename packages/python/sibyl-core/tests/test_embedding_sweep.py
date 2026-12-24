"""Graph vectors follow the configured model without re-embedding what is already right."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from uuid import uuid4

import pytest

from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.backends.surreal.schema import EMBEDDING_DIM
from sibyl_core.backends.surreal.schema_embedding_states import REOPEN_EMBEDDING_STATES
from sibyl_core.embeddings.provenance import (
    UNVERIFIED_ORIGIN_ARCHIVE,
    is_transient_provider_error,
    unverified_embedding_metadata,
)
from sibyl_core.embeddings.providers import DeterministicEmbeddingProvider, EmbeddingMetadata
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.services import embedding_sweep as sweep_module
from sibyl_core.services.content_client import close_shared_surreal_content_client
from sibyl_core.services.embedding_sweep import (
    SWEEP_BUSY,
    SWEEP_COMPLETED,
    SWEEP_CURRENT,
    SWEEP_PARTIAL,
    SWEEP_SKIPPED_DIMENSION_MISMATCH,
    SWEEP_SKIPPED_NO_PROVIDER,
    LegacyEvidence,
    LegacyVectorBasis,
    LegacyVectorDecision,
    OwedVectors,
    decide_legacy_vectors,
    read_embedding_sweep_state,
)
from sibyl_core.services.graph import EntityManager, RelationshipManager, SurrealGraphClient
from sibyl_core.services.graph_embedding_sweep import (
    GRAPH_EMBEDDING_PLANE,
    entity_row_embedding_text,
    entity_sweep_table,
    repair_missing_graph_embeddings,
    sweep_graph_embeddings,
)
from sibyl_core.services.graph_runtime import GraphRuntime, prepare_graph_schema
from tests.embedding_upgrade import previous_release_stamp, upgrade_graph_to_sweep


class CountingProvider(DeterministicEmbeddingProvider):
    """Deterministic vectors that also count how many texts it was asked for."""

    def __init__(self, model: str, *, dimensions: int = EMBEDDING_DIM) -> None:
        super().__init__(
            EmbeddingMetadata(
                provider="deterministic",
                model=model,
                dimensions=dimensions,
                cache_namespace="graph",
                tokenizer_estimate_method="utf8-byte-length",
            )
        )
        self.texts: list[str] = []

    async def embed_texts(self, texts: Sequence[str], *, input_kind="document"):
        self.texts.extend(texts)
        return await super().embed_texts(texts, input_kind=input_kind)


class ThrottleError(Exception):
    status_code = 429


@pytest.fixture
async def own_content_client() -> AsyncIterator[None]:
    """The process's shared content client, opened anew for this test.

    Its pool belongs to the event loop of whoever first had to wait for it. One
    that an earlier test left behind fails any two of this test's batches that
    read the content store at the same time.
    """
    await close_shared_surreal_content_client()
    yield
    await close_shared_surreal_content_client()


@pytest.fixture
async def runtime(own_content_client: None) -> AsyncIterator[GraphRuntime]:
    client = SurrealGraphClient(group_id=f"sweep-{uuid4().hex}", url="memory://")
    try:
        await prepare_graph_schema(client)
        yield GraphRuntime(
            client=client,
            entity_manager=EntityManager(client, group_id=client.group_id),
            relationship_manager=RelationshipManager(client, group_id=client.group_id),
        )
    finally:
        await client.close()


async def _seed_many(runtime: GraphRuntime, count: int, *, stamp) -> None:
    await runtime.entity_manager.create_direct_bulk(
        [
            Entity(
                id=f"row-{index:03d}",
                entity_type=EntityType.TOPIC,
                name=f"Entity row-{index:03d}",
                metadata={"embedding_metadata": stamp},
                embedding=_vector(0.5),
            )
            for index in range(count)
        ]
    )


def _vector(seed: float) -> list[float]:
    return [seed, *([0.0] * (EMBEDDING_DIM - 1))]


async def _entity(
    runtime: GraphRuntime,
    entity_id: str,
    *,
    stamp=None,
    vector=True,
    entity_type=EntityType.TOPIC,
) -> None:
    metadata = {"summary": f"summary of {entity_id}"}
    if stamp is not None:
        metadata["embedding_metadata"] = stamp
    await runtime.entity_manager.create_direct(
        Entity(
            id=entity_id,
            entity_type=entity_type,
            name=f"Entity {entity_id}",
            description=f"Description of {entity_id}",
            metadata=metadata,
            embedding=_vector(0.5) if vector else None,
        ),
        generate_embedding=False,
    )


async def _relationship(runtime: GraphRuntime, rel_id: str, source: str, target: str, *, stamp):
    metadata: dict[str, object] = {"fact": f"{source} relates to {target}"}
    metadata["fact_embedding"] = _vector(0.25)
    if stamp is not None:
        metadata["embedding_metadata"] = stamp
    await runtime.relationship_manager.create_direct_bulk(
        [
            Relationship(
                id=rel_id,
                relationship_type=RelationshipType.RELATED_TO,
                source_id=source,
                target_id=target,
                metadata=metadata,
            )
        ],
        generate_embeddings=False,
    )


async def _rows(runtime: GraphRuntime, table: str) -> dict[str, dict[str, object]]:
    vector = "name_embedding" if table == "entity" else "fact_embedding"
    rows = normalize_records(
        await runtime.client.execute_query(
            f"SELECT uuid, {vector} AS vector, attributes.embedding_metadata AS stamp, "
            f"revision, updated_at FROM {table} WHERE group_id = $group_id;",
            group_id=runtime.client.group_id,
        )
    )
    return {str(row["uuid"]): row for row in rows}


def test_legacy_verdict_prefers_the_operator_then_the_plane_evidence() -> None:
    differs = LegacyEvidence(differs=True, matches=True)
    matches = LegacyEvidence(differs=False, matches=True)
    silent = LegacyEvidence(differs=False, matches=False)

    assert decide_legacy_vectors(legacy_rows=False, evidence=differs, policy="auto") == (
        LegacyVectorDecision.NONE,
        LegacyVectorBasis.NO_LEGACY_ROWS,
    )
    assert decide_legacy_vectors(legacy_rows=True, evidence=differs, policy="auto") == (
        LegacyVectorDecision.REEMBED,
        LegacyVectorBasis.PRIOR_STAMPS_DIFFER,
    )
    assert decide_legacy_vectors(legacy_rows=True, evidence=matches, policy="auto") == (
        LegacyVectorDecision.ADOPT,
        LegacyVectorBasis.PRIOR_STAMPS_MATCH,
    )
    assert decide_legacy_vectors(legacy_rows=True, evidence=silent, policy="auto") == (
        LegacyVectorDecision.ADOPT,
        LegacyVectorBasis.NO_PRIOR_EVIDENCE,
    )
    # Without stamps of its own, a plane follows the deployment record, then
    # the other plane; its own stamps outrank both.
    assert decide_legacy_vectors(
        legacy_rows=True, evidence=LegacyEvidence(deployment_differs=True), policy="auto"
    ) == (LegacyVectorDecision.REEMBED, LegacyVectorBasis.DEPLOYMENT_STAMPS_DIFFER)
    assert decide_legacy_vectors(
        legacy_rows=True, evidence=LegacyEvidence(model_changed=True), policy="auto"
    ) == (LegacyVectorDecision.REEMBED, LegacyVectorBasis.DEPLOYMENT_MODEL_CHANGED)
    assert decide_legacy_vectors(
        legacy_rows=True, evidence=LegacyEvidence(other_plane_switched=True), policy="auto"
    ) == (LegacyVectorDecision.REEMBED, LegacyVectorBasis.OTHER_PLANE_SWITCHED)
    # Any switch outranks any continuity: conflicting evidence re-embeds.
    assert decide_legacy_vectors(
        legacy_rows=True,
        evidence=LegacyEvidence(matches=True, other_plane_switched=True),
        policy="auto",
    ) == (LegacyVectorDecision.REEMBED, LegacyVectorBasis.OTHER_PLANE_SWITCHED)
    assert decide_legacy_vectors(
        legacy_rows=True,
        evidence=LegacyEvidence(matches=True, model_changed=True),
        policy="auto",
    ) == (LegacyVectorDecision.REEMBED, LegacyVectorBasis.DEPLOYMENT_MODEL_CHANGED)
    assert decide_legacy_vectors(
        legacy_rows=True,
        evidence=LegacyEvidence(matches=True, deployment_differs=True),
        policy="auto",
    ) == (LegacyVectorDecision.REEMBED, LegacyVectorBasis.DEPLOYMENT_STAMPS_DIFFER)
    # Another organization's matching stamps adopt without a warning.
    assert decide_legacy_vectors(
        legacy_rows=True, evidence=LegacyEvidence(deployment_matches=True), policy="auto"
    ) == (LegacyVectorDecision.ADOPT, LegacyVectorBasis.DEPLOYMENT_STAMPS_MATCH)
    assert decide_legacy_vectors(legacy_rows=True, evidence=matches, policy="reembed") == (
        LegacyVectorDecision.REEMBED,
        LegacyVectorBasis.OPERATOR_REEMBED,
    )
    assert decide_legacy_vectors(legacy_rows=True, evidence=differs, policy="adopt") == (
        LegacyVectorDecision.ADOPT,
        LegacyVectorBasis.OPERATOR_ADOPT,
    )


def test_transient_provider_errors_are_recognized_through_their_cause() -> None:
    class BotoLike(Exception):
        def __init__(self, code: str) -> None:
            super().__init__(code)
            self.response = {"Error": {"Code": code}}

    class ServerError(Exception):
        status_code = 503

    class BadRequest(Exception):
        status_code = 400

    wrapped = RuntimeError("provider call failed")
    wrapped.__cause__ = ThrottleError()

    assert is_transient_provider_error(ThrottleError())
    assert is_transient_provider_error(BotoLike("ThrottlingException"))
    assert is_transient_provider_error(BotoLike("ServiceUnavailableException"))
    assert is_transient_provider_error(BotoLike("ModelNotReadyException"))
    assert is_transient_provider_error(ServerError())
    assert is_transient_provider_error(wrapped)
    # A refused input is not a capacity signal; the sweep bisects those instead.
    assert not is_transient_provider_error(BotoLike("ValidationException"))
    assert not is_transient_provider_error(BadRequest())
    assert not is_transient_provider_error(ValueError("bad input"))


async def test_plain_upgrade_adopts_unstamped_vectors_without_embedding(runtime) -> None:
    provider = CountingProvider("current")
    stamp = provider.metadata.to_dict()
    await _entity(runtime, "stamped", stamp=previous_release_stamp(stamp))
    await _entity(runtime, "legacy-a")
    await _entity(runtime, "legacy-b")
    await _entity(runtime, "lexical", vector=False)
    await _relationship(runtime, "edge-legacy", "legacy-a", "legacy-b", stamp=None)
    await upgrade_graph_to_sweep(runtime.client)
    before = await _rows(runtime, "entity")

    result = await sweep_graph_embeddings(runtime, embedding_provider=provider)

    assert result.status == SWEEP_COMPLETED
    assert result.legacy_decision == LegacyVectorDecision.ADOPT.value
    assert result.warning is None
    assert (result.adopted, result.recovered, result.pending, result.failed) == (3, 0, 0, 0)
    assert provider.texts == []
    entities = await _rows(runtime, "entity")
    # The stamped row keeps the previous release's stamp: its model matches.
    assert entities["stamped"]["stamp"] == previous_release_stamp(stamp)
    for entity_id in ("stamped", "legacy-a", "legacy-b"):
        if entity_id != "stamped":
            assert entities[entity_id]["stamp"] == stamp
        assert entities[entity_id]["vector"] == before[entity_id]["vector"]
        assert entities[entity_id]["revision"] == before[entity_id]["revision"]
    # A row that never had a vector stays lexical: the sweep repairs models, not coverage.
    assert entities["lexical"]["vector"] is None
    assert entities["lexical"]["stamp"] is None
    assert (await _rows(runtime, "relates_to"))["edge-legacy"]["stamp"] == stamp
    state = await read_embedding_sweep_state(
        GRAPH_EMBEDDING_PLANE, runtime.client.group_id, runtime.client.execute_query
    )
    assert state["legacy_basis"] == LegacyVectorBasis.PRIOR_STAMPS_MATCH.value
    assert state["complete_metadata"] == stamp

    repeated = await sweep_graph_embeddings(runtime, embedding_provider=provider)
    assert repeated.status == SWEEP_CURRENT
    assert provider.texts == []


async def test_switch_during_upgrade_reembeds_old_stamps_and_unstamped_vectors(runtime) -> None:
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    await _entity(runtime, "old", stamp=previous_release_stamp(previous.metadata.to_dict()))
    await _entity(runtime, "legacy")
    await _relationship(
        runtime,
        "edge-old",
        "old",
        "legacy",
        stamp=previous_release_stamp(previous.metadata.to_dict()),
    )
    await upgrade_graph_to_sweep(runtime.client)
    # Written by the upgraded process before its first pass.
    await _entity(runtime, "fresh", stamp=current.metadata.to_dict())
    await _relationship(runtime, "edge-legacy", "legacy", "fresh", stamp=None)
    before = await _rows(runtime, "entity")

    result = await sweep_graph_embeddings(runtime, embedding_provider=current)

    assert result.status == SWEEP_COMPLETED
    assert result.legacy_decision == LegacyVectorDecision.REEMBED.value
    assert (result.adopted, result.recovered, result.pending, result.failed) == (0, 4, 0, 0)
    stamp = current.metadata.to_dict()
    entities = await _rows(runtime, "entity")
    for entity_id in ("old", "legacy"):
        assert entities[entity_id]["stamp"] == stamp
        assert entities[entity_id]["vector"] != before[entity_id]["vector"]
        # A sweep is not an edit: recency and optimistic concurrency stay put.
        assert entities[entity_id]["revision"] == before[entity_id]["revision"]
        assert entities[entity_id]["updated_at"] == before[entity_id]["updated_at"]
    assert entities["fresh"]["vector"] == before["fresh"]["vector"]
    edges = await _rows(runtime, "relates_to")
    assert {edge["stamp"]["model"] for edge in edges.values()} == {"current"}
    # Only stale rows reached the provider, each exactly once.
    assert len(current.texts) == 4


async def test_legacy_verdict_is_decided_once_even_after_the_evidence_is_gone(
    runtime,
) -> None:
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    await _entity(runtime, "old", stamp=previous_release_stamp(previous.metadata.to_dict()))
    for index in range(4):
        await _entity(runtime, f"legacy-{index}")
    await upgrade_graph_to_sweep(runtime.client)

    first = await sweep_graph_embeddings(runtime, embedding_provider=current, budget_seconds=0.0)
    assert first.status == SWEEP_PARTIAL
    # The stamp that proved a switch is replaced before the legacy rows are,
    # but the persisted verdict keeps them from being adopted as current.
    await runtime.client.execute_query(
        "UPDATE entity SET attributes.embedding_metadata = $stamp WHERE uuid = 'old';",
        stamp=current.metadata.to_dict(),
    )
    finished = await sweep_graph_embeddings(runtime, embedding_provider=current)

    assert finished.status == SWEEP_COMPLETED
    assert finished.adopted == 0
    assert finished.recovered == 4


async def test_a_new_namespace_records_an_empty_snapshot(runtime) -> None:
    from sibyl_core.services.embedding_evidence import read_graph_snapshot

    state = await read_embedding_sweep_state(
        GRAPH_EMBEDDING_PLANE, runtime.client.group_id, runtime.client.execute_query
    )

    assert state["legacy_evidence"]["stamps"] == []
    assert await read_graph_snapshot(runtime.client.execute_query, runtime.client.group_id) == []


async def test_the_upgrade_photographs_stamps_once_by_model(runtime) -> None:
    from sibyl_core.backends.surreal.schema_embedding_states import (
        snapshot_graph_embedding_evidence,
    )
    from sibyl_core.services.embedding_evidence import read_graph_snapshot

    previous = previous_release_stamp(CountingProvider("previous").metadata.to_dict())
    await _entity(runtime, "old-a", stamp=previous)
    await _entity(runtime, "old-b", stamp=previous)
    await _entity(
        runtime, "unknown", stamp=unverified_embedding_metadata(UNVERIFIED_ORIGIN_ARCHIVE)
    )
    await _relationship(runtime, "edge-old", "old-a", "old-b", stamp=previous)
    await upgrade_graph_to_sweep(runtime.client)
    await _entity(runtime, "after", stamp=CountingProvider("current").metadata.to_dict())
    # A second run, as after an interrupted bootstrap, keeps the first photograph.
    await snapshot_graph_embedding_evidence(
        runtime.client.execute_query, group_id=runtime.client.group_id
    )

    stamps = await read_graph_snapshot(runtime.client.execute_query, runtime.client.group_id)

    assert sorted((stamp["model"], stamp["rows"]) for stamp in stamps) == [
        ("previous", 1),
        ("previous", 2),
    ]


async def test_writes_after_the_upgrade_are_not_evidence(runtime) -> None:
    current = CountingProvider("current")
    for index in range(3):
        await _entity(runtime, f"legacy-{index}")
    await upgrade_graph_to_sweep(runtime.client)
    # The upgraded process writes before its first pass; that stamp matches
    # the configured model but says nothing about the older vectors.
    await _entity(runtime, "fresh", stamp=current.metadata.to_dict())

    result = await sweep_graph_embeddings(runtime, embedding_provider=current)

    state = await read_embedding_sweep_state(
        GRAPH_EMBEDDING_PLANE, runtime.client.group_id, runtime.client.execute_query
    )
    assert state["legacy_basis"] == LegacyVectorBasis.NO_PRIOR_EVIDENCE.value
    assert state["legacy_warning"] == sweep_module.LEGACY_WARNING_ADOPTED_WITHOUT_EVIDENCE
    assert result.warning == sweep_module.LEGACY_WARNING_ADOPTED_WITHOUT_EVIDENCE
    assert result.adopted == 3


async def test_an_operator_reembed_clears_the_adoption_warning(runtime) -> None:
    from sibyl_core.services.graph_embedding_sweep import (
        count_graph_embeddings_for_reembed,
        mark_graph_embeddings_for_reembed,
    )

    current = CountingProvider("current")
    for index in range(3):
        await _entity(runtime, f"legacy-{index}")
    await _entity(runtime, "lexical", vector=False, entity_type=EntityType.DOCUMENT)
    await upgrade_graph_to_sweep(runtime.client)
    adopted = await sweep_graph_embeddings(runtime, embedding_provider=current)
    assert adopted.warning == sweep_module.LEGACY_WARNING_ADOPTED_WITHOUT_EVIDENCE

    assert await count_graph_embeddings_for_reembed(runtime.client) == OwedVectors(owed=3)
    assert await mark_graph_embeddings_for_reembed(runtime.client) == OwedVectors(owed=3)
    replaced = await sweep_graph_embeddings(runtime, embedding_provider=current)

    assert replaced.warning is None
    assert (replaced.recovered, replaced.pending) == (3, 0)
    assert len(current.texts) == 3


async def test_only_fields_that_shape_the_vector_trigger_a_reembed(runtime) -> None:
    current = CountingProvider("current")
    stamp = current.metadata.to_dict()
    await _entity(runtime, "bookkeeping", stamp={**stamp, "cache_namespace": "renamed"})
    await _entity(runtime, "estimator", stamp={**stamp, "tokenizer_estimate_method": "other"})
    await _entity(runtime, "text", stamp={**stamp, "text_version": "native-graph-v0"})
    await _entity(runtime, "input-kind", stamp={**stamp, "input_kind_sensitive": False})
    await upgrade_graph_to_sweep(runtime.client)

    result = await sweep_graph_embeddings(runtime, embedding_provider=current)

    assert result.status == SWEEP_COMPLETED
    assert result.recovered == 2
    assert len(current.texts) == 2
    entities = await _rows(runtime, "entity")
    assert entities["bookkeeping"]["stamp"]["cache_namespace"] == "renamed"
    assert entities["estimator"]["stamp"]["tokenizer_estimate_method"] == "other"
    assert entities["text"]["stamp"] == stamp
    assert entities["input-kind"]["stamp"] == stamp
    # A finished plane stays current when only bookkeeping differs.
    assert (
        await sweep_graph_embeddings(
            runtime,
            embedding_provider=CountingProvider("current"),
        )
    ).status == SWEEP_CURRENT


async def test_operator_policy_reembeds_vectors_without_evidence(runtime, monkeypatch) -> None:
    monkeypatch.setenv("SIBYL_EMBEDDING_LEGACY_VECTORS", "reembed")
    provider = CountingProvider("current")
    await _entity(runtime, "legacy")

    result = await sweep_graph_embeddings(runtime, embedding_provider=provider)

    assert result.legacy_decision == LegacyVectorDecision.REEMBED.value
    assert (result.adopted, result.recovered) == (0, 1)
    state = await read_embedding_sweep_state(
        GRAPH_EMBEDDING_PLANE, runtime.client.group_id, runtime.client.execute_query
    )
    assert state["legacy_basis"] == LegacyVectorBasis.OPERATOR_REEMBED.value


async def test_sweep_resumes_from_its_cursor_after_a_restart(runtime) -> None:
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    for index in range(9):
        await _entity(runtime, f"row-{index}", stamp=previous.metadata.to_dict())

    embed = current.embed_texts
    calls = 0

    async def interrupted(texts, *, input_kind="document"):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise asyncio.CancelledError
        return await embed(texts, input_kind=input_kind)

    current.embed_texts = interrupted  # type: ignore[method-assign]
    with pytest.raises(asyncio.CancelledError):
        await sweep_graph_embeddings(
            runtime, embedding_provider=current, page_size=3, batch_size=3, concurrency=1
        )
    state = await read_embedding_sweep_state(
        GRAPH_EMBEDDING_PLANE, runtime.client.group_id, runtime.client.execute_query
    )
    # The interrupted pass released its lease and kept the rows it finished.
    assert state.get("lease_owner") is None
    assert len(current.texts) == 3

    current.embed_texts = embed  # type: ignore[method-assign]
    resumed = await sweep_graph_embeddings(
        runtime, embedding_provider=current, page_size=3, batch_size=3, concurrency=1
    )

    assert resumed.status == SWEEP_COMPLETED
    assert resumed.recovered == 6
    assert len(current.texts) == 9
    stamps = {row["stamp"]["model"] for row in (await _rows(runtime, "entity")).values()}
    assert stamps == {"current"}


async def test_a_row_edited_mid_pass_keeps_its_new_text_and_is_retried(runtime) -> None:
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    await _entity(runtime, "moving", stamp=previous.metadata.to_dict())
    embed = current.embed_texts

    async def edit_while_embedding(texts, *, input_kind="document"):
        await runtime.client.execute_query(
            "UPDATE entity SET name = 'Renamed' WHERE uuid = 'moving';"
        )
        current.embed_texts = embed  # type: ignore[method-assign]
        return await embed(texts, input_kind=input_kind)

    current.embed_texts = edit_while_embedding  # type: ignore[method-assign]
    first = await sweep_graph_embeddings(runtime, embedding_provider=current)

    assert (first.recovered, first.skipped) == (0, 1)
    assert (await _rows(runtime, "entity"))["moving"]["stamp"]["model"] == "previous"

    second = await sweep_graph_embeddings(runtime, embedding_provider=current)
    assert second.recovered == 1
    assert current.texts[-1] == entity_row_embedding_text(
        {
            "uuid": "moving",
            "entity_type": "topic",
            "name": "Renamed",
            "description": "Description of moving",
            "summary": "summary of moving",
        }
    )


async def test_vectors_cleared_by_a_dimension_rebuild_are_regenerated(runtime) -> None:
    from sibyl_core.backends.surreal.schema import rebuild_embedding_indexes_for_dimension
    from sibyl_core.embeddings.provenance import UNVERIFIED_ORIGIN_REBUILD

    provider = CountingProvider("current")
    await _entity(runtime, "stamped", stamp=provider.metadata.to_dict())
    await _entity(runtime, "legacy")
    await _relationship(runtime, "edge-legacy", "stamped", "legacy", stamp=None)
    await _entity(runtime, "lexical", vector=False)

    await rebuild_embedding_indexes_for_dimension(runtime.client, dimension=EMBEDDING_DIM)
    cleared = await _rows(runtime, "entity")

    # The rebuild empties every vector but leaves each one a stamp to be found by.
    assert cleared["stamped"]["vector"] is None
    assert cleared["legacy"]["vector"] is None
    assert cleared["legacy"]["stamp"]["origin"] == UNVERIFIED_ORIGIN_REBUILD
    assert cleared["lexical"]["stamp"] is None

    result = await sweep_graph_embeddings(runtime, embedding_provider=provider)

    assert (result.recovered, result.pending) == (3, 0)
    entities = await _rows(runtime, "entity")
    for entity_id in ("stamped", "legacy"):
        assert entities[entity_id]["vector"] is not None
        assert entities[entity_id]["stamp"] == provider.metadata.to_dict()
    assert entities["lexical"]["vector"] is None
    assert (await _rows(runtime, "relates_to"))["edge-legacy"]["vector"] is not None


@pytest.mark.parametrize("field", ["name", "description", "content", "summary"])
async def test_an_edited_entity_is_found_by_its_new_text(runtime, field) -> None:
    provider = CountingProvider("current")
    manager = EntityManager(
        runtime.client, group_id=runtime.client.group_id, embedding_provider=provider
    )
    await manager.create(
        Entity(id="note", entity_type=EntityType.TOPIC, name="Old name", content="old body")
    )
    first = await sweep_graph_embeddings(runtime, embedding_provider=provider)
    assert (first.recovered, first.pending) == (0, 0)
    before = (await _rows(runtime, "entity"))["note"]
    text = "the kiln fires at cone six"
    edit = {"metadata": {"summary": text}} if field == "summary" else {field: text}

    edited = await manager.update("note", edit)
    swept = await sweep_graph_embeddings(
        runtime, embedding_provider=provider, verify_interval_seconds=0
    )

    after = (await _rows(runtime, "entity"))["note"]
    assert (swept.recovered, swept.pending) == (1, 0)
    assert after["vector"] is not None
    assert after["vector"] != before["vector"]
    assert after["revision"] == edited.revision
    found = await manager._vector_search(query=text, entity_types=None, limit=5)
    assert [entity.id for entity, _score in found] == ["note"]


async def test_dimension_mismatch_is_refused_before_any_embedding(runtime) -> None:
    provider = CountingProvider("wide", dimensions=EMBEDDING_DIM + 8)
    await _entity(runtime, "old", stamp=CountingProvider("old").metadata.to_dict())

    result = await sweep_graph_embeddings(runtime, embedding_provider=provider)

    assert result.status == SWEEP_SKIPPED_DIMENSION_MISMATCH
    assert (result.provider_dimensions, result.schema_dimensions) == (
        EMBEDDING_DIM + 8,
        EMBEDDING_DIM,
    )
    assert provider.texts == []
    # The refusal leaves a receipt, so status surfaces say why nothing moves.
    state = await read_embedding_sweep_state(
        GRAPH_EMBEDDING_PLANE, runtime.client.group_id, runtime.client.execute_query
    )
    assert state["last_run"]["status"] == SWEEP_SKIPPED_DIMENSION_MISMATCH
    assert state["active_metadata"]["dimensions"] == EMBEDDING_DIM + 8


async def test_no_provider_means_no_sweep(runtime) -> None:
    result = await sweep_graph_embeddings(runtime, embedding_provider=None)
    assert result.status == SWEEP_SKIPPED_NO_PROVIDER


async def test_an_overlapping_pass_yields_to_the_lease_holder(runtime) -> None:
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    await _entity(runtime, "row", stamp=previous.metadata.to_dict())
    embed = current.embed_texts
    release = asyncio.Event()
    entered = asyncio.Event()

    async def slow(texts, *, input_kind="document"):
        entered.set()
        await release.wait()
        return await embed(texts, input_kind=input_kind)

    current.embed_texts = slow  # type: ignore[method-assign]
    holder = asyncio.create_task(sweep_graph_embeddings(runtime, embedding_provider=current))
    await entered.wait()
    overlapping = await sweep_graph_embeddings(runtime, embedding_provider=current)
    release.set()
    finished = await holder

    assert overlapping.status == SWEEP_BUSY
    assert finished.recovered == 1


async def test_throttling_halves_concurrency_and_retries_the_batch(runtime, monkeypatch) -> None:
    monkeypatch.setattr(sweep_module, "_BACKOFF_BASE_SECONDS", 0.01)
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    for index in range(4):
        await _entity(runtime, f"row-{index}", stamp=previous.metadata.to_dict())
    embed = current.embed_texts
    throttled = 0

    async def throttle_once(texts, *, input_kind="document"):
        nonlocal throttled
        if throttled == 0:
            throttled += 1
            raise RuntimeError("wrapped") from ThrottleError()
        return await embed(texts, input_kind=input_kind)

    current.embed_texts = throttle_once  # type: ignore[method-assign]
    result = await sweep_graph_embeddings(
        runtime, embedding_provider=current, page_size=4, batch_size=2, concurrency=2
    )

    assert throttled == 1
    assert (result.recovered, result.failed) == (4, 0)


async def test_an_import_reopens_a_finished_plane(runtime) -> None:
    provider = CountingProvider("current")
    await _entity(runtime, "known", stamp=provider.metadata.to_dict())
    assert (await sweep_graph_embeddings(runtime, embedding_provider=provider)).status == (
        SWEEP_COMPLETED
    )
    await _entity(
        runtime, "imported", stamp=unverified_embedding_metadata(UNVERIFIED_ORIGIN_ARCHIVE)
    )
    assert (await sweep_graph_embeddings(runtime, embedding_provider=provider)).status == (
        SWEEP_CURRENT
    )

    await runtime.client.execute_query(
        REOPEN_EMBEDDING_STATES, organizations=[runtime.client.group_id]
    )
    reopened = await sweep_graph_embeddings(runtime, embedding_provider=provider)

    assert reopened.status == SWEEP_COMPLETED
    assert reopened.recovered == 1
    assert (await _rows(runtime, "entity"))["imported"]["stamp"] == provider.metadata.to_dict()


async def test_operator_reembed_replaces_every_vector_including_current_ones(runtime) -> None:
    from sibyl_core.services.graph_embedding_sweep import mark_graph_embeddings_for_reembed

    provider = CountingProvider("current")
    await _entity(runtime, "current", stamp=provider.metadata.to_dict())
    await _entity(runtime, "legacy")
    await _entity(runtime, "lexical", vector=False, entity_type=EntityType.ARTIFACT)
    assert (await sweep_graph_embeddings(runtime, embedding_provider=provider)).status == (
        SWEEP_COMPLETED
    )

    marked = await mark_graph_embeddings_for_reembed(runtime.client)
    again = await mark_graph_embeddings_for_reembed(runtime.client)
    result = await sweep_graph_embeddings(runtime, embedding_provider=provider)

    assert (marked, again) == (OwedVectors(owed=2), OwedVectors())
    assert result.status == SWEEP_COMPLETED
    assert result.recovered == 2
    entities = await _rows(runtime, "entity")
    assert entities["lexical"]["stamp"] is None
    assert entities["current"]["stamp"] == provider.metadata.to_dict()


async def test_operator_reembed_takes_up_rows_with_neither_vector_nor_stamp(runtime) -> None:
    from sibyl_core.services.graph_embedding_sweep import (
        count_graph_embeddings_for_reembed,
        mark_graph_embeddings_for_reembed,
    )

    provider = CountingProvider("current")
    await _entity(runtime, "current", vector=False)
    await _entity(runtime, "lost", vector=False)
    await _entity(runtime, "document", vector=False, entity_type=EntityType.DOCUMENT)
    await _bare_edges(runtime)
    settled = await sweep_graph_embeddings(runtime, embedding_provider=provider)
    assert (settled.status, settled.recovered) == (SWEEP_COMPLETED, 0)

    assert await count_graph_embeddings_for_reembed(runtime.client) == OwedVectors(owed=3)
    assert await mark_graph_embeddings_for_reembed(runtime.client) == OwedVectors(owed=3)
    result = await sweep_graph_embeddings(runtime, embedding_provider=provider)

    assert (result.recovered, result.pending) == (3, 0)
    rows = {**await _rows(runtime, "entity"), **await _rows(runtime, "relates_to")}
    assert {uuid for uuid in rows if rows[uuid]["vector"]} == {"current", "lost", "edge-lost"}


async def _bare_edges(runtime: GraphRuntime) -> None:
    """Edges between ``current`` and ``lost`` with neither a vector nor a stamp."""

    def edge(rel_id: str, kind: RelationshipType, **metadata: object) -> Relationship:
        return Relationship(
            id=rel_id,
            relationship_type=kind,
            source_id="current",
            target_id="lost",
            metadata=metadata,
        )

    await runtime.relationship_manager.create_direct_bulk(
        [
            edge("edge-lost", RelationshipType.DEPENDS_ON, fact="current needs lost"),
            edge("edge-without-fact", RelationshipType.RELATED_TO),
            edge("edge-saved-again", RelationshipType.PART_OF),
        ]
    )
    # Read back and saved again, an edge without a fact carries its ids as one.
    stored = await runtime.relationship_manager.get("edge-saved-again")
    assert stored.metadata["fact"] == "current part_of lost"
    await runtime.relationship_manager.create_direct_bulk([stored])


async def test_a_repair_takes_up_only_the_rows_that_lost_their_vector(runtime) -> None:
    provider = CountingProvider("current")
    stamp = provider.metadata.to_dict()
    await _entity(runtime, "current", stamp=stamp)
    await _entity(runtime, "lost", vector=False)
    await _entity(runtime, "document", vector=False, entity_type=EntityType.DOCUMENT)
    await _entity(runtime, "manifest", vector=False, entity_type=EntityType.ARTIFACT)
    await _relationship(runtime, "edge-current", "current", "lost", stamp=stamp)
    await _bare_edges(runtime)
    await sweep_graph_embeddings(runtime, embedding_provider=provider)
    # Already owed: the sweep finds it by its stamp and needs no repair.
    await _entity(runtime, "owed", vector=False, stamp=stamp)
    before = {**await _rows(runtime, "entity"), **await _rows(runtime, "relates_to")}
    finished = await sweep_graph_embeddings(runtime, embedding_provider=provider)
    assert finished.status == SWEEP_CURRENT

    counted = await repair_missing_graph_embeddings(runtime.client, dry_run=True)

    assert counted == OwedVectors(owed=2)
    assert {**await _rows(runtime, "entity"), **await _rows(runtime, "relates_to")} == before
    unmoved = await sweep_graph_embeddings(runtime, embedding_provider=provider)
    assert unmoved.status == SWEEP_CURRENT

    assert await repair_missing_graph_embeddings(runtime.client) == counted
    assert await repair_missing_graph_embeddings(runtime.client) == OwedVectors()
    # The very next pass takes them up, although the plane finished just now.
    repaired = await sweep_graph_embeddings(runtime, embedding_provider=provider)

    assert (repaired.status, repaired.recovered, repaired.pending) == (SWEEP_COMPLETED, 3, 0)
    assert len(provider.texts) == 3
    after = {**await _rows(runtime, "entity"), **await _rows(runtime, "relates_to")}
    filled = {uuid for uuid in after if after[uuid]["vector"] != before[uuid]["vector"]}
    assert filled == {"lost", "edge-lost", "owed"}
    assert all(after[uuid]["stamp"] == stamp for uuid in filled)
    assert all(after[uuid] == before[uuid] for uuid in after.keys() - filled)

    # A vector without a stamp is the sweep's to judge, not a missing one.
    await _entity(runtime, "unstamped")
    assert await repair_missing_graph_embeddings(runtime.client) == OwedVectors()


async def _everything_is_served(_table, _rows) -> set[str]:
    return set()


async def _repair_entities(
    runtime: GraphRuntime, *, execute=None, retired=_everything_is_served, **options
) -> OwedVectors:
    return await sweep_module.repair_missing_vectors(
        plane=GRAPH_EMBEDDING_PLANE,
        organization_id=runtime.client.group_id,
        execute=execute or runtime.client.execute_query,
        tables=[entity_sweep_table(EMBEDDING_DIM)],
        retired=retired,
        **options,
    )


async def test_a_repair_reaches_past_its_first_page(runtime) -> None:
    for index in range(5):
        await _entity(runtime, f"lost-{index}", vector=False)

    for dry_run in (True, False):
        found = await _repair_entities(runtime, dry_run=dry_run, page_size=2)
        assert found == OwedVectors(owed=5)
    assert all(row["stamp"] for row in (await _rows(runtime, "entity")).values())


async def test_a_repair_leaves_a_vector_that_was_saved_after_it_looked(runtime) -> None:
    current = CountingProvider("current").metadata.to_dict()
    # The embedded engine aborts when a table's first vector replaces a row
    # that was stored without one.
    await _entity(runtime, "kept", stamp=current)
    await _entity(runtime, "lost", vector=False)
    await _entity(runtime, "saved-meanwhile", vector=False)
    saved = None

    async def saved_after_the_look(query, **params):
        nonlocal saved
        rows = await runtime.client.execute_query(query, **params)
        if saved is None:
            await _entity(runtime, "saved-meanwhile", stamp=current)
            saved = (await _rows(runtime, "entity"))["saved-meanwhile"]
        return rows

    found = await _repair_entities(runtime, execute=saved_after_the_look)

    assert found == OwedVectors(owed=1)
    rows = await _rows(runtime, "entity")
    assert saved["stamp"] == current
    assert rows["saved-meanwhile"] == saved
    assert rows["lost"]["stamp"]["provider"] == "unverified"


async def _is_complete(runtime: GraphRuntime) -> bool:
    state = await read_embedding_sweep_state(
        GRAPH_EMBEDDING_PLANE, runtime.client.group_id, runtime.client.execute_query
    )
    return bool(state.get("complete_at"))


async def test_a_repair_that_stopped_after_its_last_row_is_finished_by_the_next(runtime) -> None:
    provider = CountingProvider("current")
    await _entity(runtime, "kept", stamp=provider.metadata.to_dict())
    await sweep_graph_embeddings(runtime, embedding_provider=provider)
    await _entity(runtime, "lost", vector=False)

    async def stopped(query, **params):
        if "complete_at = NONE" in query:
            raise ConnectionError("stopped")
        return await runtime.client.execute_query(query, **params)

    with pytest.raises(ConnectionError, match="stopped"):
        await _repair_entities(runtime, execute=stopped)
    assert (await _rows(runtime, "entity"))["lost"]["stamp"]
    assert await _is_complete(runtime)

    assert await repair_missing_graph_embeddings(runtime.client, dry_run=True) == OwedVectors()
    assert await _is_complete(runtime)
    assert await repair_missing_graph_embeddings(runtime.client) == OwedVectors()
    assert (await sweep_graph_embeddings(runtime, embedding_provider=provider)).recovered == 1


async def test_a_repair_that_found_only_hidden_rows_reopens_the_plane(runtime) -> None:
    provider = CountingProvider("current")
    await _entity(runtime, "kept", stamp=provider.metadata.to_dict())
    await sweep_graph_embeddings(runtime, embedding_provider=provider)
    await _entity(runtime, "hidden", vector=False)
    assert await _is_complete(runtime)

    async def nothing_is_served(_table, rows):
        return {row["uuid"] for row in rows}

    found = await _repair_entities(runtime, retired=nothing_is_served)

    assert found == OwedVectors(withheld=1)
    assert not await _is_complete(runtime)


async def test_a_repair_leaves_search_by_meaning_on(runtime) -> None:
    from sibyl_core.services.embedding_lane_readiness import (
        LANE_READY_COMPLETE,
        reset_lane_readiness_cache,
        vector_lane_readiness,
    )

    previous = CountingProvider("previous")
    current = CountingProvider("current")
    await _entity(runtime, "switched", stamp=previous_release_stamp(previous.metadata.to_dict()))
    await _entity(runtime, "legacy")
    await upgrade_graph_to_sweep(runtime.client)
    await sweep_graph_embeddings(runtime, embedding_provider=current)
    await _entity(runtime, "lost", vector=False)

    async def state_and_lane():
        reset_lane_readiness_cache()
        state = await read_embedding_sweep_state(
            GRAPH_EMBEDDING_PLANE, runtime.client.group_id, runtime.client.execute_query
        )
        lane = await vector_lane_readiness(
            plane=GRAPH_EMBEDDING_PLANE,
            organization_id=runtime.client.group_id,
            execute=runtime.client.execute_query,
            query_stamp=current.metadata.to_dict(),
        )
        return state, (lane.run, lane.reason)

    # A plane that once switched models: its lanes stand aside whenever its
    # state no longer says a pass finished for the model it has now.
    state, lane = await state_and_lane()
    assert state["legacy_decision"] == LegacyVectorDecision.REEMBED.value
    assert lane == (True, LANE_READY_COMPLETE)

    assert await repair_missing_graph_embeddings(runtime.client) == OwedVectors(owed=1)
    reopened, lane = await state_and_lane()
    assert lane == (True, LANE_READY_COMPLETE)
    moved = {key for key in state.keys() | reopened.keys() if state.get(key) != reopened.get(key)}
    assert moved == {"complete_at", "complete_age_seconds", "generation", "updated_at"}

    # A pass that ran out of time before it reached the row.
    unfinished = await sweep_graph_embeddings(runtime, embedding_provider=current, budget_seconds=0)
    assert (unfinished.status, unfinished.pending) == (SWEEP_PARTIAL, 1)
    assert (await state_and_lane())[1] == (True, LANE_READY_COMPLETE)

    assert (await sweep_graph_embeddings(runtime, embedding_provider=current)).recovered == 1
    assert (await state_and_lane())[1] == (True, LANE_READY_COMPLETE)


async def test_a_repair_during_a_pass_is_finished_by_the_next_one(runtime) -> None:
    provider = CountingProvider("current")
    previous = CountingProvider("previous").metadata.to_dict()
    await _entity(runtime, "a", stamp=previous)
    await _entity(runtime, "lost", vector=False)
    await _relationship(runtime, "edge", "a", "lost", stamp=previous)
    embed = provider.embed_texts

    async def repair_meanwhile(texts, *, input_kind="document"):
        if "a relates to lost" in texts:
            # The pass has finished with the entities and still has this edge.
            assert (await repair_missing_graph_embeddings(runtime.client)).owed == 1
        return await embed(texts, input_kind=input_kind)

    provider.embed_texts = repair_meanwhile  # type: ignore[method-assign]
    first = await sweep_graph_embeddings(runtime, embedding_provider=provider)
    provider.embed_texts = embed  # type: ignore[method-assign]
    assert first.recovered == 2

    following = await sweep_graph_embeddings(runtime, embedding_provider=provider)

    assert (following.status, following.recovered) == (SWEEP_COMPLETED, 1)
    assert (await _rows(runtime, "entity"))["lost"]["vector"] is not None


@pytest.mark.parametrize("bulk", [True, False], ids=["bulk", "single"])
async def test_rows_saved_while_the_provider_refused_are_embedded_later(runtime, bulk) -> None:
    provider = CountingProvider("current")
    healthy = provider.embed_texts

    async def refuse(texts, *, input_kind="document"):
        raise ThrottleError("no quota")

    provider.embed_texts = refuse  # type: ignore[method-assign]
    entities = EntityManager(
        runtime.client, group_id=runtime.client.group_id, embedding_provider=provider
    )
    relationships = RelationshipManager(
        runtime.client, group_id=runtime.client.group_id, embedding_provider=provider
    )
    rows = [Entity(id=name, entity_type=EntityType.TOPIC, name=name) for name in ("a", "b")]
    edge = Relationship(
        id="edge", relationship_type=RelationshipType.RELATED_TO, source_id="a", target_id="b"
    )
    if bulk:
        await entities.create_direct_bulk(rows, generate_embeddings=True)
        await relationships.create_direct_bulk([edge], generate_embeddings=True)
    else:
        for row in rows:
            await entities.create(row)
        await relationships.create(edge)

    provider.embed_texts = healthy  # type: ignore[method-assign]
    result = await sweep_graph_embeddings(runtime, embedding_provider=provider)

    assert (result.recovered, result.pending) == (3, 0)
    assert all(row["vector"] for row in (await _rows(runtime, "entity")).values())
    assert (await _rows(runtime, "relates_to"))["edge"]["vector"] is not None


async def test_a_refused_backfill_leaves_its_rows_to_the_sweep(runtime) -> None:
    provider = CountingProvider("current")
    healthy = provider.embed_texts

    async def refuse(texts, *, input_kind="document"):
        raise ThrottleError("no quota")

    provider.embed_texts = refuse  # type: ignore[method-assign]
    manager = EntityManager(
        runtime.client, group_id=runtime.client.group_id, embedding_provider=provider
    )
    row = Entity(id="deferred", entity_type=EntityType.TOPIC, name="Deferred")
    other = CountingProvider("other").metadata.to_dict()
    await manager.create_direct(row)
    await _entity(runtime, "older", stamp=other)
    kept = (await _rows(runtime, "entity"))["older"]

    assert await manager.backfill_embeddings_if_current(await manager.get_many(["older"])) == []
    assert await manager.backfill_embeddings_if_current([row]) == []
    # A refusal never takes away a vector that another model made.
    assert (await _rows(runtime, "entity"))["older"] == kept

    provider.embed_texts = healthy  # type: ignore[method-assign]
    result = await sweep_graph_embeddings(runtime, embedding_provider=provider)
    assert (result.recovered, result.pending) == (2, 0)


async def test_a_row_the_provider_rejects_does_not_hold_back_its_batch(runtime) -> None:
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    for index in range(8):
        await _entity(runtime, f"row-{index}", stamp=previous.metadata.to_dict())
    embed = current.embed_texts

    async def reject_one(texts, *, input_kind="document"):
        if any("Entity row-5" in text for text in texts):
            raise ValueError("input rejected by provider")
        return await embed(texts, input_kind=input_kind)

    current.embed_texts = reject_one  # type: ignore[method-assign]
    result = await sweep_graph_embeddings(
        runtime, embedding_provider=current, page_size=8, batch_size=8, concurrency=1
    )

    # The bad row is isolated by halving; every other row in its batch lands.
    assert (result.recovered, result.failed) == (7, 1)
    stamps = {key: row["stamp"]["model"] for key, row in (await _rows(runtime, "entity")).items()}
    assert stamps.pop("row-5") == "previous"
    assert set(stamps.values()) == {"current"}
    # The refusal is remembered, so the plane completes and the next pass does
    # not send the same text again.
    assert result.status == SWEEP_COMPLETED
    sent = len(current.texts)
    again = await sweep_graph_embeddings(
        runtime, embedding_provider=current, verify_interval_seconds=0
    )
    assert (again.rejected, again.recovered, again.failed) == (1, 0, 0)
    assert len(current.texts) == sent
    # A changed text is new input and is tried again.
    await runtime.client.execute_query(
        "UPDATE entity SET description = 'Rewritten' WHERE uuid = 'row-5';"
    )
    current.embed_texts = embed  # type: ignore[method-assign]
    retried = await sweep_graph_embeddings(
        runtime, embedding_provider=current, verify_interval_seconds=0
    )
    assert (retried.rejected, retried.recovered) == (0, 1)


async def test_rejected_rows_at_any_density_do_not_stall_a_healthy_provider(runtime) -> None:
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    bad = {f"row-{index:03d}" for index in range(0, 200, 10)}
    await _seed_many(runtime, 200, stamp=previous.metadata.to_dict())
    embed = current.embed_texts

    async def reject_tenth(texts, *, input_kind="document"):
        if any(text.split("\n")[1].removeprefix("Entity ") in bad for text in texts):
            raise ValueError("input rejected by provider")
        return await embed(texts, input_kind=input_kind)

    current.embed_texts = reject_tenth  # type: ignore[method-assign]
    result = await sweep_graph_embeddings(runtime, embedding_provider=current)

    # Concurrent bisection fails at every level above the clean halves; the
    # provider is still judged up, and every row it accepts lands.
    assert result.status != "provider_failing"
    assert (result.recovered, result.failed) == (180, 20)
    stamps = await _rows(runtime, "entity")
    assert all(
        (stamps[row_id]["stamp"]["model"] == "previous") == (row_id in bad) for row_id in stamps
    )


async def test_a_lone_refused_text_is_sent_once(runtime) -> None:
    """With nothing else owed, no other row can show that the provider is up."""
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    await _entity(runtime, "row-5", stamp=previous.metadata.to_dict())
    embed = current.embed_texts
    offered: list[str] = []

    async def refuse_the_row(texts, *, input_kind="document"):
        offered.extend(texts)
        if any("Entity row-5" in text for text in texts):
            raise ValueError("input rejected by provider")
        return await embed(texts, input_kind=input_kind)

    current.embed_texts = refuse_the_row  # type: ignore[method-assign]
    first = await sweep_graph_embeddings(runtime, embedding_provider=current)

    assert (first.status, first.rejected, first.pending) == (SWEEP_COMPLETED, 0, 0)
    assert sum("Entity row-5" in text for text in offered) == 1
    offered.clear()
    # The plane is finished, so the next minute's pass reads no table either.
    idle = await sweep_graph_embeddings(runtime, embedding_provider=current)
    assert idle.status == SWEEP_CURRENT
    verified = await sweep_graph_embeddings(
        runtime, embedding_provider=current, verify_interval_seconds=0
    )
    assert (verified.status, verified.rejected) == (SWEEP_COMPLETED, 1)
    assert offered == []


@pytest.mark.parametrize("fault", ["key", "throttle", "size"])
async def test_an_outage_is_not_remembered_as_a_refusal(runtime, monkeypatch, fault) -> None:
    from sibyl_core.services import embedding_sweep as sweep_module

    monkeypatch.setattr(sweep_module, "_BACKOFF_BASE_SECONDS", 0.001)
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    await _entity(runtime, "row-5", stamp=previous.metadata.to_dict())
    embed = current.embed_texts
    calls = 0

    async def down(texts, *, input_kind="document"):
        nonlocal calls
        calls += 1
        if fault == "size":
            return [[0.5] * 8 for _ in texts]
        raise PermissionError("bad key") if fault == "key" else ThrottleError("try later")

    current.embed_texts = down  # type: ignore[method-assign]
    failing = await sweep_graph_embeddings(runtime, embedding_provider=current)
    assert (failing.recovered, failing.rejected, failing.pending) == (0, 0, 1)
    assert failing.status != SWEEP_COMPLETED
    assert calls < 20

    current.embed_texts = embed  # type: ignore[method-assign]
    healthy = await sweep_graph_embeddings(runtime, embedding_provider=current)
    assert (healthy.recovered, healthy.pending) == (1, 0)


async def test_a_provider_that_fails_midway_is_not_blamed_on_the_rows(runtime) -> None:
    """Rows sent before the outage prove nothing about the ones sent during it."""
    from sibyl_core.services.embedding_sweep import SWEEP_PROVIDER_FAILING

    previous = CountingProvider("previous")
    current = CountingProvider("current")
    await _seed_many(runtime, 12, stamp=previous.metadata.to_dict())
    embed = current.embed_texts
    served = 0

    async def fail_after_the_first(texts, *, input_kind="document"):
        nonlocal served
        served += 1
        if served > 1:
            raise PermissionError("key revoked")
        return await embed(texts, input_kind=input_kind)

    current.embed_texts = fail_after_the_first  # type: ignore[method-assign]
    failing = await sweep_graph_embeddings(
        runtime, embedding_provider=current, page_size=12, batch_size=4, concurrency=1
    )
    assert failing.status == SWEEP_PROVIDER_FAILING
    assert (failing.recovered, failing.pending) == (4, 8)

    current.embed_texts = embed  # type: ignore[method-assign]
    healthy = await sweep_graph_embeddings(runtime, embedding_provider=current)
    assert (healthy.recovered, healthy.pending) == (8, 0)


async def test_a_provider_that_is_down_stops_the_pass_quickly(runtime) -> None:
    from sibyl_core.services.embedding_sweep import SWEEP_PROVIDER_FAILING

    previous = CountingProvider("previous")
    current = CountingProvider("current")
    await _seed_many(runtime, 160, stamp=previous.metadata.to_dict())
    calls = 0

    async def down(texts, *, input_kind="document"):
        nonlocal calls
        calls += 1
        raise PermissionError("credentials rejected")

    current.embed_texts = down  # type: ignore[method-assign]
    result = await sweep_graph_embeddings(
        runtime, embedding_provider=current, page_size=32, batch_size=8, concurrency=4
    )

    assert result.status == SWEEP_PROVIDER_FAILING
    assert result.recovered == 0
    # Every batch in flight asks once with a text that is nobody's row, and no
    # row is tried alone. Rows never tried are pending rather than failed.
    assert calls <= 4 * 2
    assert result.failed == 0
    assert result.pending == 160


async def test_a_batch_that_times_out_is_split_until_it_fits(runtime, monkeypatch) -> None:
    monkeypatch.setattr(sweep_module, "_EMBED_CALL_TIMEOUT_SECONDS", 0.2)
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    for index in range(16):
        await _entity(runtime, f"row-{index:02d}", stamp=previous.metadata.to_dict())
    embed = current.embed_texts

    async def slow_when_large(texts, *, input_kind="document"):
        if len(texts) > 4:
            await asyncio.sleep(5)  # stands in for a provider choking on a large request
        return await embed(texts, input_kind=input_kind)

    current.embed_texts = slow_when_large  # type: ignore[method-assign]
    result = await sweep_graph_embeddings(
        runtime, embedding_provider=current, page_size=16, batch_size=16, concurrency=1
    )

    assert result.status == SWEEP_COMPLETED
    assert (result.recovered, result.failed, result.skipped) == (16, 0, 0)


async def test_a_reembed_during_a_pass_is_not_undone_when_that_pass_ends(runtime) -> None:
    from sibyl_core.services.graph_embedding_sweep import mark_graph_embeddings_for_reembed

    previous = CountingProvider("previous")
    current = CountingProvider("current")
    for index in range(4):
        await _entity(runtime, f"row-{index}", stamp=previous.metadata.to_dict())
    embed = current.embed_texts
    marked = False

    async def refuse_then_reopen(texts, *, input_kind="document"):
        nonlocal marked
        if any("Entity row-2" in text for text in texts):
            raise ValueError("input too long")
        if any("Entity row-3" in text for text in texts) and not marked:
            # The operator asks for a re-embed while this pass holds the lease.
            marked = True
            await mark_graph_embeddings_for_reembed(runtime.client)
        return await embed(texts, input_kind=input_kind)

    current.embed_texts = refuse_then_reopen  # type: ignore[method-assign]
    await sweep_graph_embeddings(
        runtime, embedding_provider=current, page_size=1, batch_size=1, concurrency=1
    )
    state = await read_embedding_sweep_state(
        GRAPH_EMBEDDING_PLANE, runtime.client.group_id, runtime.client.execute_query
    )
    assert not (state.get("rejections") or {}).get("rows")

    current.embed_texts = embed  # type: ignore[method-assign]
    healed = await sweep_graph_embeddings(runtime, embedding_provider=current)
    assert healed.rejected == 0
    assert (await _rows(runtime, "entity"))["row-2"]["stamp"]["model"] == "current"


def test_the_sweep_scans_project_nothing_of_another_scopes_row() -> None:
    """A scan matches other scopes' rows to stop early in a shared table; it returns only that."""
    from sibyl_core.services.document_embedding_sweep import document_chunk_sweep_table
    from sibyl_core.services.embedding_sweep import scan_saw_everything
    from sibyl_core.services.graph_embedding_sweep import (
        entity_sweep_table,
        relationship_sweep_table,
    )

    stamp = CountingProvider("current").metadata.to_dict()
    for table in (
        entity_sweep_table(EMBEDDING_DIM),
        relationship_sweep_table(EMBEDDING_DIM),
        document_chunk_sweep_table(),
    ):
        scope = table.scope_field
        for scan in (
            table.owed_scan_query(stamp),
            table.legacy_scan_query(),
            table.legacy_scan_query(reopened=True),
        ):
            projection, rest = scan.split(" FROM ", 1)
            assert projection == (
                f"SELECT IF {scope} = $scope THEN uuid ELSE NONE END AS uuid, "
                f"({scope} = $scope) AS in_scope"
            )
            # The WHERE still matches every foreign row, undecoded like the rest.
            assert rest.startswith(f"{table.name} WITH NOINDEX WHERE {scope} != $scope OR (")
            assert "??" not in scan

    own = {"uuid": "mine", "in_scope": True}
    foreign = {"uuid": None, "in_scope": False}
    assert scan_saw_everything([], 2)
    assert scan_saw_everything([own, own], 2)
    assert not scan_saw_everything([own, foreign], 2)
    assert not scan_saw_everything([own, own, own], 2)
    # A row that does not say whose it is counts as foreign.
    assert not scan_saw_everything([{"uuid": "mine"}], 2)


def test_every_kind_of_dropped_connection_or_timeout_is_transient() -> None:
    class ConnectTimeout(Exception):
        pass

    assert is_transient_provider_error(ConnectionRefusedError("refused"))
    assert is_transient_provider_error(ConnectionResetError("reset"))
    assert is_transient_provider_error(TimeoutError())
    assert is_transient_provider_error(ConnectTimeout("connect timed out"))


def test_the_embedding_stamp_shape_is_pinned() -> None:
    """The stamp every stored graph vector carries.

    The sweep and the vector lanes compare only the fields that shape a vector
    (``VECTOR_IDENTITY_FIELDS``), so a bookkeeping field can move freely, but a
    change to one of those re-embeds every graph vector in every deployment.
    The stamp version marks stamps this release writes; stamps without it are
    the previous release's, the only ones counted as pre-upgrade evidence.
    """
    stamp = EmbeddingMetadata(
        provider="p",
        model="m",
        dimensions=8,
        cache_namespace="graph",
        tokenizer_estimate_method="t",
    ).to_dict()

    assert set(stamp) == {
        "provider",
        "model",
        "dimensions",
        "cache_namespace",
        "tokenizer_estimate_method",
        "text_version",
        "normalize",
        "input_kind_sensitive",
        "stamp_version",
    }
    assert (
        stamp["text_version"],
        stamp["normalize"],
        stamp["input_kind_sensitive"],
        stamp["stamp_version"],
    ) == ("native-graph-v1", True, True, 2)


async def test_a_store_that_refuses_writes_stops_the_pass(runtime, monkeypatch) -> None:
    from sibyl_core.services.embedding_sweep import SWEEP_STORE_FAILING, SweepTable

    previous = CountingProvider("previous")
    current = CountingProvider("current")
    for index in range(40):
        await _entity(runtime, f"row-{index:02d}", stamp=previous.metadata.to_dict())

    def refusing_write(self: SweepTable) -> str:
        return "THROW 'field refuses this vector';"

    monkeypatch.setattr(SweepTable, "write_query", refusing_write)
    result = await sweep_graph_embeddings(
        runtime, embedding_provider=current, page_size=8, batch_size=4, concurrency=1
    )

    # Three refused writes end the pass (batches already in flight on that page
    # finish) instead of paying for all 40 vectors.
    assert result.status == SWEEP_STORE_FAILING
    assert len(current.texts) <= 16
    assert result.recovered == 0


async def test_a_provider_stuck_unavailable_backs_off_instead_of_bisecting(
    runtime, monkeypatch
) -> None:
    from sibyl_core.services.embedding_sweep import SWEEP_PROVIDER_FAILING
    from sibyl_core.services.graph_embeddings import withheld_entity_ids

    monkeypatch.setattr(sweep_module, "_BACKOFF_BASE_SECONDS", 0.05)

    class Unavailable(Exception):
        status_code = 503

    previous = CountingProvider("previous")
    current = CountingProvider("current")
    for index in range(16):
        await _entity(runtime, f"row-{index:02d}", stamp=previous.metadata.to_dict())
    # A process loads the check's modules on its first use, which alone would
    # spend this budget.
    await withheld_entity_ids(runtime.client, ["row-00"], group_id=runtime.client.group_id)
    sizes: list[int] = []

    async def unavailable(texts, *, input_kind="document"):
        sizes.append(len(texts))
        raise Unavailable("service unavailable")

    current.embed_texts = unavailable  # type: ignore[method-assign]
    result = await sweep_graph_embeddings(
        runtime,
        embedding_provider=current,
        page_size=16,
        batch_size=16,
        concurrency=1,
        budget_seconds=1.0,
    )

    assert result.status == SWEEP_PROVIDER_FAILING
    # Every retry resends the whole batch: a brownout is not split into more calls.
    assert set(sizes) == {16}
    assert (result.failed, result.rejected) == (0, 0)


async def test_an_operator_reembed_retries_rows_the_provider_refused(runtime) -> None:
    from sibyl_core.services.graph_embedding_sweep import mark_graph_embeddings_for_reembed

    previous = CountingProvider("previous")
    current = CountingProvider("current")
    for index in range(4):
        await _entity(runtime, f"row-{index}", stamp=previous.metadata.to_dict())
    embed = current.embed_texts

    async def refuse_row_2(texts, *, input_kind="document"):
        if any("Entity row-2" in text for text in texts):
            raise ValueError("input too long")
        return await embed(texts, input_kind=input_kind)

    current.embed_texts = refuse_row_2  # type: ignore[method-assign]
    first = await sweep_graph_embeddings(runtime, embedding_provider=current)
    assert (first.recovered, first.failed) == (3, 1)

    # The provider was fixed; the operator asks for everything again.
    current.embed_texts = embed  # type: ignore[method-assign]
    await mark_graph_embeddings_for_reembed(runtime.client)
    again = await sweep_graph_embeddings(runtime, embedding_provider=current)

    assert (again.rejected, again.recovered) == (0, 4)


async def test_pending_counts_only_refusals_that_are_still_stale(runtime) -> None:
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    for index in range(4):
        await _entity(runtime, f"bad-{index}", stamp=previous.metadata.to_dict())
    embed = current.embed_texts

    async def refuse_bad(texts, *, input_kind="document"):
        if any("Entity bad-" in text for text in texts) and len(texts) == 1:
            raise ValueError("refused")
        if any("Entity bad-" in text for text in texts):
            raise ValueError("refused")
        return await embed(texts, input_kind=input_kind)

    await _entity(runtime, "good", stamp=previous.metadata.to_dict())
    current.embed_texts = refuse_bad  # type: ignore[method-assign]
    await sweep_graph_embeddings(runtime, embedding_provider=current)

    # The refused rows go away and new stale rows arrive; nothing may hide them.
    await runtime.client.execute_query("DELETE entity WHERE string::starts_with(uuid, 'bad-');")
    for index in range(3):
        await _entity(runtime, f"new-{index}", stamp=previous.metadata.to_dict())
    partial = await sweep_graph_embeddings(
        runtime, embedding_provider=current, budget_seconds=0.0, verify_interval_seconds=0
    )

    assert partial.pending == 3


async def test_a_row_the_store_refuses_does_not_hold_back_its_batch(runtime, monkeypatch) -> None:
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    for index in range(12):
        await _entity(runtime, f"row-{index:02d}", stamp=previous.metadata.to_dict())
    real_rows = sweep_module._rows

    async def refuse_row_07(plane, query, **params):
        if "SET name_embedding" in query and "row-07" in params.get("uuids", ()):
            raise RuntimeError("row-07 violates the current schema")
        return await real_rows(plane, query, **params)

    monkeypatch.setattr(sweep_module, "_rows", refuse_row_07)
    result = await sweep_graph_embeddings(
        runtime, embedding_provider=current, page_size=12, batch_size=12, concurrency=1
    )

    # One provider call; the refused write is halved until only row-07 is left.
    assert len(current.texts) == 12
    assert (result.recovered, result.failed) == (11, 1)
    assert result.status != "store_failing"


async def test_one_busy_answer_near_the_deadline_is_not_an_outage(runtime, monkeypatch) -> None:
    monkeypatch.setattr(sweep_module, "_BACKOFF_BASE_SECONDS", 5.0)
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    await _entity(runtime, "row", stamp=previous.metadata.to_dict())

    async def busy(texts, *, input_kind="document"):
        raise ThrottleError("slow down")

    current.embed_texts = busy  # type: ignore[method-assign]
    result = await sweep_graph_embeddings(runtime, embedding_provider=current, budget_seconds=0.5)

    assert result.status == SWEEP_PARTIAL
    assert result.skipped == 1


def test_connection_drops_are_transient() -> None:
    class ConnectError(Exception):
        pass

    assert is_transient_provider_error(ConnectionError("reset by peer"))
    assert is_transient_provider_error(ConnectError("connection refused"))


def test_bedrock_chunk_stamps_name_the_model_not_the_route() -> None:
    from sibyl_core.embeddings.provenance import document_chunk_embedding_metadata

    stamps = {
        document_chunk_embedding_metadata(provider="bedrock", model=model, dimensions=1536)["model"]
        for model in (
            "cohere.embed-v4:0",
            "us.cohere.embed-v4:0",
            "global.cohere.embed-v4:0",
            "arn:aws:bedrock:us-west-2:123456789012:inference-profile/us.cohere.embed-v4:0",
        )
    }
    assert stamps == {"cohere.embed-v4:0"}


async def test_a_pass_that_loses_its_lease_mid_batch_writes_nothing(runtime) -> None:
    from sibyl_core.services.embedding_sweep import SWEEP_LEASE_LOST, embedding_state_key

    previous = CountingProvider("previous")
    current = CountingProvider("current")
    for index in range(4):
        await _entity(runtime, f"old-{index}", stamp=previous.metadata.to_dict())
    await upgrade_graph_to_sweep(runtime.client)
    embed = current.embed_texts

    async def taken_over(texts, *, input_kind="document"):
        # While this call is in flight another process takes the plane.
        await runtime.client.execute_query(
            "UPDATE type::record($key) SET lease_owner = 'another-process', "
            "lease_until = time::now() + 5m;",
            key=embedding_state_key(runtime.client.group_id, GRAPH_EMBEDDING_PLANE),
        )
        return await embed(texts, input_kind=input_kind)

    current.embed_texts = taken_over  # type: ignore[method-assign]
    before = await _rows(runtime, "entity")

    result = await sweep_graph_embeddings(
        runtime, embedding_provider=current, page_size=2, batch_size=2, concurrency=1
    )

    assert result.status == SWEEP_LEASE_LOST
    assert result.recovered == 0
    after = await _rows(runtime, "entity")
    assert all(after[key]["stamp"] == before[key]["stamp"] for key in after)
    assert all(after[key]["vector"] == before[key]["vector"] for key in after)
    # The pass stopped at the first unwritten page instead of embedding on.
    assert len(current.texts) == 2
    state = await read_embedding_sweep_state(
        GRAPH_EMBEDDING_PLANE, runtime.client.group_id, runtime.client.execute_query
    )
    assert state["lease_owner"] == "another-process"


async def test_no_provider_call_starts_once_the_budget_is_spent(runtime) -> None:
    previous = CountingProvider("previous")
    current = CountingProvider("current")
    for index in range(3):
        await _entity(runtime, f"old-{index}", stamp=previous.metadata.to_dict())
    await upgrade_graph_to_sweep(runtime.client)
    embed = current.embed_texts
    calls = 0

    async def slow(texts, *, input_kind="document"):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.4)
        raise ValueError("refused slowly")

    current.embed_texts = slow  # type: ignore[method-assign]

    result = await sweep_graph_embeddings(
        runtime, embedding_provider=current, budget_seconds=0.3, batch_size=3, concurrency=1
    )

    # One call started inside the budget; neither half of its split did.
    assert calls == 1
    assert result.pending == 3
    current.embed_texts = embed  # type: ignore[method-assign]


async def test_a_pass_adopts_every_unstamped_vector_whatever_its_budget(runtime) -> None:
    """Adoption is metadata-only, so one pass finishes it even when its budget is already spent.

    The rows go in 500 at a time: the embedded engine's index range scan for
    ``uuid > $cursor`` skips the first row of such a batch, which a page that
    starts inclusively does not.
    """
    current = CountingProvider("current")
    await _entity(runtime, "stamped", stamp=previous_release_stamp(current.metadata.to_dict()))
    rows = [
        {
            "uuid": f"legacy-{index:04d}",
            "group_id": runtime.client.group_id,
            "name": f"Entity legacy-{index:04d}",
            "entity_type": "topic",
            "name_embedding": _vector(0.5),
            "attributes": {},
        }
        for index in range(510)
    ]
    for start in range(0, len(rows), 500):
        await runtime.client.execute_query(
            "INSERT INTO entity $rows RETURN NONE;", rows=rows[start : start + 500]
        )
    await upgrade_graph_to_sweep(runtime.client)

    result = await sweep_graph_embeddings(
        runtime, embedding_provider=current, budget_seconds=0.000_001
    )

    stored = await _rows(runtime, "entity")
    assert result.adopted == 510
    assert current.texts == []
    assert all(row["stamp"] is not None for row in stored.values())


async def test_adoption_renews_its_lease_after_every_statement(runtime, monkeypatch) -> None:
    """An embedded engine serves one connection, so a round's statements queue behind each other.

    At about 28 ms a row a round of four 1,000-row statements outlasts the
    lease there, so the lease must be renewed after each statement, not once
    per round: four statements, four renewals.
    """
    from sibyl_core.services import embedding_sweep as sweep_module
    from sibyl_core.services.embedding_sweep import SWEEP_LEASE_LOST

    current = CountingProvider("current")
    await _entity(runtime, "stamped", stamp=previous_release_stamp(current.metadata.to_dict()))
    await runtime.client.execute_query(
        "INSERT INTO entity $rows RETURN NONE;",
        rows=[
            {
                "uuid": f"legacy-{index:02d}",
                "group_id": runtime.client.group_id,
                "name": f"Entity legacy-{index:02d}",
                "entity_type": "topic",
                "name_embedding": _vector(0.5),
                "attributes": {},
            }
            for index in range(20)
        ],
    )
    await upgrade_graph_to_sweep(runtime.client)
    monkeypatch.setattr(sweep_module, "_ADOPT_BATCH_ROWS", 5)
    renew = sweep_module._renew_lease
    renewals: list[bool] = []

    async def counted(plane, *, owner, budget):
        held = await renew(plane, owner=owner, budget=budget)
        renewals.append(held)
        return held

    monkeypatch.setattr(sweep_module, "_renew_lease", counted)

    result = await sweep_graph_embeddings(runtime, embedding_provider=current, concurrency=4)

    assert result.status != SWEEP_LEASE_LOST
    assert result.adopted == 20
    # One page of 20 rows in four statements, each followed by a renewal.
    assert renewals == [True, True, True, True]


async def _seed_double_grant_plane(runtime, previous, current) -> None:
    """Unstamped vectors, a previous-model row, and a row the holder already re-embedded."""
    from sibyl_core.services.embedding_sweep import embedding_state_key

    await _entity(runtime, "old", stamp=previous_release_stamp(previous.metadata.to_dict()))
    for index in range(3):
        await _entity(runtime, f"legacy-{index}")
    await upgrade_graph_to_sweep(runtime.client)
    await runtime.client.execute_query(
        "UPDATE entity SET name_embedding = $vector, attributes.embedding_metadata = $stamp "
        "WHERE uuid = 'old';",
        vector=_vector(0.9),
        stamp=current.metadata.to_dict(),
    )
    # Another process holds the plane.
    await runtime.client.execute_query(
        "UPDATE type::record($key) SET lease_owner = 'holder', lease_until = time::now() + 5m;",
        key=embedding_state_key(runtime.client.group_id, GRAPH_EMBEDDING_PLANE),
    )


async def test_a_double_granted_lease_is_caught_by_reading_it_back(runtime, monkeypatch) -> None:
    """The engine lets both conditional updates succeed; only the holder owns the row."""
    from sibyl_core.services.embedding_sweep import SWEEP_BUSY

    previous = CountingProvider("previous")
    current = CountingProvider("current")
    await _seed_double_grant_plane(runtime, previous, current)
    before = await _rows(runtime, "entity")
    execute = runtime.client.execute_query

    async def double_grant(query: str, **params: object) -> object:
        if query.startswith("UPDATE type::record($key) SET lease_owner = $owner"):
            # The update reports success without owning the row, as memory
            # storage does when two contenders race.
            return [{"uuid": "state", "lease_owner": params["owner"]}]
        return await execute(query, **params)

    monkeypatch.setattr(runtime.client, "execute_query", double_grant)

    result = await sweep_graph_embeddings(runtime, embedding_provider=current)

    assert result.status == SWEEP_BUSY
    assert current.texts == []
    assert await _rows(runtime, "entity") == before


async def test_a_pass_granted_the_lease_twice_writes_nothing_and_stops(
    runtime, monkeypatch
) -> None:
    """Past the read-back too, the losing pass's first write is fenced on the lease."""
    from sibyl_core.services import embedding_sweep as sweep_module
    from sibyl_core.services.embedding_sweep import SWEEP_LEASE_LOST

    previous = CountingProvider("previous")
    current = CountingProvider("current")
    await _seed_double_grant_plane(runtime, previous, current)
    before = await _rows(runtime, "entity")

    async def granted(plane, *, owner, budget):
        return True

    monkeypatch.setattr(sweep_module, "_acquire_lease", granted)

    result = await sweep_graph_embeddings(runtime, embedding_provider=current)

    after = await _rows(runtime, "entity")
    assert result.status == SWEEP_LEASE_LOST
    assert current.texts == []
    # The unstamped vectors were not marked by the pass that lost, and the row
    # the holder re-embedded kept its vector and stamp.
    for index in range(3):
        assert after[f"legacy-{index}"]["stamp"] is None, index
    assert after["old"]["stamp"] == before["old"]["stamp"]
    assert after["old"]["vector"] == before["old"]["vector"]
