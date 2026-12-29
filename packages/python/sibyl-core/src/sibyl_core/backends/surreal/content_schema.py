"""SurrealDB schema bootstrap for Sibyl content storage."""

from __future__ import annotations

from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from sibyl_core.backends.surreal.index_engine import (
    index_engine_of,
    index_readiness_step,
    settle_database_indexes,
)
from sibyl_core.backends.surreal.schema import (
    render_fulltext_compatible_sql,
    render_surreal_compatible_sql,
)
from sibyl_core.backends.surreal.schema_archive_imports import (
    ARCHIVE_IMPORT_DEFINITIONS,
    ARCHIVE_IMPORT_TABLES,
)
from sibyl_core.backends.surreal.schema_archive_phases import (
    ARCHIVE_PHASE_DEFINITIONS,
    ARCHIVE_PHASE_STATEMENTS,
    ARCHIVE_PHASE_TABLES,
)
from sibyl_core.backends.surreal.schema_capture_project import (
    file_capture_sidecars_under_project,
)
from sibyl_core.backends.surreal.schema_correction_due import (
    CORRECTION_DUE_DEFINITIONS,
    mark_corrected_captures,
)
from sibyl_core.backends.surreal.schema_derivations import (
    DERIVATION_DEFINITIONS,
    migrate_derivation_target_index,
)
from sibyl_core.backends.surreal.schema_embedding_states import (
    EMBEDDING_DEPLOYMENT_DEFINITIONS,
    EMBEDDING_DEPLOYMENT_TABLE,
    EMBEDDING_STATE_DEFINITIONS,
    EMBEDDING_STATES_TABLE,
    RAW_EMBEDDING_REFUSAL_DEFINITIONS,
    RAW_EMBEDDING_REFUSALS_TABLE,
    snapshot_content_embedding_evidence,
)
from sibyl_core.backends.surreal.schema_helpers import is_missing_table_error, split_statements
from sibyl_core.backends.surreal.schema_invariants import (
    SchemaInvariantPlan,
    any_table_has_rows,
    expected_unique_indexes,
)
from sibyl_core.backends.surreal.schema_raw_lexical import (
    RAW_LEXICAL_STATE_TABLE,
    RAW_LEXICAL_TABLES,
    migrate_raw_lexical,
    raw_lexical_definitions,
)
from sibyl_core.backends.surreal.schema_source_integrity import (
    installed_source_events,
    migrate_source_integrity,
    prepare_source_integrity_upgrade,
    source_derivation_event,
)
from sibyl_core.backends.surreal.schema_source_states import (
    SOURCE_STATE_DEFINITIONS,
    migrate_source_states,
    retire_source_states,
    source_state_event,
)
from sibyl_core.backends.surreal.schema_source_witness import SOURCE_STATE_WITNESS_DEFINITION
from sibyl_core.backends.surreal.schema_validation_execution import (
    VALIDATION_DEPENDENCY_PURGE_EVENT,
    VALIDATION_DEPENDENCY_RETAIN_EVENT,
    VALIDATION_DEPENDENCY_SCHEMA,
    VALIDATION_DEPENDENCY_SOURCE_PURGE_EVENT,
    VALIDATION_DEPENDENCY_UPGRADE,
    VALIDATION_EXECUTION_ORGANIZATION_STATE_INDEX,
    VALIDATION_EXECUTION_SCHEMA,
    VALIDATION_ORIGIN_SCHEMA,
    VALIDATION_OWNER_INDEX_REPAIR,
    VALIDATION_PROMOTION_SCHEMA,
    VALIDATION_PROVIDER_ERROR_DEPENDENT_PURGE_EVENT,
    VALIDATION_PROVIDER_ERROR_SCHEMA,
    VALIDATION_PROVIDER_ERROR_SOURCE_PURGE_EVENT,
    VALIDATION_PURGE_EVENT,
    VALIDATION_RECEIPT_PURGE_EVENT,
    VALIDATION_RECEIPT_RECOVERY_SCHEMA,
)
from sibyl_core.backends.surreal.schema_version import (
    SCHEMA_VERSION_TABLE,
    SchemaMigration,
    apply_schema_migrations,
    ensure_schema_version_table,
    get_schema_version,
    pin_schema_compatibility_level,
)
from sibyl_core.config import core_config
from sibyl_core.memory_pipeline.observations import SourceKind
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.models.sources import CrawlStatus, SourceType

# Document chunks use the OpenAI embedder dimension (text-embedding-3-small = 1536),
# which differs from the graph node embedder dimension. Keep them as separate
# constants so a graph dim change can't silently break content search and vice versa.
EMBEDDING_DIM = core_config.embedding_dimensions
# Chunk vectors carry the model that produced them, like graph and raw vectors.
DOCUMENT_CHUNK_EMBEDDING_METADATA_FIELD = (
    "DEFINE FIELD IF NOT EXISTS embedding_metadata ON document_chunks TYPE option<object> FLEXIBLE;"
)
# Raw capture repair walks one organization's captures in uuid order. Through
# the organization index alone every page re-reads and sorts the whole
# organization (about a second a page at 20,000 captures); this index keeps
# pages near the cost of the rows they return.
RAW_CAPTURE_ORGANIZATION_UUID_INDEX = (
    "DEFINE INDEX IF NOT EXISTS idx_raw_captures_org_uuid "
    "ON raw_captures FIELDS organization_id, uuid UNIQUE;"
)
# Capture id lookups are served by `idx_raw_captures_uuid` alone (an
# organization equality beside `uuid IN` plans as a whole-org scan on 3.x). A
# live namespace was found with that unique index reporting `ready` while every
# row created before an earlier index build was absent from it, so point reads
# by uuid silently missed those captures. Rebuild it from the table so the
# index covers every row before the lookups depend on it.
RAW_CAPTURE_UUID_INDEX_REBUILD = (
    "REBUILD INDEX IF EXISTS idx_raw_captures_uuid ON TABLE raw_captures;"
)

if TYPE_CHECKING:
    from sibyl_core.backends.surreal.content_client import SurrealContentClient


# RELATE auto-creates an absent edge table as `TYPE ANY SCHEMALESS`, and a guarded
# `DEFINE TABLE IF NOT EXISTS` then no-ops against it. ALTER accepts the full relation
# clause on SurrealDB 3.x, so the repair has to carry IN/OUT/ENFORCED as well as the
# schema mode or the table stays untyped while reporting itself repaired.
CONTENT_RELATION_SPECS: Mapping[str, str] = {
    "derived_from": "TYPE RELATION IN raw_captures OUT source_imports ENFORCED",
    "chunk_of": "TYPE RELATION IN document_chunks OUT crawled_documents ENFORCED",
    "supersedes": "TYPE RELATION IN raw_captures OUT raw_captures ENFORCED",
    "extracted_into": "TYPE RELATION IN entity OUT document_chunks",
}
CONTENT_RELATION_TABLES = tuple(CONTENT_RELATION_SPECS)
CONTENT_TABLES = (
    *ARCHIVE_IMPORT_TABLES,
    *ARCHIVE_PHASE_TABLES,
    *CONTENT_RELATION_TABLES,
    "entity",
    "crawl_sources",
    "crawled_documents",
    "document_chunks",
    "raw_captures",
    "eval_attempts",
    "eval_consolidations",
    "dream_source_checkpoints",
    "dream_source_cursors",
    "memory_validation_executions",
    "memory_validation_attempts",
    "memory_usage_events",
    "api_idempotency_records",
    "source_imports",
    "content_changefeed_cursors",
    "system_settings",
    "telemetry_rollups",
    "backup_settings",
    "backups",
    "reflection_supersessions",
    "net_messages",
    "net_threads",
    "pending_purge_receipts",
    "artifact_revisions",
    "continuity_subjects",
    EMBEDDING_STATES_TABLE,
    EMBEDDING_DEPLOYMENT_TABLE,
    RAW_EMBEDDING_REFUSALS_TABLE,
    *RAW_LEXICAL_TABLES,
    RAW_LEXICAL_STATE_TABLE,
)
CONTENT_SCHEMA_CURRENT_VERSION = 65
CONTENT_SCHEMA_NAME = "content"
_SCHEMA_CHECK_BATCH_SIZE = 128
_CONTENT_MEMORY_SCOPE_VALUES = tuple(scope.value for scope in MemoryScope)
_CONTENT_REVIEW_STATE_VALUES = (
    "pending",
    "deferred",
    "promoted",
    "archived",
)
_CONTENT_SOURCE_IMPORT_STATUS_VALUES = (
    "pending",
    "running",
    "paused",
    "completed",
    "failed",
    "canceled",
)
_CONTENT_BACKUP_STATUS_VALUES = ("pending", "in_progress", "completed", "failed")

_SCHEMA_DIR = Path(__file__).with_name("schemas") / "content"


def _surql_string_array(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(f"'{value}'" for value in values) + "]"


def content_schemafull_repair_statement(table: str) -> str:
    relation_clause = CONTENT_RELATION_SPECS.get(table)
    suffix = f"{relation_clause} SCHEMAFULL" if relation_clause else "SCHEMAFULL"
    return f"ALTER TABLE IF EXISTS {table} {suffix};"


def _load_schema_file(filename: str) -> str:
    return (_SCHEMA_DIR / filename).read_text(encoding="utf-8").format(EMBEDDING_DIM=EMBEDDING_DIM)


CONTENT_ANALYZER_DEFINITIONS = _load_schema_file("01_analyzers.surql")
CONTENT_LEGACY_CONTENT_CHECKPOINT_DEFINITIONS = (
    _SCHEMA_DIR / "35_legacy_content_checkpoint.surql"
).read_text(encoding="utf-8")
CONTENT_DREAM_CHECKPOINT_DEFINITIONS = (
    _SCHEMA_DIR / "36_dream_source_checkpoints.surql"
).read_text(encoding="utf-8")
CONTENT_REFLECTION_SUPERSESSION_DEFINITIONS = (
    _SCHEMA_DIR / "37_reflection_supersessions.surql"
).read_text(encoding="utf-8")
CONTENT_NET_DEFINITIONS = (_SCHEMA_DIR / "38_net.surql").read_text(encoding="utf-8")
CONTENT_PENDING_PURGE_RECEIPT_DEFINITIONS = (
    _SCHEMA_DIR / "39_pending_purge_receipts.surql"
).read_text(encoding="utf-8")
CONTENT_ARTIFACT_AND_CONTINUITY_DEFINITIONS = "\n".join(
    (_SCHEMA_DIR / filename).read_text(encoding="utf-8")
    for filename in ("40_artifacts.surql", "41_continuity.surql")
)
CONTENT_SCHEMA_DEFINITIONS = (
    _load_schema_file("10_tables.surql")
    + "\n"
    + CONTENT_DREAM_CHECKPOINT_DEFINITIONS
    + "\n"
    + CONTENT_REFLECTION_SUPERSESSION_DEFINITIONS
    + CONTENT_NET_DEFINITIONS
    + CONTENT_PENDING_PURGE_RECEIPT_DEFINITIONS
    + CONTENT_ARTIFACT_AND_CONTINUITY_DEFINITIONS
    + EMBEDDING_STATE_DEFINITIONS
    + EMBEDDING_DEPLOYMENT_DEFINITIONS
    + RAW_EMBEDDING_REFUSAL_DEFINITIONS
    + VALIDATION_EXECUTION_SCHEMA
    + VALIDATION_DEPENDENCY_SCHEMA
    + ARCHIVE_IMPORT_DEFINITIONS
    + ARCHIVE_PHASE_DEFINITIONS
)


CONTENT_EVAL_CONSOLIDATIONS_MIGRATION_DEFINITIONS = """
DEFINE TABLE IF NOT EXISTS eval_consolidations SCHEMAFULL;
ALTER TABLE IF EXISTS eval_consolidations SCHEMAFULL;
ALTER TABLE IF EXISTS eval_consolidations PERMISSIONS NONE;
DEFINE FIELD IF NOT EXISTS uuid ON eval_consolidations TYPE string;
DEFINE FIELD IF NOT EXISTS organization_id ON eval_consolidations TYPE string;
DEFINE FIELD IF NOT EXISTS principal_id ON eval_consolidations TYPE string;
DEFINE FIELD IF NOT EXISTS request_sha256 ON eval_consolidations TYPE string;
DEFINE FIELD IF NOT EXISTS admission_bindings ON eval_consolidations TYPE array<object> FLEXIBLE DEFAULT [];
DEFINE FIELD IF NOT EXISTS candidate_id ON eval_consolidations TYPE option<string>;
DEFINE FIELD IF NOT EXISTS promoted_entity_id ON eval_consolidations TYPE option<string>;
DEFINE FIELD IF NOT EXISTS result_kind ON eval_consolidations TYPE string ASSERT $value IN ['candidate', 'abstained'];
DEFINE FIELD IF NOT EXISTS created_at ON eval_consolidations TYPE datetime DEFAULT time::now();
DEFINE INDEX IF NOT EXISTS idx_eval_consolidations_uuid ON eval_consolidations FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_eval_consolidations_candidate ON eval_consolidations FIELDS organization_id, candidate_id;
DEFINE INDEX IF NOT EXISTS idx_eval_consolidations_promoted ON eval_consolidations FIELDS organization_id, promoted_entity_id;
"""


CONTENT_EVAL_ATTEMPTS_MIGRATION_DEFINITIONS = """
DEFINE TABLE IF NOT EXISTS eval_attempts SCHEMAFULL;
ALTER TABLE IF EXISTS eval_attempts SCHEMAFULL;
ALTER TABLE IF EXISTS eval_attempts PERMISSIONS NONE;
DEFINE FIELD IF NOT EXISTS uuid ON eval_attempts TYPE string;
DEFINE FIELD IF NOT EXISTS organization_id ON eval_attempts TYPE string;
DEFINE FIELD IF NOT EXISTS experiment_id ON eval_attempts TYPE string;
DEFINE FIELD IF NOT EXISTS attempt_id ON eval_attempts TYPE string;
DEFINE FIELD IF NOT EXISTS assignment_sha256 ON eval_attempts TYPE string;
DEFINE FIELD IF NOT EXISTS assignment_json ON eval_attempts TYPE string;
DEFINE FIELD IF NOT EXISTS receipt_sha256 ON eval_attempts TYPE option<string>;
DEFINE FIELD IF NOT EXISTS receipt_base64 ON eval_attempts TYPE option<string>;
DEFINE FIELD IF NOT EXISTS outcome_sha256 ON eval_attempts TYPE option<string>;
DEFINE FIELD IF NOT EXISTS transcript_sha256 ON eval_attempts TYPE option<string>;
DEFINE FIELD IF NOT EXISTS episode_sha256 ON eval_attempts TYPE option<string>;
DEFINE FIELD IF NOT EXISTS capture_id ON eval_attempts TYPE option<string>;
DEFINE FIELD IF NOT EXISTS created_at ON eval_attempts TYPE datetime DEFAULT time::now();
DEFINE FIELD IF NOT EXISTS admitted_at ON eval_attempts TYPE option<datetime>;
DEFINE INDEX IF NOT EXISTS idx_eval_attempts_uuid ON eval_attempts FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_eval_attempts_identity ON eval_attempts
    FIELDS organization_id, experiment_id, attempt_id UNIQUE;
"""


CONTENT_SOURCE_URL_SCOPE_MIGRATION_DEFINITIONS = """
REMOVE INDEX IF EXISTS idx_crawl_sources_url ON TABLE crawl_sources;
DEFINE INDEX IF NOT EXISTS idx_crawl_sources_org_url
    ON crawl_sources FIELDS organization_id, url UNIQUE;
"""

CONTENT_DOCUMENT_URL_SCOPE_MIGRATION_DEFINITIONS = """
REMOVE INDEX IF EXISTS idx_crawled_documents_url ON TABLE crawled_documents;
DEFINE INDEX IF NOT EXISTS idx_crawled_documents_source_url
    ON crawled_documents FIELDS source_id, url UNIQUE;
"""

CONTENT_CHILD_SCOPE_MIGRATION_DEFINITIONS = """
DEFINE FIELD IF NOT EXISTS organization_id ON crawled_documents TYPE option<string> DEFAULT '';
DEFINE FIELD IF NOT EXISTS organization_id ON document_chunks TYPE option<string> DEFAULT '';
DEFINE FIELD IF NOT EXISTS source_id ON document_chunks TYPE option<string> DEFAULT '';
DEFINE INDEX IF NOT EXISTS idx_crawled_documents_org_source
    ON crawled_documents FIELDS organization_id, source_id;
DEFINE INDEX IF NOT EXISTS idx_document_chunks_org_source
    ON document_chunks FIELDS organization_id, source_id;
DEFINE INDEX IF NOT EXISTS idx_document_chunks_org_source_entities
    ON document_chunks FIELDS organization_id, source_id, has_entities;
DEFINE INDEX IF NOT EXISTS idx_document_chunks_org_document
    ON document_chunks FIELDS organization_id, document_id;
"""

CONTENT_ENUM_ASSERTION_MIGRATION_DEFINITIONS = f"""
UPDATE crawl_sources SET source_type = 'website' WHERE source_type = NONE OR source_type = '';
UPDATE crawl_sources SET crawl_status = 'pending' WHERE crawl_status = NONE OR crawl_status = '';
UPDATE raw_captures SET
    source_id = source_id ?? '',
    principal_id = principal_id ?? '',
    title = title ?? '',
    raw_content = raw_content ?? '',
    entity_type = entity_type ?? '',
    tags = tags ?? [],
    metadata = metadata ?? {{}},
    provenance = provenance ?? {{}},
    captured_at = captured_at ?? created_at ?? time::now(),
    created_at = created_at ?? captured_at ?? time::now(),
    memory_scope = IF memory_scope = NONE OR memory_scope = '' THEN 'private' ELSE memory_scope END,
    review_state = IF review_state = NONE OR review_state = '' THEN 'pending' ELSE review_state END
WHERE source_id = NONE
    OR principal_id = NONE
    OR title = NONE
    OR raw_content = NONE
    OR entity_type = NONE
    OR tags = NONE
    OR metadata = NONE
    OR provenance = NONE
    OR captured_at = NONE
    OR created_at = NONE
    OR memory_scope = NONE
    OR memory_scope = ''
    OR review_state = NONE
    OR review_state = '';
UPDATE raw_captures SET memory_scope = 'private' WHERE memory_scope = NONE OR memory_scope = '';
UPDATE raw_captures SET review_state = 'pending' WHERE review_state = NONE OR review_state = '';
UPDATE source_imports SET status = 'pending' WHERE status = NONE OR status = '';
UPDATE backups SET status = 'pending' WHERE status = NONE OR status = '';

DEFINE FIELD OVERWRITE source_type ON crawl_sources TYPE string DEFAULT 'website'
    ASSERT $value IN {_surql_string_array(tuple(source_type.value for source_type in SourceType))};
DEFINE FIELD OVERWRITE crawl_status ON crawl_sources TYPE string DEFAULT 'pending'
    ASSERT $value IN {_surql_string_array(tuple(status.value for status in CrawlStatus))};
DEFINE FIELD OVERWRITE memory_scope ON raw_captures TYPE string DEFAULT 'private'
    ASSERT $value IN {_surql_string_array(_CONTENT_MEMORY_SCOPE_VALUES)};
DEFINE FIELD OVERWRITE review_state ON raw_captures TYPE string DEFAULT 'pending'
    ASSERT $value IN {_surql_string_array(_CONTENT_REVIEW_STATE_VALUES)};
DEFINE FIELD OVERWRITE target_memory_scope ON source_imports TYPE option<string>
    ASSERT $value = NONE OR $value IN {_surql_string_array(_CONTENT_MEMORY_SCOPE_VALUES)};
DEFINE FIELD OVERWRITE status ON source_imports TYPE string DEFAULT 'pending'
    ASSERT $value IN {_surql_string_array(_CONTENT_SOURCE_IMPORT_STATUS_VALUES)};
DEFINE FIELD OVERWRITE status ON backups TYPE string DEFAULT 'pending'
    ASSERT $value IN {_surql_string_array(_CONTENT_BACKUP_STATUS_VALUES)};
"""

CONTENT_PERMISSION_MIGRATION_DEFINITIONS = """
ALTER TABLE IF EXISTS archive_phase_controls PERMISSIONS NONE;
ALTER TABLE IF EXISTS archive_phase_receipts PERMISSIONS NONE;
ALTER TABLE IF EXISTS archive_import_runs PERMISSIONS NONE;
ALTER TABLE IF EXISTS archive_import_artifacts PERMISSIONS NONE;
ALTER TABLE IF EXISTS raw_lexical_originals PERMISSIONS NONE;
ALTER TABLE IF EXISTS raw_lexical_reflections PERMISSIONS NONE;
ALTER TABLE IF EXISTS raw_lexical_states PERMISSIONS NONE;
ALTER TABLE IF EXISTS memory_validation_executions PERMISSIONS NONE;
ALTER TABLE IF EXISTS memory_validation_attempts PERMISSIONS NONE;
ALTER TABLE IF EXISTS dream_source_checkpoints PERMISSIONS NONE;
ALTER TABLE IF EXISTS dream_source_cursors PERMISSIONS NONE;
ALTER TABLE IF EXISTS reflection_supersessions PERMISSIONS NONE;
ALTER TABLE IF EXISTS net_messages PERMISSIONS NONE;
ALTER TABLE IF EXISTS net_threads PERMISSIONS NONE;
ALTER TABLE IF EXISTS pending_purge_receipts PERMISSIONS NONE;
ALTER TABLE IF EXISTS artifact_revisions PERMISSIONS NONE;
ALTER TABLE IF EXISTS continuity_subjects PERMISSIONS NONE;
ALTER TABLE IF EXISTS embedding_states PERMISSIONS NONE;
ALTER TABLE IF EXISTS embedding_deployment PERMISSIONS NONE;
ALTER TABLE IF EXISTS raw_embedding_refusals PERMISSIONS NONE;
ALTER TABLE IF EXISTS eval_consolidations PERMISSIONS NONE;
ALTER TABLE IF EXISTS eval_attempts PERMISSIONS NONE;
ALTER TABLE IF EXISTS crawl_sources PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS crawled_documents PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS document_chunks PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS raw_captures PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS memory_usage_events PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS api_idempotency_records PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS source_imports PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS content_changefeed_cursors PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS system_settings PERMISSIONS NONE;
ALTER TABLE IF EXISTS telemetry_rollups PERMISSIONS NONE;
ALTER TABLE IF EXISTS backup_settings PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS backups PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS derived_from PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS chunk_of PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS supersedes PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS extracted_into PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
ALTER TABLE IF EXISTS entity PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
"""

CONTENT_RAW_CAPTURE_CHANGEFEED_MIGRATION_DEFINITIONS = """
ALTER TABLE IF EXISTS raw_captures CHANGEFEED 7d;

DEFINE TABLE IF NOT EXISTS content_changefeed_cursors SCHEMAFULL;
ALTER TABLE IF EXISTS content_changefeed_cursors SCHEMAFULL;
DEFINE FIELD IF NOT EXISTS uuid ON content_changefeed_cursors TYPE string;
DEFINE FIELD IF NOT EXISTS organization_id ON content_changefeed_cursors TYPE string;
DEFINE FIELD IF NOT EXISTS table_name ON content_changefeed_cursors TYPE string;
DEFINE FIELD IF NOT EXISTS consumer_name ON content_changefeed_cursors TYPE string;
DEFINE FIELD IF NOT EXISTS versionstamp ON content_changefeed_cursors TYPE int DEFAULT 0;
DEFINE FIELD IF NOT EXISTS metadata ON content_changefeed_cursors TYPE object FLEXIBLE DEFAULT {};
DEFINE FIELD IF NOT EXISTS created_at ON content_changefeed_cursors TYPE datetime DEFAULT time::now();
DEFINE FIELD IF NOT EXISTS updated_at ON content_changefeed_cursors TYPE datetime DEFAULT time::now();
DEFINE INDEX IF NOT EXISTS idx_content_changefeed_cursors_uuid
    ON content_changefeed_cursors FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_content_changefeed_cursors_org_consumer
    ON content_changefeed_cursors FIELDS organization_id, table_name, consumer_name UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_content_changefeed_cursors_updated_at
    ON content_changefeed_cursors FIELDS updated_at;
ALTER TABLE IF EXISTS content_changefeed_cursors PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
"""

CONTENT_HIGHLIGHT_SNIPPET_MIGRATION_DEFINITIONS = f"""
{CONTENT_ANALYZER_DEFINITIONS}

DEFINE INDEX OVERWRITE idx_crawl_sources_name_ft
    ON crawl_sources FIELDS name FULLTEXT ANALYZER title_analyzer BM25 HIGHLIGHTS CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_crawled_documents_title_ft
    ON crawled_documents FIELDS title FULLTEXT ANALYZER title_analyzer BM25 HIGHLIGHTS CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_crawled_documents_content_ft
    ON crawled_documents FIELDS content FULLTEXT ANALYZER content_analyzer BM25 HIGHLIGHTS CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_document_chunks_content_ft
    ON document_chunks FIELDS content FULLTEXT ANALYZER content_analyzer BM25 HIGHLIGHTS CONCURRENTLY;
DEFINE INDEX IF NOT EXISTS idx_document_chunks_code_ft
    ON document_chunks FIELDS content FULLTEXT ANALYZER code_analyzer BM25 HIGHLIGHTS CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_raw_captures_title_ft
    ON raw_captures FIELDS title FULLTEXT ANALYZER title_analyzer BM25 HIGHLIGHTS CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_raw_captures_content_ft
    ON raw_captures FIELDS raw_content FULLTEXT ANALYZER content_analyzer BM25 HIGHLIGHTS CONCURRENTLY;
"""

CONTENT_REVIEW_STATE_DEFERRED_MIGRATION_DEFINITIONS = f"""
DEFINE FIELD OVERWRITE review_state ON raw_captures TYPE string DEFAULT 'pending'
    ASSERT $value IN {_surql_string_array(_CONTENT_REVIEW_STATE_VALUES)};
"""

CONTENT_RAW_CAPTURE_INGESTION_MIGRATION_DEFINITIONS = f"""
DEFINE FIELD IF NOT EXISTS embedding ON raw_captures TYPE option<array<float, {EMBEDDING_DIM}>>;
DEFINE INDEX IF NOT EXISTS idx_raw_captures_org_dedupe
    ON raw_captures FIELDS organization_id, metadata.dedupe_key;
DEFINE INDEX IF NOT EXISTS idx_raw_captures_embedding ON raw_captures FIELDS embedding
    HNSW DIMENSION {EMBEDDING_DIM} DIST COSINE TYPE F32 EFC 150 M 12;
"""

CONTENT_LINEAGE_RELATION_MIGRATION_DEFINITIONS = f"""
DEFINE TABLE IF NOT EXISTS derived_from SCHEMAFULL TYPE RELATION IN raw_captures OUT source_imports ENFORCED;
{content_schemafull_repair_statement("derived_from")}
DEFINE FIELD IF NOT EXISTS uuid ON derived_from TYPE string;
DEFINE FIELD IF NOT EXISTS organization_id ON derived_from TYPE string;
DEFINE FIELD IF NOT EXISTS raw_memory_id ON derived_from TYPE string;
DEFINE FIELD IF NOT EXISTS source_import_id ON derived_from TYPE string;
DEFINE FIELD IF NOT EXISTS source_id ON derived_from TYPE option<string>;
DEFINE FIELD IF NOT EXISTS created_at ON derived_from TYPE datetime DEFAULT time::now();
DEFINE INDEX IF NOT EXISTS idx_derived_from_uuid ON derived_from FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_derived_from_org_raw ON derived_from FIELDS organization_id, raw_memory_id;
DEFINE INDEX IF NOT EXISTS idx_derived_from_org_import ON derived_from FIELDS organization_id, source_import_id;
ALTER TABLE IF EXISTS derived_from PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;

DEFINE TABLE IF NOT EXISTS chunk_of SCHEMAFULL TYPE RELATION IN document_chunks OUT crawled_documents ENFORCED;
{content_schemafull_repair_statement("chunk_of")}
DEFINE FIELD IF NOT EXISTS uuid ON chunk_of TYPE string;
DEFINE FIELD IF NOT EXISTS organization_id ON chunk_of TYPE string;
DEFINE FIELD IF NOT EXISTS chunk_id ON chunk_of TYPE string;
DEFINE FIELD IF NOT EXISTS document_id ON chunk_of TYPE string;
DEFINE FIELD IF NOT EXISTS source_id ON chunk_of TYPE option<string>;
DEFINE FIELD IF NOT EXISTS created_at ON chunk_of TYPE datetime DEFAULT time::now();
DEFINE INDEX IF NOT EXISTS idx_chunk_of_uuid ON chunk_of FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_chunk_of_org_chunk ON chunk_of FIELDS organization_id, chunk_id;
DEFINE INDEX IF NOT EXISTS idx_chunk_of_org_document ON chunk_of FIELDS organization_id, document_id;
ALTER TABLE IF EXISTS chunk_of PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;

DEFINE TABLE IF NOT EXISTS supersedes SCHEMAFULL TYPE RELATION IN raw_captures OUT raw_captures ENFORCED;
{content_schemafull_repair_statement("supersedes")}
DEFINE FIELD IF NOT EXISTS uuid ON supersedes TYPE string;
DEFINE FIELD IF NOT EXISTS organization_id ON supersedes TYPE string;
DEFINE FIELD IF NOT EXISTS raw_memory_id ON supersedes TYPE string;
DEFINE FIELD IF NOT EXISTS superseded_raw_memory_id ON supersedes TYPE string;
DEFINE FIELD IF NOT EXISTS source_id ON supersedes TYPE option<string>;
DEFINE FIELD IF NOT EXISTS created_at ON supersedes TYPE datetime DEFAULT time::now();
DEFINE INDEX IF NOT EXISTS idx_supersedes_uuid ON supersedes FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_supersedes_org_raw ON supersedes FIELDS organization_id, raw_memory_id;
DEFINE INDEX IF NOT EXISTS idx_supersedes_org_superseded ON supersedes FIELDS organization_id, superseded_raw_memory_id;
ALTER TABLE IF EXISTS supersedes PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;

DEFINE TABLE IF NOT EXISTS extracted_into SCHEMAFULL TYPE RELATION IN entity OUT document_chunks;
{content_schemafull_repair_statement("extracted_into")}
DEFINE FIELD IF NOT EXISTS uuid ON extracted_into TYPE string;
DEFINE FIELD IF NOT EXISTS organization_id ON extracted_into TYPE string;
DEFINE FIELD IF NOT EXISTS entity_id ON extracted_into TYPE string;
DEFINE FIELD IF NOT EXISTS chunk_id ON extracted_into TYPE string;
DEFINE FIELD IF NOT EXISTS document_id ON extracted_into TYPE string;
DEFINE FIELD IF NOT EXISTS source_id ON extracted_into TYPE option<string>;
DEFINE FIELD IF NOT EXISTS created_at ON extracted_into TYPE datetime DEFAULT time::now();
DEFINE INDEX IF NOT EXISTS idx_extracted_into_uuid ON extracted_into FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_extracted_into_org_entity ON extracted_into FIELDS organization_id, entity_id;
DEFINE INDEX IF NOT EXISTS idx_extracted_into_org_chunk ON extracted_into FIELDS organization_id, chunk_id;
ALTER TABLE IF EXISTS extracted_into PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
"""

CONTENT_EXTRACTED_INTO_RELATION_MIGRATION_DEFINITIONS = f"""
DEFINE TABLE IF NOT EXISTS extracted_into SCHEMAFULL TYPE RELATION IN entity OUT document_chunks;
{content_schemafull_repair_statement("extracted_into")}
DEFINE FIELD IF NOT EXISTS uuid ON extracted_into TYPE string;
DEFINE FIELD IF NOT EXISTS organization_id ON extracted_into TYPE string;
DEFINE FIELD IF NOT EXISTS entity_id ON extracted_into TYPE string;
DEFINE FIELD IF NOT EXISTS chunk_id ON extracted_into TYPE string;
DEFINE FIELD IF NOT EXISTS document_id ON extracted_into TYPE string;
DEFINE FIELD IF NOT EXISTS source_id ON extracted_into TYPE option<string>;
DEFINE FIELD IF NOT EXISTS created_at ON extracted_into TYPE datetime DEFAULT time::now();
DEFINE INDEX IF NOT EXISTS idx_extracted_into_uuid ON extracted_into FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_extracted_into_org_entity ON extracted_into FIELDS organization_id, entity_id;
DEFINE INDEX IF NOT EXISTS idx_extracted_into_org_chunk ON extracted_into FIELDS organization_id, chunk_id;
ALTER TABLE IF EXISTS extracted_into PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
"""

CONTENT_ENTITY_ANCHOR_MIGRATION_DEFINITIONS = """
DEFINE TABLE IF NOT EXISTS entity SCHEMAFULL;
ALTER TABLE IF EXISTS entity SCHEMAFULL;
DEFINE FIELD IF NOT EXISTS uuid ON entity TYPE string;
DEFINE FIELD IF NOT EXISTS organization_id ON entity TYPE string;
DEFINE FIELD IF NOT EXISTS created_at ON entity TYPE datetime DEFAULT time::now();
DEFINE FIELD IF NOT EXISTS updated_at ON entity TYPE datetime DEFAULT time::now();
DEFINE INDEX IF NOT EXISTS idx_content_entity_uuid ON entity FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_content_entity_org_uuid ON entity FIELDS organization_id, uuid UNIQUE;
ALTER TABLE IF EXISTS entity PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
"""

CONTENT_BACKUP_LEGACY_INCLUDE_CLEANUP_DEFINITIONS = """
UPDATE backup_settings SET include_postgres = NONE;
UPDATE backups SET include_postgres = NONE;
REMOVE FIELD IF EXISTS include_postgres ON TABLE backup_settings;
REMOVE FIELD IF EXISTS include_postgres ON TABLE backups;
DEFINE FIELD OVERWRITE include_database_dump ON backup_settings TYPE option<bool>;
DEFINE FIELD OVERWRITE include_database_dump ON backups TYPE option<bool>;
DEFINE FIELD OVERWRITE include_graph ON backup_settings TYPE bool DEFAULT true;
DEFINE FIELD OVERWRITE include_graph ON backups TYPE bool DEFAULT true;
UPDATE backup_settings SET include_database_dump = false, include_graph = true;
UPDATE backups SET include_database_dump = false, include_graph = true;
"""

CONTENT_LOOKUP_INDEX_MIGRATION_DEFINITIONS = """
DEFINE INDEX IF NOT EXISTS idx_crawl_sources_org_uuid
    ON crawl_sources FIELDS organization_id, uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_crawl_sources_org_status_created
    ON crawl_sources FIELDS organization_id, crawl_status, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_crawled_documents_org_uuid
    ON crawled_documents FIELDS organization_id, uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_document_chunks_org_uuid
    ON document_chunks FIELDS organization_id, uuid UNIQUE;
"""

CONTENT_RAW_CAPTURE_REQUIRED_FIELD_OPTIONAL_DEFINITIONS = """
DEFINE FIELD OVERWRITE revision ON raw_captures TYPE option<int> DEFAULT 1;
DEFINE FIELD OVERWRITE retrieval_count ON raw_captures TYPE option<int> DEFAULT 0;
DEFINE FIELD OVERWRITE citation_count ON raw_captures TYPE option<int> DEFAULT 0;
DEFINE FIELD OVERWRITE misled_count ON raw_captures TYPE option<int> DEFAULT 0;
"""

CONTENT_USAGE_SIGNAL_MIGRATION_DEFINITIONS = (
    CONTENT_RAW_CAPTURE_REQUIRED_FIELD_OPTIONAL_DEFINITIONS
    + """
DEFINE FIELD IF NOT EXISTS last_recalled_at ON raw_captures TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS last_used_at ON raw_captures TYPE option<datetime>;
UPDATE raw_captures SET
    retrieval_count = retrieval_count ?? metadata.retrieval_count ?? 0,
    citation_count = citation_count ?? metadata.citation_count ?? 0
WHERE retrieval_count = NONE OR citation_count = NONE;
DEFINE FIELD OVERWRITE retrieval_count ON raw_captures TYPE int DEFAULT 0;
DEFINE FIELD OVERWRITE citation_count ON raw_captures TYPE int DEFAULT 0;
DEFINE INDEX IF NOT EXISTS idx_raw_captures_last_recalled
    ON raw_captures FIELDS organization_id, last_recalled_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_raw_captures_last_used
    ON raw_captures FIELDS organization_id, last_used_at, uuid;

DEFINE TABLE IF NOT EXISTS memory_usage_events SCHEMAFULL;
ALTER TABLE IF EXISTS memory_usage_events SCHEMAFULL;
DEFINE FIELD IF NOT EXISTS uuid ON memory_usage_events TYPE string;
DEFINE FIELD IF NOT EXISTS organization_id ON memory_usage_events TYPE string;
DEFINE FIELD IF NOT EXISTS session_key ON memory_usage_events TYPE string;
DEFINE FIELD IF NOT EXISTS message_key ON memory_usage_events TYPE string;
DEFINE FIELD IF NOT EXISTS source_surface ON memory_usage_events TYPE string;
DEFINE FIELD IF NOT EXISTS item_kind ON memory_usage_events TYPE string;
DEFINE FIELD IF NOT EXISTS item_id ON memory_usage_events TYPE string;
DEFINE FIELD IF NOT EXISTS signal_type ON memory_usage_events TYPE string;
DEFINE FIELD IF NOT EXISTS principal_id ON memory_usage_events TYPE option<string>;
DEFINE FIELD IF NOT EXISTS project_id ON memory_usage_events TYPE option<string>;
DEFINE FIELD IF NOT EXISTS metadata ON memory_usage_events TYPE object FLEXIBLE DEFAULT {};
DEFINE FIELD IF NOT EXISTS event_at ON memory_usage_events TYPE datetime DEFAULT time::now();
DEFINE FIELD IF NOT EXISTS created_at ON memory_usage_events TYPE datetime DEFAULT time::now();
DEFINE INDEX IF NOT EXISTS idx_memory_usage_events_uuid
    ON memory_usage_events FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_memory_usage_events_dedupe
    ON memory_usage_events
    FIELDS organization_id, session_key, message_key, source_surface, item_kind, item_id, signal_type UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_memory_usage_events_item
    ON memory_usage_events FIELDS organization_id, item_kind, item_id, signal_type, event_at;
DEFINE INDEX IF NOT EXISTS idx_memory_usage_events_session
    ON memory_usage_events FIELDS organization_id, session_key, message_key;
DEFINE INDEX IF NOT EXISTS idx_memory_usage_events_created_at
    ON memory_usage_events FIELDS created_at;
ALTER TABLE IF EXISTS memory_usage_events PERMISSIONS
    FOR select, create, update, delete WHERE organization_id = $token.org OR organization_id = $auth.organization_id;
UPDATE raw_captures SET
    last_recalled_at = metadata.last_recalled_at,
    last_used_at = metadata.last_used_at,
    retrieval_count = metadata.retrieval_count ?? 0,
    citation_count = metadata.citation_count ?? 0
WHERE last_recalled_at = NONE
    AND last_used_at = NONE
    AND metadata != NONE
    AND (
        metadata.last_recalled_at != NONE
        OR metadata.last_used_at != NONE
        OR metadata.retrieval_count != NONE
        OR metadata.citation_count != NONE
    );
"""
)

CONTENT_SOURCE_IMPORT_RECEIPT_MIGRATION_DEFINITIONS = """
DEFINE FIELD IF NOT EXISTS skipped_records.* ON source_imports TYPE object FLEXIBLE;
DEFINE FIELD IF NOT EXISTS errors.* ON source_imports TYPE object FLEXIBLE;
DEFINE FIELD OVERWRITE skipped_records.* ON source_imports TYPE object FLEXIBLE;
DEFINE FIELD OVERWRITE errors.* ON source_imports TYPE object FLEXIBLE;
"""

# A runtime rollup stores metric, event and trend rows whose labels vary by
# metric, inside arrays of objects. SurrealDB 3.x stored undeclared keys of
# such an object; 4.0 refuses the write ("Found field 'metrics[58].avg', but
# no such field exists"), so every rollup failed. Each element is FLEXIBLE,
# as the source_imports receipt arrays already were. OVERWRITE reaches tables
# whose element definitions already exist, which 4.0 reports for every array
# of objects.
CONTENT_TELEMETRY_ROLLUP_ENTRY_MIGRATION_DEFINITIONS = """
DEFINE FIELD IF NOT EXISTS trends.* ON telemetry_rollups TYPE object FLEXIBLE;
DEFINE FIELD IF NOT EXISTS metrics.* ON telemetry_rollups TYPE object FLEXIBLE;
DEFINE FIELD IF NOT EXISTS recent_events.* ON telemetry_rollups TYPE object FLEXIBLE;
DEFINE FIELD OVERWRITE trends.* ON telemetry_rollups TYPE object FLEXIBLE;
DEFINE FIELD OVERWRITE metrics.* ON telemetry_rollups TYPE object FLEXIBLE;
DEFINE FIELD OVERWRITE recent_events.* ON telemetry_rollups TYPE object FLEXIBLE;
"""

CONTENT_SOURCE_IMPORT_REVISION_MIGRATION_DEFINITIONS = """
DEFINE FIELD IF NOT EXISTS revision ON source_imports TYPE option<int>;
UPDATE source_imports SET revision = 0 WHERE revision = NONE;
DEFINE FIELD OVERWRITE revision ON source_imports TYPE int DEFAULT 0 ASSERT $value >= 0;
"""

CONTENT_RAW_CAPTURE_LOOKUP_MIGRATION_DEFINITIONS = """
DEFINE INDEX IF NOT EXISTS idx_raw_captures_dedupe_lookup
    ON raw_captures FIELDS metadata.dedupe_key, organization_id, memory_scope, scope_key;
DEFINE INDEX IF NOT EXISTS idx_raw_captures_source_lookup
    ON raw_captures FIELDS source_id, organization_id, memory_scope, scope_key;
"""

# Recall, memory listing and the embedding coverage probe read one scope
# (organization, memory_scope, then principal or scope key) ordered by
# captured_at. The scope index ends at scope_key, which private captures leave
# empty, so the planner matched every private capture of the organization and
# sorted it in memory on each call. These indexes end in the order the readers
# use, so the scan streams in index order and the limit bounds it. The review
# and listing indexes do the same for the reflection review page and the
# capture list.
CONTENT_RAW_CAPTURE_RECENT_INDEX_MIGRATION_DEFINITIONS = """
DEFINE INDEX IF NOT EXISTS idx_raw_captures_private_recent
    ON raw_captures FIELDS organization_id, memory_scope, principal_id, captured_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_raw_captures_scoped_recent
    ON raw_captures FIELDS organization_id, memory_scope, scope_key, captured_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_raw_captures_surface_review
    ON raw_captures FIELDS organization_id, capture_surface, review_state, captured_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_raw_captures_org_created
    ON raw_captures FIELDS organization_id, created_at, uuid;
"""

# raw_captures carried 22 indexes, every one maintained on each capture write
# and on every recall exposure stamp. The two FULLTEXT indexes tokenise title
# and content into BM25 postings that no statement reads (the lexical lane
# queries the raw_lexical_* mirror tables), the single-column source and
# org_dedupe indexes duplicate the (source_id, ...) and (dedupe_key, ...)
# lookup composites, the captured_at and created_at singles were never chosen
# over the organization index and are superseded by the recent-first
# composites, and nothing filters captures by entity_id. purge_after stays:
# the purge job ranges on it without an organization. The source lineage
# element index is re-asserted here because a live namespace at the current
# version was found without it although migration 26 defines it; the hinted
# lineage lookup silently table-scans whenever the index is absent.
CONTENT_RAW_CAPTURE_INDEX_PRUNE_MIGRATION_DEFINITIONS = """
REMOVE INDEX IF EXISTS idx_raw_captures_title_ft ON TABLE raw_captures;
REMOVE INDEX IF EXISTS idx_raw_captures_content_ft ON TABLE raw_captures;
REMOVE INDEX IF EXISTS idx_raw_captures_source ON TABLE raw_captures;
REMOVE INDEX IF EXISTS idx_raw_captures_org_dedupe ON TABLE raw_captures;
REMOVE INDEX IF EXISTS idx_raw_captures_captured_at ON TABLE raw_captures;
REMOVE INDEX IF EXISTS idx_raw_captures_created_at ON TABLE raw_captures;
REMOVE INDEX IF EXISTS idx_raw_captures_entity_id ON TABLE raw_captures;
DEFINE INDEX IF NOT EXISTS idx_raw_captures_source_lineage ON raw_captures FIELDS metadata.raw_source_ids.*;
"""

CONTENT_LIFECYCLE_REVIEW_SPLIT_MIGRATION_DEFINITIONS = f"""
UPDATE raw_captures SET
    metadata.lifecycle_state = 'active',
    metadata.lifecycle_flags = ['hidden'],
    metadata.memory_lifecycle = NONE
WHERE review_state = 'hidden';
UPDATE raw_captures SET
    metadata.lifecycle_state = 'active',
    metadata.lifecycle_flags = ['redacted'],
    metadata.memory_lifecycle = NONE
WHERE review_state = 'redacted';
UPDATE raw_captures SET
    metadata.lifecycle_state = 'active',
    metadata.lifecycle_flags = ['sensitive'],
    metadata.memory_lifecycle = NONE
WHERE review_state = 'sensitive';
UPDATE raw_captures SET
    metadata.lifecycle_state = 'contested',
    metadata.lifecycle_flags = [],
    metadata.memory_lifecycle = NONE
WHERE review_state IN ['duplicate', 'stale', 'wrong'];
UPDATE raw_captures SET
    metadata.lifecycle_state = review_state,
    metadata.lifecycle_flags = [],
    metadata.memory_lifecycle = NONE
WHERE review_state IN ['deleted', 'superseded'];
UPDATE raw_captures SET
    metadata.lifecycle_state = 'contested',
    metadata.lifecycle_flags = [],
    metadata.memory_lifecycle = NONE
WHERE review_state NOT IN {_surql_string_array((*_CONTENT_REVIEW_STATE_VALUES, "hidden", "redacted", "sensitive", "duplicate", "stale", "wrong", "deleted", "superseded"))};
UPDATE raw_captures SET review_state =
    IF metadata.prior_review_state IN {_surql_string_array(_CONTENT_REVIEW_STATE_VALUES)}
    THEN metadata.prior_review_state
    ELSE 'pending'
    END
WHERE review_state NOT IN {_surql_string_array(_CONTENT_REVIEW_STATE_VALUES)};
UPDATE raw_captures SET metadata.review_state = review_state
WHERE metadata.review_state != NONE;
DEFINE FIELD OVERWRITE review_state ON raw_captures TYPE string DEFAULT 'pending'
    ASSERT $value IN {_surql_string_array(_CONTENT_REVIEW_STATE_VALUES)};
"""

CONTENT_MEMORY_QUALITY_METADATA_MIGRATION_DEFINITIONS = """
UPDATE raw_captures SET metadata.importance = metadata.retention_importance
WHERE metadata.importance = NONE
    AND type::is::number(metadata.retention_importance);
UPDATE raw_captures SET metadata.importance = metadata.memory_importance
WHERE metadata.importance = NONE
    AND type::is::number(metadata.memory_importance);
UPDATE raw_captures SET metadata.confidence = metadata.promotion_confidence
WHERE metadata.confidence = NONE
    AND type::is::number(metadata.promotion_confidence);
UPDATE raw_captures SET metadata.confidence = metadata.reflection_confidence
WHERE metadata.confidence = NONE
    AND type::is::number(metadata.reflection_confidence);
UPDATE raw_captures SET metadata.confidence = metadata.projection_confidence
WHERE metadata.confidence = NONE
    AND type::is::number(metadata.projection_confidence);
UPDATE raw_captures SET metadata.confidence = metadata.share_confidence
WHERE metadata.confidence = NONE
    AND type::is::number(metadata.share_confidence);
UPDATE raw_captures SET
    metadata.retention_importance = metadata.importance,
    metadata.memory_importance = metadata.importance
WHERE type::is::number(metadata.importance);
UPDATE raw_captures SET
    metadata.promotion_confidence = metadata.confidence,
    metadata.reflection_confidence = metadata.confidence,
    metadata.projection_confidence = metadata.confidence,
    metadata.share_confidence = metadata.confidence
WHERE type::is::number(metadata.confidence);
"""

CONTENT_RAW_CAPTURE_REVISION_MIGRATION_DEFINITIONS = (
    CONTENT_RAW_CAPTURE_REQUIRED_FIELD_OPTIONAL_DEFINITIONS
    + """
UPDATE raw_captures SET revision = 1 WHERE revision = NONE OR revision < 1;
DEFINE FIELD OVERWRITE revision ON raw_captures TYPE int DEFAULT 1 ASSERT $value >= 1;
"""
)

CONTENT_MISLED_USAGE_SIGNAL_MIGRATION_DEFINITIONS = (
    CONTENT_RAW_CAPTURE_REQUIRED_FIELD_OPTIONAL_DEFINITIONS
    + """
UPDATE raw_captures SET misled_count = metadata.misled_count ?? 0
WHERE misled_count = NONE;
DEFINE FIELD OVERWRITE misled_count ON raw_captures TYPE int DEFAULT 0;
"""
)

CONTENT_RAW_CAPTURE_REQUIRED_FIELD_REPAIR_DEFINITIONS = (
    CONTENT_RAW_CAPTURE_REQUIRED_FIELD_OPTIONAL_DEFINITIONS
    + """
UPDATE raw_captures SET revision = 1 WHERE revision = NONE OR revision < 1;
UPDATE raw_captures SET
    retrieval_count = retrieval_count ?? metadata.retrieval_count ?? 0,
    citation_count = citation_count ?? metadata.citation_count ?? 0,
    misled_count = misled_count ?? metadata.misled_count ?? 0
WHERE retrieval_count = NONE OR citation_count = NONE OR misled_count = NONE;
DEFINE FIELD OVERWRITE revision ON raw_captures TYPE int DEFAULT 1 ASSERT $value >= 1;
DEFINE FIELD OVERWRITE retrieval_count ON raw_captures TYPE int DEFAULT 0;
DEFINE FIELD OVERWRITE citation_count ON raw_captures TYPE int DEFAULT 0;
DEFINE FIELD OVERWRITE misled_count ON raw_captures TYPE int DEFAULT 0;
"""
)


# `DEFINE TABLE IF NOT EXISTS ... SCHEMAFULL` silently no-ops against a table Surreal
# already auto-created SCHEMALESS on an application write, so a table whose writer shipped
# ahead of its migration stays SCHEMALESS forever. Every DEFINE is paired with an ALTER at
# the definition site; this sweep repairs tables that already drifted before that pairing.
CONTENT_SCHEMAFULL_REPAIR_DEFINITIONS = "\n".join(
    content_schemafull_repair_statement(table) for table in CONTENT_TABLES
)


# Maintenance backfill, deliberately NOT in the migration list.
#
# Projected captures carry metadata.raw_memory_id; the raw rows they project
# do not know about them, so a raw row written before the projection stamp
# existed still lists alongside its projection. This statement stamps those
# pairs so the review queue can hide them.
#
# It runs one UPDATE per projection row (22ms each against a live 3.x server,
# so about 48s for 2,200 pairs) and holds the connection for the duration,
# which is why schema bootstrap must never run it: an API start would block
# on it and wedge the database for every other client. Run it deliberately
# against a quiet instance instead.
#
# The stamp matches organization and principal, never the uuid alone:
# raw_memory_id arrives in a client request body, so a capture in another
# organization naming a foreign uuid would otherwise hide that row from its
# own owner's queue.
#
# The rows go through LET and a coalesce rather than FOR over the SELECT
# directly: SurrealDB 3.x rejects `FOR $x IN (SELECT ...)` with "Cannot
# execute statement using value: NONE" whether or not the table has rows,
# while the SDK-embedded engine accepts it.
CONTENT_RAW_CAPTURE_PROJECTION_FOLD_BACKFILL = """
LET $projections = (
    SELECT uuid, organization_id, principal_id, metadata.raw_memory_id AS raw_memory_id
    FROM raw_captures
    WHERE metadata.raw_memory_id IS NOT NONE
);
FOR $projection IN ($projections ?? []) {
    UPDATE raw_captures SET metadata.projected_capture_id = $projection.uuid
    WHERE uuid = $projection.raw_memory_id
        AND organization_id = $projection.organization_id
        AND principal_id = $projection.principal_id
        AND entity_type = 'raw_memory'
        AND metadata.projected_capture_id IS NONE;
};
""".strip()


# Index builds rewrite existing rows under the current schema. Legacy tables
# may have become SCHEMAFULL before all raw-capture fields were declared; define
# the complete capture shape before a rebuild can discard their stored values.
CONTENT_SOURCE_LINEAGE_INDEX_MIGRATION_DEFINITIONS = f"""
DEFINE FIELD IF NOT EXISTS uuid ON raw_captures TYPE string;
DEFINE FIELD IF NOT EXISTS organization_id ON raw_captures TYPE string;
DEFINE FIELD IF NOT EXISTS source_id ON raw_captures TYPE string DEFAULT '';
DEFINE FIELD IF NOT EXISTS principal_id ON raw_captures TYPE string DEFAULT '';
DEFINE FIELD IF NOT EXISTS memory_scope ON raw_captures TYPE string DEFAULT 'private';
DEFINE FIELD IF NOT EXISTS scope_key ON raw_captures TYPE option<string>;
DEFINE FIELD IF NOT EXISTS agent_id ON raw_captures TYPE option<string>;
DEFINE FIELD IF NOT EXISTS project_id ON raw_captures TYPE option<string>;
DEFINE FIELD IF NOT EXISTS review_state ON raw_captures TYPE string DEFAULT 'pending';
DEFINE FIELD IF NOT EXISTS entity_id ON raw_captures TYPE option<string>;
DEFINE FIELD IF NOT EXISTS title ON raw_captures TYPE string DEFAULT '';
DEFINE FIELD IF NOT EXISTS raw_content ON raw_captures TYPE string DEFAULT '';
DEFINE FIELD IF NOT EXISTS entity_type ON raw_captures TYPE string DEFAULT '';
DEFINE FIELD IF NOT EXISTS tags ON raw_captures TYPE array<string> DEFAULT [];
DEFINE FIELD IF NOT EXISTS embedding ON raw_captures TYPE option<array<float, {EMBEDDING_DIM}>>;
DEFINE FIELD IF NOT EXISTS metadata ON raw_captures TYPE object FLEXIBLE DEFAULT {{}};
DEFINE FIELD IF NOT EXISTS provenance ON raw_captures TYPE object FLEXIBLE DEFAULT {{}};
DEFINE FIELD IF NOT EXISTS capture_surface ON raw_captures TYPE option<string>;
DEFINE FIELD IF NOT EXISTS created_by_user_id ON raw_captures TYPE option<string>;
DEFINE FIELD IF NOT EXISTS revision ON raw_captures TYPE option<int> DEFAULT 1;
DEFINE FIELD IF NOT EXISTS captured_at ON raw_captures TYPE datetime DEFAULT time::now();
DEFINE FIELD IF NOT EXISTS deleted_at ON raw_captures TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS purge_after ON raw_captures TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS last_recalled_at ON raw_captures TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS last_used_at ON raw_captures TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS retrieval_count ON raw_captures TYPE option<int> DEFAULT 0;
DEFINE FIELD IF NOT EXISTS citation_count ON raw_captures TYPE option<int> DEFAULT 0;
DEFINE FIELD IF NOT EXISTS misled_count ON raw_captures TYPE option<int> DEFAULT 0;
DEFINE FIELD IF NOT EXISTS created_at ON raw_captures TYPE datetime DEFAULT time::now();
DEFINE INDEX IF NOT EXISTS idx_raw_captures_source_lineage ON raw_captures FIELDS metadata.raw_source_ids.*;
"""


CONTENT_LEGACY_CONTENT_CHECKPOINT_BACKFILL = """
LET $checkpoint_rows = (SELECT id, revision, metadata FROM raw_captures
             WHERE legacy_content_checkpoint = NONE
             AND array::len((metadata.correction_history ?? []).filter(|$entry|
                 type::is::object($entry)
                 AND string::lowercase(string::trim(type::string($entry.action ?? ''))) = 'revise'
                 AND $entry.prior_revision = NONE)) > 0);
FOR $row IN $checkpoint_rows {
    LET $history = $row.metadata.correction_history ?? [];
    LET $legacy = $history.filter(|$entry| type::is::object($entry)
        AND string::lowercase(string::trim(type::string($entry.action ?? ''))) = 'revise'
        AND $entry.prior_revision = NONE);
    LET $capture_id = $row.id;
    UPDATE $capture_id MERGE {
        revision: $row.revision + 1,
        legacy_content_checkpoint: {
            entries: $legacy,
            observed_revision: IF array::len($legacy) > 0 { $row.revision } ELSE { 0 }
        }
    } WHERE revision = $row.revision AND legacy_content_checkpoint = NONE;
};
"""


def _content_schema_migrations(*, url: str) -> tuple[SchemaMigration, ...]:
    compatible_schema = render_fulltext_compatible_sql(
        CONTENT_SCHEMA_DEFINITIONS.removesuffix(ARCHIVE_PHASE_DEFINITIONS),
        url=url,
    )
    phase_statements = tuple(
        render_surreal_compatible_sql(statement, url=url) for statement in ARCHIVE_PHASE_STATEMENTS
    )
    return (
        SchemaMigration(
            version=1,
            name="content_schema_bootstrap",
            statements=tuple(
                split_statements(CONTENT_ANALYZER_DEFINITIONS) + split_statements(compatible_schema)
            )
            + phase_statements,
        ),
        SchemaMigration(
            version=2,
            name="content_source_url_org_scope",
            statements=tuple(split_statements(CONTENT_SOURCE_URL_SCOPE_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=3,
            name="content_document_url_source_scope",
            statements=tuple(split_statements(CONTENT_DOCUMENT_URL_SCOPE_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=4,
            name="content_child_scope_fields",
            statements=tuple(split_statements(CONTENT_CHILD_SCOPE_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=5,
            name="content_enum_assertions",
            statements=tuple(split_statements(CONTENT_ENUM_ASSERTION_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=6,
            name="content_table_permissions",
            statements=tuple(split_statements(CONTENT_PERMISSION_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=7,
            name="content_review_state_deferred",
            statements=tuple(split_statements(CONTENT_REVIEW_STATE_DEFERRED_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=8,
            name="content_raw_capture_ingestion_indexes",
            statements=tuple(split_statements(CONTENT_RAW_CAPTURE_INGESTION_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=9,
            name="content_lineage_relation_tables",
            statements=tuple(split_statements(CONTENT_LINEAGE_RELATION_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=10,
            name="raw_capture_changefeed_cursor",
            statements=tuple(
                split_statements(CONTENT_RAW_CAPTURE_CHANGEFEED_MIGRATION_DEFINITIONS)
            ),
        ),
        SchemaMigration(
            version=11,
            name="highlight_snippets_and_code_analyzer",
            statements=tuple(
                split_statements(
                    render_fulltext_compatible_sql(
                        CONTENT_HIGHLIGHT_SNIPPET_MIGRATION_DEFINITIONS,
                        url=url,
                    )
                )
            ),
        ),
        SchemaMigration(
            version=12,
            name="content_extracted_into_relation_table",
            statements=tuple(
                split_statements(CONTENT_EXTRACTED_INTO_RELATION_MIGRATION_DEFINITIONS)
            ),
        ),
        SchemaMigration(
            version=13,
            name="content_entity_anchors",
            statements=tuple(split_statements(CONTENT_ENTITY_ANCHOR_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=14,
            name="content_backup_full_org_archives",
            statements=tuple(split_statements(CONTENT_BACKUP_LEGACY_INCLUDE_CLEANUP_DEFINITIONS)),
        ),
        SchemaMigration(
            version=15,
            name="content_lookup_indexes",
            statements=tuple(split_statements(CONTENT_LOOKUP_INDEX_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=16,
            name="content_usage_signals",
            statements=tuple(split_statements(CONTENT_USAGE_SIGNAL_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=17,
            name="content_source_import_receipt_arrays",
            statements=tuple(split_statements(CONTENT_SOURCE_IMPORT_RECEIPT_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=18,
            name="content_raw_capture_lookup_indexes",
            statements=tuple(split_statements(CONTENT_RAW_CAPTURE_LOOKUP_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=19,
            name="content_lifecycle_review_split",
            statements=tuple(
                split_statements(CONTENT_LIFECYCLE_REVIEW_SPLIT_MIGRATION_DEFINITIONS)
            ),
        ),
        SchemaMigration(
            version=20,
            name="content_memory_quality_metadata",
            statements=tuple(
                split_statements(
                    render_surreal_compatible_sql(
                        CONTENT_MEMORY_QUALITY_METADATA_MIGRATION_DEFINITIONS,
                        url=url,
                    )
                )
            ),
        ),
        SchemaMigration(
            version=21,
            name="content_raw_capture_revision",
            statements=tuple(split_statements(CONTENT_RAW_CAPTURE_REVISION_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=22,
            name="content_misled_usage_signal",
            statements=tuple(split_statements(CONTENT_MISLED_USAGE_SIGNAL_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=23,
            name="content_raw_capture_required_field_repair",
            statements=tuple(
                split_statements(CONTENT_RAW_CAPTURE_REQUIRED_FIELD_REPAIR_DEFINITIONS)
            ),
        ),
        SchemaMigration(
            version=24,
            name="content_schemafull_repair",
            statements=tuple(split_statements(CONTENT_SCHEMAFULL_REPAIR_DEFINITIONS)),
        ),
        SchemaMigration(
            version=25,
            name="content_source_import_revision",
            statements=tuple(
                split_statements(CONTENT_SOURCE_IMPORT_REVISION_MIGRATION_DEFINITIONS)
            ),
        ),
        SchemaMigration(
            version=26,
            name="content_source_lineage_index",
            statements=tuple(split_statements(CONTENT_SOURCE_LINEAGE_INDEX_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=27,
            name="content_legacy_content_checkpoint",
            statements=tuple(
                render_surreal_compatible_sql(statement, url=url)
                for statement in (
                    CONTENT_LEGACY_CONTENT_CHECKPOINT_DEFINITIONS,
                    CONTENT_LEGACY_CONTENT_CHECKPOINT_BACKFILL,
                )
            ),
        ),
        SchemaMigration(
            version=28,
            name="content_eval_attempts",
            statements=tuple(split_statements(CONTENT_EVAL_ATTEMPTS_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=29,
            name="content_raw_source_validation_index",
            statements=(
                "DEFINE INDEX IF NOT EXISTS idx_raw_captures_source_validation "
                "ON raw_captures FIELDS organization_id, metadata.source_validation_pending, uuid",
            ),
        ),
        SchemaMigration(
            version=30,
            name="content_eval_consolidations",
            statements=tuple(split_statements(CONTENT_EVAL_CONSOLIDATIONS_MIGRATION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=31,
            name="content_source_states",
            statements=(
                *split_statements(SOURCE_STATE_DEFINITIONS),
                source_state_event(SourceKind.RAW_CAPTURE),
            ),
            action=partial(migrate_source_states, kind=SourceKind.RAW_CAPTURE),
        ),
        SchemaMigration(
            version=32,
            name="content_observation_associations",
            statements=(
                *split_statements(DERIVATION_DEFINITIONS),
                source_state_event(SourceKind.RAW_CAPTURE, retire_derivations=True).replace(
                    "DEFINE EVENT IF NOT EXISTS", "DEFINE EVENT OVERWRITE"
                ),
            ),
        ),
        SchemaMigration(
            version=33,
            name="content_source_publication_bookkeeping",
            statements=(
                source_state_event(
                    SourceKind.RAW_CAPTURE,
                    retire_derivations=True,
                    publication_bookkeeping=True,
                ).replace("DEFINE EVENT IF NOT EXISTS", "DEFINE EVENT OVERWRITE"),
            ),
        ),
        SchemaMigration(
            version=34,
            name="content_source_integrity",
            action=partial(migrate_source_integrity, kind=SourceKind.RAW_CAPTURE),
        ),
        SchemaMigration(
            version=35,
            name="content_consolidation_receipts",
            statements=(
                "DEFINE FIELD IF NOT EXISTS build_receipt_json ON eval_consolidations "
                "TYPE option<string>",
            ),
        ),
        SchemaMigration(
            version=36,
            name="content_dream_source_checkpoints",
            statements=tuple(split_statements(CONTENT_DREAM_CHECKPOINT_DEFINITIONS)),
        ),
        SchemaMigration(
            version=37,
            name="content_memory_validation_execution",
            statements=(*split_statements(VALIDATION_EXECUTION_SCHEMA), VALIDATION_PURGE_EVENT),
        ),
        SchemaMigration(
            version=38,
            name="content_source_write_witness",
            statements=tuple(split_statements(SOURCE_STATE_WITNESS_DEFINITION)),
        ),
        SchemaMigration(
            version=39,
            name="content_validation_promotion_binding",
            statements=tuple(split_statements(VALIDATION_PROMOTION_SCHEMA)),
        ),
        SchemaMigration(
            version=40,
            name="content_validation_receipt_recovery",
            statements=(VALIDATION_RECEIPT_RECOVERY_SCHEMA, VALIDATION_RECEIPT_PURGE_EVENT),
        ),
        SchemaMigration(
            version=41,
            name="content_validation_dependencies",
            statements=(
                *split_statements(VALIDATION_DEPENDENCY_UPGRADE),
                VALIDATION_OWNER_INDEX_REPAIR,
            ),
            action=_migrate_validation_dependencies,
        ),
        SchemaMigration(
            version=42,
            name="content_validation_derivation_origin",
            statements=tuple(split_statements(VALIDATION_ORIGIN_SCHEMA)),
        ),
        SchemaMigration(
            version=43,
            name="content_validation_provider_error",
            statements=tuple(split_statements(VALIDATION_PROVIDER_ERROR_SCHEMA)),
        ),
        SchemaMigration(
            version=44,
            name="content_validation_provider_error_purge",
            statements=(
                VALIDATION_PROVIDER_ERROR_DEPENDENT_PURGE_EVENT,
                VALIDATION_PROVIDER_ERROR_SOURCE_PURGE_EVENT,
            ),
        ),
        SchemaMigration(
            version=45,
            name="content_reflection_supersessions",
            statements=tuple(split_statements(CONTENT_REFLECTION_SUPERSESSION_DEFINITIONS)),
        ),
        SchemaMigration(
            version=46,
            name="content_validation_execution_organization_state",
            statements=tuple(split_statements(VALIDATION_EXECUTION_ORGANIZATION_STATE_INDEX)),
        ),
        SchemaMigration(
            version=47,
            name="content_embedding_provenance",
            statements=(
                DOCUMENT_CHUNK_EMBEDDING_METADATA_FIELD,
                RAW_CAPTURE_ORGANIZATION_UUID_INDEX,
                *split_statements(EMBEDDING_STATE_DEFINITIONS),
                *split_statements(EMBEDDING_DEPLOYMENT_DEFINITIONS),
            ),
            action=snapshot_content_embedding_evidence,
        ),
        SchemaMigration(
            version=48,
            name="content_raw_embedding_refusals",
            statements=tuple(split_statements(RAW_EMBEDDING_REFUSAL_DEFINITIONS)),
        ),
        SchemaMigration(
            version=49,
            name="content_raw_lexical_corpora",
            statements=tuple(
                split_statements(
                    render_surreal_compatible_sql(
                        raw_lexical_definitions(_load_schema_file("10_tables.surql")), url=url
                    )
                )
            ),
            action=migrate_raw_lexical,
        ),
        SchemaMigration(
            version=50,
            name="content_checked_archive_imports",
            statements=tuple(split_statements(ARCHIVE_IMPORT_DEFINITIONS)),
        ),
        SchemaMigration(
            version=51,
            name="content_archive_phase_receipts",
            statements=phase_statements,
        ),
        SchemaMigration(
            version=52,
            name="content_derivation_source_witness",
            statements=(
                render_surreal_compatible_sql(
                    source_derivation_event(SourceKind.RAW_CAPTURE), url=url
                ),
            ),
        ),
        SchemaMigration(
            version=53,
            name="content_raw_source_validation_pending_index",
            # The lifecycle tick asks once per minute which organizations
            # have captures awaiting a source check. Led by the pending flag,
            # this index answers that for every organization in one read of
            # only the pending rows; the organization-led index from version
            # 29 still serves each organization's own repair walk.
            statements=(
                "DEFINE INDEX IF NOT EXISTS idx_raw_captures_validation_pending "
                "ON raw_captures FIELDS metadata.source_validation_pending, organization_id",
            ),
        ),
        # 53 (the validation-pending index) merged from a parallel lane; the
        # query-plan work takes the numbers after it.
        SchemaMigration(
            version=54,
            name="content_raw_capture_uuid_index_rebuild",
            statements=(RAW_CAPTURE_UUID_INDEX_REBUILD,),
        ),
        SchemaMigration(
            version=55,
            name="content_raw_capture_recent_indexes",
            statements=tuple(
                split_statements(CONTENT_RAW_CAPTURE_RECENT_INDEX_MIGRATION_DEFINITIONS)
            ),
        ),
        SchemaMigration(
            version=56,
            name="content_raw_capture_index_prune",
            statements=tuple(
                split_statements(CONTENT_RAW_CAPTURE_INDEX_PRUNE_MIGRATION_DEFINITIONS)
            ),
        ),
        SchemaMigration(
            version=57,
            name="content_raw_capture_expiry_index",
            # The expiry sweep ranges over every organization's due captures
            # once a minute. Only time-boxed captures carry the stamp, and the
            # sweep moves it off a capture once handled, so the range holds
            # just the captures still waiting to expire.
            statements=(
                "DEFINE INDEX IF NOT EXISTS idx_raw_captures_expires_at "
                "ON raw_captures FIELDS metadata.expires_at",
            ),
        ),
        SchemaMigration(
            version=58,
            name="content_capture_sidecar_project",
            action=file_capture_sidecars_under_project,
        ),
        SchemaMigration(
            version=59,
            name="content_telemetry_rollup_flexible_entries",
            statements=tuple(
                split_statements(CONTENT_TELEMETRY_ROLLUP_ENTRY_MIGRATION_DEFINITIONS)
            ),
        ),
        SchemaMigration(
            version=60,
            name="content_net_channels",
            statements=tuple(split_statements(CONTENT_NET_DEFINITIONS)),
        ),
        SchemaMigration(
            version=61,
            name="content_net_event_kind",
            # A database that defined the net tables before events existed
            # holds the two-kind assertion, and IF NOT EXISTS leaves it there.
            statements=(
                "DEFINE FIELD OVERWRITE kind ON net_messages TYPE string "
                "ASSERT $value IN ['message', 'decision', 'event']",
            ),
        ),
        SchemaMigration(
            version=62,
            name="content_pending_purge_receipts",
            statements=tuple(split_statements(CONTENT_PENDING_PURGE_RECEIPT_DEFINITIONS)),
        ),
        SchemaMigration(
            version=63,
            name="content_artifacts_and_continuity",
            statements=tuple(split_statements(CONTENT_ARTIFACT_AND_CONTINUITY_DEFINITIONS)),
        ),
        SchemaMigration(
            version=64,
            name="content_correction_due",
            statements=CORRECTION_DUE_DEFINITIONS,
            action=mark_corrected_captures,
        ),
        SchemaMigration(
            version=65,
            name="content_event_lookups",
            statements=tuple(
                render_surreal_compatible_sql(event, url=url)
                for event in installed_source_events(SourceKind.RAW_CAPTURE)
            ),
            # Deleting a capture retires its association by the ID of the capture.
            action=migrate_derivation_target_index,
        ),
    )


async def _migrate_validation_dependencies(execute_query) -> None:
    from sibyl_core.backends.surreal.records import normalize_records
    from sibyl_core.services.validation_dependencies import normalize_legacy_dependencies

    captured = normalize_records(
        await execute_query(
            "RETURN { LET $rows=(SELECT * FROM memory_validation_executions ORDER BY uuid); RETURN {rows:$rows, fingerprint:crypto::sha256(type::string($rows))}; };"
        )
    )[0]
    snapshot = normalize_records(captured["rows"])
    legacy = []
    for original in snapshot:
        row = dict(original)
        if not row.get("dependency_ids"):
            row.pop("dependency_ids", None)
        legacy.append(row)
    normalized = normalize_legacy_dependencies(legacy)
    updates = [
        {"uuid": row["uuid"], "dependency_ids": row.get("dependency_ids", [])}
        for row, previous in zip(normalized, snapshot, strict=True)
        if row.get("dependency_ids", []) != previous.get("dependency_ids", [])
    ]
    if updates:
        await execute_query(
            "RETURN { IF crypto::sha256(type::string((SELECT * FROM memory_validation_executions ORDER BY uuid))) != $snapshot { THROW 'Validation history changed during migration'; }; UPDATE memory_validation_executions SET promotion_write_witness=(promotion_write_witness ?? 0)+1; FOR $update IN $updates { UPDATE memory_validation_executions SET dependency_ids=$update.dependency_ids WHERE uuid=$update.uuid; }; };",
            snapshot=captured["fingerprint"],
            updates=updates,
        )
    for statement in (
        VALIDATION_DEPENDENCY_RETAIN_EVENT,
        VALIDATION_DEPENDENCY_PURGE_EVENT,
        VALIDATION_DEPENDENCY_SOURCE_PURGE_EVENT,
    ):
        await execute_query(statement)


def content_schema_invariant_plan(*, url: str = "") -> SchemaInvariantPlan:
    return SchemaInvariantPlan(
        schemafull_tables=(*CONTENT_TABLES, "source_states", "memory_derivations"),
        relation_tables=CONTENT_RELATION_TABLES,
        unique_indexes=expected_unique_indexes(_content_schema_migrations(url=url)),
    )


async def bootstrap_content_schema(client: SurrealContentClient, *, reset: bool = False) -> None:
    async def execute_definition_batch(statement: str) -> object:
        return await client.execute_query(f"BEGIN TRANSACTION;\n{statement}\nCOMMIT TRANSACTION;")

    # A reset rebuilds every table from nothing; otherwise a database written
    # before its 4.x server has every index rebuilt before anything reads it.
    async with index_readiness_step("content"):
        info = await pin_schema_compatibility_level(client.execute_query, client.execute_query)
        index_engine = (
            index_engine_of(info)
            if reset
            else await settle_database_indexes(client, name=CONTENT_SCHEMA_NAME, info=info)
        )
    await prepare_source_integrity_upgrade(client.execute_query)
    if reset:
        await retire_source_states(client.execute_query, kind=SourceKind.RAW_CAPTURE)
        for table in (*CONTENT_TABLES, SCHEMA_VERSION_TABLE):
            await client.execute_query(f"REMOVE TABLE IF EXISTS {table};")

    await _assert_content_migrations_safe(client)
    await apply_schema_migrations(
        client.execute_query,
        _content_schema_migrations(url=getattr(client, "_url", "")),
        name=CONTENT_SCHEMA_NAME,
        scope="content_schema_migration",
        batch_execute=execute_definition_batch,
        index_engine=index_engine,
    )


async def _assert_content_migrations_safe(client: SurrealContentClient) -> None:
    await ensure_schema_version_table(
        client.execute_query,
        scope="content_schema_migration_version",
    )
    current_version = await get_schema_version(client.execute_query, name=CONTENT_SCHEMA_NAME)
    if current_version == 0 and not await any_table_has_rows(client.execute_query, CONTENT_TABLES):
        return
    if current_version < 2:
        duplicates = await _duplicate_count_rows(
            client,
            """
            SELECT organization_id, url, count() AS total
            FROM crawl_sources
            WHERE organization_id != NONE AND url != ''
            GROUP BY organization_id, url;
            """,
        )
        if duplicates:
            raise RuntimeError(
                "Cannot migrate crawl_sources URL uniqueness: duplicate "
                "organization_id/url rows exist"
            )
    if current_version < 3:
        duplicates = await _duplicate_count_rows(
            client,
            """
            SELECT source_id, url, count() AS total
            FROM crawled_documents
            WHERE source_id != NONE AND url != ''
            GROUP BY source_id, url;
            """,
        )
        if duplicates:
            raise RuntimeError(
                "Cannot migrate crawled_documents URL uniqueness: duplicate "
                "source_id/url rows exist"
            )
    if current_version < 4:
        missing_source_id = await _matching_rows(
            client,
            """
            SELECT uuid FROM crawled_documents
            WHERE source_id = NONE OR source_id = ''
            LIMIT 1;
            """,
        )
        if missing_source_id:
            raise RuntimeError(
                "Cannot migrate crawled_documents organization scope: source_id is missing"
            )
        orphan_source_id = await _missing_parent_reference(
            client,
            child_table="crawled_documents",
            child_field="source_id",
            parent_table="crawl_sources",
        )
        if orphan_source_id is not None:
            raise RuntimeError(
                "Cannot migrate crawled_documents organization scope: "
                "parent crawl_sources rows are missing"
            )
        missing_document_id = await _matching_rows(
            client,
            """
            SELECT uuid FROM document_chunks
            WHERE document_id = NONE OR document_id = ''
            LIMIT 1;
            """,
        )
        if missing_document_id:
            raise RuntimeError(
                "Cannot migrate document_chunks content scope: document_id is missing"
            )
        orphan_document_id = await _missing_parent_reference(
            client,
            child_table="document_chunks",
            child_field="document_id",
            parent_table="crawled_documents",
        )
        if orphan_document_id is not None:
            raise RuntimeError(
                "Cannot migrate document_chunks content scope: "
                "parent crawled_documents rows are missing"
            )
    if current_version < 5:
        await _normalize_legacy_enum_values(client)
        enum_checks = (
            (
                "crawl_sources",
                "source_type",
                tuple(source_type.value for source_type in SourceType),
                True,
            ),
            ("crawl_sources", "crawl_status", tuple(status.value for status in CrawlStatus), True),
            ("raw_captures", "memory_scope", _CONTENT_MEMORY_SCOPE_VALUES, True),
            ("raw_captures", "review_state", _CONTENT_REVIEW_STATE_VALUES, True),
            ("source_imports", "target_memory_scope", _CONTENT_MEMORY_SCOPE_VALUES, True),
            ("source_imports", "status", _CONTENT_SOURCE_IMPORT_STATUS_VALUES, True),
            ("backups", "status", _CONTENT_BACKUP_STATUS_VALUES, True),
        )
        for table, field, allowed, optional in enum_checks:
            invalid_value = await _first_invalid_enum_value(
                client,
                table=table,
                field=field,
                allowed=allowed,
                optional=optional,
            )
            if invalid_value is not None:
                raise RuntimeError(
                    f"Cannot migrate {table}.{field} enum assertion: "
                    f"invalid existing value {invalid_value!r}"
                )


async def _normalize_legacy_enum_values(client: SurrealContentClient) -> None:
    for value in SourceType:
        await _execute_optional_table_update(
            client,
            "UPDATE crawl_sources SET source_type = $normalized WHERE source_type = $legacy;",
            legacy=value.value.upper(),
            normalized=value.value,
        )
    for value in CrawlStatus:
        await _execute_optional_table_update(
            client,
            "UPDATE crawl_sources SET crawl_status = $normalized WHERE crawl_status = $legacy;",
            legacy=value.value.upper(),
            normalized=value.value,
        )
    for value in MemoryScope:
        await _execute_optional_table_update(
            client,
            "UPDATE raw_captures SET memory_scope = $normalized WHERE memory_scope = $legacy;",
            legacy=value.value.upper(),
            normalized=value.value,
        )
    for value in _CONTENT_REVIEW_STATE_VALUES:
        await _execute_optional_table_update(
            client,
            "UPDATE raw_captures SET review_state = $normalized WHERE review_state = $legacy;",
            legacy=value.upper(),
            normalized=value,
        )
    for value in MemoryScope:
        await _execute_optional_table_update(
            client,
            "UPDATE source_imports SET target_memory_scope = $normalized "
            "WHERE target_memory_scope = $legacy;",
            legacy=value.value.upper(),
            normalized=value.value,
        )
    for value in _CONTENT_SOURCE_IMPORT_STATUS_VALUES:
        await _execute_optional_table_update(
            client,
            "UPDATE source_imports SET status = $normalized WHERE status = $legacy;",
            legacy=value.upper(),
            normalized=value,
        )
    for value in _CONTENT_BACKUP_STATUS_VALUES:
        await _execute_optional_table_update(
            client,
            "UPDATE backups SET status = $normalized WHERE status = $legacy;",
            legacy=value.upper(),
            normalized=value,
        )


async def _matching_rows(
    client: SurrealContentClient,
    statement: str,
    **params: object,
) -> list[dict[str, object]]:
    from sibyl_core.backends.surreal.records import normalize_records

    try:
        return normalize_records(await client.execute_query(statement, **params))
    except Exception as exc:
        if is_missing_table_error(exc):
            return []
        raise


async def _missing_parent_reference(
    client: SurrealContentClient,
    *,
    child_table: str,
    child_field: str,
    parent_table: str,
) -> str | None:
    child_values = await _distinct_field_values(client, table=child_table, field=child_field)
    for batch in _batches(child_values):
        rows = await _matching_rows(
            client,
            f"SELECT uuid FROM {parent_table} WHERE uuid INSIDE $values;",
            values=batch,
        )
        existing = {str(row["uuid"]) for row in rows if row.get("uuid") is not None}
        for value in batch:
            if value not in existing:
                return value
    return None


async def _distinct_field_values(
    client: SurrealContentClient,
    *,
    table: str,
    field: str,
) -> list[str]:
    rows = await _matching_rows(
        client,
        f"""
        SELECT {field}
        FROM {table}
        WHERE {field} != NONE AND {field} != ''
        GROUP BY {field};
        """,
    )
    values: set[str] = set()
    for row in rows:
        value = row.get(field)
        if value not in {None, ""}:
            values.add(str(value))
    return sorted(values)


async def _first_invalid_enum_value(
    client: SurrealContentClient,
    *,
    table: str,
    field: str,
    allowed: tuple[str, ...],
    optional: bool,
) -> str | None:
    rows = await _matching_rows(
        client,
        f"""
        SELECT {field}
        FROM {table}
        GROUP BY {field};
        """,
    )
    allowed_values = set(allowed)
    for row in rows:
        value = row.get(field)
        if value in {None, ""}:
            if optional:
                continue
            return "" if value == "" else "NONE"
        normalized = str(value)
        if normalized not in allowed_values:
            return normalized
    return None


def _batches(values: list[str]) -> list[list[str]]:
    return [
        values[index : index + _SCHEMA_CHECK_BATCH_SIZE]
        for index in range(0, len(values), _SCHEMA_CHECK_BATCH_SIZE)
    ]


async def _duplicate_count_rows(
    client: SurrealContentClient,
    statement: str,
) -> list[dict[str, object]]:
    rows = await _matching_rows(client, statement)
    return [row for row in rows if _coerce_int(row.get("total")) > 1]


async def _execute_optional_table_update(
    client: SurrealContentClient,
    statement: str,
    **params: object,
) -> None:
    try:
        await client.execute_query(statement, **params)
    except Exception as exc:
        if is_missing_table_error(exc):
            return
        raise


def _coerce_int(value: object) -> int:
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
            return 0
    return 0


__all__ = [
    "CONTENT_ANALYZER_DEFINITIONS",
    "CONTENT_BACKUP_LEGACY_INCLUDE_CLEANUP_DEFINITIONS",
    "CONTENT_CHILD_SCOPE_MIGRATION_DEFINITIONS",
    "CONTENT_DOCUMENT_URL_SCOPE_MIGRATION_DEFINITIONS",
    "CONTENT_ENTITY_ANCHOR_MIGRATION_DEFINITIONS",
    "CONTENT_ENUM_ASSERTION_MIGRATION_DEFINITIONS",
    "CONTENT_EXTRACTED_INTO_RELATION_MIGRATION_DEFINITIONS",
    "CONTENT_HIGHLIGHT_SNIPPET_MIGRATION_DEFINITIONS",
    "CONTENT_LINEAGE_RELATION_MIGRATION_DEFINITIONS",
    "CONTENT_LOOKUP_INDEX_MIGRATION_DEFINITIONS",
    "CONTENT_MEMORY_QUALITY_METADATA_MIGRATION_DEFINITIONS",
    "CONTENT_MISLED_USAGE_SIGNAL_MIGRATION_DEFINITIONS",
    "CONTENT_PERMISSION_MIGRATION_DEFINITIONS",
    "CONTENT_RAW_CAPTURE_LOOKUP_MIGRATION_DEFINITIONS",
    "CONTENT_RAW_CAPTURE_REQUIRED_FIELD_OPTIONAL_DEFINITIONS",
    "CONTENT_RAW_CAPTURE_REQUIRED_FIELD_REPAIR_DEFINITIONS",
    "CONTENT_RAW_CAPTURE_REVISION_MIGRATION_DEFINITIONS",
    "CONTENT_RELATION_SPECS",
    "CONTENT_RELATION_TABLES",
    "CONTENT_REVIEW_STATE_DEFERRED_MIGRATION_DEFINITIONS",
    "CONTENT_SCHEMAFULL_REPAIR_DEFINITIONS",
    "CONTENT_SCHEMA_CURRENT_VERSION",
    "CONTENT_SCHEMA_DEFINITIONS",
    "CONTENT_SCHEMA_NAME",
    "CONTENT_SOURCE_IMPORT_RECEIPT_MIGRATION_DEFINITIONS",
    "CONTENT_SOURCE_IMPORT_REVISION_MIGRATION_DEFINITIONS",
    "CONTENT_SOURCE_URL_SCOPE_MIGRATION_DEFINITIONS",
    "CONTENT_TABLES",
    "CONTENT_TELEMETRY_ROLLUP_ENTRY_MIGRATION_DEFINITIONS",
    "CONTENT_USAGE_SIGNAL_MIGRATION_DEFINITIONS",
    "bootstrap_content_schema",
    "content_schema_invariant_plan",
    "content_schemafull_repair_statement",
]
