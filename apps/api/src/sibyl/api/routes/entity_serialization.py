"""Canonical serialization ownership for entity routes."""

from collections.abc import Mapping
from datetime import datetime
from typing import Any

import structlog
from fastapi import HTTPException

from sibyl.api.errors import unprocessable_entity
from sibyl.api.routes.memory_serialization import (
    lifecycle_redacts_content,
    withheld_memory_metadata,
)
from sibyl.api.schemas import (
    EntityCreate,
    EntityResponse,
    RawCaptureResponse,
    RawCaptureSummary,
)
from sibyl.persistence.content_common import RawCaptureRecord
from sibyl_core.auth.memory_policy import (
    MEMORY_PROVENANCE_METADATA_KEYS,
    MEMORY_RESULT_METADATA_KEYS,
    PROJECT_ADDRESSED_TYPES,
    memory_row_names_audience,
    stamp_memory_scope_metadata,
)
from sibyl_core.embeddings.provenance import EMBEDDING_STAMP_KEY
from sibyl_core.memory_pipeline.retrieval_keys import normalize_retrieval_keys
from sibyl_core.memory_pipeline.source_lifecycle import public_memory_metadata
from sibyl_core.memory_pipeline.spans import AGENT_ATOMIC_METADATA_KEY
from sibyl_core.memory_pipeline.structure import strip_structure_metadata
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.services.bookkeeping import requested_metadata
from sibyl_core.services.graph_write_authority import stored_description
from sibyl_core.tools.add import stored_scope
from sibyl_core.tools.helpers import _generate_id, unnamed_fields

log = structlog.get_logger()

BULK_UNSUPPORTED_TYPES = frozenset(
    {EntityType.DOCUMENT, EntityType.EPIC, EntityType.PROJECT, EntityType.TASK}
)
_RAW_CAPTURE_METADATA_DENYLIST = MEMORY_PROVENANCE_METADATA_KEYS | frozenset(
    {
        *MEMORY_RESULT_METADATA_KEYS,
        "principal_id",
        "memory_scope",
        "scope_key",
        "agent_id",
        "project_id",
        "review_state",
        "source_id",
        "raw_source_id",
        EMBEDDING_STAMP_KEY,
    }
)
_RAW_CAPTURE_REVIEW_STATES = frozenset({"pending", "deferred", "promoted", "archived"})


def sanitize_raw_capture_metadata(metadata: dict[str, object]) -> dict[str, object]:
    """Keep capture ownership and evidence provenance under server control."""
    return {
        key: value for key, value in metadata.items() if key not in _RAW_CAPTURE_METADATA_DENYLIST
    }


def written_memory_scope(metadata: Mapping[str, Any] | None, *, entity_type: EntityType) -> Any:
    """The scope a new row gets: the one it names, or private when it names no audience.

    A row in a project needs no scope, because the project is its audience, and
    neither does work, which always has one.
    """
    if entity_type in PROJECT_ADDRESSED_TYPES or memory_row_names_audience(metadata):
        return (metadata or {}).get("memory_scope")
    return MemoryScope.PRIVATE


def keep_scope(
    metadata: Mapping[str, Any] | None, row: Entity, scope_key: str | None
) -> tuple[dict[str, Any], str | None]:
    """The metadata and scope key of a save that names no scope, onto the row it edits.

    Both come back as they were when the row names none, because its project
    or its writer is its audience then, as it is for a new row.
    """
    scope, key = stored_scope(row)
    if scope is None:
        return dict(metadata or {}), scope_key
    return {**(metadata or {}), "memory_scope": scope, "scope_key": key}, key


def scoped_graph_metadata(
    metadata: dict[str, Any] | None,
    *,
    entity_type: EntityType,
    principal_id: str | None,
    authorized_scope_key: str | None,
) -> dict[str, Any]:
    """Stamp a write's scope metadata from the authenticated request context.

    The scope key is the one the route authorized for the declared scope (see
    ``entity_policy.authorized_graph_scope_key``), never the payload's, so a
    write cannot address a row at an audience its writer was not admitted to.
    """
    return stamp_memory_scope_metadata(
        metadata,
        memory_scope=written_memory_scope(metadata, entity_type=entity_type),
        scope_key=authorized_scope_key,
        principal_id=principal_id,
    )


def normalized_raw_capture_review_state(value: object) -> str:
    state = str(value or "pending").strip().lower()
    return state if state in _RAW_CAPTURE_REVIEW_STATES else "pending"


def _raw_capture_review_state(capture: RawCaptureRecord) -> str:
    return normalized_raw_capture_review_state(capture.review_state)


def _raw_capture_project_id(capture: RawCaptureRecord) -> str | None:
    if capture.project_id:
        return capture.project_id
    value = capture.metadata.get("project_id")
    return str(value) if value else None


def serialize_raw_capture_summary(capture: RawCaptureRecord) -> RawCaptureSummary:
    redacted = lifecycle_redacts_content(capture)
    return RawCaptureSummary(
        id=str(capture.id),
        entity_id=capture.entity_id,
        title="" if redacted else capture.title,
        content_redacted=redacted,
        entity_type=capture.entity_type,
        tags=[] if redacted else list(capture.tags or []),
        metadata=(
            withheld_memory_metadata(capture.metadata)
            if redacted
            else public_memory_metadata(capture.metadata)
        ),
        capture_surface=capture.capture_surface,
        review_state=_raw_capture_review_state(capture),
        memory_scope=capture.memory_scope,
        project_id=_raw_capture_project_id(capture),
        created_by_user_id=str(capture.created_by_user_id) if capture.created_by_user_id else None,
        created_at=capture.created_at,
    )


def serialize_raw_capture(capture: RawCaptureRecord) -> RawCaptureResponse:
    summary = serialize_raw_capture_summary(capture)
    return RawCaptureResponse(
        **summary.model_dump(),
        raw_content="" if summary.content_redacted else capture.raw_content,
    )


def bulk_create_metadata(
    entity: EntityCreate,
    *,
    group_id: str,
    now: datetime,
    principal_id: str | None,
    authorized_scope_key: str | None,
) -> dict[str, Any]:
    request_metadata = requested_metadata(strip_structure_metadata(entity.metadata))
    metadata: dict[str, Any] = {
        "category": entity.category,
        "languages": entity.languages or [],
        "tags": entity.tags or [],
        "added_at": now.isoformat(),
        "organization_id": group_id,
        **scoped_graph_metadata(
            request_metadata,
            entity_type=entity.entity_type,
            principal_id=principal_id,
            authorized_scope_key=authorized_scope_key,
        ),
    }
    # The bulk path builds its Entity rows directly rather than through add(),
    # so it has to normalize the declaration itself or the field would be
    # accepted on the wire and silently dropped before the row is written.
    declared_keys, _match_forms = normalize_retrieval_keys(entity.retrieval_keys)
    if entity.retrieval_keys is not None:
        metadata["retrieval_keys"] = declared_keys
    else:
        metadata.pop("retrieval_keys", None)
    return metadata


def if_sent(entity: EntityCreate, field: str) -> Any:
    """A field's value, or None when the request left it out and it has its default."""
    return getattr(entity, field) if field in entity.model_fields_set else None


def reject_unsupported_bulk_entry(entity: EntityCreate) -> None:
    """Fault a batch entry the direct-write path cannot honor.

    All three structure fields are refused rather than accepted and ignored. This
    path writes rows itself and enqueues ``project_memory_batch``, which extracts
    memory entities and never mints passages, so there is no cutter here to honor
    a declared plan and nothing searchable to rehearse a probe against. Storing a
    validated plan no cutter reads would be a promise with no keeper.
    """
    if entity.entity_type in BULK_UNSUPPORTED_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"{entity.entity_type.value} entities are not supported by bulk create",
        )
    if not _bulk_content(entity):
        raise HTTPException(status_code=400, detail="Content cannot be empty")
    if not entity.skip_conflicts:
        raise HTTPException(
            status_code=400,
            detail=(
                "bulk create requires skip_conflicts=true; "
                "use POST /entities for conflict detection"
            ),
        )
    declared = [
        name
        for name, sent in (
            ("spans", entity.spans is not None),
            ("atomic", entity.atomic),
            ("probes", bool(entity.probes)),
        )
        if sent
    ]
    if declared:
        raise unprocessable_entity(
            f"{', '.join(declared)} not supported on bulk create; "
            "write the memory through POST /entities",
            field=declared[0],
        )


def _bulk_content(entity: EntityCreate) -> str:
    """The text of a new row. A save that names none leaves a stored one its own."""
    return (entity.content or entity.description or entity.name).strip()


def entity_from_bulk_create(
    entity: EntityCreate,
    *,
    group_id: str,
    now: datetime,
    authorized_scope_key: str | None,
    principal_id: str | None = None,
) -> Entity:
    content = _bulk_content(entity)
    metadata = bulk_create_metadata(
        entity,
        group_id=group_id,
        now=now,
        principal_id=principal_id,
        authorized_scope_key=authorized_scope_key,
    )
    return Entity(
        id=_generate_id(entity.entity_type.value, *bulk_identity_parts(entity, metadata)),
        entity_type=entity.entity_type,
        name=entity.name,
        description=stored_description(entity.entity_type.value, content, entity.description),
        content=content,
        organization_id=group_id,
        # Bulk refuses a declared structure, but takes one back.
        metadata=metadata
        | ({AGENT_ATOMIC_METADATA_KEY: False} if if_sent(entity, "atomic") is False else {}),
        unnamed=unnamed_fields(
            entity.metadata,
            scope_named=(entity.metadata or {}).get("memory_scope") is not None,
            content=entity.content,
            description=entity.description.strip(),
            category=entity.category,
            languages=if_sent(entity, "languages"),
            tags=if_sent(entity, "tags"),
        ),
        created_by=principal_id,
        created_at=now,
        updated_at=now,
    )


def bulk_identity_parts(entity: EntityCreate, metadata: Mapping[str, Any]) -> list[str]:
    """What a bulk row's plain id hashes: its project when it has one, name, category."""
    identity_parts = [entity.name, entity.category or "general"]
    project_id = str(metadata.get("project_id") or "").strip()
    if project_id:
        identity_parts.insert(0, project_id)
    return identity_parts


def entity_response_from_bulk_create(
    entity: EntityCreate,
    *,
    stored: Entity,
    group_id: str,
    now: datetime,
    authorized_scope_key: str | None,
    principal_id: str | None = None,
) -> EntityResponse:
    """Repeat an entry as it was sent, with the text, place, readers and age that are stored."""
    sent, authorized_scope_key = keep_scope(entity.metadata, stored, authorized_scope_key)
    metadata = bulk_create_metadata(
        entity.model_copy(update={"metadata": sent}),
        group_id=group_id,
        now=now,
        principal_id=principal_id,
        authorized_scope_key=authorized_scope_key,
    )
    return EntityResponse(
        id=stored.id,
        entity_type=entity.entity_type,
        name=entity.name,
        description=stored.description,
        content=stored.content,
        category=entity.category,
        languages=entity.languages or [],
        tags=entity.tags or [],
        metadata=metadata,
        source_file=None,
        created_at=stored.created_at,
        updated_at=now,
        left_out=stored.left_out or None,
    )
