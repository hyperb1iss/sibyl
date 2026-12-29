"""Raw memory capture persistence and revision-aware mutations."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast
from uuid import uuid4

import structlog

from sibyl_core.auth.memory_policy import (
    EVAL_CONSOLIDATION_METADATA_KEY,
    MEMORY_PROVENANCE_METADATA_KEYS,
    MEMORY_RESULT_METADATA_KEYS,
)
from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.backends.surreal.schema_source_witness import SOURCE_STATE_WRITE_WITNESS
from sibyl_core.backends.surreal.vector_upserts import rows_and_vectors
from sibyl_core.config import settings
from sibyl_core.embeddings.provenance import provider_error_fields
from sibyl_core.embeddings.providers import (
    EmbeddingProvider,
)
from sibyl_core.errors import RevisionConflictError, SourceObservationConflictError
from sibyl_core.memory_pipeline.lifecycle import lifecycle_withholds_text
from sibyl_core.memory_pipeline.quality import (
    expand_memory_quality_storage_metadata,
    normalize_memory_quality_metadata,
)
from sibyl_core.memory_pipeline.source_lifecycle import (
    SOURCE_BINDINGS_KEY,
    SOURCE_VALIDATION_PENDING_KEY,
    declared_source_ids,
    source_revision_bindings,
)
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.models.reflection import (
    MemoryLifecycle,
    MemoryLifecycleState,
    ReflectionCandidate,
    with_memory_lifecycle_metadata,
)
from sibyl_core.services import content_client
from sibyl_core.services import content_lineage as lineage
from sibyl_core.services import content_models as models
from sibyl_core.services.bookkeeping import (
    CAPTURE_BOOKKEEPING,
    CORRECTION_DUE_AT,
    EDITED_CAPTURE_FIELDS,
    KEPT_CAPTURE_FIELDS,
    TEXT_REPLACED_AT,
    TEXT_REPLACED_BY,
    without_bookkeeping,
)
from sibyl_core.services.content_models import RawMemory, RawMemoryDigest, RawMemoryWrite
from sibyl_core.services.eval_publication_guards import PUBLICATION_ADMISSION_GUARD

if TYPE_CHECKING:
    from sibyl_core.memory_pipeline.observations import SourceObservation
    from sibyl_core.services.dream_checkpoints import DreamCandidateWrite
    from sibyl_core.services.operational_capture import OperationalSourceWrite
    from sibyl_core.services.validation_candidate import ValidationCandidateWrite
    from sibyl_core.services.validation_promotion import ValidatedPromotion

log = structlog.get_logger()

_RAW_MEMORY_EMBEDDING_AUTO = object()

# The guards read `$ids` and `$organizations` as client parameters, the ids in
# index-served clumps (see backends/surreal/in_clumps.py). Derived in the block
# from `$rows`, they are unknown when 4.0 plans the statement, and both guards
# scanned raw_captures on every remember.
_RAW_FOREIGN_GUARD = (
    "SELECT VALUE uuid FROM raw_captures WHERE uuid IN $ids"
    " AND organization_id != $organizations[uuid]"
)
_RAW_LEGACY_SHARED_GUARD = (
    "SELECT VALUE uuid FROM raw_captures WHERE uuid IN $ids"
    " AND organization_id = $organizations[uuid] AND memory_scope = 'shared'"
)

_RAW_STORED_UUIDS = "SELECT VALUE uuid FROM raw_captures WHERE uuid IN $ids"

_RAW_MEMORY_BULK_UPSERT_QUERY = (
    """
RETURN {
LET $foreign = __RAW_FOREIGN__;
IF array::len($foreign) > 0 {
    THROW 'raw capture organization cannot change';
};
LET $legacy_shared = __RAW_LEGACY_SHARED__;
LET $new_shared = $rows.filter(|$row| $row.memory_scope = 'shared'
    AND $row.uuid NOT IN $legacy_shared);
IF array::len($new_shared) > 0 {
    THROW 'shared memory scope is retired; use a verified team scope';
};
LET $stored = __RAW_STORED__;
"""
    + rows_and_vectors("embedding")
    + """LET $saved = (INSERT INTO raw_captures $placed ON DUPLICATE KEY UPDATE
    uuid = $input.uuid,
    organization_id = $input.organization_id,
    source_id = $input.source_id,
    principal_id = $input.principal_id,
    memory_scope = $input.memory_scope,
    scope_key = $input.scope_key,
    agent_id = $input.agent_id,
    project_id = $input.project_id,
    review_state = $input.review_state,
    entity_id = $input.entity_id,
    title = $input.title,
    raw_content = $input.raw_content,
    entity_type = $input.entity_type,
    tags = $input.tags,
    embedding = $vectors[$input.uuid],
    metadata = $input.metadata,
    metadata.last_recalled_at = $input.last_recalled_at ?? last_recalled_at,
    metadata.last_used_at = $input.last_used_at ?? last_used_at,
    metadata.retrieval_count = $input.retrieval_count ?? retrieval_count ?? 0,
    metadata.citation_count = $input.citation_count ?? citation_count ?? 0,
    metadata.misled_count = $input.misled_count ?? misled_count ?? 0,
    provenance = $input.provenance,
    capture_surface = $input.capture_surface,
    created_by_user_id = $input.created_by_user_id,
    revision = (revision ?? 0) + 1,
    captured_at = $input.captured_at,
    deleted_at = $input.deleted_at,
    purge_after = $input.purge_after,
    last_recalled_at = $input.last_recalled_at ?? last_recalled_at,
    last_used_at = $input.last_used_at ?? last_used_at,
    retrieval_count = $input.retrieval_count ?? retrieval_count ?? 0,
    citation_count = $input.citation_count ?? citation_count ?? 0,
    misled_count = $input.misled_count ?? misled_count ?? 0,
    created_at = $input.created_at RETURN AFTER);
RETURN $saved;
};
"""
)
# The whole write is one RETURN block statement, like save_raw_memory below,
# rather than a BEGIN/COMMIT transaction. A statement runs in its own
# transaction, so the guards, the insert and the derivation splice are still
# atomic, and the response carries exactly one result on every engine: the
# server (3.x) answers a BEGIN/COMMIT block with one entry per statement,
# while the embedded engine the unit tests run collapses it to one, so a
# RETURN placed inside the transaction read the saved rows on one engine and
# COMMIT's empty result on the other. One statement is also what the
# dedicated client replays after a lost commit race on raw_captures (one
# table for every organization, with two FULLTEXT indexes and an HNSW index
# rewritten by each insert); a trailing RETURN after COMMIT had made the
# write non-replayable and surfaced the race as a failed remember.
_RAW_MEMORY_BULK_RETURN = "RETURN $saved;"

_RAW_PROMOTION_VISIBLE_SCOPES = (
    MemoryScope.ORGANIZATION.value,
    MemoryScope.PUBLIC.value,
)


async def replace_raw_memory_records_bulk(
    client: SurrealContentClient,
    records: Sequence[models.SurrealRecord],
    *,
    derivations: Sequence[models.SurrealRecord] = (),
) -> list[models.SurrealRecord]:
    if not records:
        return []
    identities = [record.get("uuid") for record in records]
    if any(not isinstance(value, str) or not value for value in identities):
        raise ValueError("raw capture batch requires non-empty UUID strings")
    if len(set(identities)) != len(identities):
        raise ValueError("raw capture batch requires distinct UUIDs")
    for record in records:
        if record.get("organization_id") is None:
            uuid = record.get("uuid") or "<unknown>"
            raise RuntimeError(f"raw_captures record {uuid} requires organization_id")
    foreign, id_clumps = clumped(_RAW_FOREIGN_GUARD, "ids", identities)
    legacy_shared, _ = clumped(_RAW_LEGACY_SHARED_GUARD, "ids", identities)
    stored_uuids, _ = clumped(_RAW_STORED_UUIDS, "ids", identities)
    query = (
        _RAW_MEMORY_BULK_UPSERT_QUERY.replace("__RAW_FOREIGN__", foreign)
        .replace("__RAW_LEGACY_SHARED__", legacy_shared)
        .replace("__RAW_STORED__", stored_uuids)
    )
    protected_targets = {derivation["target_id"] for derivation in derivations}
    if derivations:
        from sibyl_core.backends.surreal.schema_derivations import store_raw_derivations

        stored, target_clumps = store_raw_derivations(
            str(derivation["target_id"]) for derivation in derivations
        )
        query = query.replace(_RAW_MEMORY_BULK_RETURN, stored + _RAW_MEMORY_BULK_RETURN)
        id_clumps |= target_clumps
    rows = await content_client.select_many_raw(
        client,
        query,
        rows=[
            {
                **record,
                "revision": 1,
                **({"derivation_required": True} if record["uuid"] in protected_targets else {}),
            }
            for record in records
        ],
        derivations=list(derivations),
        organizations={record["uuid"]: record["organization_id"] for record in records},
        **id_clumps,
    )
    if len(rows) != len(records):
        raise RuntimeError(
            f"failed to persist raw_captures batch: {len(rows)} of {len(records)} returned"
        )
    return rows


def _order_raw_memory_records_by_input(
    memories: Sequence[RawMemory],
    records: Sequence[models.SurrealRecord],
) -> list[models.SurrealRecord]:
    records_by_uuid: dict[str, models.SurrealRecord] = {}
    for record in records:
        uuid = str(record.get("uuid") or "")
        if not uuid:
            raise RuntimeError("raw_captures bulk returned a record without uuid")
        if uuid in records_by_uuid:
            raise RuntimeError(f"raw_captures bulk returned duplicate uuid {uuid}")
        records_by_uuid[uuid] = record

    ordered_records: list[models.SurrealRecord] = []
    for memory in memories:
        record = records_by_uuid.get(memory.id)
        if record is None:
            raise RuntimeError(f"raw_captures bulk omitted uuid {memory.id}")
        ordered_records.append(record)
    return ordered_records


def _raw_memory_from_write(write: RawMemoryWrite, *, captured_at: datetime) -> RawMemory:
    normalized_scope = models.coerce_memory_scope(write.memory_scope)
    if normalized_scope is MemoryScope.SHARED:
        raise ValueError("shared memory scope is retired; use a verified team scope")
    models.validate_raw_memory_scope(normalized_scope, write.scope_key)
    metadata = normalize_memory_quality_metadata(write.metadata or {})
    # Sibyl counts the uses of a capture and stamps its vector, never the caller.
    # Only a promotion names the entry that it made.
    metadata = without_bookkeeping(
        metadata,
        CAPTURE_BOOKKEEPING
        | MEMORY_PROVENANCE_METADATA_KEYS
        | MEMORY_RESULT_METADATA_KEYS
        | {"promoted_entity_id"},
    )
    sources = declared_source_ids(metadata)
    if sources:
        metadata["raw_source_ids"] = list(sources)
        metadata[SOURCE_VALIDATION_PENDING_KEY] = True
    return RawMemory(
        id=str(uuid4()),
        organization_id=write.organization_id,
        source_id=write.source_id,
        principal_id=write.principal_id,
        memory_scope=normalized_scope,
        scope_key=write.scope_key,
        agent_id=models.coerce_optional_str(metadata.get("agent_id")),
        project_id=models.coerce_optional_str(metadata.get("project_id")),
        review_state=models.coerce_str(metadata.get("review_state"), default="pending"),
        entity_type=write.entity_type,
        title=write.title,
        raw_content=write.raw_content,
        tags=list(write.tags or []),
        metadata=metadata,
        provenance=dict(write.provenance or {}),
        capture_surface=write.capture_surface,
        captured_at=captured_at,
        created_at=captured_at,
    )


def _raw_memory_embedding_timeout_seconds() -> float:
    """The write path's embedding budget: the same bound the graph path uses."""
    return float(settings.graph_embedding_timeout_seconds)


async def _embed_raw_texts(
    embedding_provider: EmbeddingProvider,
    texts: Sequence[str],
    *,
    timeout_seconds: float | None,
    raise_failures: bool = False,
) -> list[list[float]] | None:
    """Embed raw capture text, or return None when the provider gives no vectors.

    The graph write path bounds its provider call; the raw path held the
    request, the idempotency lease and a content socket for as long as the
    provider felt like taking (the SDK default is minutes). A capture stored
    without a vector is still lexically searchable and is exactly what the
    embedding repair sweep walks, so a provider that is slow, unreachable or
    refuses the key degrades to that instead of failing the remember. The sweep
    itself passes ``raise_failures``, because it reads the error to tell a row
    the provider rejects from a provider that is down.
    """
    started = time.perf_counter()
    try:
        if timeout_seconds is not None and timeout_seconds > 0:
            return await asyncio.wait_for(
                embedding_provider.embed_texts(texts, input_kind="document"),
                timeout=timeout_seconds,
            )
        return await embedding_provider.embed_texts(texts, input_kind="document")
    except Exception as exc:
        if raise_failures:
            raise
        log.warning(
            "raw_memory_embedding_failed",
            provider=embedding_provider.metadata.provider,
            model=embedding_provider.metadata.model,
            items=len(texts),
            timeout_seconds=timeout_seconds,
            elapsed_ms=round((time.perf_counter() - started) * 1000, 2),
            **provider_error_fields(exc),
        )
        return None


async def _raw_memory_with_embedding(
    memory: RawMemory,
    embedding_provider: EmbeddingProvider | None,
    *,
    timeout_seconds: float | None = None,
) -> RawMemory:
    if (
        embedding_provider is None
        or memory.embedding is not None
        or not models.raw_memory_recallable(memory)
    ):
        return memory
    embeddings = await _embed_raw_texts(
        embedding_provider,
        [
            models.raw_memory_embedding_text(
                title=memory.title,
                raw_content=memory.raw_content,
            )
        ],
        timeout_seconds=timeout_seconds,
    )
    if embeddings is None:
        return memory
    memory.embedding = models.embedding_vector_from_batch(
        embeddings,
        embedding_provider.metadata.dimensions,
    )
    metadata = dict(memory.metadata)
    metadata["embedding_metadata"] = models.raw_memory_embedding_metadata(
        embedding_provider.metadata
    )
    memory.metadata = metadata
    return memory


async def _raw_memories_with_embeddings(
    memories: Sequence[RawMemory],
    embedding_provider: EmbeddingProvider | None,
    *,
    timeout_seconds: float | None = None,
    raise_failures: bool = False,
) -> list[RawMemory]:
    if embedding_provider is None:
        return list(memories)
    pending = [
        memory
        for memory in memories
        if memory.embedding is None and models.raw_memory_recallable(memory)
    ]
    if not pending:
        return list(memories)

    embeddings = await _embed_raw_texts(
        embedding_provider,
        [
            models.raw_memory_embedding_text(
                title=memory.title,
                raw_content=memory.raw_content,
            )
            for memory in pending
        ],
        timeout_seconds=timeout_seconds,
        raise_failures=raise_failures,
    )
    if embeddings is None:
        return list(memories)
    if len(embeddings) != len(pending):
        raise ValueError(
            f"embedding provider returned {len(embeddings)} vectors for {len(pending)} raw memories"
        )

    dimensions = embedding_provider.metadata.dimensions
    embedding_metadata = models.raw_memory_embedding_metadata(embedding_provider.metadata)
    for memory, embedding_values in zip(pending, embeddings, strict=True):
        memory.embedding = models.embedding_vector_from_batch([embedding_values], dimensions)
        metadata = dict(memory.metadata)
        metadata["embedding_metadata"] = embedding_metadata
        memory.metadata = metadata
    return list(memories)


def _raw_memory_embedding_surface(memory: RawMemory) -> str:
    return models.raw_memory_embedding_text(title=memory.title, raw_content=memory.raw_content)


def _raw_memory_without_embedding(memory: RawMemory) -> RawMemory:
    metadata = dict(memory.metadata)
    metadata.pop("embedding_metadata", None)
    return replace(memory, embedding=None, metadata=metadata)


def _raw_memory_with_existing_embedding(memory: RawMemory, existing: RawMemory) -> RawMemory:
    """The stored vector with its stamp. The caller's comes from an earlier read."""
    memory = _raw_memory_without_embedding(memory)
    stamp = existing.metadata.get("embedding_metadata")
    if stamp is not None:
        memory.metadata["embedding_metadata"] = stamp
    return replace(memory, embedding=existing.embedding)


async def _raw_memory_with_save_embedding(
    memory: RawMemory,
    embedding_provider: EmbeddingProvider | object | None,
) -> RawMemory:
    provider = (
        models.configured_raw_memory_embedding_provider()
        if embedding_provider is _RAW_MEMORY_EMBEDDING_AUTO
        else cast("EmbeddingProvider | None", embedding_provider)
    )
    return await _raw_memory_with_embedding(
        _raw_memory_without_embedding(memory),
        provider,
        timeout_seconds=_raw_memory_embedding_timeout_seconds(),
    )


_PROJECTION_STAMP_KEY = "projected_capture_id"


def _with_projection_stamp(memory: RawMemory, existing_record: Mapping[str, object]) -> RawMemory:
    """Carry the capture queue's projection stamp across a full-row save.

    The API stamps metadata.projected_capture_id on the stored raw row when
    its projection is archived. A job that loaded the RawMemory seconds
    earlier and saves it back wholesale would otherwise erase the stamp,
    and the queue would list the memory twice again with nothing left to
    repair it.
    """
    if memory.metadata.get(_PROJECTION_STAMP_KEY):
        return memory
    existing_metadata = existing_record.get("metadata")
    stamp = (
        existing_metadata.get(_PROJECTION_STAMP_KEY)
        if isinstance(existing_metadata, Mapping)
        else None
    )
    if not stamp:
        return memory
    return replace(memory, metadata={**memory.metadata, _PROJECTION_STAMP_KEY: stamp})


async def _raw_memory_prepared_for_save(
    memory: RawMemory,
    *,
    existing: RawMemory | None,
    embedding_provider: EmbeddingProvider | object | None,
) -> RawMemory:
    if not models.raw_memory_recallable(memory):
        return _raw_memory_without_embedding(memory)
    if existing is None:
        if memory.embedding is not None:
            return memory
        return await _raw_memory_with_save_embedding(memory, embedding_provider)

    text_changed = _raw_memory_embedding_surface(memory) != _raw_memory_embedding_surface(existing)
    if not text_changed and models.raw_memory_recallable(existing):
        return _raw_memory_with_existing_embedding(memory, existing)
    return await _raw_memory_with_save_embedding(memory, embedding_provider)


async def remember_raw_memory(
    *,
    organization_id: str,
    principal_id: str,
    source_id: str,
    raw_content: str,
    title: str = "",
    memory_scope: MemoryScope | str = MemoryScope.PRIVATE,
    scope_key: str | None = None,
    tags: list[str] | None = None,
    metadata: dict[str, object] | None = None,
    provenance: dict[str, object] | None = None,
    capture_surface: str | None = None,
    entity_type: str = "raw_memory",
    embedding_provider: EmbeddingProvider | object | None = _RAW_MEMORY_EMBEDDING_AUTO,
    source_memories: Sequence[RawMemory] = (),
    dream_write: DreamCandidateWrite | None = None,
    validation_write: ValidationCandidateWrite | None = None,
    operational_write: OperationalSourceWrite | None = None,
    source_observations: Sequence[SourceObservation] = (),
    accessible_projects: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    allowed_memory_scope_keys: Iterable[str] | None = None,
    expires_at: datetime | None = None,
    memory_id: str | None = None,
) -> RawMemory:
    from sibyl_core.services.memory_expiry import capture_expiry_metadata
    from sibyl_core.services.memory_source_validation import (
        SOURCE_VALIDATION_CONTEXT_KEY,
        SourceReadAuthority,
    )

    accessible_projects = tuple(accessible_projects or ())
    accessible_teams = tuple(accessible_teams or ())
    accessible_delegations = tuple(accessible_delegations or ())
    allowed_memory_scope_keys = (
        None if allowed_memory_scope_keys is None else frozenset(allowed_memory_scope_keys)
    )
    memory = _raw_memory_from_write(
        RawMemoryWrite(
            organization_id=organization_id,
            principal_id=principal_id,
            source_id=source_id,
            raw_content=raw_content,
            title=title,
            memory_scope=memory_scope,
            scope_key=scope_key,
            tags=tags,
            metadata=metadata,
            provenance=provenance,
            capture_surface=capture_surface,
            entity_type=entity_type,
        ),
        captured_at=models.utcnow(),
    )
    memory.id = memory_id or memory.id
    # Stamped after the write strip, so only a validated request sets it.
    memory.metadata.update(capture_expiry_metadata(expires_at))
    if operational_write is not None:
        if (
            dream_write is not None
            or validation_write is not None
            or source_memories
            or source_observations
        ):
            raise ValueError("Operational source cannot also be a derived candidate")
        operational_write.validate(memory, incoming=True)
        memory.id = operational_write.id
    if validation_write is not None:
        if dream_write is not None or not source_observations:
            raise ValueError("Corrected review requires observed original sources")
        memory.id = validation_write.id
    if dream_write is not None:
        if source_observations or len(source_memories) != 1:
            raise ValueError("Dream review requires its single captured source")
        if source_memories[0] != dream_write.work.snapshot.memory:
            raise ValueError("Dream review source snapshot differs")
        memory.id = dream_write.id
    if source_memories:
        memory.metadata[SOURCE_BINDINGS_KEY] = source_revision_bindings(source_memories)
        memory.metadata["raw_source_ids"] = list(
            dict.fromkeys(
                [*declared_source_ids(memory.metadata), *(source.id for source in source_memories)]
            )
        )
        memory.metadata[SOURCE_VALIDATION_PENDING_KEY] = True
    if source_observations:
        memory.metadata[SOURCE_VALIDATION_PENDING_KEY] = True
    if memory.metadata.get(SOURCE_VALIDATION_PENDING_KEY):
        memory.metadata[SOURCE_VALIDATION_CONTEXT_KEY] = SourceReadAuthority(
            principal_id=principal_id,
            projects=frozenset(accessible_projects),
            teams=frozenset(accessible_teams),
            delegations=frozenset(accessible_delegations),
            scope_keys=allowed_memory_scope_keys,
        ).ceiling_metadata()
    provider = (
        models.configured_raw_memory_embedding_provider()
        if embedding_provider is _RAW_MEMORY_EMBEDDING_AUTO
        else cast("EmbeddingProvider | None", embedding_provider)
    )
    embedding_timeout = _raw_memory_embedding_timeout_seconds()
    if operational_write is None:
        memory = await _raw_memory_with_embedding(
            memory, provider, timeout_seconds=embedding_timeout
        )
    async with content_client.surreal_content_client() as client:
        if operational_write is not None:
            from sibyl_core.services.operational_capture import write_operational_source

            async def prepare_operational_record() -> dict[str, object]:
                embedded = await _raw_memory_with_embedding(
                    memory, provider, timeout_seconds=embedding_timeout
                )
                return models.raw_memory_record(embedded)

            record = await write_operational_source(
                client,
                models.raw_memory_record(memory),
                operational_write,
                prepare_record=prepare_operational_record,
            )
        elif validation_write is not None:
            from sibyl_core.services.memory_derivations import raw_derivation_record
            from sibyl_core.services.validation_candidate import insert_validation_candidate

            authority = SourceReadAuthority(
                principal_id=principal_id,
                projects=frozenset(accessible_projects),
                teams=frozenset(accessible_teams),
                delegations=frozenset(accessible_delegations),
                scope_keys=allowed_memory_scope_keys,
            )
            record = await insert_validation_candidate(
                client,
                models.raw_memory_record(memory),
                validation_write,
                raw_derivation_record(memory, source_observations, authority),
            )
        elif dream_write is not None:
            from sibyl_core.services.dream_checkpoints import insert_dream_candidate

            record = await insert_dream_candidate(
                client, models.raw_memory_record(memory), dream_write
            )
        elif source_observations:
            from sibyl_core.services.memory_derivations import raw_derivation_record

            authority = SourceReadAuthority(
                principal_id=principal_id,
                projects=frozenset(accessible_projects),
                teams=frozenset(accessible_teams),
                delegations=frozenset(accessible_delegations),
                scope_keys=allowed_memory_scope_keys,
            )
            record = (
                await replace_raw_memory_records_bulk(
                    client,
                    [models.raw_memory_record(memory)],
                    derivations=[raw_derivation_record(memory, source_observations, authority)],
                )
            )[0]
        else:
            record = await content_client.replace_record(
                client,
                "raw_captures",
                uuid=memory.id,
                record=models.raw_memory_record(memory),
            )
    stored = models.raw_memory_from_record(record)
    if stored.metadata.get(SOURCE_VALIDATION_PENDING_KEY):
        from sibyl_core.services.memory_source_validation import reconcile_raw_source_lifecycle

        stored = await reconcile_raw_source_lifecycle(
            stored,
            principal_id=principal_id,
            accessible_projects=accessible_projects,
            accessible_teams=accessible_teams,
            accessible_delegations=accessible_delegations,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
            embedding_provider=provider,
        )
    return stored


async def remember_raw_memories(
    writes: Sequence[RawMemoryWrite],
    *,
    embedding_provider: EmbeddingProvider | object | None = _RAW_MEMORY_EMBEDDING_AUTO,
    accessible_projects: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    allowed_memory_scope_keys: Iterable[str] | None = None,
) -> list[RawMemory]:
    from sibyl_core.services.memory_source_validation import (
        SOURCE_VALIDATION_CONTEXT_KEY,
        SourceReadAuthority,
    )

    if not writes:
        return []
    accessible_projects = None if accessible_projects is None else tuple(accessible_projects)
    accessible_teams = None if accessible_teams is None else tuple(accessible_teams)
    accessible_delegations = (
        None if accessible_delegations is None else tuple(accessible_delegations)
    )
    allowed_memory_scope_keys = (
        None if allowed_memory_scope_keys is None else frozenset(allowed_memory_scope_keys)
    )
    now = models.utcnow()
    memories = [_raw_memory_from_write(write, captured_at=now) for write in writes]
    for memory in memories:
        if memory.metadata.get(SOURCE_VALIDATION_PENDING_KEY):
            memory.metadata[SOURCE_VALIDATION_CONTEXT_KEY] = SourceReadAuthority(
                principal_id=memory.principal_id,
                projects=frozenset(accessible_projects or ()),
                teams=frozenset(accessible_teams or ()),
                delegations=frozenset(accessible_delegations or ()),
                scope_keys=allowed_memory_scope_keys,
            ).ceiling_metadata()
    provider = (
        models.configured_raw_memory_embedding_provider()
        if embedding_provider is _RAW_MEMORY_EMBEDDING_AUTO
        else cast("EmbeddingProvider | None", embedding_provider)
    )
    memories = await _raw_memories_with_embeddings(
        memories, provider, timeout_seconds=_raw_memory_embedding_timeout_seconds()
    )
    async with content_client.surreal_content_client() as client:
        records = await replace_raw_memory_records_bulk(
            client,
            [models.raw_memory_record(memory) for memory in memories],
        )
    ordered_records = _order_raw_memory_records_by_input(memories, records)
    stored = [models.raw_memory_from_record(record) for record in ordered_records]
    if any(memory.metadata.get(SOURCE_VALIDATION_PENDING_KEY) for memory in stored):
        from sibyl_core.services.memory_source_validation import reconcile_raw_source_lifecycle

        pending = [
            (index, memory)
            for index, memory in enumerate(stored)
            if memory.metadata.get(SOURCE_VALIDATION_PENDING_KEY)
        ]
        checked = await asyncio.gather(
            *(
                reconcile_raw_source_lifecycle(
                    memory,
                    principal_id=memory.principal_id,
                    accessible_projects=accessible_projects,
                    accessible_teams=accessible_teams,
                    accessible_delegations=accessible_delegations,
                    allowed_memory_scope_keys=allowed_memory_scope_keys,
                    embedding_provider=provider,
                )
                for _, memory in pending
            )
        )
        for (index, _), memory in zip(pending, checked, strict=True):
            stored[index] = memory
    return stored


def reflection_candidate_metadata(
    *,
    candidate: ReflectionCandidate,
    raw_source_ids: Sequence[str],
    memory_scope: MemoryScope | str,
    source_id: str | None = None,
    suggested_memory_scope: MemoryScope | str | None = None,
    suggested_scope_key: str | None = None,
    extraction_prompt_metadata: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build review metadata for both ordinary and atomic candidate persistence."""
    normalized_scope = models.coerce_memory_scope(memory_scope)
    suggested_scope = (
        models.coerce_memory_scope(suggested_memory_scope)
        if suggested_memory_scope is not None
        else normalized_scope
    )
    source_ids = list(dict.fromkeys(raw_source_ids))
    resolved_source_id = source_id or (source_ids[0] if source_ids else "reflection:manual")
    metadata: dict[str, object] = {
        **candidate.metadata,
        "capture_mode": "reflect",
        "capture_surface": "reflection_candidate",
        "remember_kind": candidate.kind,
        "reflection_reason": candidate.reason,
        "confidence": candidate.confidence,
        "raw_source_ids": source_ids,
        "source_ids": source_ids,
        "extraction_prompt_metadata": dict(extraction_prompt_metadata or {}),
        "suggested_memory_scope": suggested_scope.value,
        "suggested_scope_key": suggested_scope_key,
        "review_state": "pending",
    }
    metadata = with_memory_lifecycle_metadata(
        metadata,
        MemoryLifecycle(
            state=MemoryLifecycleState.ACTIVE,
            source_id=resolved_source_id,
            action="capture",
            reason="reflection_candidate_pending",
        ),
    )
    return metadata


async def remember_reflection_candidate_review(
    *,
    embedding_provider: EmbeddingProvider | object | None = _RAW_MEMORY_EMBEDDING_AUTO,
    organization_id: str,
    principal_id: str,
    candidate: ReflectionCandidate,
    raw_source_ids: list[str],
    source_id: str | None = None,
    memory_scope: MemoryScope | str = MemoryScope.PRIVATE,
    scope_key: str | None = None,
    suggested_memory_scope: MemoryScope | str | None = None,
    suggested_scope_key: str | None = None,
    extraction_prompt_metadata: dict[str, object] | None = None,
    source_memories: Sequence[RawMemory] = (),
    source_observations: Sequence[SourceObservation] = (),
    dream_write: DreamCandidateWrite | None = None,
    validation_write: ValidationCandidateWrite | None = None,
    accessible_projects: Iterable[str] | None = None,
    accessible_teams: Iterable[str] | None = None,
    accessible_delegations: Iterable[str] | None = None,
    allowed_memory_scope_keys: Iterable[str] | None = None,
) -> RawMemory:
    normalized_scope = models.coerce_memory_scope(memory_scope)
    source_ids = list(dict.fromkeys(raw_source_ids))
    resolved_source_id = source_id or (source_ids[0] if source_ids else "reflection:manual")
    metadata = reflection_candidate_metadata(
        candidate=candidate,
        raw_source_ids=source_ids,
        memory_scope=normalized_scope,
        source_id=resolved_source_id,
        suggested_memory_scope=suggested_memory_scope,
        suggested_scope_key=suggested_scope_key,
        extraction_prompt_metadata=extraction_prompt_metadata,
    )
    return await remember_raw_memory(
        embedding_provider=embedding_provider,
        organization_id=organization_id,
        principal_id=principal_id,
        source_id=resolved_source_id,
        raw_content=candidate.content,
        title=candidate.title,
        memory_scope=normalized_scope,
        scope_key=scope_key,
        tags=candidate.tags,
        metadata=metadata,
        provenance={"raw_source_ids": source_ids},
        capture_surface="reflection_candidate",
        entity_type=candidate.kind,
        source_memories=source_memories,
        dream_write=dream_write,
        validation_write=validation_write,
        source_observations=source_observations,
        accessible_projects=accessible_projects,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
    )


async def texts_taken_back(
    organization_id: str, metadata_by_id: Mapping[str, Mapping[str, object]]
) -> set[str]:
    """Which of these texts led to one that was deleted or redacted since.

    Whoever deletes a memory names the text that its entry has now, and means
    the earlier ones too. That is asked at the read, so nothing more is written
    and `restore` brings all of them back.
    """
    following = {
        text: str(metadata[TEXT_REPLACED_BY])
        for text, metadata in metadata_by_id.items()
        if metadata.get(TEXT_REPLACED_BY)
    }
    if not following:
        return set()
    after: dict[str, str | None] = {}
    asked = set(following.values())
    async with content_client.surreal_content_client() as client:
        while asked:
            texts, ids = clumped(
                "SELECT VALUE id FROM raw_captures WHERE uuid IN $ids", "ids", sorted(asked)
            )
            rows = await content_client.select_many(
                client,
                "SELECT uuid, organization_id, review_state, deleted_at, metadata "
                "OMIT metadata.content_revisions, metadata.correction_history "
                f"FROM {texts} WHERE organization_id = $organization_id;",
                organization_id=organization_id,
                **ids,
            )
            after |= dict.fromkeys(asked)
            after |= {
                memory.id: _follower(memory) for memory in map(models.raw_memory_from_record, rows)
            }
            asked = {text for text in after.values() if text} - after.keys()
    return {text for text, follower in following.items() if _leads_nowhere(follower, after)}


def taken_back_among(captures: Mapping[str, models.RawMemory]) -> frozenset[str]:
    """What `texts_taken_back` says, for somebody who holds every capture of the organization."""
    after = {identifier: _follower(memory) for identifier, memory in captures.items()}
    return frozenset(text for text, by in after.items() if by and _leads_nowhere(by, after))


def _follower(memory: models.RawMemory) -> str | None:
    """The text after this one, empty for the last one, and None for one that was taken back."""
    if memory.deleted_at is not None or lifecycle_withholds_text(memory):
        return None
    return str(memory.metadata.get(TEXT_REPLACED_BY) or "")


def _leads_nowhere(text: str | None, after: Mapping[str, str | None]) -> bool:
    passed: set[str] = set()
    while text and text not in passed:
        passed.add(text)
        text = after.get(text)
    return text is None


async def raw_memories_from_rows(
    organization_id: str, rows: Iterable[Mapping[str, object]]
) -> list[RawMemory]:
    memories = [models.raw_memory_from_record(row) for row in rows]
    gone = await texts_taken_back(
        organization_id, {memory.id: memory.metadata for memory in memories}
    )
    for memory in memories:
        memory.taken_back = memory.id in gone
    return memories


async def get_raw_memory(
    *,
    organization_id: str,
    memory_id: str,
) -> RawMemory | None:
    async with content_client.surreal_content_client() as client:
        rows = await content_client.select_many(
            client,
            "SELECT * FROM raw_captures "
            "WHERE uuid = $memory_id AND organization_id = $organization_id LIMIT 1;",
            memory_id=memory_id,
            organization_id=organization_id,
        )
        memories = await raw_memories_from_rows(organization_id, rows)
    return memories[0] if memories else None


async def list_archived_copy_writers(organization_id: str) -> dict[str, str]:
    """Who remembered each graph row that the server archived a copy of, by row id.

    A row that two people wrote under one id is left out, because the copies
    don't say whose text it holds now. Promotion puts a row's id on
    organization and public captures too, and those are nobody's copy.
    """
    async with content_client.surreal_content_client() as client:
        records = await content_client.select_many(
            client,
            "SELECT entity_id, array::group(principal_id) AS writers FROM raw_captures "
            "WHERE organization_id = $organization_id AND entity_id != NONE "
            "AND principal_id != '' AND entity_type != 'raw_memory' "
            "AND memory_scope NOT IN $promoted "
            "GROUP BY entity_id;",
            organization_id=organization_id,
            promoted=[MemoryScope.ORGANIZATION.value, MemoryScope.PUBLIC.value],
        )
    writers = {
        str(record["entity_id"]): models.coerce_str_list(record["writers"]) for record in records
    }
    return {entity_id: names[0] for entity_id, names in writers.items() if len(names) == 1}


async def get_raw_memory_by_source_id(
    *,
    organization_id: str,
    source_id: str,
    principal_id: str | None = None,
    memory_scope: MemoryScope | str | None = None,
    scope_key: str | None = None,
) -> RawMemory | None:
    filters = [
        "source_id = $source_id",
        "organization_id = $organization_id",
    ]
    params: dict[str, object] = {
        "source_id": source_id,
        "organization_id": organization_id,
    }
    if principal_id is not None:
        filters.append("principal_id = $principal_id")
        params["principal_id"] = principal_id
    if memory_scope is not None:
        filters.append("memory_scope = $memory_scope")
        params["memory_scope"] = models.coerce_memory_scope(memory_scope).value
        if scope_key is None:
            filters.append("scope_key IS NONE")
        else:
            filters.append("scope_key = $scope_key")
            params["scope_key"] = scope_key

    async with content_client.surreal_content_client() as client:
        rows = await content_client.select_many(
            client,
            "SELECT * FROM raw_captures "
            f"WHERE {' AND '.join(filters)} "
            "ORDER BY captured_at DESC LIMIT 1;",
            **params,
        )
        memories = await raw_memories_from_rows(organization_id, rows)
    return memories[0] if memories else None


async def list_raw_memories_by_source_id(
    *,
    organization_id: str,
    source_id: str,
) -> list[RawMemory]:
    async with content_client.surreal_content_client() as client:
        rows = await content_client.select_many(
            client,
            "SELECT * FROM raw_captures "
            "WHERE source_id = $source_id AND organization_id = $organization_id "
            "ORDER BY captured_at DESC LIMIT 100;",
            source_id=source_id,
            organization_id=organization_id,
        )
    return [models.raw_memory_from_record(row) for row in rows]


async def get_raw_memory_by_dedupe_key(
    *,
    organization_id: str,
    dedupe_key: str,
    principal_id: str | None = None,
    memory_scope: MemoryScope | str | None = None,
    scope_key: str | None = None,
) -> RawMemory | None:
    filters = [
        "organization_id = $organization_id",
        "metadata.dedupe_key = $dedupe_key",
    ]
    params: dict[str, object] = {
        "organization_id": organization_id,
        "dedupe_key": dedupe_key,
    }
    if principal_id is not None:
        filters.append("principal_id = $principal_id")
        params["principal_id"] = principal_id
    if memory_scope is not None:
        filters.append("memory_scope = $memory_scope")
        params["memory_scope"] = models.coerce_memory_scope(memory_scope).value
        if scope_key is None:
            filters.append("scope_key IS NONE")
        else:
            filters.append("scope_key = $scope_key")
            params["scope_key"] = scope_key

    async with content_client.surreal_content_client() as client:
        record = await content_client.select_one(
            client,
            f"SELECT * FROM raw_captures WHERE {' AND '.join(filters)} "
            "ORDER BY captured_at DESC LIMIT 1;",
            **params,
        )
    return models.raw_memory_from_record(record) if record is not None else None


async def resolve_raw_memory_prefix(
    *,
    organization_id: str,
    prefix: str,
    limit: int = 20,
    start: int = 0,
) -> list[RawMemory]:
    """The memories whose ID or source ID begins like this, newest first, without their words.

    Whether the caller may read them is not asked here. Somebody who may read
    only some of them goes on at ``start`` until there are enough.
    """
    normalized = prefix.strip()
    if not normalized or limit <= 0:
        return []
    async with content_client.surreal_content_client() as client:
        # The prefix ranges are index-served (uuid and source_id both lead an
        # index) only when no organization equality sits beside them; the 3.x
        # planner otherwise takes the org index and scans the whole
        # organization. The inner select unions the lookups and the outer
        # statement applies the organization, order and limit. A whole source ID
        # has a lookup of its own: the embedded engine leaves the lower bound out
        # of a range on a column that isn't the last of its index.
        rows = await content_client.select_many(
            client,
            "SELECT * FROM ("
            "SELECT * OMIT raw_content, embedding, metadata.content_revisions, "
            "metadata.correction_history FROM raw_captures "
            "WHERE (uuid >= $prefix AND uuid < $prefix_upper) "
            "OR source_id = $prefix "
            "OR (source_id >= $prefix AND source_id < $prefix_upper)"
            ") WHERE organization_id = $organization_id "
            "ORDER BY captured_at DESC, uuid DESC LIMIT $limit START $start;",
            organization_id=organization_id,
            prefix=normalized,
            prefix_upper=f"{normalized}\uffff",
            limit=limit,
            start=start,
        )
        return await raw_memories_from_rows(organization_id, rows)


async def list_principal_raw_memory_digests(
    *,
    organization_id: str,
    principal_id: str,
    source_prefix: str,
) -> list[RawMemoryDigest]:
    """Every capture this principal made under a source ID prefix, in any state.

    Its text stays in the database and only a digest of it comes back, with
    neither the embedding nor the edit history, so a caller can compare its own
    copies against thousands of captures in one read.
    """
    async with content_client.surreal_content_client() as client:
        rows = await content_client.select_many(
            client,
            # Without the hint, the server planner answers the organization
            # equality from an organization index and reads every capture there.
            "SELECT uuid, organization_id, source_id, principal_id, revision, memory_scope, "
            "scope_key, project_id, review_state, metadata, "
            "crypto::sha256(string::trim(raw_content)) AS content_sha256 "
            "OMIT metadata.content_revisions, metadata.correction_history, "
            "metadata.reflection_findings, metadata.embedding_metadata "
            "FROM raw_captures WITH INDEX idx_raw_captures_source_lookup "
            "WHERE source_id >= $prefix AND source_id < $prefix_upper "
            "AND organization_id = $organization_id AND principal_id = $principal_id "
            "ORDER BY source_id, uuid;",
            organization_id=organization_id,
            principal_id=principal_id,
            prefix=source_prefix,
            prefix_upper=f"{source_prefix}\uffff",
        )
    return [
        RawMemoryDigest(
            memory=models.raw_memory_from_record(row),
            content_sha256=models.coerce_str(row.get("content_sha256")),
        )
        for row in rows
    ]


async def list_raw_memories_for_promotion(
    *,
    organization_id: str,
    raw_memory_ids: list[str] | None = None,
    limit: int = 100,
) -> list[RawMemory]:
    if limit <= 0:
        return []
    if raw_memory_ids:
        rows: list[models.SurrealRecord] = []
        for batch in content_client.value_batches(
            list(dict.fromkeys(raw_memory_ids)), batch_size=content_client.ID_LOOKUP_BATCH_SIZE
        ):
            async with content_client.surreal_content_client() as client:
                # Served by the uuid index alone; an organization equality
                # beside `uuid INSIDE` plans as a whole-org scan on 3.x. The
                # organization is verified on the returned rows below.
                rows.extend(
                    await content_client.select_many(
                        client,
                        "SELECT * FROM raw_captures "
                        "WHERE uuid INSIDE $raw_memory_ids "
                        "AND memory_scope INSIDE $raw_promotion_visible_scopes "
                        "ORDER BY captured_at ASC, uuid ASC;",
                        raw_memory_ids=batch,
                        raw_promotion_visible_scopes=list(_RAW_PROMOTION_VISIBLE_SCOPES),
                    )
                )
        memories = [models.raw_memory_from_record(row) for row in rows]
        order = {memory_id: index for index, memory_id in enumerate(raw_memory_ids)}
        return [
            memory
            for memory in sorted(memories, key=lambda memory: order.get(memory.id, len(order)))
            if memory.organization_id == organization_id
            and memory.memory_scope.value in _RAW_PROMOTION_VISIBLE_SCOPES
        ][:limit]

    query_limit = limit * content_client.LIFECYCLE_FILTER_OVERFETCH_FACTOR
    async with content_client.surreal_content_client() as client:
        rows = await content_client.select_many(
            client,
            "SELECT * FROM raw_captures "
            "WHERE organization_id = $organization_id "
            "AND memory_scope INSIDE $raw_promotion_visible_scopes "
            "AND deleted_at = NONE "
            "AND (metadata.raw_promotion_state = NONE "
            "OR metadata.raw_promotion_state = '' "
            "OR metadata.raw_promotion_state = 'pending' "
            "OR (metadata.raw_promotion_state = 'promoted' "
            "AND (metadata.raw_promotion_lineage_missing_count > 0 "
            "OR (metadata.raw_promotion_lineage_missing_count = NONE "
            "AND (metadata.source_record_metadata.parent_uuid != NONE "
            "OR metadata.source_record_metadata.forked_from != NONE "
            "OR metadata.source_record_metadata.source_tool_assistant_uuid != NONE "
            "OR metadata.source_record_metadata.is_sidechain = true))))) "
            "ORDER BY captured_at ASC, uuid ASC LIMIT $limit;",
            organization_id=organization_id,
            raw_promotion_visible_scopes=list(_RAW_PROMOTION_VISIBLE_SCOPES),
            limit=query_limit,
        )
    memories = [models.raw_memory_from_record(row) for row in rows]
    return [
        memory
        for memory in memories
        if memory.memory_scope.value in _RAW_PROMOTION_VISIBLE_SCOPES
        and memory.deleted_at is None
        and models.raw_memory_currently_recallable(memory)
    ][:limit]


def _observed_source(source: RawMemory) -> dict[str, object]:
    """What a publication compares a source with, in both stored metadata shapes."""
    record = models.raw_memory_record(source)
    legacy = expand_memory_quality_storage_metadata(source.metadata)
    return {
        **record,
        "metadata": without_bookkeeping(
            models.coerce_dict(record["metadata"]), CAPTURE_BOOKKEEPING
        ),
        "legacy_metadata": without_bookkeeping(legacy, CAPTURE_BOOKKEEPING),
    }


def _kept_by_a_save(
    memory: RawMemory, existing: RawMemory | None, *, fenced: bool
) -> frozenset[str]:
    """What a save leaves as the row has it, since its own copy may be older.

    Usage alone counts recalls, and only the entry's own save says that it has
    another text. A vector stays while the text it describes does, which only
    a save that names its revision can know.
    """
    if (
        fenced
        and existing is not None
        and models.raw_memory_recallable(memory)
        and models.raw_memory_recallable(existing)
        and _raw_memory_embedding_surface(memory) == _raw_memory_embedding_surface(existing)
    ):
        return CAPTURE_BOOKKEEPING
    return KEPT_CAPTURE_FIELDS


def replaced_by(old: Mapping[str, object], new: Mapping[str, object]) -> tuple[bool, bool]:
    """What it means for one capture that its entry has the text of another one now.

    First, whether recall leaves the old text out: only if everybody who could
    read it can read the new one. Then, whether a deletion of the new one takes
    it along: only if one person wrote both for the same readers.
    """
    author = bool(old["principal_id"]) and old["principal_id"] == new["principal_id"]
    readers = all(old[key] == new[key] for key in ("memory_scope", "scope_key"))
    return (author if old["memory_scope"] == "private" else readers), author and readers


async def mark_texts_replaced(
    organization_id: str,
    replaced: Mapping[str, str],
    *,
    current: Collection[str],
    before: datetime,
) -> None:
    """Note which capture took the place of which in the entry that they were saved for.

    ``replaced`` names the new one by the old one. Recall leaves the old text
    out from now on, also when the entry is deleted later. It is no correction:
    the capture keeps its lifecycle, and a summary that was made from it stays.
    The facts of the entry follow its text by themselves (made_from_replaced_text).
    The texts in ``current`` lose a mark from ``before``. A later one is from a
    save that has replaced them since.

    `replaced_by` decides whether there is a mark, and whether it names the
    later text. Whoever deletes a memory takes the earlier texts along that the
    marks lead back to. That is settled here and not at the read, because a
    deleted capture is purged, and its author and readers with it.
    """
    if not (replaced or current):
        return
    captures, ids = clumped(
        "SELECT VALUE id FROM raw_captures WHERE uuid IN $ids",
        "ids",
        [*replaced, *replaced.values(), *current],
    )
    async with content_client.surreal_content_client() as client:
        rows = await content_client.select_many(
            client,
            f"SELECT uuid, principal_id, memory_scope, scope_key FROM {captures} "
            "WHERE organization_id = $organization_id;",
            organization_id=organization_id,
            **ids,
        )
        stored = {str(row["uuid"]): row for row in rows}
        now = datetime.now(UTC).isoformat()
        marks = {}
        for old, new in replaced.items():
            if old in stored and new in stored:
                leaves, goes_along = replaced_by(stored[old], stored[new])
                if leaves:
                    marks[old] = {"at": now, "by": new if goes_along else None}
        await content_client.select_many(
            client,
            f"""
            UPDATE {captures}
            SET metadata.{TEXT_REPLACED_AT} = $marks[uuid].at,
                metadata.{TEXT_REPLACED_BY} = $marks[uuid].by ?? NONE
            WHERE organization_id = $organization_id
            AND ($marks[uuid] != NONE OR (uuid IN $current
                AND metadata.{TEXT_REPLACED_AT} != NONE AND metadata.{TEXT_REPLACED_AT} < $before))
            RETURN uuid;
            """,
            organization_id=organization_id,
            marks=marks,
            current=list(current),
            before=before.isoformat(),
            **ids,
        )


async def save_raw_memory(
    memory: RawMemory,
    *,
    embedding_provider: EmbeddingProvider | object | None = _RAW_MEMORY_EMBEDDING_AUTO,
    expected_revision: int | None = None,
    superseded_by_memory_id: str | None = None,
    cleared_metadata_keys: Sequence[str] = (),
    correction_due_at: datetime | None = None,
    source_observations: Sequence[RawMemory] = (),
    publication_operation_id: str | None = None,
    validation_promotion: ValidatedPromotion | None = None,
    validation_derivation: dict[str, object] | None = None,
) -> RawMemory:
    from sibyl_core.services.procedure_artifact import publication_build_receipt_json
    from sibyl_core.services.validation_promotion import VALIDATION_PROMOTION_GUARD
    from sibyl_core.tasks._evidence_json import canonical

    validation_guard, validation_params = "", {}
    if validation_promotion is not None:
        if (memory.organization_id, memory.principal_id, memory.id) != (
            validation_promotion.organization_id,
            validation_promotion.principal_id,
            validation_promotion.candidate_id,
        ):
            raise ValueError("Validation promotion owner differs")
        validation_guard, validation_params = await validation_promotion.current_guard()

    if expected_revision is not None and expected_revision < 1:
        raise ValueError("expected_revision must be at least 1")
    if (
        source_observations or publication_operation_id or validation_promotion
    ) and expected_revision is None:
        raise ValueError("source-observed publication requires a revision fence")
    if any(source.organization_id != memory.organization_id for source in source_observations):
        raise ValueError("source observations must belong to the publication organization")
    async with content_client.surreal_content_client() as client:
        existing_record = await content_client.select_one(
            client,
            "SELECT * FROM raw_captures "
            "WHERE organization_id = $organization_id AND uuid = $uuid LIMIT 1;",
            organization_id=memory.organization_id,
            uuid=memory.id,
        )
        if memory.memory_scope is MemoryScope.SHARED and (
            existing_record is None or existing_record.get("memory_scope") != "shared"
        ):
            raise ValueError("shared memory scope is retired; use a verified team scope")
        existing = models.raw_memory_from_record(existing_record) if existing_record else None
        memory = await _raw_memory_prepared_for_save(
            memory,
            existing=existing,
            embedding_provider=embedding_provider,
        )
        if existing_record is None:
            if expected_revision is not None:
                raise RevisionConflictError(memory.id, expected_revision, 0)
            if superseded_by_memory_id is not None:
                raise ValueError("supersession requires an existing raw memory")
            record = await content_client.replace_record(
                client,
                "raw_captures",
                uuid=memory.id,
                record=models.raw_memory_record(memory),
            )
        else:
            memory = _with_projection_stamp(memory, existing_record)
            kept = _kept_by_a_save(memory, existing, fenced=expected_revision is not None)
            update_record = without_bookkeeping(models.raw_memory_record(memory), kept)
            update_record.pop("revision", None)
            # The save merges into the stored metadata, so a key the caller only
            # left out would stay; an explicit none is what removes it.
            update_record["metadata"] = {
                **dict.fromkeys(cleared_metadata_keys),
                **without_bookkeeping(models.coerce_dict(update_record["metadata"]), kept),
            }
            reviewed = existing is not None and memory.review_state != existing.review_state
            if reviewed and existing.metadata.get("correction_history"):
                # Rows made from it hold what recall said of the memory before.
                correction_due_at = correction_due_at or models.utcnow()
            if correction_due_at is not None:
                update_record[CORRECTION_DUE_AT] = correction_due_at
            supersession = None
            if superseded_by_memory_id is not None:
                edge_uuid = lineage.lineage_edge_id(
                    "supersedes",
                    memory.organization_id,
                    superseded_by_memory_id,
                    memory.id,
                )
                supersession = {
                    "uuid": edge_uuid,
                    "edge_ref": lineage.lineage_record_ref("supersedes", edge_uuid),
                    "raw_memory_id": superseded_by_memory_id,
                    "superseded_raw_memory_id": memory.id,
                    "organization_id": memory.organization_id,
                    "created_at": models.utcnow(),
                }
            observed_ids = list(dict.fromkeys(source.id for source in source_observations))
            observed_rows, observed_clumps = clumped(
                f"SELECT {EDITED_CAPTURE_FIELDS} FROM raw_captures WHERE uuid IN $observed_ids",
                "observed_ids",
                observed_ids,
            )
            # One atomic statement preserves the actual guard error instead
            # of an earlier statement's transaction-aborted sentinel.
            try:
                rows = await content_client.select_many_raw(
                    client,
                    """
                        RETURN {
                        __VALIDATION_SOURCE_GUARD__
                        __VALIDATION_PROMOTION_GUARD__
                        __PUBLICATION_ADMISSION_GUARD__
                        LET $observed_rows = __OBSERVED_ROWS__;
                        FOR $source IN $source_observations {
                            LET $observed = $observed_rows[WHERE uuid = $source.uuid
                                AND organization_id = $organization_id][0];
                            IF $observed = NONE OR $observed.deleted_at != NONE
                                OR $observed.revision != $source.revision
                                OR $observed.raw_content != $source.raw_content
                                OR $observed.title != $source.title
                                OR $observed.principal_id != $source.principal_id
                                OR $observed.memory_scope != $source.memory_scope
                                OR $observed.scope_key != $source.scope_key
                                OR $observed.review_state != $source.review_state
                                OR ($observed.metadata != $source.metadata
                                    AND $observed.metadata != $source.legacy_metadata) {
                                THROW 'publication_source_observation_changed';
                            };
                        };
                        -- A ledger row is read by the record key its writer gives it.
                        LET $source_states_to_fence = SELECT * FROM $observed_identities.map(|$identity|
                            type::record(string::concat('source_states:',
                                crypto::sha256(type::string($identity)))));
                        IF array::len($source_states_to_fence) != array::len($observed_identities) {
                            THROW 'publication_source_observation_changed';
                        };
                        __SOURCE_STATE_WRITE_WITNESS__
                        LET $legacy_scope = (SELECT VALUE memory_scope FROM raw_captures
                            WHERE organization_id = $organization_id AND uuid = $uuid LIMIT 1)[0];
                        IF $record.memory_scope = 'shared' AND $legacy_scope != 'shared' {
                            THROW 'shared memory scope is retired; use a verified team scope';
                        };
                        LET $current = (SELECT revision FROM raw_captures
                            WHERE organization_id = $organization_id AND uuid = $uuid LIMIT 1)[0];
                        LET $next = object::from_entries(array::concat(
                            object::entries($record), [['revision', $current.revision + 1]]));
                        -- The row is found by uuid alone: given the organization too,
                        -- the server plans the UPDATE through an organization index
                        -- and walks every capture the organization has.
                        LET $saved = (
                            UPDATE (SELECT VALUE id FROM raw_captures WHERE uuid = $uuid) MERGE $next
                            WHERE organization_id = $organization_id
                                AND ($expected_revision = NONE OR revision = $expected_revision)
                            RETURN AFTER
                        );
                        IF $publication_operation_id != NONE AND array::len($saved) > 0 {
                            LET $ledger = (SELECT * FROM eval_consolidations WHERE uuid = $publication_operation_id
                                AND organization_id = $organization_id LIMIT 1)[0];
                            IF $ledger.promoted_entity_id != NONE
                                AND $ledger.promoted_entity_id != $record.metadata.promoted_entity_id {
                                THROW 'publication_source_observation_changed';
                            };
                            UPDATE (SELECT VALUE id FROM eval_consolidations
                                    WHERE uuid = $publication_operation_id)
                                SET promoted_entity_id = $record.metadata.promoted_entity_id
                                WHERE organization_id = $organization_id;
                        };
                        IF $supersession != NONE AND array::len($saved) > 0 {
                            LET $replacement = (
                                SELECT id, source_id FROM raw_captures
                                WHERE organization_id = $organization_id
                                    AND uuid = $supersession.raw_memory_id
                                LIMIT 1
                            )[0];
                            LET $superseded = (
                                SELECT VALUE id FROM raw_captures
                                WHERE organization_id = $organization_id
                                    AND uuid = $supersession.superseded_raw_memory_id
                                LIMIT 1
                            )[0];
                            IF $replacement = NONE OR $superseded = NONE {
                                THROW "supersession_reference_missing";
                            };
                            LET $replacement_id = $replacement.id;
                            LET $edge = type::record($supersession.edge_ref);
                            LET $existing_edge = (SELECT VALUE id FROM $edge)[0];
                            IF $existing_edge = NONE {
                                RELATE $replacement_id->$edge->$superseded CONTENT {
                                    uuid: $supersession.uuid,
                                    organization_id: $organization_id,
                                    raw_memory_id: $supersession.raw_memory_id,
                                    superseded_raw_memory_id: $supersession.superseded_raw_memory_id,
                                    source_id: $replacement.source_id,
                                    created_at: $supersession.created_at
                                };
                            };
                        };
                        RETURN $saved;
                        };
                    """.replace("__PUBLICATION_ADMISSION_GUARD__", PUBLICATION_ADMISSION_GUARD)
                    .replace("__OBSERVED_ROWS__", observed_rows)
                    .replace("__SOURCE_STATE_WRITE_WITNESS__", SOURCE_STATE_WRITE_WITNESS)
                    .replace("__VALIDATION_SOURCE_GUARD__", validation_guard)
                    .replace("__VALIDATION_PROMOTION_GUARD__", VALIDATION_PROMOTION_GUARD),
                    **validation_params,
                    validation_binding=validation_promotion.binding.model_dump()
                    if validation_promotion
                    else None,
                    validation_binding_json=canonical(validation_promotion.binding.model_dump())
                    if validation_promotion
                    else None,
                    validation_principal=memory.principal_id,
                    validation_entity_id=memory.metadata.get("promoted_entity_id")
                    if validation_promotion
                    else None,
                    validation_derivation={
                        **validation_derivation,
                        "validation_entity_id": memory.metadata.get("promoted_entity_id"),
                        "validation_binding_json": canonical(
                            validation_promotion.binding.model_dump()
                        ),
                    }
                    if validation_derivation and validation_promotion
                    else None,
                    organization_id=memory.organization_id,
                    publication_operation_id=publication_operation_id
                    or (
                        memory.metadata.get(EVAL_CONSOLIDATION_METADATA_KEY)
                        if source_observations
                        else None
                    ),
                    publication_principal_id=memory.principal_id,
                    publication_build_receipt_json=(
                        publication_build_receipt_json(memory)
                        if publication_operation_id or source_observations
                        else None
                    ),
                    uuid=memory.id,
                    expected_revision=expected_revision,
                    record=update_record,
                    supersession=supersession,
                    **observed_clumps,
                    observed_identities=[
                        [memory.organization_id, "raw_capture", identity]
                        for identity in observed_ids
                    ],
                    source_observations=[
                        _observed_source(source) for source in source_observations
                    ],
                )
            except Exception as exc:
                if "publication_source_observation_changed" in str(exc):
                    raise SourceObservationConflictError(
                        "publication source changed before commit"
                    ) from exc
                raise
            if not rows and expected_revision is not None:
                current = await content_client.select_one(
                    client,
                    "SELECT revision FROM raw_captures "
                    "WHERE organization_id = $organization_id AND uuid = $uuid LIMIT 1;",
                    organization_id=memory.organization_id,
                    uuid=memory.id,
                )
                actual_revision = max(models.coerce_int((current or {}).get("revision")), 0)
                raise RevisionConflictError(
                    memory.id,
                    expected_revision,
                    actual_revision,
                )
            if not rows:
                raise RuntimeError(f"failed to persist raw_captures record {memory.id}")
            record = rows[0]
    return models.raw_memory_from_record(record)
