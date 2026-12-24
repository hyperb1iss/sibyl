"""Embedding preparation shared by native graph entity and relationship writes.

A write whose provider call fails is stored without a vector but still names
the configured model. A stamp without a vector is what the embedding sweep
looks for, so the row gets its vector once the provider answers again.

A row that is already retired when it is written (its note was corrected while
the write was queued) is stored the same way: the text stays here, and the row
gets its vector if it is ever restored. So is a write that leaves its vector to
a job, which can be lost, or find that the text has changed.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence, Set
from typing import Any

import structlog

from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.config import settings
from sibyl_core.embeddings.provenance import provider_error_fields
from sibyl_core.embeddings.providers import (
    EmbeddingInputKind,
    EmbeddingProvider,
    entity_embedding_text,
    relationship_embedding_text,
)
from sibyl_core.memory_pipeline.lifecycle import graph_metadata_retired
from sibyl_core.models.entities import Entity, Relationship
from sibyl_core.services.graph_common import normalize_graph_records
from sibyl_core.services.graph_compute import compute_rows
from sibyl_core.services.graph_records import (
    ENTITY_ROW_FIELDS_WITHOUT_VECTORS,
    _metadata_float_list,
    entity_from_surreal_row,
    entity_metadata_from_surreal_row,
)

log = structlog.get_logger()

# Manifests and crawled documents are stored without a vector on purpose.
ENTITY_TYPES_WITHOUT_VECTOR = ("artifact", "document")


async def withheld_entity_ids(
    client: Any, entity_ids: Sequence[str], *, group_id: str, projecting: bool = False
) -> set[str]:
    """Which of these entities readers are not served: gone, retired, or without a source.

    A correction leaves a retired row its text, and so does a new recording
    that drops the step a row was made from, so whoever sends stored text to a
    provider asks this last, right before the call: the row may have been
    retired after it was read, or after the job holding it was queued.
    ``projecting`` is for a writer whose own unfinished work is what holds the
    rows (see ``graph_metadata_retired``).
    """
    columns = "uuid, group_id, attributes" if projecting else ENTITY_ROW_FIELDS_WITHOUT_VECTORS
    lookup, clumps = clumped(
        f"SELECT {columns} FROM entity WHERE uuid IN $uuids",
        "uuids",
        [entity_id for entity_id in entity_ids if entity_id],
    )
    if not clumps:
        return set()
    rows = [
        row
        for row in normalize_graph_records(
            await client.execute_query(f"RETURN {lookup};", **clumps)
        )
        if row.get("group_id") == group_id
    ]
    if projecting:
        served = {
            str(row["uuid"])
            for row in rows
            if not graph_metadata_retired(entity_metadata_from_surreal_row(row))
        }
    else:
        served = await _served_entity_ids(client, rows, group_id=group_id)
    return {entity_id for entity_id in entity_ids if entity_id not in served}


async def _served_entity_ids(
    client: Any, rows: Sequence[dict[str, Any]], *, group_id: str
) -> set[str]:
    from sibyl_core.services.eval_publication_guards import available_graph_entity_rows
    from sibyl_core.services.graph_read_validation import GraphReadValidation

    entities = await compute_rows(len(rows), _loadable_entities, rows)
    return set(
        await available_graph_entity_rows(
            group_id, entities, graph_client=client, read=GraphReadValidation(group_id)
        )
    )


def _loadable_entities(rows: Sequence[dict[str, Any]]) -> dict[str, Entity]:
    """The rows by id, less any whose own type refuses to load it."""
    entities = {}
    for row in rows:
        try:
            entity = entity_from_surreal_row(row)
        except ValueError:
            continue
        entities[entity.id] = entity
    return entities


async def _entity_with_native_embedding(
    entity: Entity,
    provider: EmbeddingProvider | None,
) -> Entity:
    if provider is None or entity.embedding:
        return entity
    if graph_metadata_retired(entity.metadata):
        return entity_owed_a_vector(entity, provider)
    embeddings = await _embed_texts_for_write(
        provider,
        [entity_embedding_text(entity)],
        operation="entity_create",
    )
    embedding = (
        None
        if embeddings is None
        else _embedding_vector_from_batch(embeddings, provider.metadata.dimensions)
    )
    return entity_owed_a_vector(entity, provider).model_copy(update={"embedding": embedding})


def entity_owed_a_vector(entity: Entity, provider: EmbeddingProvider) -> Entity:
    """The entity naming the configured model, which without a vector means it is owed one."""
    metadata = {
        **dict(entity.metadata or {}),
        "embedding_metadata": provider.metadata.to_dict(),
    }
    return entity.model_copy(update={"metadata": metadata})


def entity_left_without_a_vector(entity: Entity, provider: EmbeddingProvider | None) -> Entity:
    """The entity as stored by a write that does not embed it."""
    if (
        provider is None
        or entity.embedding
        or entity.entity_type.value in ENTITY_TYPES_WITHOUT_VECTOR
        # Its manifest counts the vectors that are still missing.
        or (entity.metadata or {}).get("operational_source_id")
    ):
        return entity
    return entity_owed_a_vector(entity, provider)


async def _entities_with_native_embeddings(
    entities: Sequence[Entity],
    provider: EmbeddingProvider | None,
    *,
    batch_size: int,
) -> list[Entity]:
    if provider is None:
        return list(entities)

    updated_entities = [
        entity if entity.embedding else entity_owed_a_vector(entity, provider)
        for entity in entities
    ]
    pending_indexes = [
        index
        for index, entity in enumerate(updated_entities)
        if not entity.embedding and not graph_metadata_retired(entity.metadata)
    ]
    if not pending_indexes:
        return updated_entities

    dimensions = provider.metadata.dimensions
    for start in range(0, len(pending_indexes), max(int(batch_size), 1)):
        batch_indexes = pending_indexes[start : start + max(int(batch_size), 1)]
        embeddings = await _embed_texts_for_write(
            provider,
            [entity_embedding_text(updated_entities[index]) for index in batch_indexes],
            operation="entity_bulk_create",
        )
        if embeddings is not None and len(embeddings) != len(batch_indexes):
            raise ValueError(
                "embedding provider returned "
                f"{len(embeddings)} vectors for {len(batch_indexes)} entities"
            )
        for offset, index in enumerate(batch_indexes):
            embedding = (
                None
                if embeddings is None
                else _embedding_vector_from_batch([embeddings[offset]], dimensions)
            )
            updated_entities[index] = updated_entities[index].model_copy(
                update={"embedding": embedding}
            )

    return updated_entities


async def _relationships_with_native_embeddings(
    relationships: Sequence[Relationship],
    provider: EmbeddingProvider | None,
    *,
    batch_size: int,
    withheld: Set[str] = frozenset(),
) -> list[Relationship]:
    """Embed each edge's fact, except those ``withheld`` names by id."""
    if provider is None:
        return list(relationships)

    updated = [
        relationship
        if _has_fact_vector(relationship)
        else _relationship_owed_a_vector(relationship, provider)
        for relationship in relationships
    ]
    pending_indexes = [
        index
        for index, relationship in enumerate(updated)
        if not _has_fact_vector(relationship) and relationship.id not in withheld
    ]
    if not pending_indexes:
        return updated

    dimensions = provider.metadata.dimensions
    for start in range(0, len(pending_indexes), max(int(batch_size), 1)):
        batch_indexes = pending_indexes[start : start + max(int(batch_size), 1)]
        embeddings = await _embed_texts_for_write(
            provider,
            [relationship_embedding_text(updated[index]) for index in batch_indexes],
            operation="relationship_bulk_create",
        )
        if embeddings is not None and len(embeddings) != len(batch_indexes):
            raise ValueError(
                "embedding provider returned "
                f"{len(embeddings)} vectors for {len(batch_indexes)} relationships"
            )
        for offset, index in enumerate(batch_indexes):
            if embeddings is None:
                continue
            relationship = updated[index]
            metadata = {
                **relationship.metadata,
                "fact_embedding": _embedding_vector_from_batch([embeddings[offset]], dimensions),
            }
            updated[index] = relationship.model_copy(update={"metadata": metadata})

    return updated


def _has_fact_vector(relationship: Relationship) -> bool:
    return bool(_metadata_float_list((relationship.metadata or {}).get("fact_embedding")))


def relationship_left_without_a_vector(
    relationship: Relationship, provider: EmbeddingProvider | None
) -> Relationship:
    """The edge as stored by a write that does not embed it.

    An edge without a fact has only its ids to embed, so it is owed nothing.
    """
    if (
        provider is None
        or _has_fact_vector(relationship)
        or not (relationship.metadata or {}).get("fact")
    ):
        return relationship
    return _relationship_owed_a_vector(relationship, provider)


def _relationship_owed_a_vector(
    relationship: Relationship, provider: EmbeddingProvider
) -> Relationship:
    metadata = {
        **dict(relationship.metadata or {}),
        "embedding_metadata": provider.metadata.to_dict(),
    }
    return relationship.model_copy(update={"metadata": metadata})


async def _embed_texts_for_write(
    provider: EmbeddingProvider,
    texts: Sequence[str],
    *,
    operation: str,
) -> list[list[float]] | None:
    started = time.perf_counter()
    try:
        return await _embed_texts_with_timeout(
            provider,
            texts,
            input_kind="document",
            operation=operation,
        )
    except Exception as exc:
        log.warning(
            "graph_embedding_failed",
            operation=operation,
            provider=provider.metadata.provider,
            model=provider.metadata.model,
            items=len(texts),
            timeout_seconds=settings.graph_embedding_timeout_seconds,
            elapsed_ms=round((time.perf_counter() - started) * 1000, 2),
            **provider_error_fields(exc),
        )
        return None


async def _embed_texts_with_timeout(
    provider: EmbeddingProvider,
    texts: Sequence[str],
    *,
    input_kind: EmbeddingInputKind,
    operation: str,
    timeout_seconds: float | None = None,
) -> list[list[float]]:
    timeout_seconds = (
        settings.graph_embedding_timeout_seconds if timeout_seconds is None else timeout_seconds
    )
    started = time.perf_counter()
    if timeout_seconds > 0:
        embeddings = await asyncio.wait_for(
            provider.embed_texts(texts, input_kind=input_kind),
            timeout=timeout_seconds,
        )
    else:
        embeddings = await provider.embed_texts(texts, input_kind=input_kind)

    log.info(
        "graph_embedding_complete",
        operation=operation,
        provider=provider.metadata.provider,
        model=provider.metadata.model,
        items=len(texts),
        timeout_seconds=timeout_seconds,
        elapsed_ms=round((time.perf_counter() - started) * 1000, 2),
    )
    return embeddings


def _embedding_vector_from_batch(
    embeddings: Sequence[Sequence[float]],
    dimensions: int,
) -> list[float]:
    if not embeddings:
        raise ValueError("embedding provider returned no vectors")
    embedding = [float(value) for value in embeddings[0]]
    if len(embedding) != dimensions:
        raise ValueError(
            f"embedding provider returned {len(embedding)} dimensions, expected {dimensions}"
        )
    return embedding
