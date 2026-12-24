"""The document chunk plane of the embedding sweep.

Chunks live in the shared content namespace, scoped by organization. The
chunk embedder is owned by the application (it builds contextual chunk text
and resolves the content embedding configuration), so callers inject it as a
function that returns vectors together with the stamp it wrote them under.

Chunks gained a stamp in the same release as the sweep, so a plane's first
verdict reads raw capture stamps instead: one content configuration embeds
every organization's chunks and raw captures, and raw captures have carried a
stamp for longer. The stamps weighed are the ones the whole deployment's raw
captures carried when the content schema upgraded, so any organization's
captures speak for every chunk plane and nothing written since counts.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.content_schema import EMBEDDING_DIM
from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.backends.surreal.schema_embedding_states import CONTENT_SWEEP_SCHEMA_VERSION
from sibyl_core.backends.surreal.schema_invariants import fetch_vector_field_dimension
from sibyl_core.services import content_client
from sibyl_core.services.content_documents import (
    load_search_documents_by_ids,
    load_sources_for_org,
)
from sibyl_core.services.embedding_evidence import gather_legacy_evidence
from sibyl_core.services.embedding_sweep import (
    SWEEP_SKIPPED_NO_PROVIDER,
    SWEEP_SKIPPED_SCHEMA_PENDING,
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

DOCUMENT_CHUNK_EMBEDDING_PLANE = "document_chunks"

type ChunkEmbedder = Callable[
    [Sequence[SweepRow]], Awaitable[tuple[list[list[float]], EmbeddingStamp]]
]

_CHUNK_FENCE = (
    "content = $rows_by_uuid[uuid].content "
    "AND (context ?? '') = ($rows_by_uuid[uuid].context ?? '') "
    "AND heading_path = $rows_by_uuid[uuid].heading_path"
)


def document_chunk_sweep_table(dimensions: int = EMBEDDING_DIM) -> SweepTable:
    return SweepTable(
        name="document_chunks",
        scope_field="organization_id",
        vector_field="embedding",
        metadata_path="embedding_metadata",
        projection="content, context, heading_path",
        fence=_CHUNK_FENCE,
        dimensions=dimensions,
        text_column="content",
    )


def _unserved_chunks(organization_id: str, client: SurrealContentClient) -> RetiredRows:
    """Chunks whose source or document is gone.

    A crawl that is still running when its source is deleted can save more
    chunks afterwards. A search looks only through the sources there are, so
    nobody is shown those.
    """

    async def retired(_table: SweepTable, rows: Sequence[SweepRow]) -> set[str]:
        uuids = [str(row["uuid"]) for row in rows]
        lookup, clumps = clumped(
            "SELECT uuid, source_id, document_id FROM document_chunks WHERE uuid IN $uuids",
            "uuids",
            uuids,
        )
        chunks = await content_client.select_many(client, f"RETURN {lookup};", **clumps)
        sources = {
            source.id
            for source in await load_sources_for_org(client, organization_id=organization_id)
        }
        documents = {
            document.id
            for document in await load_search_documents_by_ids(
                client, sorted({str(chunk["document_id"]) for chunk in chunks})
            )
            if document.source_id in sources
        }
        served = {
            str(chunk["uuid"])
            for chunk in chunks
            if str(chunk["source_id"]) in sources and str(chunk["document_id"]) in documents
        }
        return {uuid for uuid in uuids if uuid not in served}

    return retired


async def document_chunk_embedding_plane(
    organization_id: str,
    *,
    client: SurrealContentClient,
    stamp: EmbeddingStamp,
    embed_chunks: ChunkEmbedder,
    evidence: Callable[[], Awaitable[LegacyEvidence]] | None = None,
) -> SweepPlane:
    """Build the chunk plane against the chunk vector field as the database declares it.

    The content schema sizes that field once and never resizes it, so the
    configured dimension can move past it; the declared size is the one a
    write must fit. ``evidence`` replaces the default, which weighs the
    deployment's pre-upgrade raw capture stamps and its model record but not
    the organization's graph stamps.
    """

    async def execute(query: str, **params: object) -> object:
        return await content_client.select_many(client, query, **params)

    declared = await fetch_vector_field_dimension(
        client.execute_query, "document_chunks", "embedding"
    )
    table = document_chunk_sweep_table(declared or EMBEDDING_DIM)

    async def embed(
        _table: SweepTable, rows: Sequence[SweepRow]
    ) -> tuple[list[list[float]], EmbeddingStamp]:
        return await embed_chunks(rows)

    async def default_evidence() -> LegacyEvidence:
        gathered = await gather_legacy_evidence(
            organization_id=organization_id, content_execute=execute, content_stamp=stamp
        )
        return gathered.document_chunks

    dimensions = stamp.get("dimensions")
    return SweepPlane(
        name=DOCUMENT_CHUNK_EMBEDDING_PLANE,
        organization_id=organization_id,
        execute=execute,
        tables=(table,),
        stamp=dict(stamp),
        embed=embed,
        provider_dimensions=int(dimensions) if isinstance(dimensions, int) else 0,
        schema_dimensions=table.dimensions,
        evidence=evidence or default_evidence,
        retired=_unserved_chunks(organization_id, client),
    )


async def content_sweep_schema_ready(client: SurrealContentClient) -> bool:
    """Whether the shared content namespace has taken the sweep's evidence snapshot.

    Remembered per client once true, so the scheduled passes do not re-read
    the version record for every organization every minute.
    """
    return await content_client.content_schema_version_at_least(
        client, CONTENT_SWEEP_SCHEMA_VERSION
    )


async def require_content_sweep_schema(client: SurrealContentClient) -> None:
    """Refuse to touch chunk or raw capture evidence before the content upgrade snapshot."""
    if not await content_sweep_schema_ready(client):
        raise EmbeddingSchemaPendingError(
            "the content namespace has not run its embedding sweep migration"
        )


@asynccontextmanager
async def content_session(
    client: SurrealContentClient | None,
) -> AsyncGenerator[SurrealContentClient]:
    if client is not None:
        yield client
        return
    async with content_client.surreal_content_client() as shared:
        yield shared


async def decide_document_chunk_legacy_vectors(
    organization_id: str,
    *,
    stamp: EmbeddingStamp | None,
    embed_chunks: ChunkEmbedder,
    client: SurrealContentClient | None = None,
    evidence: Callable[[], Awaitable[LegacyEvidence]] | None = None,
) -> dict[str, Any] | None:
    """Record the chunk plane's legacy verdict if no pass has yet."""
    if stamp is None:
        return None
    async with content_session(client) as session:
        await require_content_sweep_schema(session)
        plane = await document_chunk_embedding_plane(
            organization_id,
            client=session,
            stamp=stamp,
            embed_chunks=embed_chunks,
            evidence=evidence,
        )
        return await ensure_legacy_decision(plane)


async def sweep_document_chunk_embeddings(
    organization_id: str,
    *,
    stamp: EmbeddingStamp | None,
    embed_chunks: ChunkEmbedder,
    client: SurrealContentClient | None = None,
    **options: Any,
) -> EmbeddingSweepResult:
    """Re-embed chunk vectors from another model, or chunks whose model is unknown.

    ``stamp`` is what the chunk embedder writes today; ``None`` means no
    embedder is configured.
    """
    if stamp is None:
        return EmbeddingSweepResult(
            plane=DOCUMENT_CHUNK_EMBEDDING_PLANE, status=SWEEP_SKIPPED_NO_PROVIDER
        )
    async with content_session(client) as session:
        if not await content_sweep_schema_ready(session):
            return EmbeddingSweepResult(
                plane=DOCUMENT_CHUNK_EMBEDDING_PLANE, status=SWEEP_SKIPPED_SCHEMA_PENDING
            )
        plane = await document_chunk_embedding_plane(
            organization_id, client=session, stamp=stamp, embed_chunks=embed_chunks
        )
        return await run_embedding_sweep(plane, **options)


async def _chunk_tables(session: SurrealContentClient) -> tuple[SweepTable]:
    await require_content_sweep_schema(session)
    declared = await fetch_vector_field_dimension(
        session.execute_query, "document_chunks", "embedding"
    )
    return (document_chunk_sweep_table(declared or EMBEDDING_DIM),)


async def mark_document_chunk_embeddings_for_reembed(
    organization_id: str, *, client: SurrealContentClient | None = None
) -> OwedVectors:
    """Queue every chunk vector of one organization for the sweep to replace."""
    async with content_session(client) as session:

        async def execute(query: str, **params: object) -> object:
            return await content_client.select_many(session, query, **params)

        return await mark_plane_for_reembed(
            plane=DOCUMENT_CHUNK_EMBEDDING_PLANE,
            organization_id=organization_id,
            execute=execute,
            tables=await _chunk_tables(session),
            retired=_unserved_chunks(organization_id, session),
        )


async def count_document_chunk_embeddings_for_reembed(
    organization_id: str, *, client: SurrealContentClient | None = None
) -> OwedVectors:
    """How many of one organization's chunks a re-embed would replace."""
    async with content_session(client) as session:

        async def execute(query: str, **params: object) -> object:
            return await content_client.select_many(session, query, **params)

        return await count_plane_reembed(
            organization_id=organization_id,
            execute=execute,
            tables=await _chunk_tables(session),
            retired=_unserved_chunks(organization_id, session),
        )


async def repair_missing_document_chunk_embeddings(
    organization_id: str, *, client: SurrealContentClient | None = None, dry_run: bool = False
) -> OwedVectors:
    """Queue one organization's chunks that have no vector, and nothing else.

    A crawl told to make no vectors stores the same chunk as one whose
    provider refused. A re-embed therefore leaves bare chunks alone, and only
    an operator who asks for the missing vectors gets them.
    """
    async with content_session(client) as session:

        async def execute(query: str, **params: object) -> object:
            return await content_client.select_many(session, query, **params)

        return await repair_missing_vectors(
            plane=DOCUMENT_CHUNK_EMBEDDING_PLANE,
            organization_id=organization_id,
            execute=execute,
            tables=[replace(table, stranded="true") for table in await _chunk_tables(session)],
            retired=_unserved_chunks(organization_id, session),
            dry_run=dry_run,
        )


__all__ = [
    "DOCUMENT_CHUNK_EMBEDDING_PLANE",
    "ChunkEmbedder",
    "content_session",
    "content_sweep_schema_ready",
    "count_document_chunk_embeddings_for_reembed",
    "decide_document_chunk_legacy_vectors",
    "document_chunk_embedding_plane",
    "document_chunk_sweep_table",
    "mark_document_chunk_embeddings_for_reembed",
    "repair_missing_document_chunk_embeddings",
    "require_content_sweep_schema",
    "sweep_document_chunk_embeddings",
]
