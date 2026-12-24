"""The graph plane of the embedding sweep: entity and relationship vectors.

Both tables are embedded by the configured graph provider and stamp
``attributes.embedding_metadata`` with that provider's metadata, so the
plane's configured stamp is simply ``provider.metadata.to_dict()``.

On its own a graph plane's legacy verdict weighs the stamps its namespace
carried when it upgraded; lifecycle repair also supplies the deployment's
model record and the chunk plane's evidence (see ``embedding_verdicts``).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any, cast

import structlog

from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.backends.surreal.schema import EMBEDDING_DIM
from sibyl_core.backends.surreal.schema_embedding_states import (
    GRAPH_EMBEDDING_STATE_PLANE,
    embedding_sweep_schema_ready,
)
from sibyl_core.backends.surreal.schema_version import get_schema_embedding_dimension
from sibyl_core.embeddings.providers import (
    EmbeddingProvider,
    configured_embedding_provider,
    entity_embedding_text,
    relationship_embedding_text,
)
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_recallable
from sibyl_core.services.embedding_evidence import classify_stamps, read_graph_snapshot
from sibyl_core.services.embedding_sweep import (
    SWEEP_SKIPPED_NO_PROVIDER,
    SWEEP_SKIPPED_SCHEMA_PENDING,
    SWEEP_STORE_FAILING,
    EmbeddingSchemaPendingError,
    EmbeddingStamp,
    EmbeddingSweepResult,
    LegacyEvidence,
    OwedVectors,
    RetiredRows,
    SweepPlane,
    SweepRow,
    SweepTable,
    count_plane_reembed,
    ensure_legacy_decision,
    mark_plane_for_reembed,
    repair_missing_vectors,
    run_embedding_sweep,
)
from sibyl_core.services.graph_client import (
    graph_schema_fact,
    mark_graph_schema_dirty,
    remember_graph_schema_fact,
)
from sibyl_core.services.graph_embeddings import (
    ENTITY_TYPES_WITHOUT_VECTOR,
    _embed_texts_with_timeout,
    withheld_entity_ids,
)
from sibyl_core.services.graph_records import (
    _relationship_metadata,
    entity_from_surreal_row,
    relationship_from_surreal_row,
)

if TYPE_CHECKING:
    from sibyl_core.services.graph_runtime import GraphRuntime

log = structlog.get_logger()

GRAPH_EMBEDDING_PLANE = GRAPH_EMBEDDING_STATE_PLANE
_AUTO = object()
_SWEEP_READY_FACT = "embedding_sweep_schema_ready"
_DIMENSION_FACT = "embedding_dimension"


async def graph_sweep_schema_ready(client: Any) -> bool:
    """Whether the namespace has taken the sweep's upgrade snapshot.

    Schema versions only move up, so a namespace once found ready is
    remembered for the process (until its schema is marked dirty) instead of
    being asked again by every pass of every minute.
    """
    group_id = str(client.group_id)
    if graph_schema_fact(group_id, _SWEEP_READY_FACT) is True:
        return True
    ready = await embedding_sweep_schema_ready(client.execute_query, graph=True)
    if ready:
        remember_graph_schema_fact(group_id, _SWEEP_READY_FACT, True)
    return ready


async def recorded_graph_embedding_dimension(client: Any) -> int | None:
    """The embedding dimension the namespace's schema version record names.

    Remembered until the schema is marked dirty: a rebuild changes it only
    through a migration, which marks the schema dirty on its way.
    """
    group_id = str(client.group_id)
    known = graph_schema_fact(group_id, _DIMENSION_FACT)
    if isinstance(known, int):
        return known
    recorded = await get_schema_embedding_dimension(client.execute_query)
    if recorded is not None:
        remember_graph_schema_fact(group_id, _DIMENSION_FACT, recorded)
    return recorded


type EvidenceSource = Callable[[], Awaitable[LegacyEvidence]]

_ENTITY_FENCE = (
    "entity_type = $rows_by_uuid[uuid].entity_type "
    "AND name = $rows_by_uuid[uuid].name "
    "AND (description ?? '') = ($rows_by_uuid[uuid].description ?? '') "
    "AND (content ?? '') = ($rows_by_uuid[uuid].content ?? '') "
    "AND (attributes.summary ?? '') = ($rows_by_uuid[uuid].summary ?? '')"
)
_RELATIONSHIP_FENCE = (
    "name = $rows_by_uuid[uuid].name "
    "AND fact = $rows_by_uuid[uuid].fact "
    "AND (attributes.fact ?? '') = ($rows_by_uuid[uuid].attribute_fact ?? '')"
)


# An edge saved without a fact stores its two ids and its type in the column,
# which is nothing to search by meaning.
_EDGE_HAS_A_FACT = (
    "fact NOT IN [NONE, NULL, ''] "
    "AND fact != string::concat(source_id, ' ', string::lowercase(name), ' ', target_id)"
)


def entity_sweep_table(dimensions: int) -> SweepTable:
    return SweepTable(
        name="entity",
        scope_field="group_id",
        vector_field="name_embedding",
        metadata_path="attributes.embedding_metadata",
        projection="entity_type, name, description, content, attributes.summary AS summary",
        fence=_ENTITY_FENCE,
        dimensions=dimensions,
        text_column="name",
        stranded=f"entity_type NOT IN {list(ENTITY_TYPES_WITHOUT_VECTOR)}",
    )


def relationship_sweep_table(dimensions: int) -> SweepTable:
    return SweepTable(
        name="relates_to",
        scope_field="group_id",
        vector_field="fact_embedding",
        metadata_path="attributes.embedding_metadata",
        projection="name, fact, source_id, target_id, attributes.fact AS attribute_fact",
        fence=_RELATIONSHIP_FENCE,
        dimensions=dimensions,
        text_column="fact",
        stranded=_EDGE_HAS_A_FACT,
    )


def entity_row_embedding_text(row: SweepRow) -> str:
    """The text the write path embeds, rebuilt from the stored columns."""
    return entity_embedding_text(
        entity_from_surreal_row(
            {
                "uuid": row["uuid"],
                "entity_type": row.get("entity_type"),
                "name": row.get("name") or "",
                "description": row.get("description"),
                "content": row.get("content"),
                "attributes": {"summary": row.get("summary")},
            }
        )
    )


def relationship_row_embedding_text(row: SweepRow) -> str:
    return relationship_embedding_text(
        relationship_from_surreal_row(
            {
                "uuid": row["uuid"],
                "name": row.get("name"),
                "fact": row.get("fact") or "",
                "source_id": row.get("source_id"),
                "target_id": row.get("target_id"),
                "attributes": (
                    {"fact": row["attribute_fact"]} if row.get("attribute_fact") else {}
                ),
            }
        )
    )


def _retired_graph_rows(client: Any) -> RetiredRows:
    group_id = str(client.group_id)

    async def retired(table: SweepTable, rows: Sequence[SweepRow]) -> set[str]:
        uuids = [str(row["uuid"]) for row in rows]
        if table.name == "entity":
            return await withheld_entity_ids(client, uuids, group_id=group_id)
        # A correction stamps the entities and leaves their edges alone, so an
        # edge is also judged by its endpoints.
        lookup, clumps = clumped(
            "SELECT uuid, source_id, target_id, attributes FROM relates_to WHERE uuid IN $uuids",
            "uuids",
            uuids,
        )
        served = {
            str(row["uuid"]): (str(row["source_id"]), str(row["target_id"]))
            for row in normalize_records(await client.execute_query(f"RETURN {lookup};", **clumps))
            if graph_metadata_recallable(_relationship_metadata(row))
        }
        withheld = await withheld_entity_ids(
            client, [uuid for pair in served.values() for uuid in pair], group_id=group_id
        )
        return {
            uuid for uuid in uuids if uuid not in served or not withheld.isdisjoint(served[uuid])
        }

    return retired


async def graph_embedding_plane(
    client: Any,
    provider: EmbeddingProvider,
    *,
    evidence: EvidenceSource | None = None,
) -> SweepPlane:
    """Build the graph plane for one organization's namespace.

    The schema dimension is the one the namespace recorded for its vector
    fields, which can lag the configured size on an embedded store that
    skipped a rebuild. ``evidence`` replaces the default, which weighs only
    this namespace's pre-upgrade stamps.
    """
    recorded = await recorded_graph_embedding_dimension(client)
    dimensions = recorded or EMBEDDING_DIM
    tables = (entity_sweep_table(dimensions), relationship_sweep_table(dimensions))
    stamp: EmbeddingStamp = provider.metadata.to_dict()
    group_id = str(client.group_id)

    async def embed(
        table: SweepTable, rows: Sequence[SweepRow]
    ) -> tuple[list[list[float]], EmbeddingStamp]:
        text_of = (
            entity_row_embedding_text if table.name == "entity" else relationship_row_embedding_text
        )
        vectors = await _embed_texts_with_timeout(
            provider,
            [text_of(row) for row in rows],
            input_kind="document",
            operation=f"embedding_sweep_{table.name}",
        )
        return [[float(value) for value in vector] for vector in vectors], dict(stamp)

    async def own_evidence() -> LegacyEvidence:
        differs, matches = classify_stamps(
            await read_graph_snapshot(client.execute_query, group_id), stamp
        )
        return LegacyEvidence(differs=differs, matches=matches)

    return SweepPlane(
        name=GRAPH_EMBEDDING_PLANE,
        organization_id=group_id,
        execute=client.execute_query,
        tables=tables,
        stamp=stamp,
        embed=embed,
        provider_dimensions=provider.metadata.dimensions,
        schema_dimensions=dimensions,
        evidence=evidence or own_evidence,
        retired=_retired_graph_rows(client),
    )


def _resolve_provider(embedding_provider: object) -> EmbeddingProvider | None:
    if embedding_provider is _AUTO:
        return configured_embedding_provider()
    return cast("EmbeddingProvider | None", embedding_provider)


async def decide_graph_legacy_vectors(
    runtime: GraphRuntime,
    *,
    embedding_provider: object = _AUTO,
    evidence: EvidenceSource | None = None,
) -> dict[str, Any] | None:
    """Record the graph plane's legacy verdict if no pass has yet."""
    provider = _resolve_provider(embedding_provider)
    if provider is None:
        return None
    await require_graph_sweep_schema(runtime.client)
    return await ensure_legacy_decision(
        await graph_embedding_plane(runtime.client, provider, evidence=evidence)
    )


async def require_graph_sweep_schema(client: Any) -> None:
    """Refuse to touch graph embedding evidence before the namespace's upgrade snapshot."""
    if not await graph_sweep_schema_ready(client):
        raise EmbeddingSchemaPendingError(
            f"graph namespace for {client.group_id} has not run its embedding sweep migration"
        )


async def sweep_graph_embeddings(
    runtime: GraphRuntime,
    *,
    embedding_provider: object = _AUTO,
    **options: Any,
) -> EmbeddingSweepResult:
    """Re-embed entity and relationship vectors from another model.

    ``options`` forwards pass tuning (budget, page, batch, concurrency) to
    ``run_embedding_sweep``; production uses the configured defaults.
    """
    provider = _resolve_provider(embedding_provider)
    if provider is None:
        return EmbeddingSweepResult(plane=GRAPH_EMBEDDING_PLANE, status=SWEEP_SKIPPED_NO_PROVIDER)
    if not await graph_sweep_schema_ready(runtime.client):
        return EmbeddingSweepResult(
            plane=GRAPH_EMBEDDING_PLANE, status=SWEEP_SKIPPED_SCHEMA_PENDING
        )
    group_id = str(runtime.client.group_id)
    remembered = graph_schema_fact(group_id, _DIMENSION_FACT)
    plane = await graph_embedding_plane(runtime.client, provider)
    result = await run_embedding_sweep(plane, **options)
    if result.status != SWEEP_STORE_FAILING or remembered is None:
        return result
    # The store refused the writes while the dimension came from memory. A
    # rebuild run from another process resizes the vector fields without
    # marking this process's schema dirty, so the recorded dimension is read
    # once more; if it moved, the pass is decided again on it, and a
    # mismatch is reported as one rather than as a failing store.
    mark_graph_schema_dirty(group_id)
    recorded = await recorded_graph_embedding_dimension(runtime.client)
    if recorded == plane.schema_dimensions:
        return result
    log.warning(
        "embedding_sweep_dimension_rechecked",
        organization_id=group_id,
        remembered_dimensions=plane.schema_dimensions,
        recorded_dimensions=recorded,
    )
    plane = await graph_embedding_plane(runtime.client, provider)
    return await run_embedding_sweep(plane, **options)


async def _graph_tables(client: Any) -> tuple[SweepTable, SweepTable]:
    recorded = await recorded_graph_embedding_dimension(client)
    dimensions = recorded or EMBEDDING_DIM
    return entity_sweep_table(dimensions), relationship_sweep_table(dimensions)


async def mark_graph_embeddings_for_reembed(client: Any) -> OwedVectors:
    """Queue every entity and relationship vector for the sweep to replace."""
    return await mark_plane_for_reembed(
        plane=GRAPH_EMBEDDING_PLANE,
        organization_id=str(client.group_id),
        execute=client.execute_query,
        tables=await _graph_tables(client),
        retired=_retired_graph_rows(client),
    )


async def count_graph_embeddings_for_reembed(client: Any) -> OwedVectors:
    """How many entity and relationship rows a re-embed would replace."""
    return await count_plane_reembed(
        organization_id=str(client.group_id),
        execute=client.execute_query,
        tables=await _graph_tables(client),
        retired=_retired_graph_rows(client),
    )


async def repair_missing_graph_embeddings(client: Any, *, dry_run: bool = False) -> OwedVectors:
    """Queue the entities and relationships that lost their vector, and nothing else."""
    return await repair_missing_vectors(
        plane=GRAPH_EMBEDDING_PLANE,
        organization_id=str(client.group_id),
        execute=client.execute_query,
        tables=await _graph_tables(client),
        retired=_retired_graph_rows(client),
        dry_run=dry_run,
    )


__all__ = [
    "GRAPH_EMBEDDING_PLANE",
    "EvidenceSource",
    "count_graph_embeddings_for_reembed",
    "decide_graph_legacy_vectors",
    "entity_row_embedding_text",
    "entity_sweep_table",
    "graph_embedding_plane",
    "graph_sweep_schema_ready",
    "mark_graph_embeddings_for_reembed",
    "recorded_graph_embedding_dimension",
    "relationship_row_embedding_text",
    "relationship_sweep_table",
    "repair_missing_graph_embeddings",
    "require_graph_sweep_schema",
    "sweep_graph_embeddings",
]
