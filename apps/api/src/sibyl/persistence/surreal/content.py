"""Surreal-backed content query helpers."""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator, Collection, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from itertools import batched
from typing import Protocol, cast
from uuid import UUID, uuid4

import structlog

from sibyl import config as config_module
from sibyl.persistence.content_common import (
    ApiIdempotencyRecord,
    ContentConflictError,
    CrawledDocumentRecord as CrawledDocument,
    CrawlSourceRecord as CrawlSource,
    CrawlStats,
    DocumentChunkRecord as DocumentChunk,
    DocumentEntityRecord,
    LinkGraphSourceStatusData,
    LinkGraphStatusData,
    RawCaptureRecord,
    SourceAlreadyExistsError,
)
from sibyl.persistence.surreal.pool import warm_shared_pool
from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.fulltext import build_fulltext_query
from sibyl_core.backends.surreal.knn import knn_search_effort
from sibyl_core.backends.surreal.records import (
    coerce_datetime as _coerce_datetime,
    coerce_uuid as _coerce_uuid,
    normalize_records as _normalize_records,
    query_error as _query_error,
    raise_on_error as _raise_on_error,
    utcnow as _utcnow,
)
from sibyl_core.embeddings.provenance import vector_space_predicate
from sibyl_core.memory_pipeline.quality import (
    expand_memory_quality_storage_metadata,
    normalize_memory_quality_metadata,
)
from sibyl_core.models import ChunkType, CrawlStatus, SourceType
from sibyl_core.models.reflection import (
    MemoryLifecycle,
    MemoryLifecycleState,
    memory_lifecycle_from_metadata,
    with_memory_lifecycle_metadata,
)
from sibyl_core.services.content_client import ID_LOOKUP_BATCH_SIZE
from sibyl_core.services.content_documents import invalidate_document_chunk_counts
from sibyl_core.services.content_raw_persistence import texts_taken_back
from sibyl_core.services.embedding_lane_readiness import chunk_vector_lane_readiness
from sibyl_core.utils.query import query_tokens

log = structlog.get_logger()

# `uuid INSIDE` lists are index-served only up to the 3.x planner's union cap;
# longer lists plan as a table scan. The cap lives beside the core batch helper.
_DEFAULT_BATCH_SIZE = ID_LOOKUP_BATCH_SIZE
_ACCOUNTS_TOGETHER = 50
_UPSERT_RECORD = {
    "crawl_sources": (
        "UPSERT crawl_sources CONTENT $record "
        "WHERE uuid = $uuid AND organization_id = $organization_id;"
    ),
    "crawled_documents": (
        "UPSERT crawled_documents CONTENT $record "
        "WHERE uuid = $uuid AND organization_id = $organization_id;"
    ),
    "document_chunks": (
        "UPSERT document_chunks CONTENT $record "
        "WHERE uuid = $uuid AND organization_id = $organization_id;"
    ),
    "raw_captures": (
        "UPSERT raw_captures CONTENT $record "
        "WHERE uuid = $uuid AND organization_id = $organization_id;"
    ),
    "api_idempotency_records": (
        "UPSERT api_idempotency_records CONTENT $record "
        "WHERE uuid = $uuid AND organization_id = $organization_id;"
    ),
    "source_imports": (
        "UPSERT source_imports CONTENT $record "
        "WHERE uuid = $uuid AND organization_id = $organization_id;"
    ),
}
_READ_ONLY_DEBUG_TABLES = ("memory_usage_events",)
_CRAWL_SOURCE_FIELDS = (
    "uuid, organization_id, name, url, source_type, description, crawl_depth, "
    "include_patterns, exclude_patterns, respect_robots, crawl_status, "
    "current_job_id, last_crawled_at, last_error, document_count, chunk_count, "
    "total_tokens, tags, categories, favicon_url, created_at, updated_at"
)


def _table_name_length(table: str) -> int:
    return len(table)


_CONTENT_DEBUG_TABLE_NAMES: tuple[str, ...] = tuple(
    sorted((*_UPSERT_RECORD.keys(), *_READ_ONLY_DEBUG_TABLES), key=_table_name_length, reverse=True)
)
_CONTENT_DEBUG_TABLES: frozenset[str] = frozenset(_CONTENT_DEBUG_TABLE_NAMES)
_CONTENT_DEBUG_TABLE_PATTERN = "|".join(re.escape(table) for table in _CONTENT_DEBUG_TABLE_NAMES)
_CONTENT_DEBUG_SELECT_PATTERN = re.compile(
    rf"\A\s*SELECT\b(?P<select>.*?)\bFROM\s+"
    rf"(?P<table>{_CONTENT_DEBUG_TABLE_PATTERN})\b(?P<tail>.*)\Z",
    re.IGNORECASE | re.DOTALL,
)
# GROUP is matched bare because SurrealQL spells aggregates GROUP ALL and
# allows GROUP <field> without BY; matching only GROUP BY swallows those into
# the preceding expression.
_CONTENT_DEBUG_BOUNDARY_PATTERN = re.compile(
    r"\b(?:GROUP|ORDER\s+BY|LIMIT|START|FETCH|TIMEOUT|PARALLEL|EXPLAIN)\b",
    re.IGNORECASE,
)
_CONTENT_DEBUG_WHERE_PATTERN = re.compile(r"\bWHERE\b", re.IGNORECASE)


def _content_debug_query_has_comment(query: str) -> bool:
    index = 0
    length = len(query)

    while index < length:
        char = query[index]
        next_char = query[index + 1] if index + 1 < length else ""

        if char in {"'", '"', "`"}:
            quote = char
            index += 1
            while index < length:
                current = query[index]
                if current == "\\":
                    index += 2
                    continue
                index += 1
                if current == quote:
                    break
            continue

        if char == "/" and next_char == "*":
            return True

        if (char == "-" and next_char == "-") or (char == "/" and next_char == "/"):
            return True

        if char == "#":
            return True

        index += 1

    return False


type SurrealRecord = dict[str, object]


def _is_uniqueness_error(error: str) -> bool:
    lowered = error.lower()
    return "unique" in lowered or "already contains" in lowered


type RagSearchRow = tuple[DocumentChunk, CrawledDocument, str, UUID, float]
type CodeSearchRow = tuple[DocumentChunk, CrawledDocument, UUID, str, float]
type HybridSearchRow = tuple[DocumentChunk, CrawledDocument, str, UUID, float, float]

_DOCUMENT_CHUNK_SELECT = (
    "uuid, organization_id, source_id, document_id, chunk_index, chunk_type, content, context, "
    "token_count, start_char, end_char, heading_path, language, is_complete, has_entities, "
    "entity_ids, created_at, updated_at"
)


class RawExecuteQuery(Protocol):
    async def __call__(self, query: str, **params: object) -> object: ...


@dataclass(slots=True)
class _SharedContentClientState:
    client: SurrealContentClient | None = None


_shared_content_client_state = _SharedContentClientState()
_shared_content_client_lock = asyncio.Lock()


async def check_relational_backend_health() -> dict[str, str | None]:
    return {"status": "disabled", "postgres_version": None, "pgvector_version": None}


def build_surreal_content_client() -> SurrealContentClient:
    """Build a Surreal content client from application settings."""

    return SurrealContentClient(
        url=config_module.settings.resolved_surreal_url,
        username=config_module.settings.surreal_username,
        password=config_module.settings.surreal_password.get_secret_value(),
        token=config_module.settings.surreal_token.get_secret_value(),
        pool_size=config_module.settings.surreal_client_pool_size("content"),
    )


async def get_shared_surreal_content_client() -> SurrealContentClient:
    if _shared_content_client_state.client is not None:
        return _shared_content_client_state.client

    async with _shared_content_client_lock:
        if _shared_content_client_state.client is None:
            client = build_surreal_content_client()
            # Same reasoning as the auth singleton: the handshake belongs on
            # the build, not on whichever request happens to be first.
            await warm_shared_pool(client, client_kind="content")
            _shared_content_client_state.client = client
        return _shared_content_client_state.client


async def close_shared_surreal_content_client() -> None:
    async with _shared_content_client_lock:
        client = _shared_content_client_state.client
        _shared_content_client_state.client = None
        if client is not None:
            await client.close()


@asynccontextmanager
async def surreal_content_client() -> AsyncGenerator[SurrealContentClient]:
    yield await get_shared_surreal_content_client()


def _serialize_value(value: object) -> object:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value
    if hasattr(value, "value"):
        return _serialize_value(value.value)
    if isinstance(value, dict):
        return {str(key): _serialize_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_serialize_value(item) for item in value]
    return value


def _coerce_optional_uuid(value: object | None) -> UUID | None:
    if value is None or value == "":
        return None
    if isinstance(value, UUID):
        return value
    if isinstance(value, str):
        return UUID(value)
    return None


def _coerce_uuid_or_str(value: object | None, *, field_name: str) -> UUID | str:
    text = _coerce_str(value)
    if not text:
        msg = f"Missing UUID/string field {field_name}"
        raise ValueError(msg)
    try:
        return UUID(text)
    except ValueError:
        return text


def _coerce_optional_uuid_or_str(value: object | None) -> UUID | str | None:
    if value is None or value == "":
        return None
    return _coerce_uuid_or_str(value, field_name="record")


def _coerce_str(value: object | None, *, default: str = "") -> str:
    return str(value) if value is not None else default


def _coerce_optional_str(value: object | None) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text or None


def _coerce_int(value: object | None, *, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value:
        try:
            return int(value)
        except ValueError:
            return default
    return default


def _coerce_bool(value: object | None, *, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "on"}:
            return True
        if lowered in {"false", "0", "no", "off", ""}:
            return False
    return default


def _coerce_float(value: object | None, *, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return float(value)
        except ValueError:
            return default
    return default


def _coerce_str_list(value: object | None) -> list[str]:
    if isinstance(value, list | tuple):
        return [str(item) for item in value if item is not None]
    return []


def _coerce_float_list(value: object | None) -> list[float] | None:
    if not isinstance(value, list | tuple):
        return None
    out: list[float] = []
    for item in value:
        if isinstance(item, bool):
            out.append(float(item))
            continue
        if isinstance(item, int | float):
            out.append(float(item))
            continue
        if isinstance(item, str) and item:
            try:
                out.append(float(item))
            except ValueError:
                return None
            continue
        return None
    return out


def _coerce_optional_dict(value: object | None) -> dict[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    return {str(key): item for key, item in value.items()}


def _coerce_dict(value: object | None) -> dict[str, object]:
    if isinstance(value, dict):
        return {str(key): item for key, item in value.items()}
    return {}


def _coerce_source_type(value: object | None) -> SourceType:
    try:
        return SourceType(_coerce_str(value, default=SourceType.WEBSITE.value))
    except ValueError:
        return SourceType.WEBSITE


def _coerce_crawl_status(value: object | None) -> CrawlStatus:
    try:
        return CrawlStatus(_coerce_str(value, default=CrawlStatus.PENDING.value))
    except ValueError:
        return CrawlStatus.PENDING


def _coerce_chunk_type(value: object | None) -> ChunkType:
    try:
        return ChunkType(_coerce_str(value, default=ChunkType.TEXT.value))
    except ValueError:
        return ChunkType.TEXT


def _sort_key(dt: datetime | None) -> tuple[int, str]:
    return (0 if dt is None else 1, dt.isoformat() if dt is not None else "")


def _source_record(source: CrawlSource) -> SurrealRecord:
    return {
        "uuid": str(source.id),
        "organization_id": str(source.organization_id),
        "name": source.name,
        "url": source.url,
        "source_type": _serialize_value(source.source_type),
        "description": source.description,
        "crawl_depth": source.crawl_depth,
        "include_patterns": list(source.include_patterns or []),
        "exclude_patterns": list(source.exclude_patterns or []),
        "respect_robots": source.respect_robots,
        "crawl_status": _serialize_value(source.crawl_status),
        "current_job_id": source.current_job_id,
        "last_crawled_at": source.last_crawled_at,
        "last_error": source.last_error,
        "document_count": source.document_count,
        "chunk_count": source.chunk_count,
        "total_tokens": source.total_tokens,
        "tags": list(source.tags or []),
        "categories": list(source.categories or []),
        "favicon_url": source.favicon_url,
        "created_at": source.created_at,
        "updated_at": source.updated_at,
    }


def _source_from_record(record: Mapping[str, object]) -> CrawlSource:
    now = datetime.now(UTC).replace(tzinfo=None)
    return CrawlSource(
        id=_coerce_uuid(record.get("uuid"), field_name="crawl_sources.uuid"),
        organization_id=_coerce_uuid(
            record.get("organization_id"),
            field_name="crawl_sources.organization_id",
        ),
        name=_coerce_str(record.get("name")),
        url=_coerce_str(record.get("url")),
        source_type=_coerce_source_type(record.get("source_type")),
        description=_coerce_optional_str(record.get("description")),
        crawl_depth=_coerce_int(record.get("crawl_depth"), default=2),
        include_patterns=_coerce_str_list(record.get("include_patterns")),
        exclude_patterns=_coerce_str_list(record.get("exclude_patterns")),
        respect_robots=_coerce_bool(record.get("respect_robots"), default=True),
        crawl_status=_coerce_crawl_status(record.get("crawl_status")),
        current_job_id=_coerce_optional_str(record.get("current_job_id")),
        last_crawled_at=_coerce_datetime(record.get("last_crawled_at")),
        last_error=_coerce_optional_str(record.get("last_error")),
        document_count=_coerce_int(record.get("document_count")),
        chunk_count=_coerce_int(record.get("chunk_count")),
        total_tokens=_coerce_int(record.get("total_tokens")),
        tags=_coerce_str_list(record.get("tags")),
        categories=_coerce_str_list(record.get("categories")),
        favicon_url=_coerce_optional_str(record.get("favicon_url")),
        created_at=_coerce_datetime(record.get("created_at")) or now,
        updated_at=_coerce_datetime(record.get("updated_at")) or now,
    )


def _document_from_record(record: Mapping[str, object]) -> CrawledDocument:
    now = datetime.now(UTC).replace(tzinfo=None)
    return CrawledDocument(
        id=_coerce_uuid(record.get("uuid"), field_name="crawled_documents.uuid"),
        source_id=_coerce_uuid_or_str(
            record.get("source_id"),
            field_name="crawled_documents.source_id",
        ),
        organization_id=_coerce_optional_uuid(record.get("organization_id")),
        url=_coerce_str(record.get("url")),
        title=_coerce_str(record.get("title")),
        raw_content=_coerce_str(record.get("raw_content")),
        content=_coerce_str(record.get("content")),
        content_hash=_coerce_str(record.get("content_hash")),
        parent_url=_coerce_optional_str(record.get("parent_url")),
        section_path=_coerce_str_list(record.get("section_path")),
        depth=_coerce_int(record.get("depth")),
        language=_coerce_optional_str(record.get("language")),
        word_count=_coerce_int(record.get("word_count")),
        token_count=_coerce_int(record.get("token_count")),
        has_code=_coerce_bool(record.get("has_code")),
        is_index=_coerce_bool(record.get("is_index")),
        headings=_coerce_str_list(record.get("headings")),
        links=_coerce_str_list(record.get("links")),
        code_languages=_coerce_str_list(record.get("code_languages")),
        crawled_at=_coerce_datetime(record.get("crawled_at")) or now,
        http_status=_coerce_int(record.get("http_status")) if record.get("http_status") else None,
        created_at=_coerce_datetime(record.get("created_at")) or now,
        updated_at=_coerce_datetime(record.get("updated_at")) or now,
    )


def _document_record(document: CrawledDocument) -> SurrealRecord:
    return {
        "uuid": str(document.id),
        "organization_id": str(document.organization_id or ""),
        "source_id": str(document.source_id),
        "url": document.url,
        "title": document.title,
        "raw_content": document.raw_content,
        "content": document.content,
        "content_hash": document.content_hash,
        "parent_url": document.parent_url,
        "section_path": list(document.section_path or []),
        "depth": document.depth,
        "language": document.language,
        "word_count": document.word_count,
        "token_count": document.token_count,
        "has_code": document.has_code,
        "is_index": document.is_index,
        "headings": list(document.headings or []),
        "links": list(document.links or []),
        "code_languages": list(document.code_languages or []),
        "crawled_at": document.crawled_at,
        "http_status": document.http_status,
        "created_at": document.created_at,
        "updated_at": document.updated_at,
    }


def _chunk_from_record(record: Mapping[str, object]) -> DocumentChunk:
    now = datetime.now(UTC).replace(tzinfo=None)
    return DocumentChunk(
        id=_coerce_uuid(record.get("uuid"), field_name="document_chunks.uuid"),
        document_id=_coerce_uuid(
            record.get("document_id"), field_name="document_chunks.document_id"
        ),
        organization_id=_coerce_optional_uuid(record.get("organization_id")),
        source_id=_coerce_optional_uuid_or_str(record.get("source_id")),
        chunk_index=_coerce_int(record.get("chunk_index")),
        chunk_type=_coerce_chunk_type(record.get("chunk_type")),
        content=_coerce_str(record.get("content")),
        context=_coerce_optional_str(record.get("context")),
        token_count=_coerce_int(record.get("token_count")),
        start_char=_coerce_int(record.get("start_char")),
        end_char=_coerce_int(record.get("end_char")),
        heading_path=_coerce_str_list(record.get("heading_path")),
        embedding=_coerce_float_list(record.get("embedding")),
        embedding_metadata=_coerce_optional_dict(record.get("embedding_metadata")),
        language=_coerce_optional_str(record.get("language")),
        is_complete=_coerce_bool(record.get("is_complete"), default=True),
        has_entities=_coerce_bool(record.get("has_entities")),
        entity_ids=_coerce_str_list(record.get("entity_ids")),
        snippet=_coerce_optional_str(record.get("snippet")),
        created_at=_coerce_datetime(record.get("created_at")) or now,
        updated_at=_coerce_datetime(record.get("updated_at")) or now,
    )


def _chunk_record(chunk: DocumentChunk) -> SurrealRecord:
    return {
        "uuid": str(chunk.id),
        "organization_id": str(chunk.organization_id or ""),
        "source_id": str(chunk.source_id or ""),
        "document_id": str(chunk.document_id),
        "chunk_index": chunk.chunk_index,
        "chunk_type": _serialize_value(chunk.chunk_type),
        "content": chunk.content,
        "context": chunk.context,
        "token_count": chunk.token_count,
        "start_char": chunk.start_char,
        "end_char": chunk.end_char,
        "heading_path": list(chunk.heading_path or []),
        "embedding": _serialize_value(chunk.embedding),
        "embedding_metadata": (
            dict(chunk.embedding_metadata) if chunk.embedding_metadata else None
        ),
        "language": chunk.language,
        "is_complete": chunk.is_complete,
        "has_entities": chunk.has_entities,
        "entity_ids": list(chunk.entity_ids or []),
        "created_at": chunk.created_at,
        "updated_at": chunk.updated_at,
    }


def _raw_capture_from_record(record: Mapping[str, object]) -> RawCaptureRecord:
    now = datetime.now(UTC).replace(tzinfo=None)
    metadata = normalize_memory_quality_metadata(
        _coerce_dict(record.get("metadata") or record.get("metadata_"))
    )
    created_by_user_id = _coerce_optional_uuid(record.get("created_by_user_id"))
    return RawCaptureRecord(
        id=_coerce_uuid(record.get("uuid"), field_name="raw_captures.uuid"),
        organization_id=_coerce_uuid(
            record.get("organization_id"),
            field_name="raw_captures.organization_id",
        ),
        source_id=_coerce_str(
            record.get("source_id") or metadata.get("raw_source_id") or metadata.get("source_id")
        ),
        principal_id=_coerce_str(
            record.get("principal_id")
            or metadata.get("principal_id")
            or (str(created_by_user_id) if created_by_user_id else "")
        ),
        memory_scope=_coerce_str(
            record.get("memory_scope") or metadata.get("memory_scope"), default="private"
        ),
        scope_key=_coerce_optional_str(record.get("scope_key"))
        or _coerce_optional_str(metadata.get("scope_key")),
        agent_id=_coerce_optional_str(record.get("agent_id"))
        or _coerce_optional_str(metadata.get("agent_id")),
        project_id=_coerce_optional_str(record.get("project_id"))
        or _coerce_optional_str(metadata.get("project_id")),
        review_state=_coerce_str(
            record.get("review_state") or metadata.get("review_state"), default="pending"
        ),
        entity_id=_coerce_optional_str(record.get("entity_id")),
        title=_coerce_str(record.get("title")),
        raw_content=_coerce_str(record.get("raw_content")),
        entity_type=_coerce_str(record.get("entity_type")),
        tags=_coerce_str_list(record.get("tags")),
        embedding=_coerce_float_list(record.get("embedding")),
        metadata=metadata,
        provenance=_coerce_dict(record.get("provenance") or metadata.get("provenance")),
        capture_surface=_coerce_optional_str(record.get("capture_surface")),
        created_by_user_id=created_by_user_id,
        captured_at=_coerce_datetime(record.get("captured_at"))
        or _coerce_datetime(record.get("created_at"))
        or now,
        deleted_at=_coerce_datetime(record.get("deleted_at")),
        purge_after=_coerce_datetime(record.get("purge_after")),
        created_at=_coerce_datetime(record.get("created_at")) or now,
    )


async def _raw_captures_from_rows(
    organization_id: UUID, rows: list[SurrealRecord]
) -> list[RawCaptureRecord]:
    captures = [_raw_capture_from_record(row) for row in rows]
    gone = await texts_taken_back(
        str(organization_id), {str(capture.id): capture.metadata for capture in captures}
    )
    return [replace(capture, taken_back=str(capture.id) in gone) for capture in captures]


def _raw_capture_record(capture: RawCaptureRecord) -> SurrealRecord:
    metadata = expand_memory_quality_storage_metadata(capture.metadata or {})
    created_by_user_id = str(capture.created_by_user_id) if capture.created_by_user_id else ""
    source_id = capture.source_id or str(
        metadata.get("raw_source_id") or metadata.get("source_id") or ""
    )
    principal_id = capture.principal_id or str(metadata.get("principal_id") or created_by_user_id)
    memory_scope = capture.memory_scope or str(metadata.get("memory_scope") or "private")
    review_state = capture.review_state or str(metadata.get("review_state") or "pending")
    return {
        "uuid": str(capture.id),
        "organization_id": str(capture.organization_id),
        "source_id": source_id,
        "principal_id": principal_id,
        "memory_scope": memory_scope,
        "scope_key": capture.scope_key
        if capture.scope_key is not None
        else metadata.get("scope_key"),
        "agent_id": capture.agent_id if capture.agent_id is not None else metadata.get("agent_id"),
        "project_id": capture.project_id
        if capture.project_id is not None
        else metadata.get("project_id"),
        "review_state": review_state,
        "entity_id": capture.entity_id,
        "title": capture.title,
        "raw_content": capture.raw_content,
        "entity_type": capture.entity_type,
        "tags": list(capture.tags or []),
        "embedding": _serialize_value(capture.embedding),
        "metadata": metadata,
        "provenance": dict(
            capture.provenance or cast("Mapping[str, object]", metadata.get("provenance") or {})
        ),
        "capture_surface": capture.capture_surface,
        "created_by_user_id": created_by_user_id or None,
        "captured_at": capture.captured_at,
        "deleted_at": capture.deleted_at,
        "purge_after": capture.purge_after,
        "created_at": capture.created_at,
    }


def _api_idempotency_from_record(record: Mapping[str, object]) -> ApiIdempotencyRecord:
    now = datetime.now(UTC).replace(tzinfo=None)
    return ApiIdempotencyRecord(
        id=_coerce_uuid(record.get("uuid"), field_name="api_idempotency_records.uuid"),
        organization_id=_coerce_uuid(
            record.get("organization_id"),
            field_name="api_idempotency_records.organization_id",
        ),
        principal_id=_coerce_str(record.get("principal_id")),
        idempotency_key=_coerce_str(record.get("idempotency_key")),
        method=_coerce_str(record.get("method")),
        path=_coerce_str(record.get("path")),
        request_hash=_coerce_str(record.get("request_hash")),
        response_status_code=_coerce_int(record.get("response_status_code")),
        response_body=_coerce_dict(record.get("response_body")),
        created_at=_coerce_datetime(record.get("created_at")) or now,
    )


def _api_idempotency_record(record: ApiIdempotencyRecord) -> SurrealRecord:
    return {
        "uuid": str(record.id),
        "organization_id": str(record.organization_id),
        "principal_id": record.principal_id,
        "idempotency_key": record.idempotency_key,
        "method": record.method,
        "path": record.path,
        "request_hash": record.request_hash,
        "response_status_code": record.response_status_code,
        "response_body": dict(record.response_body),
        "created_at": record.created_at,
    }


def _rrf_score(rank: int, *, k: float = 60.0) -> float:
    return 1.0 / (k + rank)


def _combined_hybrid_score(vector_rank: int | None, lexical_rank: int | None) -> float:
    score = 0.0
    if vector_rank is not None:
        score += _rrf_score(vector_rank)
    if lexical_rank is not None:
        score += _rrf_score(lexical_rank)
    return score


_CONTENT_KNN_EF_FLOOR = 40


def _search_candidate_limit(limit: int) -> int:
    return min(max(limit * 5, limit, 1), 100)


def _chunk_space_clause(
    embedding_metadata: Mapping[str, object] | None,
    *,
    admit_unstamped: bool = False,
) -> tuple[str, dict[str, object]]:
    """Keep a query's vector lane to chunks embedded in the query's space.

    Chunks awaiting the embedding sweep after a model change still carry the
    old model's vector; they drop out of the vector lane, not the lexical one.
    The clause goes inside the HNSW bracket, beside the scope filters: applied
    after the read, nearer old-model chunks would fill the candidate pool and
    leave the lane empty until the sweep finished. The source filter beside it
    is spelled ``$source_ids CONTAINS source_id``, because the embedded engine
    drops every row for an INSIDE predicate inside the bracket. Unstamped chunks
    count as the query's model while their plane adopts them (see
    ``embedding_lane_readiness``).
    """
    if embedding_metadata is None:
        return "", {}
    predicate = vector_space_predicate(
        "embedding_metadata", "embedding_metadata", admit_unstamped=admit_unstamped
    )
    return f"AND {predicate} ", {"embedding_metadata": dict(embedding_metadata)}


def _code_chunk_clause(language: str | None) -> tuple[str, dict[str, object]]:
    if not language:
        return " AND chunk_type = 'code' ", {}
    return (
        " AND chunk_type = 'code' AND string::lowercase(language ?? '') = $language ",
        {"language": language.lower()},
    )


def _value_batches(
    values: Iterable[str], *, batch_size: int = _DEFAULT_BATCH_SIZE
) -> list[list[str]]:
    batch: list[str] = []
    batches: list[list[str]] = []
    for value in values:
        batch.append(value)
        if len(batch) >= batch_size:
            batches.append(batch)
            batch = []
    if batch:
        batches.append(batch)
    return batches


def _where_equals(field: str, values: Sequence[str], *, prefix: str) -> tuple[str, dict[str, str]]:
    clauses: list[str] = []
    params: dict[str, str] = {}
    for index, value in enumerate(values):
        key = f"{prefix}_{index}"
        clauses.append(f"{field} = ${key}")
        params[key] = value
    return " OR ".join(clauses), params


async def _select_many(
    client: SurrealContentClient, query: str, **params: object
) -> list[SurrealRecord]:
    result = await client.execute_query(query, **params)
    error = _query_error(result)
    if error is not None:
        raise RuntimeError(error)
    return _normalize_records(result)


def _normalize_raw_statement_records(
    result: object, *, statement_index: int
) -> list[SurrealRecord]:
    if isinstance(result, dict):
        payload = {str(key): value for key, value in result.items()}
        statements = payload.get("result")
        if (
            "status" not in payload
            and isinstance(statements, list)
            and statements
            and all(isinstance(statement, dict) for statement in statements)
        ):
            return _normalize_records(statements[statement_index])
    return _normalize_records(result)


async def _select_many_raw(
    client: SurrealContentClient,
    query: str,
    **params: object,
) -> list[SurrealRecord]:
    execute_query_raw = getattr(client, "execute_query_raw", None)
    if callable(execute_query_raw):
        result = await cast("RawExecuteQuery", execute_query_raw)(query, **params)
    else:
        result = await client.execute_query(query, **params)
    error = _query_error(result)
    if error is not None:
        raise RuntimeError(error)
    return _normalize_raw_statement_records(result, statement_index=-1)


async def _execute_raw_transaction(
    client: SurrealContentClient, query: str, **params: object
) -> None:
    execute_query_raw = getattr(client, "execute_query_raw", None)
    if callable(execute_query_raw):
        result = await cast("RawExecuteQuery", execute_query_raw)(query, **params)
    else:
        result = await client.execute_query(query, **params)
    _raise_on_error(result, query=query)


async def _select_one(
    client: SurrealContentClient, query: str, **params: object
) -> SurrealRecord | None:
    rows = await _select_many(client, query, **params)
    return rows[0] if rows else None


def _scope_content_debug_query(query: str) -> str:
    stripped = query.strip()
    if stripped.endswith(";"):
        stripped = stripped[:-1].rstrip()
    if ";" in stripped:
        msg = "Content debug queries must use a single statement"
        raise ValueError(msg)
    if _content_debug_query_has_comment(stripped):
        msg = "Content debug queries cannot contain comments"
        raise ValueError(msg)

    tokens = [token.upper() for token in query_tokens(stripped)]
    content_table_count = sum(token.lower() in _CONTENT_DEBUG_TABLES for token in tokens)
    if content_table_count != 1:
        msg = "Content debug queries must inspect one content table at a time"
        raise ValueError(msg)
    if tokens.count("SELECT") != 1 or tokens.count("FROM") != 1:
        msg = "Content debug queries must use one SELECT ... FROM statement"
        raise ValueError(msg)

    match = _CONTENT_DEBUG_SELECT_PATTERN.match(stripped)
    if match is None:
        msg = "Content debug queries must select from a known content table"
        raise ValueError(msg)

    tail = match.group("tail")
    prefix = stripped[: match.start("tail")]
    boundary_match = _CONTENT_DEBUG_BOUNDARY_PATTERN.search(tail)
    boundary_start = boundary_match.start() if boundary_match is not None else len(tail)
    where_match = _CONTENT_DEBUG_WHERE_PATTERN.search(tail)

    if where_match is not None and where_match.start() < boundary_start:
        condition_start = where_match.end()
        condition_boundary_match = _CONTENT_DEBUG_BOUNDARY_PATTERN.search(tail, condition_start)
        condition_end = (
            condition_boundary_match.start() if condition_boundary_match is not None else len(tail)
        )
        condition = tail[condition_start:condition_end].strip()
        if not condition:
            msg = "Content debug query WHERE clause cannot be empty"
            raise ValueError(msg)
        before_where = tail[: where_match.start()]
        after_condition = tail[condition_end:].lstrip()
        suffix = f" {after_condition}" if after_condition else ""
        head = _content_debug_scope_head(f"{prefix}{before_where}")
        return f"{head}WHERE ({condition}) AND organization_id = $organization_id{suffix}"

    before_boundary = tail[:boundary_start]
    after_boundary = tail[boundary_start:].lstrip()
    suffix = f" {after_boundary}" if after_boundary else ""
    head = _content_debug_scope_head(f"{prefix}{before_boundary}")
    return f"{head}WHERE organization_id = $organization_id{suffix}"


def _content_debug_scope_head(head: str) -> str:
    # A bare `SELECT * FROM <table>` has an empty tail, so nothing supplies the
    # separator before the injected WHERE and the query melts into
    # `<table>WHERE ...`. Guarantee it here rather than at each call site.
    if head and not head[-1].isspace():
        return f"{head} "
    return head


async def execute_debug_query(
    query: str,
    *,
    organization_id: str,
    **params: object,
) -> list[dict[str, object]]:
    scoped_params = dict(params)
    scoped_params["organization_id"] = organization_id
    scoped_query = _scope_content_debug_query(query)
    async with surreal_content_client() as client:
        rows = await _select_many(client, scoped_query, **scoped_params)
    return [dict(row) for row in rows]


async def _select_scalar_count(client: SurrealContentClient, query: str, **params: object) -> int:
    row = await _select_one(client, query, **params)
    return _coerce_int(row.get("total")) if row is not None else 0


async def _replace_record(
    client: SurrealContentClient,
    table: str,
    *,
    uuid: UUID | str,
    record: SurrealRecord,
) -> SurrealRecord:
    organization_id = record.get("organization_id")
    if organization_id is None:
        msg = f"{table} record {uuid} requires organization_id"
        raise RuntimeError(msg)
    if table == "raw_captures":
        from sibyl_core.services.content_raw_persistence import replace_raw_memory_records_bulk

        return (await replace_raw_memory_records_bulk(client, [record]))[0]
    created = await _select_many(
        client,
        _UPSERT_RECORD[table],
        uuid=str(uuid),
        organization_id=str(organization_id),
        record=record,
    )
    if created:
        return created[0]
    try:
        created = await _select_many(client, f"CREATE {table} CONTENT $record;", record=record)
    except Exception as exc:
        created = await _select_many(
            client,
            _UPSERT_RECORD[table],
            uuid=str(uuid),
            organization_id=str(organization_id),
            record=record,
        )
        if created:
            return created[0]
        msg = f"Failed to write {table} record {uuid}"
        raise RuntimeError(msg) from exc
    if created:
        return created[0]
    msg = f"Failed to write {table} record {uuid}"
    raise RuntimeError(msg)


async def _load_sources_for_org(
    client: SurrealContentClient,
    *,
    organization_id: UUID | str,
) -> list[CrawlSource]:
    rows = await _select_many(
        client,
        f"SELECT {_CRAWL_SOURCE_FIELDS} "  # noqa: S608
        "FROM crawl_sources WHERE organization_id = $organization_id;",
        organization_id=str(organization_id),
    )
    sources = [_source_from_record(row) for row in rows]
    return sorted(sources, key=lambda source: _sort_key(source.created_at), reverse=True)


def _scalar_values(result: object) -> list[object]:
    """Flatten a ``SELECT VALUE`` result to its scalar list.

    ``normalize_records`` only keeps dict rows, so a ``VALUE`` projection
    (which yields bare scalars) must be unwrapped from the statement envelope
    directly.
    """
    payload: object = result
    if isinstance(payload, dict):
        mapping = cast("Mapping[str, object]", payload)
        if "result" in mapping:
            payload = mapping["result"]
    if isinstance(payload, list) and len(payload) == 1 and isinstance(payload[0], dict):
        inner = cast("Mapping[str, object]", payload[0])
        if "result" in inner and ("status" in inner or "time" in inner):
            payload = inner["result"]
    if isinstance(payload, list):
        return [item for item in payload if not isinstance(item, dict)]
    return []


async def _org_source_ids(
    client: SurrealContentClient,
    *,
    organization_id: UUID | str,
) -> list[str]:
    # A ``SELECT VALUE`` projection yields a list of bare scalar strings;
    # ``query_error`` would misread any such string as an error, and the
    # driver already raises on a genuine SurrealDB error for a non-raw query.
    result = await client.execute_query(
        "SELECT VALUE uuid FROM crawl_sources WHERE organization_id = $organization_id;",
        organization_id=str(organization_id),
    )
    return [str(value) for value in _scalar_values(result)]


async def _organization_id_for_source(
    client: SurrealContentClient,
    *,
    source_id: UUID | str,
) -> UUID:
    record = await _select_one(
        client,
        "SELECT organization_id FROM crawl_sources WHERE uuid = $source_id LIMIT 1;",
        source_id=str(source_id),
    )
    if record is None:
        msg = f"Cannot resolve organization for crawl source {source_id}"
        raise RuntimeError(msg)
    return _coerce_uuid(record.get("organization_id"), field_name="crawl_sources.organization_id")


async def _document_scopes_by_id(
    client: SurrealContentClient,
    document_ids: Sequence[str],
) -> dict[str, tuple[UUID, UUID]]:
    if not document_ids:
        return {}

    rows: list[SurrealRecord] = []
    for batch in _value_batches(document_ids):
        rows.extend(
            await _select_many(
                client,
                "SELECT uuid, organization_id, source_id FROM crawled_documents "
                "WHERE uuid INSIDE $document_ids;",
                document_ids=batch,
            )
        )

    scopes: dict[str, tuple[UUID, UUID]] = {}
    for row in rows:
        document_id = _coerce_str(row.get("uuid"))
        if not document_id:
            continue
        source_id = _coerce_uuid(row.get("source_id"), field_name="crawled_documents.source_id")
        organization_id = _coerce_optional_uuid(row.get("organization_id"))
        if organization_id is None:
            organization_id = await _organization_id_for_source(client, source_id=source_id)
        scopes[document_id] = (organization_id, source_id)
    return scopes


async def _load_all_sources(
    client: SurrealContentClient,
    *,
    status: CrawlStatus | None = None,
    limit: int | None = None,
) -> list[CrawlSource]:
    clauses: list[str] = []
    params: dict[str, object] = {}
    if status is not None:
        clauses.append("crawl_status = $status")
        params["status"] = status.value
    where_clause = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    limit_clause = ""
    if limit is not None:
        limit_clause = " LIMIT $limit"
        params["limit"] = max(limit, 0)
    rows = await _select_many(
        client,
        (
            f"SELECT {_CRAWL_SOURCE_FIELDS} FROM crawl_sources{where_clause} "  # noqa: S608
            f"ORDER BY created_at DESC, uuid DESC{limit_clause};"
        ),
        **params,
    )
    return [_source_from_record(row) for row in rows]


async def _load_documents_for_source_ids(
    client: SurrealContentClient,
    source_ids: Sequence[str],
) -> list[CrawledDocument]:
    if not source_ids:
        return []

    rows: list[SurrealRecord] = []
    for batch_index, batch in enumerate(_value_batches(source_ids), start=1):
        where_clause, params = _where_equals("source_id", batch, prefix=f"source_{batch_index}")
        rows.extend(
            await _select_many(
                client,
                f"SELECT * FROM crawled_documents WHERE {where_clause};",  # noqa: S608
                **params,
            )
        )
    return [_document_from_record(row) for row in rows]


async def _load_search_documents_by_ids(
    client: SurrealContentClient,
    document_ids: Sequence[str],
) -> list[CrawledDocument]:
    if not document_ids:
        return []

    rows: list[SurrealRecord] = []
    for batch in _value_batches(document_ids):
        rows.extend(
            await _select_many(
                client,
                "SELECT uuid, organization_id, source_id, url, title, has_code "
                "FROM crawled_documents WHERE uuid INSIDE $document_ids;",
                document_ids=batch,
            )
        )
    return [_document_from_record(row) for row in rows]


async def _load_chunks_for_document_ids(
    client: SurrealContentClient,
    document_ids: Sequence[str],
) -> list[DocumentChunk]:
    if not document_ids:
        return []

    rows: list[SurrealRecord] = []
    for batch_index, batch in enumerate(_value_batches(document_ids), start=1):
        where_clause, params = _where_equals(
            "document_id",
            batch,
            prefix=f"document_{batch_index}",
        )
        rows.extend(
            await _select_many(
                client,
                f"SELECT {_DOCUMENT_CHUNK_SELECT} FROM document_chunks WHERE {where_clause};",  # noqa: S608
                **params,
            )
        )
    return [_chunk_from_record(row) for row in rows]


def _source_search_scope_clause(
    *,
    organization_id: UUID | str,
    source_id: UUID | None,
    source_name: str | None,
) -> tuple[str, dict[str, object]]:
    clauses = ["organization_id = $organization_id"]
    params: dict[str, object] = {"organization_id": str(organization_id)}
    if source_id is not None:
        clauses.append("uuid = $source_id")
        params["source_id"] = str(source_id)
    elif source_name is not None:
        normalized_source_name = build_fulltext_query(source_name.lower())
        if normalized_source_name:
            clauses.append("name @0@ $source_name")
            params["source_name"] = normalized_source_name
        else:
            clauses.append("uuid = $source_name_empty_sentinel")
            params["source_name_empty_sentinel"] = "__sibyl_empty_source_name__"
    return " AND ".join(clauses), params


def _document_ids_from_search_rows(
    *row_groups: Sequence[Mapping[str, object]],
) -> list[str]:
    document_ids: set[str] = set()
    for rows in row_groups:
        for row in rows:
            document_id = row.get("document_id")
            if document_id is not None:
                document_ids.add(str(document_id))
    return sorted(document_ids)


def _hydrate_search_rows(
    rows: Sequence[Mapping[str, object]],
    *,
    documents_by_id: dict[str, CrawledDocument],
    sources_by_id: dict[str, CrawlSource],
) -> list[tuple[DocumentChunk, CrawledDocument, str, UUID, float]]:
    hydrated: list[tuple[DocumentChunk, CrawledDocument, str, UUID, float]] = []
    for row in rows:
        chunk = _chunk_from_record(row)
        document = documents_by_id.get(str(chunk.document_id))
        if document is None:
            continue
        source = sources_by_id.get(str(document.source_id))
        if source is None:
            continue
        hydrated.append((chunk, document, source.name, source.id, _coerce_float(row.get("score"))))
    return hydrated


async def _load_sources_for_search_scope(
    client: SurrealContentClient,
    *,
    organization_id: UUID | str,
    source_id: UUID | None,
    source_name: str | None,
) -> list[CrawlSource]:
    where_clause, params = _source_search_scope_clause(
        organization_id=organization_id,
        source_id=source_id,
        source_name=source_name,
    )
    rows = await _select_many(
        client,
        f"SELECT {_CRAWL_SOURCE_FIELDS} FROM crawl_sources WHERE {where_clause};",  # noqa: S608
        **params,
    )
    sources = [_source_from_record(row) for row in rows]
    return sorted(sources, key=lambda source: _sort_key(source.created_at), reverse=True)


async def list_crawl_sources_for_org(
    _session: object,
    *,
    organization_id: UUID,
    status: CrawlStatus | None = None,
    limit: int,
) -> tuple[list[CrawlSource], int]:
    clauses = ["organization_id = $organization_id"]
    params: dict[str, object] = {"organization_id": str(organization_id)}
    if status is not None:
        clauses.append("crawl_status = $status")
        params["status"] = status.value
    where_clause = " AND ".join(clauses)
    async with surreal_content_client() as client:
        total = await _select_scalar_count(
            client,
            f"SELECT count() AS total FROM crawl_sources WHERE {where_clause} GROUP ALL;",  # noqa: S608
            **params,
        )
        rows = await _select_many(
            client,
            f"SELECT {_CRAWL_SOURCE_FIELDS} FROM crawl_sources WHERE {where_clause} "  # noqa: S608
            "ORDER BY created_at DESC, uuid DESC LIMIT $limit;",
            **params,
            limit=max(limit, 0),
        )
    return [_source_from_record(row) for row in rows], total


async def get_org_crawl_source(
    _session: object,
    *,
    source_id: UUID,
    organization_id: UUID,
) -> CrawlSource | None:
    async with surreal_content_client() as client:
        record = await _select_one(
            client,
            "SELECT * FROM crawl_sources "
            "WHERE uuid = $source_id AND organization_id = $organization_id LIMIT 1;",
            source_id=str(source_id),
            organization_id=str(organization_id),
        )
    return _source_from_record(record) if record is not None else None


async def get_crawl_source_by_id(
    _session: object,
    *,
    source_id: UUID,
) -> CrawlSource | None:
    async with surreal_content_client() as client:
        record = await _select_one(
            client,
            "SELECT * FROM crawl_sources WHERE uuid = $source_id LIMIT 1;",
            source_id=str(source_id),
        )
    return _source_from_record(record) if record is not None else None


# `uuid IN $list` is served by a union of index lookups up to 32 values on
# SurrealDB 3.x and falls back to a table scan beyond that.
_UUID_LOOKUP_BATCH = 32


async def list_crawl_source_organization_ids(
    _session: object,
    *,
    source_ids: Sequence[UUID],
) -> dict[UUID, UUID]:
    """Map crawl source ids to their organizations in a few indexed statements.

    The organization is read back rather than put in the WHERE: beside an
    IN list the planner takes the organization index and scans the whole
    org, while uuid alone stays on its unique index. The caller checks the
    org on what comes back.
    """
    wanted = list(dict.fromkeys(str(source_id) for source_id in source_ids))
    if not wanted:
        return {}
    organizations: dict[UUID, UUID] = {}
    async with surreal_content_client() as client:
        for start in range(0, len(wanted), _UUID_LOOKUP_BATCH):
            rows = await _select_many(
                client,
                "SELECT uuid, organization_id FROM crawl_sources WHERE uuid IN $source_ids;",
                source_ids=wanted[start : start + _UUID_LOOKUP_BATCH],
            )
            for row in rows:
                try:
                    organizations[UUID(str(row.get("uuid")))] = UUID(
                        str(row.get("organization_id"))
                    )
                except (TypeError, ValueError):
                    continue
    return organizations


async def get_crawl_stats_payload(
    _session: object,
    *,
    organization_id: UUID,
) -> CrawlStats:
    async with surreal_content_client() as client:
        sources = await _load_sources_for_org(client, organization_id=organization_id)
        total_documents = await _select_scalar_count(
            client,
            "SELECT count() AS total FROM crawled_documents "
            "WHERE organization_id = $organization_id GROUP ALL;",
            organization_id=str(organization_id),
        )
        total_chunks = await _select_scalar_count(
            client,
            "SELECT count() AS total FROM document_chunks "
            "WHERE organization_id = $organization_id GROUP ALL;",
            organization_id=str(organization_id),
        )
        chunks_with_embeddings = await _select_scalar_count(
            client,
            "SELECT count() AS total FROM document_chunks "
            "WHERE organization_id = $organization_id AND embedding != NONE GROUP ALL;",
            organization_id=str(organization_id),
        )

    status_counts: dict[str, int] = {}
    for source in sources:
        key = (
            source.crawl_status.value
            if hasattr(source.crawl_status, "value")
            else str(source.crawl_status)
        )
        status_counts[key] = status_counts.get(key, 0) + 1

    return CrawlStats(
        total_sources=len(sources),
        total_documents=total_documents,
        total_chunks=total_chunks,
        chunks_with_embeddings=chunks_with_embeddings,
        sources_by_status=status_counts,
    )


async def list_crawled_documents_for_org(
    _session: object,
    *,
    organization_id: UUID,
    limit: int,
    offset: int,
) -> tuple[list[CrawledDocument], int]:
    async with surreal_content_client() as client:
        total = await _select_scalar_count(
            client,
            "SELECT count() AS total FROM crawled_documents "
            "WHERE organization_id = $organization_id GROUP ALL;",
            organization_id=str(organization_id),
        )
        rows = await _select_many(
            client,
            "SELECT * FROM crawled_documents WHERE organization_id = $organization_id "
            "ORDER BY crawled_at DESC, uuid DESC START $offset LIMIT $limit;",
            organization_id=str(organization_id),
            offset=max(offset, 0),
            limit=max(limit, 0),
        )

    return [_document_from_record(row) for row in rows], total


async def list_crawl_sources(
    _session: object,
    *,
    status: CrawlStatus | None = None,
    limit: int | None = 50,
) -> list[CrawlSource]:
    async with surreal_content_client() as client:
        return await _load_all_sources(client, status=status, limit=limit)


async def create_crawl_source_record(
    _session: object,
    *,
    name: str,
    url: str,
    organization_id: UUID,
    source_type: SourceType,
    description: str | None,
    include_patterns: list[str] | None = None,
    exclude_patterns: list[str] | None = None,
) -> CrawlSource:
    normalized_url = url.rstrip("/")
    now = _utcnow()

    async with surreal_content_client() as client:
        existing = await _select_one(
            client,
            "SELECT * FROM crawl_sources "
            "WHERE url = $url AND organization_id = $organization_id LIMIT 1;",
            url=normalized_url,
            organization_id=str(organization_id),
        )
        if existing is not None:
            raise SourceAlreadyExistsError(normalized_url)

        source = CrawlSource(
            id=uuid4(),
            organization_id=organization_id,
            name=name,
            url=normalized_url,
            source_type=source_type,
            description=description,
            include_patterns=include_patterns or [],
            exclude_patterns=exclude_patterns or [],
            created_at=now,
            updated_at=now,
        )

        try:
            record = await _replace_record(
                client,
                "crawl_sources",
                uuid=source.id,
                record=_source_record(source),
            )
        except Exception as exc:
            duplicate = await _select_one(
                client,
                "SELECT * FROM crawl_sources "
                "WHERE url = $url AND organization_id = $organization_id LIMIT 1;",
                url=normalized_url,
                organization_id=str(organization_id),
            )
            if duplicate is not None:
                raise SourceAlreadyExistsError(normalized_url) from exc
            raise

    return _source_from_record(record)


async def get_crawled_document_for_org(
    _session: object,
    *,
    document_id: UUID,
    organization_id: UUID,
) -> CrawledDocument | None:
    async with surreal_content_client() as client:
        record = await _select_one(
            client,
            "SELECT * FROM crawled_documents "
            "WHERE uuid = $document_id AND organization_id = $organization_id LIMIT 1;",
            document_id=str(document_id),
            organization_id=str(organization_id),
        )
    return _document_from_record(record) if record is not None else None


async def save_crawl_source_record(
    _session: object,
    *,
    source: CrawlSource,
) -> CrawlSource | None:
    """Save a source that exists. One deleted since it was read stays deleted: None."""
    source.updated_at = _utcnow()
    async with surreal_content_client() as client:
        record = await _select_one(
            client,
            "UPDATE crawl_sources CONTENT $record "
            "WHERE uuid = $uuid AND organization_id = $organization_id RETURN AFTER;",
            uuid=str(source.id),
            organization_id=str(source.organization_id),
            record=_source_record(source),
        )
    return _source_from_record(record) if record is not None else None


_RESET_STUCK_CRAWL_SOURCE = """
    UPDATE crawl_sources SET
        crawl_status = $crawl_status,
        current_job_id = NONE,
        document_count = $document_count,
        chunk_count = $chunk_count,
        last_crawled_at = last_crawled_at ?? $crawled_at,
        last_error = $last_error ?? last_error,
        updated_at = $now
    WHERE uuid = $uuid
        AND crawl_status = $expected_status
        AND (current_job_id ?? '') = $expected_job_id
    RETURN AFTER;
"""


async def reset_stuck_crawl_source(
    _session: object,
    *,
    source_id: UUID,
    expected_job_id: str | None,
    crawl_status: CrawlStatus,
    document_count: int,
    chunk_count: int,
    expected_status: CrawlStatus = CrawlStatus.IN_PROGRESS,
    last_error: str | None = None,
    crawled_at: datetime | None = None,
) -> CrawlSource | None:
    """Move a source out of a status it is stuck in, unless a crawl claimed it since.

    The update matches only while the source still has ``expected_status`` and
    the job id the caller saw, so a crawl that started, finished or failed in
    between keeps its status, job id and error. ``last_error`` replaces the
    stored one when it is given, and ``crawled_at`` fills ``last_crawled_at``
    only when it is unset. Returns None when nothing matched.
    """
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            _RESET_STUCK_CRAWL_SOURCE,
            uuid=str(source_id),
            crawl_status=_serialize_value(crawl_status),
            document_count=document_count,
            chunk_count=chunk_count,
            crawled_at=crawled_at,
            last_error=last_error,
            expected_status=_serialize_value(expected_status),
            expected_job_id=expected_job_id or "",
            now=_utcnow(),
        )
    return _source_from_record(rows[0]) if rows else None


async def update_crawl_source_counts(
    _session: object,
    *,
    source_id: UUID,
    document_count: int,
    chunk_count: int,
) -> CrawlSource | None:
    """Set a source's document and chunk counts, and nothing else about it."""
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            "UPDATE crawl_sources SET document_count = $document_count, "
            "chunk_count = $chunk_count, updated_at = $now WHERE uuid = $uuid RETURN AFTER;",
            uuid=str(source_id),
            document_count=document_count,
            chunk_count=chunk_count,
            now=_utcnow(),
        )
    return _source_from_record(rows[0]) if rows else None


async def list_document_chunks(
    _session: object,
    *,
    document_id: UUID,
    organization_id: UUID | str | None = None,
) -> list[DocumentChunk]:
    params: dict[str, object] = {"document_id": str(document_id)}
    if organization_id is not None:
        params["organization_id"] = str(organization_id)
        query = (
            "SELECT * FROM document_chunks "
            "WHERE document_id = $document_id AND organization_id = $organization_id;"
        )
    else:
        query = "SELECT * FROM document_chunks WHERE document_id = $document_id;"
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            query,
            **params,
        )
    chunks = [_chunk_from_record(row) for row in rows]
    return sorted(chunks, key=lambda chunk: chunk.chunk_index)


async def document_has_first_chunk(
    _session: object,
    *,
    document_id: UUID,
    organization_id: UUID | str,
) -> bool:
    async with surreal_content_client() as client:
        row = await _select_one(
            client,
            "SELECT uuid FROM document_chunks WHERE document_id = $document_id "
            "AND organization_id = $organization_id AND chunk_index = 0 LIMIT 1;",
            document_id=str(document_id),
            organization_id=str(organization_id),
        )
    return row is not None


def _source_document_filter_clause(
    *,
    source_id: UUID,
    has_code: bool | None,
    is_index: bool | None,
) -> tuple[str, dict[str, object]]:
    clauses = ["source_id = $source_id"]
    params: dict[str, object] = {"source_id": str(source_id)}
    if has_code is not None:
        clauses.append("has_code = $has_code")
        params["has_code"] = has_code
    if is_index is not None:
        clauses.append("is_index = $is_index")
        params["is_index"] = is_index
    return " AND ".join(clauses), params


async def _page_source_documents(
    *,
    source_id: UUID,
    limit: int,
    offset: int,
    has_code: bool | None,
    is_index: bool | None,
    order_by: str,
) -> tuple[list[CrawledDocument], int]:
    where_clause, params = _source_document_filter_clause(
        source_id=source_id,
        has_code=has_code,
        is_index=is_index,
    )
    async with surreal_content_client() as client:
        total = await _select_scalar_count(
            client,
            f"SELECT count() AS total FROM crawled_documents WHERE {where_clause} GROUP ALL;",  # noqa: S608
            **params,
        )
        rows = await _select_many(
            client,
            f"SELECT * FROM crawled_documents WHERE {where_clause} "  # noqa: S608
            f"ORDER BY {order_by} START $offset LIMIT $limit;",
            offset=max(offset, 0),
            limit=max(limit, 0),
            **params,
        )
    return [_document_from_record(row) for row in rows], total


async def list_source_documents_page(
    _session: object,
    *,
    source_id: UUID,
    limit: int,
    offset: int,
    has_code: bool | None = None,
    is_index: bool | None = None,
) -> tuple[list[CrawledDocument], int]:
    return await _page_source_documents(
        source_id=source_id,
        limit=limit,
        offset=offset,
        has_code=has_code,
        is_index=is_index,
        order_by="crawled_at DESC, uuid DESC",
    )


async def list_rag_source_documents_page(
    _session: object,
    *,
    source_id: UUID,
    limit: int,
    offset: int,
    has_code: bool | None = None,
    is_index: bool | None = None,
) -> tuple[list[CrawledDocument], int]:
    return await _page_source_documents(
        source_id=source_id,
        limit=limit,
        offset=offset,
        has_code=has_code,
        is_index=is_index,
        order_by="title COLLATE ASC, uuid ASC",
    )


async def list_source_chunks(
    _session: object,
    *,
    source_id: UUID,
) -> list[DocumentChunk]:
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            "SELECT * FROM document_chunks WHERE source_id = $source_id;",
            source_id=str(source_id),
        )
    chunks = [_chunk_from_record(row) for row in rows]
    return sorted(
        chunks,
        key=lambda chunk: (str(chunk.document_id), chunk.chunk_index, str(chunk.id)),
    )


async def list_source_documents(
    _session: object,
    *,
    source_id: UUID,
) -> list[CrawledDocument]:
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            "SELECT * FROM crawled_documents WHERE source_id = $source_id;",
            source_id=str(source_id),
        )
    documents = [_document_from_record(row) for row in rows]
    return sorted(documents, key=lambda doc: _sort_key(doc.crawled_at), reverse=True)


async def list_source_document_ids(_session: object, *, source_id: UUID) -> list[UUID]:
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            "SELECT uuid FROM crawled_documents WHERE source_id = $source_id;",
            source_id=str(source_id),
        )
    return [UUID(str(row["uuid"])) for row in rows]


async def get_link_graph_status_payload(
    _session: object,
    *,
    organization_id: UUID,
) -> LinkGraphStatusData:
    async with surreal_content_client() as client:
        sources = await _load_sources_for_org(client, organization_id=organization_id)
        total_chunks = await _select_scalar_count(
            client,
            "SELECT count() AS total FROM document_chunks "
            "WHERE organization_id = $organization_id GROUP ALL;",
            organization_id=str(organization_id),
        )
        chunks_with_entities = await _select_scalar_count(
            client,
            "SELECT count() AS total FROM document_chunks "
            "WHERE organization_id = $organization_id AND has_entities = true GROUP ALL;",
            organization_id=str(organization_id),
        )
        pending_rows = await _select_many(
            client,
            "SELECT source_id, count() AS pending FROM document_chunks "
            "WHERE organization_id = $organization_id AND source_id != NONE "
            "AND (has_entities = false OR has_entities = NONE) "
            "GROUP BY source_id;",
            organization_id=str(organization_id),
        )

    pending_by_source = {str(source.id): 0 for source in sources}
    for row in pending_rows:
        source_id = _coerce_optional_str(row.get("source_id"))
        if source_id:
            pending_by_source[source_id] = _coerce_int(row.get("pending"))

    return LinkGraphStatusData(
        total_chunks=total_chunks,
        chunks_with_entities=chunks_with_entities,
        sources=[
            LinkGraphSourceStatusData(
                source_id=str(source.id),
                name=source.name,
                pending=pending_by_source[str(source.id)],
            )
            for source in sources
            if pending_by_source[str(source.id)] > 0
        ],
    )


async def get_source_sync_counts(
    session: object,
    *,
    source_id: UUID,
) -> tuple[int, int]:
    documents = await list_source_documents(session, source_id=source_id)
    chunks = await list_source_chunks(session, source_id=source_id)
    return len(documents), len(chunks)


async def list_sources_for_graph_linking(
    _session: object,
    *,
    organization_id: UUID,
    source_id: UUID | None = None,
) -> list[CrawlSource]:
    if source_id is not None:
        async with surreal_content_client() as client:
            record = await _select_one(
                client,
                "SELECT * FROM crawl_sources "
                "WHERE uuid = $source_id AND organization_id = $organization_id LIMIT 1;",
                source_id=str(source_id),
                organization_id=str(organization_id),
            )
        source = _source_from_record(record) if record is not None else None
        return [source] if source is not None else []

    async with surreal_content_client() as client:
        return await _load_sources_for_org(client, organization_id=organization_id)


async def list_unlinked_source_chunks(
    _session: object,
    *,
    source_id: UUID,
    limit: int,
) -> list[DocumentChunk]:
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            "SELECT * FROM document_chunks "
            "WHERE source_id = $source_id AND has_entities = false "
            "ORDER BY document_id ASC, chunk_index ASC, uuid ASC LIMIT $limit;",
            source_id=str(source_id),
            limit=max(limit, 0),
        )
    return [_chunk_from_record(row) for row in rows]


async def count_remaining_unlinked_chunks(
    _session: object,
    *,
    organization_id: UUID,
    source_id: UUID | None = None,
) -> int:
    clauses = ["organization_id = $organization_id", "has_entities = false"]
    params: dict[str, object] = {"organization_id": str(organization_id)}
    if source_id is not None:
        clauses.append("source_id = $source_id")
        params["source_id"] = str(source_id)
    async with surreal_content_client() as client:
        return await _select_scalar_count(
            client,
            f"SELECT count() AS total FROM document_chunks WHERE {' AND '.join(clauses)} GROUP ALL;",  # noqa: S608
            **params,
        )


# A `sibyl remember` archives the verbatim raw memory as a raw_memory capture
# and then archives the projected graph entity as a second capture. Listing
# both doubled every memory in the review queue. The projection write stamps
# metadata.projected_capture_id on the raw row (see mark_raw_capture_projected
# and the content_raw_capture_projection_fold migration for history), and the
# list hides raw rows carrying that stamp. Raw rows that never projected still
# surface, which is the "needs link" case the queue exists for. The stamp is a
# plain column predicate on purpose: a join against the projection rows takes
# seconds on SurrealDB 3.x at a few thousand captures.
_PROJECTED_RAW_MEMORY_EXCLUSION = (
    "NOT (entity_type = 'raw_memory' AND metadata.projected_capture_id IS NOT NONE)"
)


def _raw_capture_filter_clause(
    *,
    organization_id: UUID,
    entity_type: str | None,
    capture_surface: str | None,
    review_state: str | None,
    project_ids: list[str] | None = None,
    private_owner: str | None = None,
) -> tuple[str, dict[str, object]]:
    clauses = ["organization_id = $organization_id"]
    params: dict[str, object] = {"organization_id": str(organization_id)}
    if project_ids is not None:
        clauses.append("(project_id ?? metadata.project_id) IN $project_ids")
        params["project_ids"] = project_ids
    if private_owner:
        # The reader policy drops other principals' private rows after the
        # page is cut, so a page of them would come back empty with has_more
        # set. Rows without a stamped principal stay for the policy to judge.
        clauses.append(
            "NOT (memory_scope = 'private' AND (principal_id ?? '') != '' "
            "AND principal_id != $private_owner)"
        )
        params["private_owner"] = private_owner
    if entity_type:
        clauses.append("entity_type = $entity_type")
        params["entity_type"] = entity_type
    if capture_surface:
        clauses.append("(capture_surface ?? '') = $capture_surface")
        params["capture_surface"] = capture_surface
    if review_state:
        # The top-level review_state column mirrors metadata.review_state on
        # every write and defaults to 'pending', so a 'pending' filter also
        # matches captures whose metadata never set the key.
        clauses.append("(review_state ?? 'pending') = $review_state")
        params["review_state"] = review_state
    return " AND ".join(clauses), params


async def list_raw_captures(
    _session: object,
    *,
    organization_id: UUID,
    entity_type: str | None,
    capture_surface: str | None,
    review_state: str | None,
    project_ids: list[str] | None = None,
    private_owner: str | None = None,
    limit: int,
    offset: int,
) -> tuple[list[RawCaptureRecord], bool]:
    where_clause, params = _raw_capture_filter_clause(
        organization_id=organization_id,
        entity_type=entity_type,
        capture_surface=capture_surface,
        review_state=review_state,
        project_ids=project_ids,
        private_owner=private_owner,
    )
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            f"SELECT * FROM raw_captures WHERE {where_clause} "  # noqa: S608
            f"AND {_PROJECTED_RAW_MEMORY_EXCLUSION} "
            "ORDER BY created_at DESC, uuid DESC START $offset LIMIT $lookahead;",
            offset=max(offset, 0),
            lookahead=max(limit, 0) + 1,
            **params,
        )

        captures = await _raw_captures_from_rows(organization_id, rows)
    return captures[:limit], len(captures) > limit


# Every column the reader policy and the lifecycle verdict consult, and nothing
# heavier: the body and the vector stay on the server.
_RAW_ACTIVITY_FIELDS = (
    "uuid, organization_id, source_id, principal_id, memory_scope, scope_key, agent_id, "
    "project_id, review_state, entity_id, title, entity_type, metadata, provenance, "
    "capture_surface, created_by_user_id, revision, captured_at, created_at, deleted_at"
)

# The planner prefers the bare organization index for an organization equality
# and would walk every capture the organization holds, so the statement names
# the (organization_id, created_at, uuid) index and ranges on created_at.
# Only standalone raw memories qualify: a sidecar row (entity_type is the graph
# type) and a raw memory carrying projected_capture_id (REST) or
# projected_entity_id (MCP) all mirror a graph row the activity view counts on
# its own.
RAW_ACTIVITY_STATEMENT = (
    f"SELECT {_RAW_ACTIVITY_FIELDS} FROM raw_captures "  # noqa: S608
    "WITH INDEX idx_raw_captures_org_created "
    "WHERE organization_id = $organization_id "
    "AND created_at >= $since AND created_at < $until "
    "AND deleted_at = NONE "
    "AND entity_type = 'raw_memory' "
    "AND metadata.projected_capture_id = NONE "
    "AND metadata.projected_entity_id = NONE"
)
# Narrows the scan to rows the reader policy could allow. The policy still runs
# on every row returned; a private row without a stamped principal is left to it.
_RAW_ACTIVITY_OWN_PRIVATE_ONLY = (
    " AND NOT (memory_scope = 'private' AND principal_id != '' AND principal_id != $private_owner)"
)
_RAW_ACTIVITY_NO_PRIVATE = " AND memory_scope != 'private'"


async def list_raw_memories_created_between(
    _session: object,
    *,
    organization_id: UUID,
    since: datetime,
    until: datetime,
    private_owner: str | None,
) -> list[RawCaptureRecord]:
    """Standalone raw memories the organization captured in ``[since, until)``.

    ``private_owner`` keeps that principal's private rows and drops everyone
    else's; ``None`` drops private rows entirely. Callers still apply the reader
    policy and the lifecycle verdict to each record.
    """
    params: dict[str, object] = {
        "organization_id": str(organization_id),
        "since": since,
        "until": until,
    }
    if private_owner:
        statement = RAW_ACTIVITY_STATEMENT + _RAW_ACTIVITY_OWN_PRIVATE_ONLY
        params["private_owner"] = private_owner
    else:
        statement = RAW_ACTIVITY_STATEMENT + _RAW_ACTIVITY_NO_PRIVATE
    async with surreal_content_client() as client:
        rows = await _select_many(client, statement + ";", **params)
    return [_raw_capture_from_record(row) for row in rows]


async def mark_raw_capture_projected(
    _session: object,
    *,
    organization_id: UUID,
    raw_capture_id: str,
    projected_capture_id: UUID,
    principal_id: str,
    memory_scope: str,
    scope_key: str | None,
) -> dict[str, object] | None:
    """Claim a raw memory for the graph row about to be written from it.

    The raw_memory_id arrives in the entity request body, so it is a claim,
    and this one statement is the proof behind it. The raw row has to be in
    this organization, written by this principal, a raw memory, in the same
    scope and scope key as the graph row, and not yet projected through
    either path (a sidecar here, ``projected_entity_id`` over MCP). Because
    the check and the stamp are a single UPDATE, two writes naming the same
    capture cannot both win it. The one stamp a claim accepts is its own: a
    retried request derives the same ``projected_capture_id`` and gets the
    row back instead of losing it to its own first attempt.

    Returns the claimed row's id, source id, revision, current text and
    metadata, which is what the graph row's provenance is built from, or None
    when any check failed. A private row has no audience key, so only its
    scope is matched.
    """
    if not principal_id or not memory_scope:
        return None
    if memory_scope != "private" and not scope_key:
        return None
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            # Found by uuid alone; with the organization beside it the server
            # plans the UPDATE through an organization index.
            "UPDATE (SELECT VALUE id FROM raw_captures WHERE uuid = $raw_capture_id) "
            "SET metadata.projected_capture_id = $projected_capture_id "
            "WHERE organization_id = $organization_id "
            "AND principal_id = $principal_id "
            "AND entity_type = 'raw_memory' "
            "AND memory_scope = $memory_scope "
            "AND ($memory_scope = 'private' OR scope_key = $scope_key) "
            "AND (metadata.projected_capture_id IS NONE "
            "OR metadata.projected_capture_id = $projected_capture_id) "
            "AND metadata.projected_entity_id IS NONE "
            "RETURN uuid, source_id, revision, raw_content, metadata;",
            raw_capture_id=raw_capture_id,
            organization_id=str(organization_id),
            principal_id=principal_id,
            memory_scope=memory_scope,
            scope_key=scope_key or "",
            projected_capture_id=str(projected_capture_id),
        )
    return dict(rows[0]) if rows else None


async def release_raw_capture_projection(
    _session: object,
    *,
    organization_id: UUID,
    raw_capture_id: str,
    projected_capture_id: UUID,
    principal_id: str,
) -> bool:
    """Undo a claim whose graph write or sidecar never landed.

    Only the claim this request made is cleared: the stamp has to still name
    this request's sidecar, so a release can never free a capture somebody
    else's write projected.
    """
    if not principal_id:
        return False
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            "UPDATE (SELECT VALUE id FROM raw_captures WHERE uuid = $raw_capture_id) "
            "SET metadata.projected_capture_id = NONE "
            "WHERE organization_id = $organization_id "
            "AND principal_id = $principal_id "
            "AND metadata.projected_capture_id = $projected_capture_id "
            "RETURN uuid;",
            raw_capture_id=raw_capture_id,
            organization_id=str(organization_id),
            principal_id=principal_id,
            projected_capture_id=str(projected_capture_id),
        )
    return len(rows) > 0


async def mark_raw_memory_projected_entity(
    _session: object,
    *,
    organization_id: UUID,
    raw_capture_id: str,
    entity_id: str,
    principal_id: str,
) -> bool:
    """Record that a raw memory now stands behind a graph row written from it.

    The MCP capture path writes the raw memory and the graph row with no
    archive sidecar, so it links the pair here rather than through
    ``projected_capture_id``, which the capture review list reads as "a
    sidecar exists" and would hide the only row. Bound to the principal that
    wrote the raw row, like ``mark_raw_capture_projected``.
    """
    if not principal_id or not entity_id:
        return False
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            "UPDATE (SELECT VALUE id FROM raw_captures WHERE uuid = $raw_capture_id) "
            "SET metadata.projected_entity_id = $entity_id "
            "WHERE organization_id = $organization_id "
            "AND principal_id = $principal_id "
            "AND entity_type = 'raw_memory' AND metadata.projected_entity_id IS NONE "
            "RETURN uuid;",
            raw_capture_id=raw_capture_id,
            organization_id=str(organization_id),
            principal_id=principal_id,
            entity_id=entity_id,
        )
    return len(rows) > 0


async def get_raw_capture(
    _session: object,
    *,
    organization_id: UUID,
    capture_id: UUID,
) -> RawCaptureRecord | None:
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            "SELECT * FROM raw_captures "
            "WHERE uuid = $capture_id AND organization_id = $organization_id LIMIT 1;",
            capture_id=str(capture_id),
            organization_id=str(organization_id),
        )
        captures = await _raw_captures_from_rows(organization_id, rows)
    return captures[0] if captures else None


async def save_raw_capture_record(
    _session: object,
    *,
    capture: RawCaptureRecord,
) -> RawCaptureRecord:
    """Save a new capture. One that is there stays, as it may have been corrected since."""
    stored = await get_raw_capture(
        _session, organization_id=capture.organization_id, capture_id=capture.id
    )
    if stored is not None:
        return stored
    async with surreal_content_client() as client:
        record = await _replace_record(
            client,
            "raw_captures",
            uuid=capture.id,
            record=_raw_capture_record(capture),
        )
    return _raw_capture_from_record(record)


async def update_raw_capture_review_state(
    _session: object,
    *,
    organization_id: UUID,
    capture_id: UUID,
    review_state: str,
) -> RawCaptureRecord | None:
    async with surreal_content_client() as client:
        record = await _select_one(
            client,
            "SELECT * FROM raw_captures "
            "WHERE uuid = $capture_id AND organization_id = $organization_id LIMIT 1;",
            capture_id=str(capture_id),
            organization_id=str(organization_id),
        )
        if record is None:
            return None

        metadata = _coerce_dict(record.get("metadata") or record.get("metadata_"))
        reviewed_at = datetime.now(UTC).isoformat()
        metadata["review_state"] = review_state
        metadata["reviewed_at"] = reviewed_at
        if review_state == "pending":
            metadata.pop("archived_at", None)
            metadata.pop("deferred_at", None)
            metadata.pop("promoted_at", None)
        elif review_state == "deferred":
            metadata["deferred_at"] = reviewed_at
            metadata.pop("archived_at", None)
            metadata.pop("promoted_at", None)
        elif review_state == "archived":
            metadata["archived_at"] = reviewed_at
            metadata.pop("deferred_at", None)
            metadata.pop("promoted_at", None)
        else:
            metadata["promoted_at"] = reviewed_at
            metadata.pop("archived_at", None)
            metadata.pop("deferred_at", None)

        rows = await _select_many_raw(
            client,
            "BEGIN TRANSACTION; "
            "LET $current = (SELECT * FROM raw_captures WHERE uuid = $capture_id "
            "AND organization_id = $organization_id LIMIT 1)[0]; "
            "LET $saved = (UPDATE (SELECT VALUE id FROM raw_captures WHERE uuid = $capture_id) "
            "MERGE {"
            "metadata: object::from_entries(array::concat(object::entries($current.metadata), "
            "object::entries($review_patch))), "
            "review_state: $review_state, revision: $current.revision + 1, "
            # Rows made from a corrected memory hold what recall said of it before.
            "correction_due_at: IF $current.metadata.correction_history[0] != NONE "
            "THEN $now ELSE $current.correction_due_at END} "
            "WHERE organization_id = $organization_id RETURN AFTER); "
            "COMMIT TRANSACTION; RETURN $saved;",
            capture_id=str(capture_id),
            organization_id=str(organization_id),
            review_patch={
                key: metadata.get(key)
                for key in (
                    "review_state",
                    "reviewed_at",
                    "archived_at",
                    "deferred_at",
                    "promoted_at",
                )
            },
            review_state=review_state,
            now=_utcnow(),
        )
        captures = await _raw_captures_from_rows(organization_id, rows[:1])
    return captures[0] if captures else None


async def soft_delete_private_raw_captures_for_user(
    *,
    user_id: UUID | str,
    purge_after: datetime,
) -> int:
    user_id_str = str(user_id)
    deleted_at = _utcnow()
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            """
                SELECT * FROM raw_captures
                WHERE principal_id = $user_id
                    AND memory_scope = 'private'
                    AND deleted_at = NONE;
            """,
            user_id=user_id_str,
        )
        count = 0
        for row in rows:
            capture_id = _coerce_uuid(row.get("uuid"), field_name="raw_captures.uuid")
            metadata = _coerce_dict(row.get("metadata") or row.get("metadata_"))
            lifecycle = memory_lifecycle_from_metadata(
                metadata,
                source_id=str(capture_id),
                review_state=str(row.get("review_state") or "pending"),
            )
            metadata.update(
                {
                    "deletion_requested_at": deleted_at.isoformat(),
                    "purge_after": purge_after.isoformat(),
                    "deleted_by_user_id": user_id_str,
                }
            )
            metadata = with_memory_lifecycle_metadata(
                metadata,
                MemoryLifecycle(
                    state=MemoryLifecycleState.DELETED,
                    source_id=str(capture_id),
                    action="delete",
                    reason="user_deletion_requested",
                    prior_state=str(lifecycle.state),
                    flags=list(lifecycle.flags),
                    reversible=False,
                ),
            )
            updated = await _select_many(
                client,
                """
                    UPDATE raw_captures
                    SET metadata = $metadata,
                        deleted_at = $deleted_at,
                        purge_after = $purge_after
                    WHERE uuid = $capture_id;
                """,
                capture_id=str(capture_id),
                metadata=metadata,
                deleted_at=deleted_at,
                purge_after=purge_after,
            )
            count += 1 if updated else 0
    return count


async def purge_due_deleted_raw_captures(*, now: datetime | None = None) -> int:
    """Delete captures whose retention window has elapsed, leaving a pending receipt for each.

    A capture whose correction still has rows to reach waits until it has,
    because nothing could tell those rows afterwards. The log names what waits.

    The audit receipt belongs to the auth store, which no content transaction
    reaches, so one statement deletes each due capture and records its receipt
    fields in pending_purge_receipts: both happen or neither does. Each row
    mints its own receipt_id, so the receipt belongs to this deletion and a
    capture purged again later owes a receipt of its own. The purge job
    writes the receipts and clears them; a receipt it cannot write stays
    pending for the next run. Returns how many captures were deleted.
    """
    cutoff = now or _utcnow()
    async with surreal_content_client() as client:
        pending = await _select_many(
            client,
            """
                INSERT INTO pending_purge_receipts (
                    DELETE FROM raw_captures
                    WHERE deleted_at != NONE
                        AND purge_after != NONE
                        AND purge_after <= $now
                        AND correction_due_at = NONE
                    RETURN $before.uuid AS uuid,
                        $before.organization_id AS organization_id,
                        $before.principal_id AS principal_id,
                        $before.deleted_at AS deleted_at,
                        $before.purge_after AS purge_after,
                        $now AS purged_at,
                        <string> rand::uuid() AS receipt_id
                );
            """,
            now=cutoff,
        )
        waiting = await _select_many(
            client,
            "SELECT uuid FROM raw_captures WHERE deleted_at != NONE AND purge_after != NONE "
            "AND purge_after <= $now AND correction_due_at != NONE ORDER BY uuid;",
            now=cutoff,
        )
    if waiting:
        first = [row["uuid"] for row in waiting[:5]]
        log.warning("purge_waits_for_corrections", count=len(waiting), source_ids=first)
    return len(pending)


async def list_pending_purge_receipts() -> list[SurrealRecord]:
    async with surreal_content_client() as client:
        return await _select_many(
            client,
            "SELECT receipt_id, uuid, organization_id, principal_id, deleted_at, purge_after, "
            "purged_at FROM pending_purge_receipts ORDER BY purged_at;",
        )


async def clear_pending_purge_receipt(receipt_id: str) -> None:
    async with surreal_content_client() as client:
        await _select_many(
            client,
            "DELETE FROM pending_purge_receipts WHERE receipt_id = $receipt_id;",
            receipt_id=receipt_id,
        )


async def delete_private_content_of(owners: Collection[str], *, organization_id: str) -> int:
    """Delete what the content store keeps for these people alone, besides their captures.

    That is the stored answers to their writes and the artifact revisions they
    never shared. Only for accounts that can't sign in again: the answer is what
    keeps a repeated request from writing twice. Returns how many rows went.
    """
    async with surreal_content_client() as client:
        deleted = len(
            await _select_many(
                client,
                "DELETE (SELECT VALUE id FROM artifact_revisions "
                "WHERE organization_id = $organization_id AND visibility = 'private' "
                "AND author_id IN $owners) RETURN $before.uuid AS uuid;",
                organization_id=organization_id,
                owners=sorted(owners),
            )
        )
        for together in batched(sorted(owners), _ACCOUNTS_TOGETHER, strict=False):
            # One lookup for each account, which both engines answer from the index.
            named = {f"owner_{number}": owner for number, owner in enumerate(together)}
            lookups = ", ".join(
                "(SELECT VALUE id FROM api_idempotency_records "  # noqa: S608
                f"WHERE organization_id = $organization_id AND principal_id = ${name})"
                for name in named
            )
            deleted += len(
                await _select_many(
                    client,
                    f"DELETE array::flatten([{lookups}]) RETURN $before.uuid AS uuid;",
                    organization_id=organization_id,
                    **named,
                )
            )
    return deleted


async def get_api_idempotency_record(
    _session: object,
    *,
    organization_id: UUID,
    principal_id: str,
    idempotency_key: str,
    method: str,
    path: str,
) -> ApiIdempotencyRecord | None:
    async with surreal_content_client() as client:
        record = await _select_one(
            client,
            "SELECT * FROM api_idempotency_records "
            "WHERE organization_id = $organization_id "
            "AND principal_id = $principal_id "
            "AND idempotency_key = $idempotency_key "
            "AND method = $method "
            "AND path = $path LIMIT 1;",
            organization_id=str(organization_id),
            principal_id=principal_id,
            idempotency_key=idempotency_key,
            method=method,
            path=path,
        )
    return _api_idempotency_from_record(record) if record is not None else None


async def save_api_idempotency_record(
    _session: object,
    *,
    record: ApiIdempotencyRecord,
) -> ApiIdempotencyRecord:
    async with surreal_content_client() as client:
        saved = await _replace_record(
            client,
            "api_idempotency_records",
            uuid=record.id,
            record=_api_idempotency_record(record),
        )
    return _api_idempotency_from_record(saved)


# The scope index (organization, principal, method, path, key) is UNIQUE, so
# one INSERT either claims the scope or trips ON DUPLICATE KEY and hands back
# the record already holding it. A no-op assignment keeps that record as it
# is. One statement replaces a lookup, an UPSERT and a CREATE fallback, and
# being one statement it is replayed after a lost commit race.
_API_IDEMPOTENCY_RESERVE_QUERY = (
    "INSERT INTO api_idempotency_records $record ON DUPLICATE KEY UPDATE uuid = uuid RETURN AFTER;"
)
_API_IDEMPOTENCY_COMPLETE_QUERY = (
    "UPDATE api_idempotency_records SET "
    "response_status_code = $response_status_code, "
    "response_body = $response_body "
    "WHERE uuid = $uuid AND organization_id = $organization_id "
    "RETURN AFTER;"
)


_API_IDEMPOTENCY_RELEASE_QUERY = (
    "DELETE api_idempotency_records WHERE uuid = $uuid AND organization_id = $organization_id;"
)


async def reserve_api_idempotency_record(
    _session: object,
    *,
    record: ApiIdempotencyRecord,
) -> tuple[ApiIdempotencyRecord, bool]:
    """Claim the record's scope in one write, or return the record holding it.

    Returns the stored record and whether this call claimed the scope.
    """
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            _API_IDEMPOTENCY_RESERVE_QUERY,
            record=_api_idempotency_record(record),
        )
    if not rows:
        msg = f"Failed to reserve api_idempotency_records {record.id}"
        raise RuntimeError(msg)
    saved = _api_idempotency_from_record(rows[0])
    return saved, saved.id == record.id


async def complete_api_idempotency_record(
    _session: object,
    *,
    record: ApiIdempotencyRecord,
) -> ApiIdempotencyRecord | None:
    """Write the response onto a reserved record; None when the record is gone."""
    async with surreal_content_client() as client:
        rows = await _select_many(
            client,
            _API_IDEMPOTENCY_COMPLETE_QUERY,
            uuid=str(record.id),
            organization_id=str(record.organization_id),
            response_status_code=record.response_status_code,
            response_body=dict(record.response_body),
        )
    return _api_idempotency_from_record(rows[0]) if rows else None


async def release_api_idempotency_record(
    _session: object,
    *,
    record: ApiIdempotencyRecord,
) -> None:
    """Drop a reservation, so that the next request may claim its scope."""
    async with surreal_content_client() as client:
        await _select_many(
            client,
            _API_IDEMPOTENCY_RELEASE_QUERY,
            uuid=str(record.id),
            organization_id=str(record.organization_id),
        )


async def _load_document_entity_chunk(
    client: SurrealContentClient,
    *,
    organization_id: UUID,
    entity_id: str,
) -> DocumentChunk | None:
    try:
        chunk_id = UUID(entity_id)
    except ValueError:
        normalized_prefix = entity_id.lower().replace("-", "")
        if len(normalized_prefix) < 4 or any(
            char not in "0123456789abcdef" for char in normalized_prefix
        ):
            return None
        rows = await _select_many(
            client,
            f"SELECT {_DOCUMENT_CHUNK_SELECT} FROM document_chunks "  # noqa: S608
            "WHERE organization_id = $organization_id;",
            organization_id=str(organization_id),
        )
        for row in rows:
            row_id = _coerce_str(row.get("uuid")).replace("-", "").lower()
            if row_id.startswith(normalized_prefix):
                return _chunk_from_record(row)
        return None

    record = await _select_one(
        client,
        f"SELECT {_DOCUMENT_CHUNK_SELECT} FROM document_chunks "  # noqa: S608
        "WHERE organization_id = $organization_id AND uuid = $chunk_id LIMIT 1;",
        organization_id=str(organization_id),
        chunk_id=str(chunk_id),
    )
    return _chunk_from_record(record) if record is not None else None


async def _load_document_entity_document(
    client: SurrealContentClient,
    *,
    organization_id: UUID,
    document_id: UUID,
) -> CrawledDocument | None:
    record = await _select_one(
        client,
        "SELECT * FROM crawled_documents "
        "WHERE organization_id = $organization_id AND uuid = $document_id LIMIT 1;",
        organization_id=str(organization_id),
        document_id=str(document_id),
    )
    return _document_from_record(record) if record is not None else None


async def _load_document_entity_source(
    client: SurrealContentClient,
    *,
    organization_id: UUID,
    source_id: UUID | str,
) -> CrawlSource | None:
    record = await _select_one(
        client,
        "SELECT * FROM crawl_sources "
        "WHERE organization_id = $organization_id AND uuid = $source_id LIMIT 1;",
        organization_id=str(organization_id),
        source_id=str(source_id),
    )
    return _source_from_record(record) if record is not None else None


async def _load_following_document_chunks(
    client: SurrealContentClient,
    *,
    organization_id: UUID,
    chunk: DocumentChunk,
) -> list[DocumentChunk]:
    rows = await _select_many(
        client,
        f"SELECT {_DOCUMENT_CHUNK_SELECT} FROM document_chunks "  # noqa: S608
        "WHERE organization_id = $organization_id "
        "AND document_id = $document_id "
        "AND chunk_index > $chunk_index "
        "ORDER BY chunk_index ASC, uuid ASC;",
        organization_id=str(organization_id),
        document_id=str(chunk.document_id),
        chunk_index=chunk.chunk_index,
    )
    return [_chunk_from_record(row) for row in rows]


async def resolve_document_entity(
    _session: object,
    *,
    organization_id: UUID,
    entity_id: str,
) -> DocumentEntityRecord | None:
    async with surreal_content_client() as client:
        chunk = await _load_document_entity_chunk(
            client,
            organization_id=organization_id,
            entity_id=entity_id,
        )
        if chunk is None:
            return None
        document = await _load_document_entity_document(
            client,
            organization_id=organization_id,
            document_id=chunk.document_id,
        )
        if document is None:
            return None
        source = await _load_document_entity_source(
            client,
            organization_id=organization_id,
            source_id=document.source_id,
        )
        if source is None:
            return None
        following_chunks = (
            await _load_following_document_chunks(
                client,
                organization_id=organization_id,
                chunk=chunk,
            )
            if chunk.chunk_type == ChunkType.HEADING
            else []
        )

    content = chunk.content or ""
    if chunk.chunk_type == ChunkType.HEADING:
        section_parts = [content]
        for following_chunk in following_chunks:
            if following_chunk.chunk_type == ChunkType.HEADING:
                break
            section_parts.append(following_chunk.content or "")
        content = "\n\n".join(section_parts)

    return DocumentEntityRecord(
        chunk_id=chunk.id,
        document_id=document.id,
        source_id=source.id,
        source_name=source.name,
        source_url=source.url,
        document_title=document.title,
        document_url=document.url,
        chunk_index=chunk.chunk_index,
        chunk_type=chunk.chunk_type,
        heading_path=tuple(chunk.heading_path or ()),
        language=chunk.language,
        content=content,
        created_at=chunk.created_at,
        updated_at=chunk.updated_at,
    )


async def get_document_by_url_for_org(
    _session: object,
    *,
    url: str,
    organization_id: UUID | str,
    source_id: UUID | str | None = None,
) -> CrawledDocument | None:
    clauses = ["url = $url", "organization_id = $organization_id"]
    params: dict[str, object] = {
        "url": url,
        "organization_id": str(organization_id),
    }
    if source_id is not None:
        clauses.append("source_id = $source_id")
        params["source_id"] = str(source_id)
    async with surreal_content_client() as client:
        record = await _select_one(
            client,
            f"SELECT * FROM crawled_documents WHERE {' AND '.join(clauses)} LIMIT 1;",  # noqa: S608
            **params,
        )
    return _document_from_record(record) if record is not None else None


async def save_crawled_document_record(
    _session: object,
    *,
    document: CrawledDocument,
) -> CrawledDocument:
    document.updated_at = _utcnow()
    async with surreal_content_client() as client:
        if document.organization_id is None:
            document.organization_id = await _organization_id_for_source(
                client,
                source_id=document.source_id,
            )
        try:
            record = await _replace_record(
                client,
                "crawled_documents",
                uuid=document.id,
                record=_document_record(document),
            )
        except RuntimeError as exc:
            if _is_uniqueness_error(str(exc)):
                raise ContentConflictError(str(exc)) from exc
            raise
    return _document_from_record(record)


async def save_document_chunks(
    _session: object,
    *,
    chunks: list[DocumentChunk],
) -> list[DocumentChunk]:
    """Save the chunks one after the other, in the order given."""
    async with surreal_content_client() as client:
        missing_scope_ids = sorted(
            {
                str(chunk.document_id)
                for chunk in chunks
                if chunk.organization_id is None or chunk.source_id is None
            }
        )
        scopes = await _document_scopes_by_id(client, missing_scope_ids)
        saved: list[DocumentChunk] = []
        for chunk in chunks:
            if chunk.organization_id is None or chunk.source_id is None:
                scope = scopes.get(str(chunk.document_id))
                if scope is None:
                    msg = f"Cannot resolve content scope for document {chunk.document_id}"
                    raise RuntimeError(msg)
                chunk.organization_id, chunk.source_id = scope
            chunk.updated_at = _utcnow()
            record = await _replace_record(
                client,
                "document_chunks",
                uuid=chunk.id,
                record=_chunk_record(chunk),
            )
            saved.append(_chunk_from_record(record))
    for organization_id in {str(chunk.organization_id) for chunk in saved}:
        invalidate_document_chunk_counts(organization_id)
    return saved


async def delete_document_chunks_for_document(
    _session: object,
    *,
    document_id: UUID,
    organization_id: UUID,
) -> None:
    async with surreal_content_client() as client:
        await _select_many(
            client,
            "DELETE FROM document_chunks "
            "WHERE document_id = $document_id AND organization_id = $organization_id;",
            document_id=str(document_id),
            organization_id=str(organization_id),
        )
    invalidate_document_chunk_counts(str(organization_id))


async def delete_crawled_document_record(
    _session: object,
    *,
    document_id: UUID,
    organization_id: UUID,
) -> tuple[CrawledDocument, int] | None:
    async with surreal_content_client() as client:
        record = await _select_one(
            client,
            "SELECT * FROM crawled_documents "
            "WHERE uuid = $document_id AND organization_id = $organization_id LIMIT 1;",
            document_id=str(document_id),
            organization_id=str(organization_id),
        )
        if record is None:
            return None

        document = _document_from_record(record)
        chunk_rows = await _select_many(
            client,
            "SELECT * FROM document_chunks "
            "WHERE document_id = $document_id AND organization_id = $organization_id;",
            document_id=str(document_id),
            organization_id=str(organization_id),
        )
        chunks_deleted = len(chunk_rows)

        await _execute_raw_transaction(
            client,
            "BEGIN TRANSACTION;\n"
            "DELETE FROM document_chunks "
            "WHERE document_id = $document_id AND organization_id = $organization_id;\n"
            "DELETE FROM crawled_documents "
            "WHERE uuid = $document_uuid AND organization_id = $organization_id;\n"
            "COMMIT TRANSACTION;",
            document_id=str(document_id),
            document_uuid=str(document.id),
            organization_id=str(organization_id),
        )

        await _select_many(
            client,
            "UPDATE crawl_sources SET "
            "document_count = math::max([0, document_count - 1]), "
            "chunk_count = math::max([0, chunk_count - $chunks_deleted]), "
            "updated_at = $now "
            "WHERE uuid = $source_id AND organization_id = $organization_id;",
            source_id=str(document.source_id),
            organization_id=str(organization_id),
            chunks_deleted=chunks_deleted,
            now=_utcnow(),
        )

    invalidate_document_chunk_counts(str(organization_id))
    return document, chunks_deleted


async def delete_crawl_source_record(
    _session: object,
    *,
    source_id: UUID,
    organization_id: UUID,
) -> tuple[CrawlSource, list[UUID]] | None:
    """Delete a source with its documents and chunks, and say which documents went."""
    async with surreal_content_client() as client:
        source_record = await _select_one(
            client,
            "SELECT * FROM crawl_sources "
            "WHERE uuid = $source_id AND organization_id = $organization_id LIMIT 1;",
            source_id=str(source_id),
            organization_id=str(organization_id),
        )
        if source_record is None:
            return None

        source = _source_from_record(source_record)
        document_ids: list[UUID] = []
        # Twice: a transaction doesn't see what a running crawl saves while it
        # runs, and the crawl still sees the source then, so it keeps its rows.
        for _ in range(2):
            rows = await _select_many_raw(
                client,
                # One block, which the client repeats when its commit loses a race.
                "RETURN {\n"
                "LET $documents = (SELECT uuid FROM crawled_documents "
                "WHERE source_id = $source_id AND organization_id = $organization_id);\n"
                "DELETE FROM document_chunks "
                "WHERE source_id = $source_id AND organization_id = $organization_id;\n"
                "DELETE FROM crawled_documents "
                "WHERE source_id = $source_id AND organization_id = $organization_id;\n"
                "DELETE FROM crawl_sources "
                "WHERE uuid = $source_uuid AND organization_id = $organization_id;\n"
                "RETURN $documents;\n"
                "};",
                source_id=str(source_id),
                source_uuid=str(source.id),
                organization_id=str(organization_id),
            )
            document_ids += [UUID(str(row["uuid"])) for row in rows]

    invalidate_document_chunk_counts(str(organization_id))
    return source, document_ids


async def _load_search_scope(
    *,
    organization_id: UUID | str,
    source_id: UUID | None,
    source_name: str | None,
) -> tuple[
    list[CrawlSource], dict[str, CrawlSource], dict[str, CrawledDocument], list[DocumentChunk]
]:
    async with surreal_content_client() as client:
        sources = await _load_sources_for_search_scope(
            client,
            organization_id=organization_id,
            source_id=source_id,
            source_name=source_name,
        )
        source_ids = [str(source.id) for source in sources]
        documents = await _load_documents_for_source_ids(client, source_ids)
        chunks = await _load_chunks_for_document_ids(
            client, [str(document.id) for document in documents]
        )

    sources_by_id = {str(source.id): source for source in sources}
    documents_by_id = {str(document.id): document for document in documents}
    return sources, sources_by_id, documents_by_id, chunks


async def search_rag_chunks(
    _session: object,
    *,
    query_embedding: list[float],
    organization_id: UUID | str,
    similarity_threshold: float,
    match_count: int,
    source_id: UUID | None = None,
    source_name: str | None = None,
    embedding_metadata: Mapping[str, object] | None = None,
) -> list[RagSearchRow]:
    if match_count <= 0:
        return []

    candidate_limit = _search_candidate_limit(match_count)
    knn_effort = knn_search_effort(candidate_limit, _CONTENT_KNN_EF_FLOOR)
    async with surreal_content_client() as client:
        sources = await _load_sources_for_search_scope(
            client,
            organization_id=organization_id,
            source_id=source_id,
            source_name=source_name,
        )
        if not sources:
            return []

        source_ids = [str(source.id) for source in sources]
        sources_by_id = {str(source.id): source for source in sources}
        # A vector-only endpoint has no lexical lane to hand the query to, so
        # it always runs; readiness only says whether unstamped chunks count.
        readiness = await chunk_vector_lane_readiness(
            client, str(organization_id), embedding_metadata
        )
        space_clause, space_params = _chunk_space_clause(
            embedding_metadata, admit_unstamped=readiness.admit_unstamped
        )
        rows = await _select_many_raw(
            client,
            "SELECT * FROM ("  # noqa: S608
            "SELECT uuid, organization_id, source_id, document_id, chunk_index, "
            "chunk_type, content, context, heading_path, language, has_entities, entity_ids, "
            "embedding_metadata, (1 - vector::distance::knn()) AS score "
            "FROM document_chunks WHERE organization_id = $organization_id "
            f"AND $source_ids CONTAINS source_id {space_clause}"
            f"AND embedding <|{candidate_limit}, {knn_effort}|> $query_embedding"
            ") WHERE score >= $similarity_threshold "
            "ORDER BY score DESC LIMIT $candidate_limit;",
            organization_id=str(organization_id),
            source_ids=source_ids,
            query_embedding=query_embedding,
            similarity_threshold=similarity_threshold,
            candidate_limit=candidate_limit,
            **space_params,
        )
        documents = await _load_search_documents_by_ids(
            client, _document_ids_from_search_rows(rows)
        )
        documents_by_id = {str(document.id): document for document in documents}

    return _hydrate_search_rows(
        rows,
        documents_by_id=documents_by_id,
        sources_by_id=sources_by_id,
    )[:match_count]


async def search_code_example_chunks(
    _session: object,
    *,
    query_embedding: list[float],
    organization_id: UUID | str,
    match_count: int,
    source_id: UUID | None = None,
    language: str | None = None,
    embedding_metadata: Mapping[str, object] | None = None,
) -> list[CodeSearchRow]:
    if match_count <= 0:
        return []

    candidate_limit = _search_candidate_limit(match_count)
    knn_effort = knn_search_effort(candidate_limit, _CONTENT_KNN_EF_FLOOR)
    language_clause, language_params = _code_chunk_clause(language)
    async with surreal_content_client() as client:
        sources = await _load_sources_for_search_scope(
            client,
            organization_id=organization_id,
            source_id=source_id,
            source_name=None,
        )
        if not sources:
            return []

        source_ids = [str(source.id) for source in sources]
        sources_by_id = {str(source.id): source for source in sources}
        # A vector-only endpoint has no lexical lane to hand the query to, so
        # it always runs; readiness only says whether unstamped chunks count.
        readiness = await chunk_vector_lane_readiness(
            client, str(organization_id), embedding_metadata
        )
        space_clause, space_params = _chunk_space_clause(
            embedding_metadata, admit_unstamped=readiness.admit_unstamped
        )
        rows = await _select_many_raw(
            client,
            "SELECT * FROM ("  # noqa: S608
            "SELECT uuid, organization_id, source_id, document_id, chunk_index, "
            "chunk_type, content, context, heading_path, language, has_entities, entity_ids, "
            "embedding_metadata, (1 - vector::distance::knn()) AS score "
            "FROM document_chunks WHERE organization_id = $organization_id "
            "AND $source_ids CONTAINS source_id"
            f"{language_clause} {space_clause}"
            f"AND embedding <|{candidate_limit}, {knn_effort}|> $query_embedding "
            ") "
            "ORDER BY score DESC LIMIT $candidate_limit;",
            organization_id=str(organization_id),
            source_ids=source_ids,
            query_embedding=query_embedding,
            candidate_limit=candidate_limit,
            **language_params,
            **space_params,
        )
        documents = await _load_search_documents_by_ids(
            client, _document_ids_from_search_rows(rows)
        )
        documents_by_id = {str(document.id): document for document in documents}

    return [
        (chunk, document, source_id, source_name, score)
        for chunk, document, source_name, source_id, score in _hydrate_search_rows(
            rows,
            documents_by_id=documents_by_id,
            sources_by_id=sources_by_id,
        )
    ][:match_count]


async def hybrid_search_chunks(
    _session: object,
    *,
    query_text: str,
    query_embedding: list[float] | None,
    organization_id: UUID | str,
    similarity_threshold: float,
    match_count: int,
    source_id: UUID | None = None,
    source_name: str | None = None,
    embedding_metadata: Mapping[str, object] | None = None,
) -> list[HybridSearchRow]:
    """Rank chunks by meaning and by words. Without a query vector, by words alone."""
    if match_count <= 0:
        return []

    candidate_limit = _search_candidate_limit(match_count)
    knn_effort = knn_search_effort(candidate_limit, _CONTENT_KNN_EF_FLOOR)
    async with surreal_content_client() as client:
        sources = await _load_sources_for_search_scope(
            client,
            organization_id=organization_id,
            source_id=source_id,
            source_name=source_name,
        )
        if not sources:
            return []

        source_ids = [str(source.id) for source in sources]
        sources_by_id = {str(source.id): source for source in sources}
        # The lexical lane below carries the query while the chunk plane has
        # too few vectors in the query's model for the vector lane to pay off.
        readiness = await chunk_vector_lane_readiness(
            client, str(organization_id), embedding_metadata
        )
        space_clause, space_params = _chunk_space_clause(
            embedding_metadata, admit_unstamped=readiness.admit_unstamped
        )
        vector_rows: list[SurrealRecord] = []
        if readiness.run and query_embedding is not None:
            vector_rows = await _select_many_raw(
                client,
                "SELECT * FROM ("  # noqa: S608
                "SELECT uuid, organization_id, source_id, document_id, chunk_index, "
                "chunk_type, content, context, heading_path, language, has_entities, entity_ids, "
                "embedding_metadata, (1 - vector::distance::knn()) AS score "
                "FROM document_chunks WHERE organization_id = $organization_id "
                f"AND $source_ids CONTAINS source_id {space_clause}"
                f"AND embedding <|{candidate_limit}, {knn_effort}|> $query_embedding"
                ") WHERE score >= $similarity_threshold "
                "ORDER BY score DESC LIMIT $candidate_limit;",
                organization_id=str(organization_id),
                source_ids=source_ids,
                query_embedding=query_embedding,
                similarity_threshold=similarity_threshold,
                candidate_limit=candidate_limit,
                **space_params,
            )
        lexical_rows = await _select_many_raw(
            client,
            "SELECT uuid, organization_id, source_id, document_id, chunk_index, "
            "chunk_type, content, context, heading_path, language, has_entities, "
            "entity_ids, search::score(0) AS score, "
            "search::highlight('<mark>', '</mark>', 0) AS snippet "
            "FROM document_chunks WHERE organization_id = $organization_id "
            "AND source_id INSIDE $source_ids "
            "AND content @0@ $search_query "
            "ORDER BY score DESC LIMIT $candidate_limit;",
            organization_id=str(organization_id),
            source_ids=source_ids,
            search_query=query_text.strip(),
            candidate_limit=candidate_limit,
        )
        document_ids = _document_ids_from_search_rows(vector_rows, lexical_rows)
        documents = await _load_search_documents_by_ids(client, document_ids)
        documents_by_id = {str(document.id): document for document in documents}

    vector_ranks = {str(row.get("uuid")): index for index, row in enumerate(vector_rows, start=1)}
    lexical_ranks = {str(row.get("uuid")): index for index, row in enumerate(lexical_rows, start=1)}
    vector_by_id = {str(row.get("uuid")): row for row in vector_rows}
    lexical_by_id = {str(row.get("uuid")): row for row in lexical_rows}

    combined: list[HybridSearchRow] = []
    for chunk_id in set(vector_by_id) | set(lexical_by_id):
        row = vector_by_id.get(chunk_id) or lexical_by_id.get(chunk_id)
        if row is None:
            continue
        chunk = _chunk_from_record(row)
        document = documents_by_id.get(str(chunk.document_id))
        if document is None:
            continue
        source = sources_by_id.get(str(document.source_id))
        if source is None:
            continue
        lexical_snippet = _coerce_optional_str(lexical_by_id.get(chunk_id, {}).get("snippet"))
        if lexical_snippet and chunk.snippet is None:
            chunk.snippet = lexical_snippet
        similarity = _coerce_float(vector_by_id.get(chunk_id, {}).get("score"))
        lexical = _coerce_float(lexical_by_id.get(chunk_id, {}).get("score"))
        combined.append((chunk, document, source.name, source.id, similarity, lexical))

    combined.sort(
        key=lambda row: (
            _combined_hybrid_score(
                vector_ranks.get(str(row[0].id)), lexical_ranks.get(str(row[0].id))
            ),
            row[4],
            row[5],
        ),
        reverse=True,
    )
    return combined[:match_count]
