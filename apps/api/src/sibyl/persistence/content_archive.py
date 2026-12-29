"""Content archive export/import helpers."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping, Sequence, Set
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

import structlog

from sibyl import config as config_module
from sibyl_core.backends.surreal import SurrealContentClient, bootstrap_content_schema
from sibyl_core.backends.surreal.id_lookups import RAW_CAPTURE_STATE_FOR_KEY
from sibyl_core.backends.surreal.records import (
    normalize_records as _normalize_records,
    query_error as _query_error,
)
from sibyl_core.backends.surreal.schema_embedding_states import REOPEN_EMBEDDING_STATES
from sibyl_core.backends.surreal.schema_invariants import (
    convert_declared_fields,
    drop_undeclared_fields as _drop_undeclared_fields,
    fetch_declared_fields,
    fetch_restore_fields,
    fetch_vector_field_dimension,
)
from sibyl_core.embeddings.provenance import leave_out_misfit_vector, mark_unverified_vector
from sibyl_core.memory_pipeline.observations import SourceKind
from sibyl_core.migrate import validation_receipt_archive
from sibyl_core.migrate.archive_lineage import LineageSection
from sibyl_core.migrate.archive_stream import (
    ArchiveSpool,
    PageReader,
    SourceCapture,
    SpooledCollection,
    Streamed,
    StreamedObject,
    capture_snapshot_rows,
    read_source_capture,
    spool_path,
    write_json_file,
)

if TYPE_CHECKING:
    from sibyl_core.services.source_archive_store import SourceRestorePlan

log = structlog.get_logger()

CONTENT_ARCHIVE_VERSION = "2.4"
_INTEGRITY_ARCHIVE_VERSIONS = {"2.0", "2.1", "2.2", "2.3", CONTENT_ARCHIVE_VERSION}
_VALIDATION_ARCHIVE_TABLES = frozenset(
    {"memory_validation_executions", "memory_validation_attempts"}
)
_DREAM_ARCHIVE_TABLES = frozenset({"dream_source_checkpoints", "dream_source_cursors"})
# sibylnet channel history, carried from content archive 2.4 on. Messages are
# kept forever, so an archive that predates them never wipes them either.
_NET_ARCHIVE_TABLES = frozenset({"net_messages", "net_threads"})
_PRE_NET_ARCHIVE_VERSIONS = frozenset({"1.0", "2.0", "2.1", "2.2", "2.3"})
_ARTIFACT_AND_CONTINUITY_TABLES = ("artifact_revisions", "continuity_subjects")
_NET_DATETIME_FIELDS = {
    "net_messages": ("created_at",),
    "net_threads": (
        "first_message_at",
        "last_message_at",
        "reflected_through",
        "reflection_claimed_at",
        "updated_at",
    ),
}


@dataclass(frozen=True)
class ContentArchiveTableSpec:
    name: str
    source_identity_field: str
    target_identity_field: str
    select_sql: str
    delete_by_identity_sql: str
    delete_all_sql: str
    create_sql: str


_CONTENT_ARCHIVE_TABLE_SPECS = (
    ContentArchiveTableSpec(
        name="crawl_sources",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM crawl_sources ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM crawl_sources WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM crawl_sources;",
        create_sql="CREATE crawl_sources CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="crawled_documents",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM crawled_documents ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM crawled_documents WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM crawled_documents;",
        create_sql="CREATE crawled_documents CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="document_chunks",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM document_chunks ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM document_chunks WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM document_chunks;",
        create_sql="CREATE document_chunks CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="entity",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM entity ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM entity WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM entity;",
        create_sql="CREATE entity CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="raw_captures",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM raw_captures ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM raw_captures WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM raw_captures;",
        create_sql="CREATE raw_captures CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="eval_attempts",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM eval_attempts ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM eval_attempts WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM eval_attempts;",
        create_sql="CREATE eval_attempts CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="eval_consolidations",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM eval_consolidations ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM eval_consolidations WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM eval_consolidations;",
        create_sql="CREATE eval_consolidations CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="api_idempotency_records",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM api_idempotency_records ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM api_idempotency_records WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM api_idempotency_records;",
        create_sql="CREATE api_idempotency_records CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="source_imports",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM source_imports ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM source_imports WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM source_imports;",
        create_sql="CREATE source_imports CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="content_changefeed_cursors",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM content_changefeed_cursors ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM content_changefeed_cursors WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM content_changefeed_cursors;",
        create_sql="CREATE content_changefeed_cursors CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="derived_from",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM derived_from ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM derived_from WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM derived_from;",
        create_sql="CREATE derived_from CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="chunk_of",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM chunk_of ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM chunk_of WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM chunk_of;",
        create_sql="CREATE chunk_of CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="supersedes",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM supersedes ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM supersedes WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM supersedes;",
        create_sql="CREATE supersedes CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="extracted_into",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM extracted_into ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM extracted_into WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM extracted_into;",
        create_sql="CREATE extracted_into CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="system_settings",
        source_identity_field="key",
        target_identity_field="key",
        select_sql="SELECT * FROM system_settings ORDER BY key ASC;",
        delete_by_identity_sql="DELETE FROM system_settings WHERE key = $identity;",
        delete_all_sql="DELETE FROM system_settings;",
        create_sql="CREATE system_settings CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="telemetry_rollups",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM telemetry_rollups ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM telemetry_rollups WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM telemetry_rollups;",
        create_sql="CREATE telemetry_rollups CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="backup_settings",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM backup_settings ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM backup_settings WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM backup_settings;",
        create_sql="CREATE backup_settings CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="backups",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM backups ORDER BY id ASC;",
        delete_by_identity_sql="DELETE FROM backups WHERE uuid = $identity;",
        delete_all_sql="DELETE FROM backups;",
        create_sql="CREATE backups CONTENT $record;",
    ),
)

_CONTENT_ARCHIVE_TABLE_SPECS += (
    ContentArchiveTableSpec(
        name="dream_source_checkpoints",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM dream_source_checkpoints ORDER BY id ASC;",
        delete_by_identity_sql="DELETE dream_source_checkpoints WHERE uuid = $identity;",
        delete_all_sql="DELETE dream_source_checkpoints;",
        create_sql="CREATE dream_source_checkpoints CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="dream_source_cursors",
        source_identity_field="organization_id",
        target_identity_field="organization_id",
        select_sql="SELECT * FROM dream_source_cursors ORDER BY id ASC;",
        delete_by_identity_sql="DELETE dream_source_cursors WHERE organization_id = $identity;",
        delete_all_sql="DELETE dream_source_cursors;",
        create_sql="CREATE dream_source_cursors CONTENT $record;",
    ),
)

_CONTENT_ARCHIVE_TABLE_SPECS += tuple(
    ContentArchiveTableSpec(
        name=name,
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql=f"SELECT * FROM {name} ORDER BY id ASC;",  # noqa: S608
        delete_by_identity_sql=f"DELETE {name} WHERE uuid = $identity;",
        delete_all_sql=f"DELETE {name};",
        create_sql=f"CREATE {name} CONTENT $record;",
    )
    for name in (
        "memory_validation_executions",
        "memory_validation_attempts",
        *_ARTIFACT_AND_CONTINUITY_TABLES,
    )
)

# A thread lives at a record keyed by the hash of its organization, channel
# and thread, the key every post upserts. A restore computes that key from
# the row's own fields, never from an archived one, so the next post lands on
# the restored row even when the archive predates the stored thread_key.
_NET_THREAD_RECORD = (
    "type::record(string::concat('net_threads:', crypto::sha256("
    "type::string([$record.organization_id, $record.channel, $record.thread]))))"
)
# A thread already in the destination keeps its later watermark and its pin:
# an older archive never rolls distillation back. Counts, first and last
# times and the pending mark are recomputed from the messages present once
# every row has landed (see _reconcile_restored_threads).
_NET_THREAD_MERGE = f"""
LET $thread = {_NET_THREAD_RECORD};
LET $current = (SELECT * FROM $thread)[0];
IF $current = NONE {{
    CREATE $thread CONTENT $record;
}} ELSE {{
    LET $archived_ns = $record.reflected_through_ns ?? -1;
    LET $current_ns = $current.reflected_through_ns ?? -1;
    LET $archived_later = $archived_ns > $current_ns
        OR ($archived_ns = $current_ns
            AND ($record.reflected_through_uuid ?? '') > ($current.reflected_through_uuid ?? ''));
    IF $archived_later {{
        UPDATE $thread SET
            reflected_through = $record.reflected_through,
            reflected_through_ns = $record.reflected_through_ns,
            reflected_through_uuid = $record.reflected_through_uuid,
            reflection_source_id = $record.reflection_source_id,
            reflection_skipped = $record.reflection_skipped ?? [],
            project_id = project_id ?? $record.project_id
        RETURN NONE;
    }} ELSE {{
        UPDATE $thread SET project_id = project_id ?? $record.project_id RETURN NONE;
    }};
}};
"""  # noqa: S608
_CONTENT_ARCHIVE_TABLE_SPECS += (
    ContentArchiveTableSpec(
        name="net_messages",
        source_identity_field="id",
        target_identity_field="uuid",
        select_sql="SELECT * FROM net_messages ORDER BY id ASC;",
        delete_by_identity_sql="DELETE net_messages WHERE uuid = $identity;",
        delete_all_sql="DELETE net_messages;",
        create_sql="CREATE net_messages CONTENT $record;",
    ),
    ContentArchiveTableSpec(
        name="net_threads",
        source_identity_field="thread_key",
        target_identity_field="thread_key",
        select_sql="SELECT * FROM net_threads ORDER BY id ASC;",
        delete_by_identity_sql=f"DELETE {_NET_THREAD_RECORD};",
        delete_all_sql="DELETE net_threads;",
        create_sql=f"CREATE {_NET_THREAD_RECORD} CONTENT $record;",
    ),
)

CONTENT_ARCHIVE_TABLES = tuple(spec.name for spec in _CONTENT_ARCHIVE_TABLE_SPECS)
_CONTENT_ARCHIVE_TABLES_BY_NAME = {spec.name: spec for spec in _CONTENT_ARCHIVE_TABLE_SPECS}
_BACKUP_ARCHIVE_TABLES = frozenset({"backup_settings", "backups"})
_GLOBAL_CONTENT_ARCHIVE_TABLES = frozenset({"system_settings", "telemetry_rollups"})
# Artifact retry receipts refer to immutable revisions, so both are retained.
_ARTIFACT_HISTORY = ("api_idempotency_records", "artifact_revisions")
_VALIDATIONS = "memory_validation_executions"
_RETAINED_OPERATION_TABLES = _VALIDATION_ARCHIVE_TABLES | frozenset(
    {"eval_attempts", "eval_consolidations", *_ARTIFACT_HISTORY}
)


@dataclass(frozen=True)
class _RecordOfWork:
    """How a record goes on after it was written.

    ``changes`` names what can change in it. ``further`` tells whether the record
    ``$archived`` is what the server's record ``$here`` became later.
    """

    changes: tuple[str, ...]
    further: str = "false"


def _grown(value: str) -> str:
    """Whether a value that grows as the work goes on is greater in the archive."""
    return " > ".join(f"({value.replace('$it', side)})" for side in ("$archived", "$here"))


# How far a validation is in each state; the ones that aren't named ended without an
# answer. An answer counts once it was returned, and one that waits for that is worth
# more than a failure.
_PROGRESS = {"running": 0, "recorded": 2, "fenced": 3, "returned": 4}
_ENDED = 1


# These records say what was done, and the server never forgets that. Between a
# backup and its restore the work goes on: a request gets its answer, an artifact
# another audience. The archive's record counts if it is what the server's became
# later, and else the server's. Only another piece of work under the same ID is a
# conflict.
_RECORDS_OF_WORK = {
    "api_idempotency_records": _RecordOfWork(
        ("response_status_code", "response_body"), _grown("$it.response_status_code != 102")
    ),
    "artifact_revisions": _RecordOfWork(("visibility",)),
    # Two servers can go on from one backup, and then a subject has another history
    # on each. A higher version doesn't say that it includes the changes made here.
    "continuity_subjects": _RecordOfWork(
        ("revision", "prior_revisions", "sources", "reasons", "version", "updated_at"),
        _grown("$it.version") + " AND ($archived.revision = $here.revision"
        " OR $archived.prior_revisions CONTAINS $here.revision)"
        " AND $archived.prior_revisions CONTAINSALL $here.prior_revisions"
        " AND $archived.sources CONTAINSALL $here.sources"
        " AND $archived.reasons.{reason_id, why, until, beneficiary, created_by}"
        " CONTAINSALL $here.reasons.{reason_id, why, until, beneficiary, created_by}"
        " AND $archived.reasons CONTAINSALL $here.reasons[WHERE settled_revision != NONE]",
    ),
    "dream_source_checkpoints": _RecordOfWork(
        ("prepared_json", "candidate_fingerprints", "completion_json"),
        _grown(
            "[$it.completion_json != NONE, $it.prepared_json != NONE, "
            "object::len($it.candidate_fingerprints ?? {})]"
        ),
    ),
    "dream_source_cursors": _RecordOfWork(("source_id", "revision"), _grown("$it.revision")),
    "eval_attempts": _RecordOfWork(
        (
            "receipt_sha256",
            "receipt_base64",
            "outcome_sha256",
            "transcript_sha256",
            "episode_sha256",
            "capture_id",
            "admitted_at",
        ),
        _grown("$it.receipt_sha256 != NONE"),
    ),
    "eval_consolidations": _RecordOfWork(
        ("promoted_entity_id",), _grown("$it.promoted_entity_id != NONE")
    ),
    "memory_validation_attempts": _RecordOfWork(
        ("outcome_json",), _grown("$it.outcome_json != NONE")
    ),
    # Whether one is purged counts too: see _Validation.
    "memory_validation_executions": _RecordOfWork(
        (
            "state",
            "claim_id",
            "result_json",
            "usage_json",
            "error_type",
            "error_detail",
            "recovery_key",
            "purged",
            "promotion_write_witness",
        ),
        _grown(f"{json.dumps(_PROGRESS)}[$it.state] ?? {_ENDED}"),
    ),
}
# Tables whose archived values are restored as they are: a message body or a
# thread name that reads like a timestamp stays text. Their datetimes are
# converted by name (see _exact_instants).
_RAW_VALUE_TABLES = _RETAINED_OPERATION_TABLES | _NET_ARCHIVE_TABLES
_CONTENT_RELATION_ARCHIVE_TABLES = frozenset(
    {"derived_from", "chunk_of", "supersedes", "extracted_into"}
)
# These rows hold record ids of the store that the archive was made from, so they
# aren't copied: _restore_links writes the links, and their anchors, again.
_LINK_ARCHIVE_TABLES = _CONTENT_RELATION_ARCHIVE_TABLES | {"entity"}


@dataclass(frozen=True)
class ContentArchiveRestoreResult:
    """Summary of one content archive restore."""

    success: bool
    tables_restored: int
    rows_restored: int
    errors: list[str] = field(default_factory=list)
    dropped_fields: dict[str, list[str]] = field(default_factory=dict)
    integrity_conflicts: list[dict[str, str]] = field(default_factory=list)
    quarantined: list[dict[str, str]] = field(default_factory=list)
    embedding_repair: dict[str, dict[str, int | str]] = field(default_factory=dict)


async def _repair_restored_capture_embeddings(
    client: SurrealContentClient,
    organizations: Sequence[str],
) -> dict[str, dict[str, int | str]]:
    """Give restored raw captures their vector before the scheduler's next pass.

    Archived rows carry no embedding, so without this a restore leaves raw
    recall lexical-only until the lifecycle job happens to run. The repair
    runs on the restore's own client so it reaches the rows that just landed.
    A repair failure is recorded per organization and never fails the restore.
    """
    from sibyl_core.services.content_raw_embedding_repair import repair_raw_capture_embeddings

    # The chunk plane's verdict weighs raw capture stamps photographed when the
    # content schema upgraded, so restamping restored captures cannot sway it.
    receipts: dict[str, dict[str, int | str]] = {}
    for organization_id in organizations:
        try:
            result = await repair_raw_capture_embeddings(organization_id, client=client)
        except Exception as exc:
            log.warning(
                "content_archive_restore_embedding_repair_failed",
                organization_id=organization_id,
                error_type=type(exc).__name__,
            )
            receipts[organization_id] = {"error": type(exc).__name__}
        else:
            receipts[organization_id] = dict(asdict(result))
    return receipts


async def _restored_embedding_follow_up(
    client: SurrealContentClient,
    tables: Mapping[str, object],
    scope: Sequence[str] | None,
    *,
    repair_captures: bool,
) -> dict[str, dict[str, int | str]]:
    await _reopen_restored_planes(client, tables, scope)
    if not repair_captures:
        return {}
    return await _repair_restored_capture_embeddings(
        client, _restored_capture_organizations(tables, scope)
    )


async def _reopen_restored_planes(
    client: SurrealContentClient,
    tables: Mapping[str, object],
    scope: Sequence[str] | None,
) -> None:
    """Send the embedding passes back over the chunks and captures a restore just wrote.

    A plane that already finished a pass, chunk sweep and raw capture repair
    alike, would otherwise skip its walk until the verify interval lapses.
    A failure here only delays that, so it never fails the restore.
    """
    organizations = list(
        dict.fromkeys(
            [
                *_restored_row_organizations(tables, "document_chunks", scope),
                *_restored_capture_organizations(tables, scope),
            ]
        )
    )
    if not organizations:
        return
    try:
        await client.execute_query(REOPEN_EMBEDDING_STATES, organizations=organizations)
    except Exception as exc:
        log.warning(
            "content_archive_restore_embedding_reopen_failed",
            error_type=type(exc).__name__,
        )


def _restored_row_organizations(
    tables: Mapping[str, object], table: str, scope: Sequence[str] | None
) -> list[str]:
    rows = tables.get(table)
    seen: dict[str, None] = {}
    for row in rows if isinstance(rows, list) else []:
        organization_id = row.get("organization_id") if isinstance(row, dict) else None
        if isinstance(organization_id, str) and organization_id.strip():
            seen.setdefault(organization_id.strip(), None)
    if scope is not None:
        allowed = {str(item) for item in scope}
        return [organization_id for organization_id in seen if organization_id in allowed]
    return list(seen)


def _restored_capture_organizations(
    tables: Mapping[str, object], scope: Sequence[str] | None
) -> list[str]:
    return _restored_row_organizations(tables, "raw_captures", scope)


def build_surreal_content_client() -> SurrealContentClient:
    """Build a Surreal content client from application settings."""

    return SurrealContentClient(
        url=config_module.settings.resolved_surreal_url,
        username=config_module.settings.surreal_username,
        password=config_module.settings.surreal_password.get_secret_value(),
        token=config_module.settings.surreal_token.get_secret_value(),
        pool_size=config_module.settings.surreal_client_pool_size("content"),
    )


def _serialize_value(value: object) -> object:
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return _serialize_value(value.value)
    if isinstance(value, dict):
        return {str(key): _serialize_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_serialize_value(item) for item in value]
    return value


def _deserialize_value(value: object) -> object:
    if isinstance(value, dict):
        return {str(key): _deserialize_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_deserialize_value(item) for item in value]
    if isinstance(value, str):
        if "T" not in value and not value.endswith("Z"):
            return value
        normalized = value.replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return value
        if parsed.tzinfo is not None:
            return parsed.astimezone(UTC).replace(tzinfo=None)
        return parsed
    return value


def _restore_value_types(
    spec: ContentArchiveTableSpec,
    row: Mapping[str, object],
    record: dict[str, object],
    vector_size: int | None,
) -> None:
    """Give the values JSON cannot type their store types back."""
    if spec.name == "document_chunks":
        record["embedding"] = _deserialize_vector(record.get("embedding"))
        # Archives from before chunk stamps carry vectors of unknown origin.
        mark_unverified_vector(record, has_vector=bool(record.get("embedding")))
        leave_out_misfit_vector(record, "embedding", vector_size)
    elif spec.name in _NET_ARCHIVE_TABLES:
        # A missing thread is the threadless one, as the schema defaults it;
        # the thread's record key is computed from it.
        if not isinstance(record.get("thread"), str):
            record["thread"] = ""
        _exact_instants(spec, row, record)


def _exact_instants(
    spec: ContentArchiveTableSpec, row: Mapping[str, object], record: dict[str, object]
) -> None:
    """Put a sibylnet row's datetimes back to the nanosecond.

    They travel as the server's own text (see ``_content_archive_projection``)
    because a decoded datetime keeps microseconds, and the feed orders and
    pages on created_ns, which the schema derives from created_at: rebuilt
    from that text, every cursor issued before the backup still points
    between the same two messages.
    """
    from surrealdb import Datetime

    for name in _NET_DATETIME_FIELDS.get(spec.name, ()):
        value = row.get(name)
        if isinstance(value, str) and value:
            record[name] = Datetime(value)
        else:
            record.pop(name, None)


def _archived_record(
    spec: ContentArchiveTableSpec, row: dict[str, object], datetimes: frozenset[str]
) -> dict[str, object]:
    """The row to write: archived values as they are, declared datetimes as instants.

    Only fields the schema declares as datetimes are instants; text that
    reads like one (a title, a chunk, a setting) stays text. Retained history
    keeps every archived value and converts its own datetimes in SQL, and
    sibylnet rows keep theirs for _exact_instants to convert by name.
    """
    record = {
        key: value
        for key, value in row.items()
        if not (
            spec.source_identity_field != spec.target_identity_field
            and key == spec.source_identity_field
        )
    }
    if spec.name in _RAW_VALUE_TABLES:
        return record
    return convert_declared_fields(record, datetimes, _deserialize_value)


def _deserialize_vector(value: object) -> list[float] | object:
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text.startswith("[") or not text.endswith("]"):
        return value
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return value
    if not isinstance(parsed, list):
        return value
    out: list[float] = []
    for item in parsed:
        if isinstance(item, bool):
            return value
        if isinstance(item, int | float):
            out.append(float(item))
            continue
        return value
    return out


def _content_row_sort_key(spec: ContentArchiveTableSpec, row: dict[str, object]) -> str:
    value = row.get(spec.target_identity_field) or row.get(spec.source_identity_field)
    if value is not None:
        return str(value)
    return json.dumps(row, sort_keys=True, default=str)


def _sort_content_rows(
    spec: ContentArchiveTableSpec,
    rows: list[dict[str, object]],
) -> list[dict[str, object]]:
    return sorted(rows, key=lambda row: _content_row_sort_key(spec, row))


def _coerce_archive_bool(value: object) -> bool | None:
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
    return None


def _resolve_archive_database_dump_value(row: dict[str, object]) -> bool | None:
    return _coerce_archive_bool(row.get("include_database_dump"))


def _normalize_backup_archive_flags(row: dict[str, object]) -> dict[str, object]:
    normalized = dict(row)
    normalized.pop("include_postgres", None)
    normalized["include_database_dump"] = False
    normalized["include_graph"] = True
    return normalized


def _normalize_content_archive_export_row(
    spec: ContentArchiveTableSpec,
    row: dict[str, object],
) -> dict[str, object]:
    normalized = dict(row)
    if spec.name not in _BACKUP_ARCHIVE_TABLES:
        return normalized

    return _normalize_backup_archive_flags(normalized)


def _normalize_content_archive_restore_row(
    spec: ContentArchiveTableSpec,
    row: dict[str, object],
) -> dict[str, object]:
    normalized = dict(row)
    if spec.name not in _BACKUP_ARCHIVE_TABLES:
        return normalized

    return _normalize_backup_archive_flags(normalized)


def _content_archive_projection(spec: ContentArchiveTableSpec) -> str:
    projection = "*"
    for name in _NET_DATETIME_FIELDS.get(spec.name, ()):
        projection += f", IF {name} != NONE {{ type::string({name}) }} ELSE {{ NONE }} AS {name}"
    if spec.name in _RETAINED_OPERATION_TABLES:
        projection += ", type::string(created_at) AS created_at"
        if spec.name == "eval_attempts":
            projection += (
                ", IF admitted_at != NONE { type::string(admitted_at) } "
                "ELSE { NONE } AS admitted_at"
            )
    return projection


def _content_archive_export_query(
    spec: ContentArchiveTableSpec,
    organization_id: str | None,
) -> tuple[str, dict[str, object]] | None:
    query = f"SELECT {_content_archive_projection(spec)} FROM {spec.name}"  # noqa: S608
    if organization_id is None:
        return query + ";", {}
    if spec.name in _GLOBAL_CONTENT_ARCHIVE_TABLES:
        return None
    return (
        query + " WHERE organization_id = $organization_id;",
        {"organization_id": organization_id},
    )


_AUXILIARY_CHANGED = "archive auxiliary destination changed before restore"


async def _plan_auxiliary_cleanup(
    client, organization_id: str | None, *, keep: frozenset[str] = frozenset()
) -> list:
    """Page the auxiliary rows a clean restore wipes; relation tables go first.

    Tables in ``keep`` are left alone: the archive did not capture them, so
    wiping them would lose rows it cannot put back.
    """
    from sibyl_core.services.source_archive_store import plan_cleanup

    wipe_specs = sorted(
        [
            spec
            for spec in _CONTENT_ARCHIVE_TABLE_SPECS
            if spec.name != "raw_captures"
            and spec.name not in keep
            and spec.name not in _RETAINED_OPERATION_TABLES
            and spec.name not in _DREAM_ARCHIVE_TABLES
            and (organization_id is None or spec.name not in _GLOBAL_CONTENT_ARCHIVE_TABLES)
        ],
        key=lambda spec: spec.name not in _CONTENT_RELATION_ARCHIVE_TABLES,
    )
    pages = []
    by_table: dict[str, list] = {}
    for spec in wipe_specs:
        by_table[spec.name] = await plan_cleanup(
            client.execute_query,
            spec.name,
            organization_field="organization_id",
            scope="true" if organization_id is None else "organization_id = $organization_id",
            keep=lambda _identity: False,
            **({} if organization_id is None else {"organization_id": organization_id}),
        )
    for spec in wipe_specs:
        if spec.name not in _NET_ARCHIVE_TABLES:
            pages += by_table[spec.name]
    # Channels are wiped last and threads first, in one page: a post or a
    # distillation pass changes only thread rows (messages never change), so
    # a clean restore racing one is refused before it deletes any message,
    # and the channels stay exactly as they were.
    threads = list(by_table.get("net_threads", []))
    if threads:
        pages.append(await _single_cleanup_page(client, threads))
    pages += by_table.get("net_messages", [])
    return pages


async def _single_cleanup_page(client, pages: list):
    """One cleanup page, deleted in one transaction, holding every row of ``pages``."""
    from sibyl_core.services.source_archive_store import CleanupPage, cleanup_digest

    records = [record for page in pages for record in page.records]
    return CleanupPage(
        records=records,
        digest=await cleanup_digest(client.execute_query, records),
        keys=[key for page in pages for key in page.keys],
    )


@dataclass(frozen=True)
class _AuxiliaryRow:
    """One checked auxiliary write and the identity it lands on."""

    table: str
    identity_field: str
    identity: str
    statement: str
    parameters: dict[str, object]
    record: dict[str, object]
    # Read-only conflict check against retained destination history, if any.
    check: str | None = None


async def _check_auxiliary_ownership(client, rows: list[_AuxiliaryRow], organization_id: str):
    """Refuse, before any write, an archive row whose identity another organization holds."""
    from sibyl_core.backends.surreal.in_clumps import clumped
    from sibyl_core.services.source_archive_store import restore_batches

    by_table: dict[tuple[str, str], list[str]] = {}
    for row in rows:
        by_table.setdefault((row.table, row.identity_field), []).append(row.identity)
    for (table, identity_field), identities in by_table.items():
        for batch in restore_batches(identities):
            lookup, parameters = clumped(
                f"SELECT VALUE organization_id FROM {table} "  # noqa: S608
                f"WHERE {identity_field} IN $identities",
                "identities",
                batch,
            )
            owners = await client.execute_query(f"RETURN {lookup};", **parameters)
            if not isinstance(owners, list):
                raise TypeError("archive auxiliary ownership read returned an invalid shape")
            if any(owner != organization_id for owner in owners):
                raise ValueError("archive identity belongs to another organization")


@dataclass(frozen=True)
class _Validation:
    """An archived validation, and what the server's own record of it makes of that."""

    archived: dict[str, Any]
    request: dict[str, Any]
    here: dict[str, Any] | None
    # Whether the server's record becomes the archive's.
    taken: bool
    # Whether the server has another answer, and whether the archive's is the one that
    # it has afterwards. Only an answer that was returned counts.
    differs: bool
    counts: bool


def _validation(archived: dict[str, Any], here: dict[str, Any] | None) -> _Validation:
    """Decide which record of a validation stays.

    One is purged when a memory of it is deleted. What was purged here doesn't come
    back, and a purge elsewhere says nothing about the memories here.
    """
    text = archived.get("result_json")
    answer = None if text is None else hashlib.sha256(str(text).encode()).hexdigest()
    differs = here is not None and not here["purged"] and here["answer"] != answer
    taken = here is None or (
        not archived["purged"]
        and not here["purged"]
        and _PROGRESS.get(archived["state"], _ENDED) > _PROGRESS.get(here["state"], _ENDED)
    )
    has_it = here is None or (here["state"] == "returned" and not here["purged"] and not differs)
    return _Validation(
        archived=archived,
        request=json.loads(archived["request_json"]),
        here=here,
        taken=taken,
        differs=differs,
        counts=archived["state"] == "returned" and (taken or has_it),
    )


async def _validations(client, rows: list[_AuxiliaryRow]) -> dict[str, _Validation]:
    """The archive's validations, each after those whose answers it goes on from."""
    from sibyl_core.backends.surreal.in_clumps import clumped
    from sibyl_core.services.source_archive_store import restore_batches

    archived = {
        row.identity: cast("dict[str, Any]", row.record)
        for row in rows
        if row.table == _VALIDATIONS
    }
    here: dict[str, dict[str, Any]] = {}
    for batch in restore_batches(list(archived)):
        lookup, parameters = clumped(
            "SELECT uuid, state, purged, recovery_key, "
            "IF result_json != NONE { crypto::sha256(result_json) } ELSE { NONE } AS answer "
            "FROM memory_validation_executions WHERE uuid IN $executions",
            "executions",
            batch,
        )
        found = await client.execute_query(f"RETURN {lookup};", **parameters)
        here |= {row["uuid"]: {"answer": None, "recovery_key": None, **row} for row in found}
    return {
        identity: _validation(record, here.get(identity)) for identity, record in archived.items()
    }


_DELETED_CAPTURES = (
    "RETURN array::flatten(array::map($keys, |$key| "  # noqa: S608
    "(SELECT organization_id, source_id FROM "
    + RAW_CAPTURE_STATE_FOR_KEY
    + " WHERE organization_id = $key.org AND source_id = $key.id AND deleted = true)));"
)


async def _deleted_here(client, validations: Mapping[str, _Validation]) -> set[tuple[str, str]]:
    """The memories of these validations that were deleted on this server."""
    from sibyl_core.services.source_archive_store import restore_batches

    read = {
        (str(it.archived["organization_id"]), source)
        for it in validations.values()
        for source in it.archived["source_ids"]
    }
    deleted = set()
    for batch in restore_batches(sorted(read)):
        states = await client.execute_query(
            _DELETED_CAPTURES,
            keys=[{"org": organization, "id": source} for organization, source in batch],
        )
        deleted |= {(state["organization_id"], state["source_id"]) for state in states}
    return deleted


def _suggestions(integrity: object) -> dict[str, str]:
    """The archive's suggestions, each with the validation that it was made from."""
    derivations = integrity.get("derivations") if isinstance(integrity, dict) else None
    return {
        str(made["target_id"]): str(made["origin_execution_id"])
        for made in derivations or []
        if made.get("origin_execution_id")
    }


def _what_counts(
    validations: Mapping[str, _Validation],
    suggestions: Mapping[str, str],
    deleted: Set[tuple[str, str]],
) -> tuple[set[str], frozenset[str]]:
    """The validations whose answer in the archive counts here, and the suggestions left out.

    Two servers can go on from one backup and ask a model the same. The answer that
    is here stays, and so does a deletion. What the archive made from another answer,
    or from a memory that was deleted here, stays out, with everything that was made
    from it in turn. A suggestion that names a validation without its answer would
    also hold up the server's next backup.
    """
    from sibyl_core.services.validation_dependencies import direct_dependencies

    left_out: frozenset[str] = frozenset()
    while True:
        counting: set[str] = set()
        for identity, it in validations.items():
            organization = str(it.archived["organization_id"])
            if (
                it.counts
                and not any(
                    source in left_out or (organization, source) in deleted
                    for source in it.archived["source_ids"]
                )
                and all(prior.execution_id in counting for prior in direct_dependencies(it.request))
            ):
                counting.add(identity)
        out = frozenset(it for it, origin in suggestions.items() if origin not in counting)
        if out == left_out:
            return counting, out
        left_out = out


def _records_to_write(
    plan: SourceRestorePlan,
    rows: list[_AuxiliaryRow],
    validations: Mapping[str, _Validation],
    counting: Set[str],
) -> list[_AuxiliaryRow]:
    """Treat what the dream job recorded about memories that aren't here as the server does.

    A memory that was deleted stays deleted. Its checkpoints go with it, and a
    validation that read it is purged, with those that go on from its answer. The
    purged row stays: the suggestion that was made from the validation names it, and
    a backup without it can't be restored.
    """
    from sibyl_core.services.validation_dependencies import direct_dependencies

    readable: set[str] = set()
    purged = 0
    written = []
    for row in rows:
        record = row.record
        if row.table == "dream_source_checkpoints":
            source = {**json.loads(str(record["request_json"])), "source_id": record["source_id"]}
            if not plan.has_sources(record["organization_id"], [source]):
                continue
        elif row.table == _VALIDATIONS:
            it = validations[row.identity]
            stands = plan.has_sources(
                record["organization_id"], it.request["source_bindings"]
            ) and all(prior.execution_id in readable for prior in direct_dependencies(it.request))
            if stands and row.identity in counting and not record["purged"]:
                readable.add(row.identity)
            if not it.taken:
                continue
            if not stands and not record["purged"]:
                purged += 1
                for text in ("result_json", "recovery_key", "error_detail"):
                    record.pop(text, None)
                record["purged"] = True
        written.append(row)
    if purged or len(written) < len(rows):
        log.info(
            "content_archive_restore_records_of_work",
            purged=purged,
            left_out=len(rows) - len(written),
        )
    return written


def _receipts_to_publish(
    pending: list[tuple[str, str, bytes]], validations: Mapping[str, _Validation]
) -> tuple[list[tuple[str, str, bytes]], set[str]]:
    """The archive's receipts to publish, and the requests that have no record here.

    A receipt holds an answer until its record has it. Where the archive's record takes
    the place of the server's, it has the answer already.
    """
    by_request = {it.archived["request_json"]: it for it in validations.values()}
    publish = []
    for receipt in pending:
        request, key, _ciphertext = receipt
        it = by_request[request]
        same_run = it.here is None or (
            not it.taken
            and not it.differs
            and (it.here["recovery_key"], it.here["state"]) == (key, it.archived["state"])
        )
        # What was purged since has no receipt.
        if same_run and not it.archived["purged"]:
            publish.append(receipt)
    return publish, {request for request, it in by_request.items() if it.here is None}


async def _drop_receipts_of_other_runs(client, validations: Mapping[str, _Validation]) -> None:
    """Drop the server's receipts whose records became the archive's.

    A receipt that doesn't fit its record spoils a backup. It goes after the records are
    written, because until then it can hold the only answer that the server has.
    """
    from sibyl_core.backends.surreal.in_clumps import clumped
    from sibyl_core.services import validation_receipts
    from sibyl_core.services.source_archive_store import restore_batches

    requests = {identity: it.archived["request_json"] for identity, it in validations.items()}
    receipts = await asyncio.to_thread(validation_receipts.capture_many, requests.values())
    held = [identity for identity, request in requests.items() if receipts[request] is not None]
    for batch in restore_batches(held):
        lookup, parameters = clumped(
            "SELECT uuid, request_json, recovery_key, result_json "
            "FROM memory_validation_executions WHERE uuid IN $executions",
            "executions",
            batch,
        )
        rows = await client.execute_query(f"RETURN {lookup};", **parameters)
        await asyncio.to_thread(
            validation_receipt_archive.drop_receipts_of_other_runs, rows, receipts
        )


async def _check_auxiliary_history(client, rows: list[_AuxiliaryRow], *, clean: bool) -> None:
    """Refuse, before any write, an archive row that is other work than the server's row."""
    from sibyl_core.services.source_archive_store import restore_batches

    checks = [
        row
        for row in rows
        if row.check is not None and not (clean and row.table == "continuity_subjects")
    ]
    for batch in restore_batches(checks):
        parameters: dict[str, object] = {}
        for row in batch:
            parameters.update(row.parameters)
        await client.execute_query("\n".join(str(row.check) for row in batch), **parameters)


async def _export_surreal_content_archive_payload(
    organization_id: str | UUID | None = None,
) -> dict[str, object]:
    tables: dict[str, list[dict[str, object]]] = {}
    row_counts: dict[str, int] = {}
    client = build_surreal_content_client()

    try:
        org_id = str(organization_id) if organization_id is not None else None
        history = await _read_artifact_history(client, org_id)
        for spec in _CONTENT_ARCHIVE_TABLE_SPECS:
            query = _content_archive_export_query(spec, org_id)
            if query is None:
                tables[spec.name] = []
                row_counts[spec.name] = 0
                continue
            rows = await _read_content_table(client, spec, query, history)
            tables[spec.name] = rows
            row_counts[spec.name] = len(rows)
        from sibyl_core.memory_pipeline.observations import SourceKind
        from sibyl_core.migrate.source_integrity import validate_integrity_archive
        from sibyl_core.services.source_archive_store import export_source_integrity

        integrity = await export_source_integrity(
            client.execute_query,
            kind=SourceKind.RAW_CAPTURE,
            organizations=[org_id] if org_id is not None else None,
        )
        raw_rows, _, _ = validate_integrity_archive(
            integrity, kind=SourceKind.RAW_CAPTURE, organizations=integrity["organizations"]
        )
        tables["raw_captures"] = [
            {
                key: _serialize_value(value)
                for key, value in row.items()
                if key != "archive_record_key"
            }
            for row in raw_rows
        ]
        row_counts["raw_captures"] = len(raw_rows)
        receipt_section = await _capture_validation_receipts(
            client, org_id, tables["memory_validation_executions"]
        )
    finally:
        await client.close()

    return {
        "version": CONTENT_ARCHIVE_VERSION,
        "source_integrity": integrity,
        "validation_receipts": receipt_section,
        "created_at": datetime.now(UTC).isoformat(),
        "organization_id": str(organization_id) if organization_id is not None else None,
        "tables": tables,
        "row_counts": row_counts,
        "total_rows": sum(row_counts.values()),
    }


async def _read_artifact_history(
    client: SurrealContentClient, organization_id: str | None
) -> dict[str, list[dict[str, object]]]:
    """Without a paged snapshot, read revisions and their retry receipts in one statement."""
    fields = []
    params = {}
    for name in _ARTIFACT_HISTORY:
        spec = _CONTENT_ARCHIVE_TABLES_BY_NAME[name]
        query = _content_archive_export_query(spec, organization_id)
        assert query is not None
        statement, bindings = query
        params.update(bindings)
        fields.append(f"{name}: ({statement.removesuffix(';')})")
    sql = "RETURN {" + ", ".join(fields) + "};"
    result = _unwrap_return(await client.execute_query(sql, **params))
    if not isinstance(result, dict) or not all(
        isinstance(result.get(name), list) for name in _ARTIFACT_HISTORY
    ):
        raise ValueError("Invalid artifact history snapshot")
    return {
        name: _content_export_rows(_CONTENT_ARCHIVE_TABLES_BY_NAME[name], result[name])
        for name in _ARTIFACT_HISTORY
    }


async def _read_content_table(
    client: SurrealContentClient,
    spec: ContentArchiveTableSpec,
    query: tuple[str, dict[str, object]],
    history: dict[str, list[dict[str, object]]] | None = None,
) -> list[dict[str, object]]:
    if history is not None and spec.name in history:
        return history.pop(spec.name)
    statement, params = query
    result = await client.execute_query(statement, **params)
    error = _query_error(result)
    if error is not None:
        raise RuntimeError(error)
    return _sort_content_rows(spec, _content_export_rows(spec, result))


def _content_export_rows(spec: ContentArchiveTableSpec, result: object) -> list[dict[str, object]]:
    return [
        _normalize_content_archive_export_row(
            spec,
            {str(key): _serialize_value(value) for key, value in row.items()},
        )
        for row in _normalize_records(result)
    ]


async def _capture_validation_receipts(
    client: SurrealContentClient,
    organization_id: str | None,
    receipt_rows: list[dict[str, object]],
) -> dict[str, object]:
    """Capture the receipts these executions name, then prove the executions held still."""
    receipt_section = await asyncio.to_thread(validation_receipt_archive.capture, receipt_rows)
    spec = _CONTENT_ARCHIVE_TABLES_BY_NAME["memory_validation_executions"]
    receipt_query = _content_archive_export_query(spec, organization_id)
    assert receipt_query is not None
    statement, params = receipt_query
    current = await client.execute_query(statement, **params)
    current_rows = _sort_content_rows(
        spec,
        [
            {str(key): _serialize_value(value) for key, value in row.items()}
            for row in _normalize_records(current)
        ],
    )
    if _query_error(current) is not None or current_rows != receipt_rows:
        raise ValueError("Validation executions changed during receipt archive capture")
    return receipt_section


async def export_content_archive_payload(
    organization_id: str | UUID | None = None,
) -> dict[str, object]:
    """Export Surreal content/operations tables into a JSON-safe payload."""

    return await _export_surreal_content_archive_payload(organization_id)


class ContentArchiveCapture:
    """One organization's content backup, captured to a spool and written as content.json.

    The document is the payload ``export_content_archive_payload`` returns for
    the organization, after the joint lineage seal the API backup applies.
    """

    def __init__(self, organization_id: str, workdir: Path) -> None:
        self.organization_id = organization_id
        self._spool = ArchiveSpool(spool_path(workdir, "content"))
        self.source = SourceCapture(SourceKind.RAW_CAPTURE, organization_id, self._spool)
        self._tables: dict[str, SpooledCollection] = {}
        self._executions: list[dict[str, object]] = []
        self._receipts: dict[str, object] = {}
        self.created_at = ""
        # The URL scheme when content was read in one statement per table, not paged.
        self.unpaged_scheme: str | None = None

    @property
    def lineage(self) -> LineageSection:
        return self.source.lineage

    @property
    def quarantined(self) -> list[dict[str, str]]:
        return []

    def finish(self, executions: list[dict[str, object]], receipts: dict[str, object]) -> None:
        self._executions = executions
        self._receipts = receipts
        self.created_at = datetime.now(UTC).isoformat()

    def add_table_rows(self, spec: ContentArchiveTableSpec, rows: list[dict[str, object]]) -> None:
        collection = self._tables.setdefault(spec.name, SpooledCollection(self._spool, (False,)))
        for row in rows:
            collection.add((_content_row_sort_key(spec, row),), row)

    def _table(self, spec: ContentArchiveTableSpec) -> tuple[Streamed | list, int]:
        if spec.name == "raw_captures":
            rows = (
                {
                    key: _serialize_value(value)
                    for key, value in row.items()
                    if key != "archive_record_key"
                }
                for row in self.source.decoded_rows(set())
            )
            return Streamed(rows), self.source.row_count
        if spec.name == "memory_validation_executions":
            return self._executions, len(self._executions)
        collection = self._tables.get(spec.name)
        if collection is None:
            return [], 0
        return Streamed(collection.ordered()), len(collection)

    def document(self, report: list[dict[str, str]]) -> StreamedObject:
        tables = {spec.name: self._table(spec) for spec in _CONTENT_ARCHIVE_TABLE_SPECS}
        row_counts = {name: count for name, (_, count) in tables.items()}
        return StreamedObject(
            [
                ("version", CONTENT_ARCHIVE_VERSION),
                ("source_integrity", self.source.section(set(self.lineage.flagged))),
                ("validation_receipts", self._receipts),
                ("created_at", self.created_at),
                ("organization_id", self.organization_id),
                ("tables", StreamedObject([(name, rows) for name, (rows, _) in tables.items()])),
                ("row_counts", row_counts),
                ("total_rows", sum(row_counts.values())),
                (
                    "lineage_validation",
                    [row for row in report if row["source_kind"] == self.source.kind.value],
                ),
            ]
        )

    def write(self, path: Path, report: list[dict[str, str]]) -> int:
        return write_json_file(path, self.document(report))

    def close(self) -> None:
        self._spool.close()


async def capture_content_archive(*, organization_id: str, workdir: Path) -> ContentArchiveCapture:
    """Capture an organization's content tables and raw capture lineage through disk.

    Tables and the raw capture ledger are read in pages inside one read
    transaction, so neither SurrealDB nor this process holds a whole table.
    Validation executions keep their own read, receipt capture and re-read,
    which proves no execution moved while its receipt was copied.
    """
    from sibyl_core.services.source_archive_store import read_source_archive_snapshot

    capture = ContentArchiveCapture(organization_id, workdir)
    client = build_surreal_content_client()
    try:
        async with client.read_snapshot() as execute:
            reader = PageReader(execute) if execute is not None else None
            if reader is None:
                capture.unpaged_scheme = client.url_scheme
                history = await _read_artifact_history(client, organization_id)
            for spec in _CONTENT_ARCHIVE_TABLE_SPECS:
                query = _content_archive_export_query(spec, organization_id)
                if query is None or spec.name in {"raw_captures", "memory_validation_executions"}:
                    continue
                if reader is None:
                    capture.add_table_rows(
                        spec, await _read_content_table(client, spec, query, history)
                    )
                    continue
                async for page in reader.pages(
                    spec.name,
                    fields=_content_archive_projection(spec),
                    where="organization_id = $organization_id",
                    params={"organization_id": organization_id},
                ):
                    capture.add_table_rows(spec, _content_export_rows(spec, page))
            if reader is None:
                capture_snapshot_rows(
                    capture.source,
                    await read_source_archive_snapshot(
                        client.execute_query,
                        kind=SourceKind.RAW_CAPTURE,
                        organizations=[organization_id],
                    ),
                )
            else:
                await read_source_capture(capture.source, reader)
        capture.source.finish()
        spec = _CONTENT_ARCHIVE_TABLES_BY_NAME["memory_validation_executions"]
        query = _content_archive_export_query(spec, organization_id)
        assert query is not None
        executions = await _read_content_table(client, spec, query)
        receipts = await _capture_validation_receipts(client, organization_id, executions)
        capture.finish(executions, receipts)
    except BaseException:
        capture.close()
        raise
    finally:
        await client.close()
    return capture


def _uncaptured_tables(version: object, tables: Mapping[str, object]) -> frozenset[str]:
    """A clean restore can only replace tables its archive captured."""
    if version in _PRE_NET_ARCHIVE_VERSIONS:
        return _NET_ARCHIVE_TABLES.union(_ARTIFACT_AND_CONTINUITY_TABLES)
    # Early 2.4 archives predate both tables. A partial pair fails validation.
    if not any(name in tables for name in _ARTIFACT_AND_CONTINUITY_TABLES):
        return frozenset(_ARTIFACT_AND_CONTINUITY_TABLES)
    return frozenset()


def _prepare_content_source_integrity(payload, tables, organization_id):
    """Validate source scope and translate legacy content before cleanup starts."""
    from sibyl_core.memory_pipeline.observations import SourceKind
    from sibyl_core.migrate.source_integrity import validate_integrity_archive

    version = payload.get("version", "1.0")
    required = set(CONTENT_ARCHIVE_TABLES)
    if version == "2.0":
        required -= _DREAM_ARCHIVE_TABLES
    if version in {"2.0", "2.1"}:
        required -= _VALIDATION_ARCHIVE_TABLES
    required -= _uncaptured_tables(version, tables)
    if version in _INTEGRITY_ARCHIVE_VERSIONS and required - set(tables):
        raise ValueError("current content archive is missing required tables")
    if version not in {"2.1", "2.2", "2.3", CONTENT_ARCHIVE_VERSION} and any(
        tables.get(name) for name in _DREAM_ARCHIVE_TABLES
    ):
        raise ValueError("dream checkpoints require content archive 2.1")
    if version not in {"2.2", "2.3", CONTENT_ARCHIVE_VERSION} and any(
        tables.get(name) for name in _VALIDATION_ARCHIVE_TABLES
    ):
        raise ValueError("validation history requires content archive 2.2")
    if version in _PRE_NET_ARCHIVE_VERSIONS and any(
        tables.get(name) for name in _NET_ARCHIVE_TABLES
    ):
        raise ValueError("sibylnet history requires content archive 2.4")
    if version in _PRE_NET_ARCHIVE_VERSIONS and any(
        tables.get(name) for name in _ARTIFACT_AND_CONTINUITY_TABLES
    ):
        raise ValueError("artifacts and continuity require content archive 2.4")
    for table, rows in tables.items():
        if table not in CONTENT_ARCHIVE_TABLES or not isinstance(rows, list):
            raise ValueError("content archive has an unknown or malformed table")
        if organization_id is not None and table in _GLOBAL_CONTENT_ARCHIVE_TABLES and rows:
            raise ValueError("organization-scoped archive cannot restore global tables")
        for row in rows:
            if not isinstance(row, dict):
                raise TypeError("content archive row must be an object")
            if (
                organization_id is not None
                and table not in _GLOBAL_CONTENT_ARCHIVE_TABLES
                and str(row.get("organization_id")) != organization_id
            ):
                raise ValueError("content archive row is outside restore organization")
    if version not in {"1.0", *_INTEGRITY_ARCHIVE_VERSIONS}:
        raise ValueError("unsupported content archive version")
    integrity = payload.get("source_integrity")
    if version in _INTEGRITY_ARCHIVE_VERSIONS:
        scope = (
            [organization_id]
            if organization_id is not None
            else (integrity.get("organizations") if isinstance(integrity, dict) else None)
        )
        if not isinstance(scope, list):
            raise ValueError("content archive integrity scope is missing")
        validate_integrity_archive(integrity, kind=SourceKind.RAW_CAPTURE, organizations=scope)
    elif integrity is not None:
        raise ValueError("legacy content archive cannot carry unrecognized integrity")

    unavailable_ids: set[str] = set()
    if version not in _INTEGRITY_ARCHIVE_VERSIONS:
        from sibyl_core.migrate.legacy_source_archive import build_legacy_source_archive

        legacy_rows = tables.get("raw_captures", [])
        if not isinstance(legacy_rows, list) or any(
            not isinstance(row, dict) for row in legacy_rows
        ):
            raise ValueError("legacy raw capture collection is malformed")
        records = []
        for row in legacy_rows:
            # Legacy rows may omit fields whose defaults only run on CREATE.
            # Complete those fields before a checked restore updates an existing row.
            now = datetime.now(UTC)
            record = {
                "source_id": "",
                "principal_id": "",
                "memory_scope": "private",
                "review_state": "pending",
                "title": "",
                "raw_content": "",
                "entity_type": "",
                "tags": [],
                "metadata": {},
                "provenance": {},
                "captured_at": now,
                "created_at": now,
                "retrieval_count": 0,
                "citation_count": 0,
                "misled_count": 0,
                **{str(key): value for key, value in row.items() if key != "id"},
            }
            for name in ("created_at", "captured_at"):
                if record[name] is None:
                    record[name] = now
            record["uuid"] = str(row.get("uuid") or row.get("id") or "").strip()
            for name in (
                "created_at",
                "updated_at",
                "captured_at",
                "deleted_at",
                "purge_after",
                "last_recalled_at",
                "last_used_at",
            ):
                if name in record:
                    record[name] = _deserialize_value(record[name])
            records.append(record)
        scope = (
            [organization_id]
            if organization_id is not None
            else sorted({str(row.get("organization_id") or "") for row in records})
        )
        integrity, unavailable_ids = build_legacy_source_archive(
            records,
            kind=SourceKind.RAW_CAPTURE,
            organizations=scope,
        )

    return integrity, scope, unavailable_ids


async def _filter_legacy_source_fields(client, integrity, scope):
    from sibyl_core.memory_pipeline.observations import SourceKind
    from sibyl_core.migrate.source_integrity import (
        build_integrity_archive,
        validate_integrity_archive,
    )

    rows, states, associations = validate_integrity_archive(
        integrity, kind=SourceKind.RAW_CAPTURE, organizations=scope
    )
    declared = await fetch_declared_fields(client.execute_query, "raw_captures")
    dropped_fields: set[str] = set()
    filtered = []
    for row in rows:
        record_key = row.pop("archive_record_key")
        record, dropped = _drop_undeclared_fields(row, declared)
        record["archive_record_key"] = record_key
        dropped_fields.update(dropped)
        filtered.append(record)
    return build_integrity_archive(
        kind=SourceKind.RAW_CAPTURE,
        organizations=scope,
        source_rows=filtered,
        source_states=states,
        derivations=associations,
    ), dropped_fields


# Every identity filter in a row's statement names the row's own client
# parameter. SurrealDB 4.0 plans a statement before it runs, and a DELETE
# whose filter operand is bound inside the batch (a block LET or a FOR
# variable) scans the whole table: 72.8 s for 200 deletes over 4,000 rows on
# 4.0.1, against 0.65 s with a client parameter. With 6,000 document chunks
# the content restore went quadratic, each batch slower by about 4 s.
def _existing_rows_sql(spec: ContentArchiveTableSpec, identity: str) -> str:
    return (
        f"LET $existing = SELECT * OMIT id FROM {spec.name} "  # noqa: S608
        f"WHERE {spec.target_identity_field} = {identity};\n"
    )


def _delete_by_identity_sql(spec: ContentArchiveTableSpec, identity: str) -> str:
    return spec.delete_by_identity_sql.replace("$identity", identity)


def _with_datetimes(record: dict[str, object]) -> str:
    """Bind an archived record of work with its times as datetimes, whatever text it holds."""
    converted = ", ".join(
        f"IF $record.{field} != NONE AND $record.{field} != NULL "
        f"{{ type::datetime($record.{field}) }} "
        f"ELSE {{ NONE }} AS {field}"
        for field in ("created_at", "admitted_at")
        if field in record
    )
    return f"LET $record = (SELECT *, {converted} FROM ONLY $record);\n" if converted else ""  # noqa: S608


def _refuse_other_work(work: _RecordOfWork) -> str:
    """Refuse a record that says something else than the server's about the same ID."""
    changes = ", ".join(("created_at", *work.changes))
    return (
        f"IF array::len($existing) > 0 AND (SELECT * OMIT {changes} FROM $existing) "  # noqa: S608
        f"!= (SELECT * OMIT {changes} FROM [$record]) {{ "
        "THROW 'archive conflicts with retained operation history'; };\n"
    )


def _keep_the_further(spec: ContentArchiveTableSpec, work: _RecordOfWork, identity: str) -> str:
    """Write a record that the server doesn't have, or that went on since."""
    row = f"(SELECT VALUE id FROM {spec.name} WHERE {spec.target_identity_field} = {identity})"  # noqa: S608
    return (
        f"IF array::len($existing) = 0 {{ {spec.create_sql} }} ELSE {{\n"
        "LET $archived = $record;\n"
        "LET $here = $existing[0];\n"
        f"IF {work.further} {{ UPDATE {row} CONTENT $record; }};\n"
        "};\n"
    )


def _auxiliary_restore_statement(
    spec: ContentArchiveTableSpec,
    organization_id: str | None,
    record: dict[str, object],
    *,
    identity: str,
) -> str:
    """Preserve operation history and reject foreign identities in the same transaction.

    ``identity`` names the client parameter holding the row's identity.
    """
    existing = _existing_rows_sql(spec, identity)
    ownership_guard = ""
    if organization_id is not None:
        ownership_guard = (
            "IF array::len($existing[WHERE organization_id = $organization_id]) "
            "!= array::len($existing) { "
            "THROW 'archive identity belongs to another organization'; };\n"
        )
    conversion = ""
    if work := _RECORDS_OF_WORK.get(spec.name):
        conversion = _with_datetimes(record)
        write = _refuse_other_work(work) + _keep_the_further(spec, work, identity)
    elif spec.name == "net_threads":
        write = _NET_THREAD_MERGE
    else:
        write = f"{_delete_by_identity_sql(spec, identity)}\n{spec.create_sql}\n"
    if spec.name in _VALIDATION_ARCHIVE_TABLES:
        from sibyl_core.services.validation_execution import validation_archive_guard

        conversion += validation_archive_guard(spec.name, record)
    elif spec.name in _DREAM_ARCHIVE_TABLES:
        from sibyl_core.services.dream_checkpoints import dream_archive_guard

        conversion += dream_archive_guard(spec.name, record)
    return f"{conversion}{existing}{ownership_guard}{write}"


def _auxiliary_history_check(
    spec: ContentArchiveTableSpec, record: dict[str, object], *, identity: str
) -> str | None:
    """Read-only form of the write's conflict with history the destination keeps.

    It reads nothing the restore itself writes, so it runs before the first
    write. The validation and dream source checks read restored captures and
    stay with the write.
    """
    work = _RECORDS_OF_WORK.get(spec.name)
    if work is None:
        return None
    return _with_datetimes(record) + _existing_rows_sql(spec, identity) + _refuse_other_work(work)


def _ordered_validation_history(rows):
    from sibyl_core.services.validation_dependencies import normalize_legacy_dependencies
    from sibyl_core.services.validation_execution import validation_archive_guard

    for row in rows:
        validation_archive_guard("memory_validation_executions", row)
    return sorted(
        normalize_legacy_dependencies(rows),
        key=lambda row: (len(row.get("dependency_ids", [])), row["uuid"]),
    )


def _unwrap_return(result: object) -> object:
    while isinstance(result, dict) and "result" in result and len(result) <= 3:
        result = result["result"]
    return result


async def _net_thread_keys(client, rows: list[object]) -> list[str | None]:
    """Each archived thread's record key, computed by the server from its own fields."""
    keys: list[str | None] = [None] * len(rows)
    named = [
        (position, row)
        for position, row in enumerate(rows)
        if isinstance(row, dict)
        and isinstance(row.get("organization_id"), str)
        and isinstance(row.get("channel"), str)
        and isinstance(row.get("thread") or "", str)
    ]
    for start in range(0, len(named), _THREAD_BATCH):
        chunk = named[start : start + _THREAD_BATCH]
        params: dict[str, object] = {}
        for number, (_, row) in enumerate(chunk):
            params.update(
                {
                    f"organization_{number}": row["organization_id"],
                    f"channel_{number}": row["channel"],
                    f"thread_{number}": row.get("thread") or "",
                }
            )
        keys_sql = ", ".join(
            f"crypto::sha256(type::string([$organization_{n}, $channel_{n}, $thread_{n}]))"
            for n in range(len(chunk))
        )
        computed = _unwrap_return(await client.execute_query(f"RETURN [{keys_sql}];", **params))
        if not isinstance(computed, list) or len(computed) != len(chunk):
            raise TypeError("thread key computation returned an invalid shape")
        for (position, _), key in zip(chunk, computed, strict=True):
            keys[position] = str(key)
    return keys


_THREAD_BATCH = 50
_TALLY_SCOPE = (
    "FROM net_messages WITH INDEX net_message_org_channel_thread_ns "
    "WHERE organization_id = $organization_{n} AND channel = $channel_{n} "
    "AND thread = $thread_{n}"
)
_TALLY_THREAD = (
    "type::record(string::concat('net_threads:', crypto::sha256("
    "type::string([$organization_{n}, $channel_{n}, $thread_{n}]))))"
)


def _tally_sql(number: int) -> tuple[str, str]:
    """One thread's state and message tally: a LET and the object it returns."""
    scope = _TALLY_SCOPE.format(n=number)
    state = f"$state_{number}"
    mark_ns = f"({state}.reflected_through_ns ?? -1)"
    mark_uuid = f"({state}.reflected_through_uuid ?? '')"
    oldest = "ORDER BY created_ns ASC, uuid ASC LIMIT 1"
    let = (
        f"LET {state} = (SELECT message_count, reflected_through_ns, reflected_through_uuid "  # noqa: S608
        f"FROM {_TALLY_THREAD.format(n=number)})[0];"
    )
    # Ordered fields stay in the projection: SurrealDB 3 refuses ORDER BY on
    # a field the SELECT leaves out.
    tally = (
        f"{{ state: {state}, count: count((SELECT VALUE uuid {scope})), "
        f"first: type::string((SELECT created_at, created_ns, uuid {scope} {oldest})[0].created_at), "
        f"last: type::string((SELECT created_at, created_ns, uuid {scope} "
        "ORDER BY created_ns DESC, uuid DESC LIMIT 1)[0].created_at), "
        f"pin: (SELECT project_id, created_ns, uuid {scope} AND project_id != NONE "
        f"{oldest})[0].project_id, "
        f"later: count((SELECT VALUE uuid {scope} AND created_ns = {mark_ns} "
        f"AND uuid > {mark_uuid})) + count((SELECT VALUE uuid {scope} "
        f"AND created_ns > {mark_ns})) }}"
    )
    return let, tally


# The recount commutes with posts: it adds the difference between the
# messages the tally counted and the count the row showed in the same read,
# so a post landing in between keeps its own increment, and a row that moved
# since the tally stays pending. Assignments apply in order, so the ones that
# read message_count come before the one that changes it. Only the row itself
# is read inside the write.
_RECOUNT_THREAD = (
    f"UPSERT {_TALLY_THREAD.format(n='0')} SET "
    "organization_id = $organization_0, channel = $channel_0, thread = $thread_0, "
    "reflection_pending = $pending OR (message_count ?? 0) != $seen, "
    "last_message_at = IF (message_count ?? 0) = $seen { $last } "
    "ELSE { time::max([$last, last_message_at ?? $last]) }, "
    "first_message_at = $first, "
    "project_id = project_id ?? $pin, "
    "message_count = (message_count ?? 0) + $delta "
    "RETURN NONE;"
)


async def _reconcile_restored_threads(client, restores: list[_AuxiliaryRow]) -> None:
    """Make every thread a restore touched agree with the messages it now holds.

    A merge keeps messages newer than the archive and the later of two
    watermarks, so the counts, first and last times and the pending mark are
    recomputed here, after every row landed: a thread with any message past
    its watermark is pending and offered to distillation again, one without
    is not. A thread whose messages arrived without a thread row gets one.
    Each thread is tallied in one read and written once with a recount that
    commutes with posts (see _RECOUNT_THREAD), so a post racing the restore
    never leaves a wrong count behind.
    """
    from surrealdb import Datetime

    threads = sorted(
        {
            (
                str(row.record.get("organization_id")),
                str(row.record.get("channel")),
                str(row.record.get("thread") or ""),
            )
            for row in restores
            if row.table in _NET_ARCHIVE_TABLES
        }
    )
    for start in range(0, len(threads), _THREAD_BATCH):
        chunk = threads[start : start + _THREAD_BATCH]
        params: dict[str, object] = {}
        lets, tallies = [], []
        for number, (organization, channel, thread) in enumerate(chunk):
            params.update(
                {
                    f"organization_{number}": organization,
                    f"channel_{number}": channel,
                    f"thread_{number}": thread,
                }
            )
            let, tally = _tally_sql(number)
            lets.append(let)
            tallies.append(tally)
        result = _unwrap_return(
            await client.execute_query(
                f"RETURN {{ {' '.join(lets)} RETURN [{', '.join(tallies)}]; }};", **params
            )
        )
        if not isinstance(result, list) or len(result) != len(chunk):
            raise TypeError("thread tally returned an invalid shape")
        for (organization, channel, thread), tally in zip(chunk, result, strict=True):
            count = int(tally.get("count") or 0)
            if count == 0:
                continue
            state = tally.get("state")
            seen = int(state.get("message_count") or 0) if isinstance(state, dict) else 0
            # A pin only applies to a named thread, and only to a row that has none.
            pin = {"pin": tally["pin"]} if thread and tally.get("pin") else {}
            await client.execute_query(
                _RECOUNT_THREAD,
                organization_0=organization,
                channel_0=channel,
                thread_0=thread,
                first=Datetime(str(tally["first"])),
                last=Datetime(str(tally["last"])),
                # A thread row this restore had to create starts pending.
                pending=int(tally.get("later") or 0) > 0 or not isinstance(state, dict),
                seen=seen,
                delta=count - seen,
                **pin,
            )


async def _prepare_auxiliary_content_restore(client, tables, organization_id, *, legacy=False):
    """Validate and compile non-source writes, one checked statement per row."""
    restores: list[_AuxiliaryRow] = []
    tables_restored = rows_restored = 0
    errors: list[str] = []
    dropped_fields: dict[str, set[str]] = {}
    for spec in _CONTENT_ARCHIVE_TABLE_SPECS:
        if spec.name == "raw_captures" or spec.name in _LINK_ARCHIVE_TABLES:
            continue
        rows = tables.get(spec.name)
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            errors.append(f"{spec.name} payload must be a list")
            continue
        if not rows:
            continue

        if spec.name == "memory_validation_executions":
            try:
                rows = _ordered_validation_history(rows)
            except ValueError as exc:
                errors.append(f"{spec.name} invalid archive row ({type(exc).__name__})")
                continue
        declared, datetimes = await fetch_restore_fields(client.execute_query, spec.name)
        thread_keys = await _net_thread_keys(client, rows) if spec.name == "net_threads" else None
        vector_size = (
            await fetch_vector_field_dimension(client.execute_query, spec.name, "embedding")
            if spec.name == "document_chunks"
            else None
        )
        tables_restored += 1
        for position, row in enumerate(rows):
            if not isinstance(row, dict):
                errors.append(f"{spec.name} row payload must be an object")
                continue
            normalized_row = _normalize_content_archive_restore_row(
                spec,
                {str(key): value for key, value in row.items()},
            )
            identity = str(
                (thread_keys[position] if thread_keys is not None else None)
                or normalized_row.get(spec.source_identity_field)
                or normalized_row.get(spec.target_identity_field)
                or ""
            ).strip()
            if not identity:
                errors.append(f"{spec.name} row is missing {spec.source_identity_field}")
                continue

            record = _archived_record(spec, normalized_row, datetimes)
            if legacy and spec.name == "eval_consolidations":
                record.setdefault("admission_bindings", [])
            elif legacy and spec.name == "api_idempotency_records":
                record.setdefault("response_body", {})
            _restore_value_types(spec, normalized_row, record, vector_size)
            record[spec.target_identity_field] = identity
            record, dropped = _drop_undeclared_fields(record, declared)
            if dropped:
                if spec.name in _DREAM_ARCHIVE_TABLES | _VALIDATION_ARCHIVE_TABLES:
                    errors.append(f"{spec.name} has undeclared checkpoint fields")
                    continue
                dropped_fields.setdefault(spec.name, set()).update(dropped)

            if spec.name == "eval_attempts" and record.get("admitted_at") is None:
                record.pop("admitted_at", None)
            index = rows_restored
            identity_parameter = f"$archive_identity_{index}"
            try:
                statement = _auxiliary_restore_statement(
                    spec, organization_id, record, identity=identity_parameter
                )
            except ValueError as exc:
                if len(errors) < 50:
                    errors.append(f"{spec.name} invalid archive row ({type(exc).__name__})")
                continue
            bind = f"FOR $archive_once IN [true] {{ LET $record = $archive_record_{index}; "
            check = _auxiliary_history_check(spec, record, identity=identity_parameter)
            restores.append(
                _AuxiliaryRow(
                    table=spec.name,
                    identity_field=spec.target_identity_field,
                    identity=identity,
                    statement=f"{bind}{statement} }};",
                    parameters={
                        f"archive_record_{index}": record,
                        f"archive_identity_{index}": identity,
                    },
                    record=record,
                    check=None if check is None else f"{bind}{check} }};",
                )
            )
            rows_restored += 1

    return tables_restored, rows_restored, errors, dropped_fields, restores


async def _restore_links(client: SurrealContentClient, tables: Mapping[str, object]) -> None:
    """Write the archived links between the rows, which have to be restored first."""
    from sibyl_core.services.content_lineage import restore_content_links

    for name in sorted(_CONTENT_RELATION_ARCHIVE_TABLES):
        rows = tables.get(name)
        links = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
        if not links:
            continue
        _, datetimes = await fetch_restore_fields(client.execute_query, name)
        spec = _CONTENT_ARCHIVE_TABLES_BY_NAME[name]
        await restore_content_links(
            client, name, [_archived_record(spec, link, datetimes) for link in links]
        )


async def _restore_content_sources_and_rows(
    client,
    integrity,
    auxiliary_restores: list[_AuxiliaryRow],
    tables: Mapping[str, object],
    pending_receipts,
    *,
    scope,
    organization_id: str | None,
    clean: bool,
    global_scope: bool,
    keep: frozenset[str] = frozenset(),
    left_alone: Set[str] = frozenset(),
) -> tuple[list[str], list[dict[str, str]], int]:
    """Plan the content restore, then write it in bounded transactions.

    Returns the restored source ids, the integrity conflicts, and how many of
    the auxiliary rows were left out.
    """
    from sibyl_core.backends.surreal.schema_correction_due import mark_corrected_captures
    from sibyl_core.memory_pipeline.observations import SourceKind
    from sibyl_core.services.source_archive_store import (
        UniqueWrite,
        apply_cleanup,
        apply_source_restore,
        check_unique_writes,
        interrupted_restore,
        plan_source_restore,
        restore_batches,
    )

    # Decide every write, and raise every refusal the destination's state alone
    # can cause, before receipts publish or any row changes.
    validations = await _validations(client, auxiliary_restores)
    counting, left_out = _what_counts(
        validations,
        _suggestions(integrity),
        await _deleted_here(client, validations),
    )
    plan = await plan_source_restore(
        client.execute_query,
        integrity,
        kind=SourceKind.RAW_CAPTURE,
        organizations=scope,
        clean=clean,
        skip_existing=False,
        keep_edited=not clean,
        left_alone=left_alone,
        taken_back=left_out,
        global_scope=global_scope,
    )
    if organization_id is not None:
        await _check_auxiliary_ownership(client, auxiliary_restores, organization_id)
    await _check_auxiliary_history(client, auxiliary_restores, clean=clean)
    archived = len(auxiliary_restores)
    auxiliary_restores = _records_to_write(plan, auxiliary_restores, validations, counting)
    receipts, unowned = _receipts_to_publish(pending_receipts, validations)
    cleanup = await _plan_auxiliary_cleanup(client, organization_id, keep=keep) if clean else []
    # Each auxiliary row deletes and recreates, or creates beside, the rows
    # sharing its identity; any other row on one of its unique keys collides.
    vacated = plan.vacated | {key for page in cleanup for key in page.keys}
    # A request that was refused gives its key back. The key's answer here is
    # then to a later request, and the one in the archive has no use anymore.
    outdated = await check_unique_writes(
        client.execute_query,
        [
            *plan.unique_writes,
            *(
                UniqueWrite(
                    row.table,
                    row.record,
                    identity=(row.identity_field,),
                    gives_way=row.table == "api_idempotency_records",
                )
                for row in auxiliary_restores
            ),
        ],
        vacated=vacated,
    )
    if outdated:
        reused = {write.record["uuid"] for write in outdated}
        auxiliary_restores = [
            row
            for row in auxiliary_restores
            if row.table != "api_idempotency_records" or row.identity not in reused
        ]
    await asyncio.to_thread(validation_receipt_archive.publish, receipts, unowned)
    # The auxiliary wipe goes first: deleting a raw capture also deletes the
    # relation edges that end at it, which would move a planned wipe page.
    # Then raw captures with their own clean deletes, then auxiliary rows in
    # archive order, each statement checking its row inside its batch.
    try:
        await apply_cleanup(client.execute_query, cleanup, refusal=_AUXILIARY_CHANGED)
        await apply_source_restore(client.execute_query, plan)
        for batch in restore_batches(auxiliary_restores):
            parameters: dict[str, object] = {"organization_id": organization_id}
            for row in batch:
                parameters.update(row.parameters)
            statements = "\n".join(row.statement for row in batch)
            await client.execute_query(
                f"BEGIN TRANSACTION;\n{statements}\nCOMMIT TRANSACTION;", **parameters
            )
        await _drop_receipts_of_other_runs(client, validations)
        await _reconcile_restored_threads(client, auxiliary_restores)
        # The archive can be older than the way corrections work now, or have been
        # made while one was under way.
        await mark_corrected_captures(client.execute_query, scope)
        await _restore_links(client, tables)
    except Exception as exc:
        raise RuntimeError(interrupted_restore(exc)) from exc
    return plan.restored, plan.conflicts, archived - len(auxiliary_restores)


async def restore_content_archive_payload(
    payload: dict[str, object],
    *,
    clean: bool = False,
    global_scope: bool = False,
    left_alone: Set[str] = frozenset(),
) -> ContentArchiveRestoreResult:
    """Restore a content payload into the Surreal content namespace.

    The raw memories in ``left_alone`` stay, because an entry that the graph
    restore leaves alone is made from them. Only a newer correction changes them.
    """

    raw_tables = payload.get("tables")
    if not isinstance(raw_tables, dict):
        raise TypeError("content archive payload is missing a tables object")
    tables = {str(key): value for key, value in raw_tables.items()}
    payload_org_id = payload.get("organization_id")
    organization_id = str(payload_org_id).strip() if payload_org_id is not None else None
    if organization_id == "":
        organization_id = None
    if organization_id is None and not global_scope:
        raise ValueError("global content restore requires explicit operator scope")
    if organization_id is not None and global_scope:
        raise ValueError("global content scope cannot be applied to an organization-scoped archive")

    from sibyl_core.migrate.archive_lineage import seal_archive_lineage
    from sibyl_core.services.source_archive_store import told

    _, sealed, _ = seal_archive_lineage(None, payload)
    assert sealed is not None
    payload = sealed
    integrity, scope, unavailable_ids = _prepare_content_source_integrity(
        payload, tables, organization_id
    )

    client = build_surreal_content_client()
    tables_restored = rows_restored = 0
    errors: list[str] = []
    dropped_fields: dict[str, set[str]] = {}
    integrity_conflicts: list[dict[str, str]] = []
    quarantined: list[dict[str, str]] = []

    try:
        await bootstrap_content_schema(client, reset=False)
        if payload.get("version", "1.0") not in _INTEGRITY_ARCHIVE_VERSIONS:
            integrity, legacy_dropped = await _filter_legacy_source_fields(client, integrity, scope)
            if legacy_dropped:
                dropped_fields["raw_captures"] = legacy_dropped
        (
            auxiliary_tables,
            auxiliary_rows,
            errors,
            auxiliary_dropped,
            auxiliary_restores,
        ) = await _prepare_auxiliary_content_restore(
            client, tables, organization_id, legacy=payload.get("version", "1.0") == "1.0"
        )
        if errors:
            return ContentArchiveRestoreResult(
                success=False, tables_restored=0, rows_restored=0, errors=errors[:50]
            )
        pending_receipts = await asyncio.to_thread(
            validation_receipt_archive.prepare_payload, payload
        )
        try:
            restored_ids, integrity_conflicts, left_out = await _restore_content_sources_and_rows(
                client,
                integrity,
                auxiliary_restores,
                tables,
                pending_receipts,
                scope=scope,
                organization_id=organization_id,
                clean=clean,
                global_scope=global_scope,
                keep=_uncaptured_tables(payload.get("version", "1.0"), tables),
                left_alone=left_alone,
            )
        except Exception as exc:
            return ContentArchiveRestoreResult(
                success=False, tables_restored=0, rows_restored=0, errors=[told(exc)]
            )
        rows_restored += len(restored_ids)
        tables_restored += 1
        quarantined = [
            {
                "source_id": identity,
                "reason": "unverifiable_legacy_lineage",
                "repair": "reauthor_under_new_capture_identity",
            }
            for identity in restored_ids
            if identity in unavailable_ids
        ]
        quarantined.extend(
            dict(row)
            for row in payload.get("lineage_validation", [])
            if isinstance(row, dict) and row.get("status") == "quarantined"
        )
        dropped_fields.update(auxiliary_dropped)
        tables_restored += auxiliary_tables
        rows_restored += auxiliary_rows - left_out

        if dropped_fields:
            log.warning(
                "content_archive_restore_dropped_undeclared_fields",
                dropped_fields={
                    table: sorted(names) for table, names in sorted(dropped_fields.items())
                },
            )
        return ContentArchiveRestoreResult(
            success=not errors,
            tables_restored=tables_restored,
            rows_restored=rows_restored,
            errors=errors[:50],
            integrity_conflicts=integrity_conflicts,
            quarantined=quarantined,
            dropped_fields={
                table: sorted(names) for table, names in sorted(dropped_fields.items())
            },
            embedding_repair=(
                await _restored_embedding_follow_up(
                    client, tables, scope, repair_captures=bool(restored_ids)
                )
                if not errors
                else {}
            ),
        )
    finally:
        await client.close()


__all__ = [
    "CONTENT_ARCHIVE_TABLES",
    "CONTENT_ARCHIVE_VERSION",
    "ContentArchiveCapture",
    "ContentArchiveRestoreResult",
    "build_surreal_content_client",
    "capture_content_archive",
    "export_content_archive_payload",
    "restore_content_archive_payload",
]
