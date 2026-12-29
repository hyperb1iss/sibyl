"""Regression checks for SurrealDB schema syntax accepted by the server parser."""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from uuid import UUID

import jwt
import pytest
from surrealdb import AsyncSurreal

from sibyl_core.backends.surreal.auth_schema import (
    AUTH_ENUM_ASSERTION_MIGRATION_DEFINITIONS,
    AUTH_INVITATION_TOKEN_MIGRATION_DEFINITIONS,
    AUTH_OAUTH_AUTHORIZATION_MIGRATION_DEFINITIONS,
    AUTH_PERMISSION_MIGRATION_DEFINITIONS,
    AUTH_PROJECT_SLUG_MIGRATION_DEFINITIONS,
    AUTH_REPLAY_IDENTITY_MIGRATION_DEFINITIONS,
    AUTH_RETIRED_MEMBER_HANDLE_DEFINITIONS,
    AUTH_SCHEMA_CURRENT_VERSION,
    AUTH_SCHEMA_DEFINITIONS,
    AUTH_SCHEMA_MIGRATIONS,
    AUTH_TABLES,
    _execute_auth_schema_query,
    bootstrap_auth_schema,
)
from sibyl_core.backends.surreal.content_schema import (
    CONTENT_ANALYZER_DEFINITIONS,
    CONTENT_ENTITY_ANCHOR_MIGRATION_DEFINITIONS,
    CONTENT_EXTRACTED_INTO_RELATION_MIGRATION_DEFINITIONS,
    CONTENT_HIGHLIGHT_SNIPPET_MIGRATION_DEFINITIONS,
    CONTENT_LIFECYCLE_REVIEW_SPLIT_MIGRATION_DEFINITIONS,
    CONTENT_LINEAGE_RELATION_MIGRATION_DEFINITIONS,
    CONTENT_LOOKUP_INDEX_MIGRATION_DEFINITIONS,
    CONTENT_MEMORY_QUALITY_METADATA_MIGRATION_DEFINITIONS,
    CONTENT_MISLED_USAGE_SIGNAL_MIGRATION_DEFINITIONS,
    CONTENT_PERMISSION_MIGRATION_DEFINITIONS,
    CONTENT_RAW_CAPTURE_CHANGEFEED_MIGRATION_DEFINITIONS,
    CONTENT_RAW_CAPTURE_INGESTION_MIGRATION_DEFINITIONS,
    CONTENT_RAW_CAPTURE_LOOKUP_MIGRATION_DEFINITIONS,
    CONTENT_RAW_CAPTURE_REQUIRED_FIELD_REPAIR_DEFINITIONS,
    CONTENT_RAW_CAPTURE_REVISION_MIGRATION_DEFINITIONS,
    CONTENT_RELATION_SPECS,
    CONTENT_RELATION_TABLES,
    CONTENT_REVIEW_STATE_DEFERRED_MIGRATION_DEFINITIONS,
    CONTENT_SCHEMA_CURRENT_VERSION,
    CONTENT_SCHEMA_DEFINITIONS,
    CONTENT_SOURCE_IMPORT_RECEIPT_MIGRATION_DEFINITIONS,
    CONTENT_SOURCE_IMPORT_REVISION_MIGRATION_DEFINITIONS,
    CONTENT_TABLES,
    CONTENT_USAGE_SIGNAL_MIGRATION_DEFINITIONS,
    _content_schema_migrations,
    bootstrap_content_schema,
    content_schemafull_repair_statement,
)
from sibyl_core.backends.surreal.schema import (
    CURRENT_SCHEMA_MAINTENANCE_DEFINITIONS,
    EDGE_DEFINITIONS,
    EMBEDDING_DIM,
    ENTITY_ACTOR_ATTRIBUTION_DEFINITIONS,
    ENTITY_MISLED_USAGE_SIGNAL_DEFINITIONS,
    ENTITY_REQUIRED_FIELD_REPAIR_DEFINITIONS,
    ENTITY_REVISION_MIGRATION_DEFINITIONS,
    ENTITY_SCHEMA_DRIFT_REPAIR_DEFINITIONS,
    ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS,
    ENTITY_USAGE_SIGNAL_DEFINITIONS,
    GRAPH_ENUM_ASSERTION_DEFINITIONS,
    GRAPH_INDEX_PRUNE_DEFINITIONS,
    GRAPH_SCHEMA_MIGRATIONS,
    MEMORY_QUALITY_METADATA_MIGRATION_DEFINITIONS,
    NODE_DEFINITIONS,
    PARENT_TASK_CANONICALIZATION_DEFINITIONS,
    RELATION_CREATED_AT_CURSOR_MIGRATION_DEFINITIONS,
    RELATION_EDGE_CLEANUP_DEFINITIONS,
    RELATION_ENDPOINT_BACKFILL_DEFINITIONS,
    RELATION_ENDPOINT_SCHEMA_DEFINITIONS,
    _graph_schema_migrations,
    bootstrap_schema,
    render_fulltext_compatible_sql,
    render_surreal_compatible_sql,
)
from sibyl_core.backends.surreal.schema_helpers import split_statements
from sibyl_core.backends.surreal.schema_version import (
    GRAPH_SCHEMA_CURRENT_VERSION,
    SCHEMA_VERSION_DEFINITIONS,
    pin_schema_compatibility_level,
)
from sibyl_core.models.entities import EntityType
from sibyl_core.pytest_stores import ask

# Graph schema v4 removed these Graphiti tables.
_DEAD_GRAPH_EDGES = ("has_episode", "next_episode", "has_member")
_DEAD_GRAPH_TABLES = ("community", "saga")


class _RecordingSchemaClient:
    def __init__(
        self,
        duplicate_index_name: str = "",
        schema_version: int = 0,
        missing_tables: set[str] | None = None,
    ) -> None:
        self.duplicate_index_name = duplicate_index_name
        self.schema_version = schema_version
        self.missing_tables = missing_tables or set()
        self.calls: list[str] = []
        self._url = ""
        self.group_id = "org_123"

    @asynccontextmanager
    async def schema_lease_executor(self):
        yield self.execute_query

    async def execute_query(self, statement: str, **params: object) -> object:
        self.calls.append(statement)
        stripped = statement.strip()
        # Syntax fixtures inspect the mutation body; database ownership is
        # exercised separately against embedded and server stores.
        if stripped.startswith("BEGIN TRANSACTION;") and "$sibyl_schema_owned" in stripped:
            stripped = stripped.split("}; ", 1)[1].rsplit("\n;\nCOMMIT TRANSACTION;", 1)[0].strip()
        elif stripped.startswith("BEGIN TRANSACTION;"):
            body = stripped.removeprefix("BEGIN TRANSACTION;").removesuffix("COMMIT TRANSACTION;")
            for definition in split_statements(body):
                await self.execute_query(definition, **params)
            return None
        if "$sibyl_schema_claimed" in stripped:
            return None
        if stripped.startswith("SELECT owner FROM schema_lease:graph") and "owner" in params:
            return [{"owner": params["owner"]}]
        if stripped.startswith("UPDATE schema_lease:graph") and "RETURN AFTER" in stripped:
            return [{"owner": params["sibyl_schema_owner"]}]
        if stripped.startswith("SELECT owner FROM schema_lease:graph"):
            return []
        if stripped.startswith("SELECT embedding_dimension FROM schema_version"):
            return [{"embedding_dimension": EMBEDDING_DIM}]
        if stripped.startswith(("INFO FOR TABLE entity", "INFO FOR TABLE memory_derivations")):
            return {"indexes": {}}
        if stripped.startswith("INFO FOR DB"):
            graph_tables = ("entity", "episode", "relates_to", "mentions")
            present = [table for table in graph_tables if table not in self.missing_tables]
            return {"tables": {table: f"DEFINE TABLE {table}" for table in present}}
        if stripped.startswith("SELECT version FROM schema_version"):
            return [{"version": self.schema_version}]
        if stripped.startswith(
            "SELECT version, index_engine FROM (IF record::exists(schema_version:graph)"
        ):
            return [{"version": self.schema_version}] if self.schema_version else []
        if stripped.startswith(
            "SELECT VALUE version FROM (IF record::exists(schema_version:graph)"
        ):
            return [self.schema_version]
        if stripped.startswith("UPSERT schema_version:"):
            version = params.get("version")
            self.schema_version = int(version) if isinstance(version, int | str | float) else 0
        for table in tuple(self.missing_tables):
            if f"FROM {table}" in stripped:
                raise RuntimeError(f"The table '{table}' does not exist")
            if stripped.startswith(f"DELETE FROM {table}") or stripped.startswith(
                f"UPDATE {table}"
            ):
                raise RuntimeError(f"The table '{table}' does not exist")
            if stripped.startswith(f"DEFINE TABLE IF NOT EXISTS {table}"):
                self.missing_tables.discard(table)
            if stripped.startswith(f"DEFINE TABLE OVERWRITE {table}"):
                self.missing_tables.discard(table)
        if stripped.startswith("RETURN { LET $rows=(SELECT * FROM memory_validation_executions"):
            return [{"rows": [], "fingerprint": "empty-validation-history"}]
        if statement.startswith(
            ("SELECT id, uuid FROM entity", "SELECT id, uuid FROM raw_captures")
        ):
            return []
        if statement.startswith(
            (
                "INFO FOR INDEX idx_entity_lifecycle_repair_key",
                "INFO FOR INDEX memory_derivation_target_id",
            )
        ):
            return [{"building": {"status": "ready"}}]
        if (
            self.duplicate_index_name
            and self.duplicate_index_name in statement
            and stripped.startswith("DEFINE")
        ):
            # The DEFINE is the tolerated failure; a REBUILD of the same index
            # is expected to propagate instead, so the stub lets it succeed.
            raise RuntimeError(
                f"Database index `{self.duplicate_index_name}` already contains 'dirty-row'"
            )
        return None


@pytest.mark.asyncio
async def test_recording_schema_validation_snapshot_requires_existing_table() -> None:
    client = _RecordingSchemaClient(missing_tables={"memory_validation_executions"})
    query = (
        "RETURN { LET $rows=(SELECT * FROM memory_validation_executions ORDER BY uuid); "
        "RETURN {rows:$rows, fingerprint:crypto::sha256(type::string($rows))}; };"
    )
    with pytest.raises(RuntimeError, match=r"memory_validation_executions.*does not exist"):
        await client.execute_query(query)

    await client.execute_query("DEFINE TABLE IF NOT EXISTS memory_validation_executions;")

    assert await client.execute_query(query) == [
        {"rows": [], "fingerprint": "empty-validation-history"}
    ]


_ACCESS_SECRET = "s" * 64


def _permission_statement(definitions: str, table: str) -> str:
    prefix = f"ALTER TABLE IF EXISTS {table} PERMISSIONS"
    return next(
        statement for statement in split_statements(definitions) if statement.startswith(prefix)
    )


def _record_access_token(*, namespace: str, database: str, organization_id: str) -> str:
    return jwt.encode(
        {
            "exp": int(time.time()) + 3600,
            "ns": namespace,
            "db": database,
            "ac": "record_user",
            "id": "access_user:org_scoped_user",
            "org": organization_id,
        },
        _ACCESS_SECRET,
        algorithm="HS512",
    )


async def _define_record_access(db: AsyncSurreal) -> None:
    await ask(
        db,
        f"""
        DEFINE ACCESS record_user ON DATABASE TYPE RECORD
            WITH JWT ALGORITHM HS512 KEY '{_ACCESS_SECRET}';
        """,
    )


def test_flexible_object_fields_keep_server_accepted_token_order() -> None:
    schema = "\n".join(
        (
            AUTH_SCHEMA_DEFINITIONS,
            CONTENT_SCHEMA_DEFINITIONS,
            NODE_DEFINITIONS,
            EDGE_DEFINITIONS,
        )
    )

    assert "FLEXIBLE TYPE object" not in schema
    assert "TYPE object FLEXIBLE" in schema


def test_runtime_schemafull_tables_pair_define_with_alter() -> None:
    """The ALTER is not redundant with the DEFINE: it is the only statement that converts.

    `DEFINE TABLE IF NOT EXISTS` no-ops against a table Surreal already auto-created
    SCHEMALESS on a first application write, so without the ALTER such a table never
    becomes SCHEMAFULL and its FLEXIBLE fields fail forever.
    """
    schema = "\n".join(
        (
            AUTH_SCHEMA_DEFINITIONS,
            AUTH_REPLAY_IDENTITY_MIGRATION_DEFINITIONS,
            AUTH_OAUTH_AUTHORIZATION_MIGRATION_DEFINITIONS,
            AUTH_RETIRED_MEMBER_HANDLE_DEFINITIONS,
            CONTENT_SCHEMA_DEFINITIONS,
            *(
                statement + ";"
                for migration in _content_schema_migrations(url="memory://")
                for statement in migration.statements
            ),
        )
    )
    content_tables = tuple(
        table
        for table in CONTENT_TABLES
        if table not in CONTENT_RELATION_TABLES and table != "raw_captures"
    )
    tables = (
        *AUTH_TABLES,
        *content_tables,
    )

    for table in tables:
        assert f"DEFINE TABLE IF NOT EXISTS {table} SCHEMAFULL;" in schema
        assert f"ALTER TABLE IF EXISTS {table} SCHEMAFULL;" in schema
    assert "DEFINE TABLE IF NOT EXISTS raw_captures SCHEMAFULL CHANGEFEED 7d;" in schema
    assert "ALTER TABLE IF EXISTS raw_captures SCHEMAFULL;" in schema
    for table in CONTENT_RELATION_TABLES:
        assert f"DEFINE TABLE IF NOT EXISTS {table} SCHEMAFULL TYPE RELATION" in schema
        assert content_schemafull_repair_statement(table) in schema


def test_auth_invitation_schema_supports_hashed_tokens() -> None:
    assert "DEFINE FIELD IF NOT EXISTS token ON organization_invitations" in AUTH_SCHEMA_DEFINITIONS
    assert (
        "DEFINE FIELD OVERWRITE token ON organization_invitations TYPE option<string>"
        in AUTH_INVITATION_TOKEN_MIGRATION_DEFINITIONS
    )
    assert "DEFINE FIELD IF NOT EXISTS token_hash ON organization_invitations" in (
        AUTH_SCHEMA_DEFINITIONS
    )
    assert "REMOVE INDEX IF EXISTS idx_organization_invitations_token" not in (
        AUTH_SCHEMA_DEFINITIONS
    )
    assert "REMOVE INDEX IF EXISTS idx_organization_invitations_token" in (
        AUTH_INVITATION_TOKEN_MIGRATION_DEFINITIONS
    )
    assert "idx_organization_invitations_token_hash" in AUTH_SCHEMA_DEFINITIONS


def test_auth_project_slug_cleanup_is_versioned() -> None:
    assert "REMOVE INDEX IF EXISTS idx_projects_org_slug" not in AUTH_SCHEMA_DEFINITIONS
    assert "idx_projects_org_slug_lookup" in AUTH_SCHEMA_DEFINITIONS
    assert "REMOVE INDEX IF EXISTS idx_projects_org_slug" in (
        AUTH_PROJECT_SLUG_MIGRATION_DEFINITIONS
    )


def test_auth_enum_assertions_are_versioned() -> None:
    migration_sql = "\n".join(
        statement for migration in AUTH_SCHEMA_MIGRATIONS for statement in migration.statements
    )

    assert "DEFINE FIELD OVERWRITE role ON organization_members" in (
        AUTH_ENUM_ASSERTION_MIGRATION_DEFINITIONS
    )
    assert "ASSERT $value IN ['owner', 'admin', 'member', 'viewer']" in (
        AUTH_ENUM_ASSERTION_MIGRATION_DEFINITIONS
    )
    assert "DEFINE FIELD OVERWRITE status ON device_authorization_requests" in (
        AUTH_ENUM_ASSERTION_MIGRATION_DEFINITIONS
    )
    assert "auth_enum_assertions" in [migration.name for migration in AUTH_SCHEMA_MIGRATIONS]
    assert AUTH_ENUM_ASSERTION_MIGRATION_DEFINITIONS.strip().splitlines()[0] in migration_sql


def test_auth_table_permissions_are_versioned() -> None:
    migration_sql = "\n".join(
        statement for migration in AUTH_SCHEMA_MIGRATIONS for statement in migration.statements
    )

    assert "auth_table_permissions" in [migration.name for migration in AUTH_SCHEMA_MIGRATIONS]
    for table in AUTH_TABLES:
        assert f"ALTER TABLE IF EXISTS {table} PERMISSIONS" in migration_sql
    assert "WHERE organization_id = $token.org" in AUTH_PERMISSION_MIGRATION_DEFINITIONS
    assert "OR organization_id = $auth.organization_id" in (AUTH_PERMISSION_MIGRATION_DEFINITIONS)
    assert "WHERE uuid = $token.org" in AUTH_PERMISSION_MIGRATION_DEFINITIONS
    assert "OR uuid = $auth.organization_id" in AUTH_PERMISSION_MIGRATION_DEFINITIONS
    for table in (
        "users",
        "api_keys",
        "user_sessions",
        "password_reset_tokens",
    ):
        assert f"ALTER TABLE IF EXISTS {table} PERMISSIONS NONE" in (
            AUTH_PERMISSION_MIGRATION_DEFINITIONS
        )
    assert AUTH_PERMISSION_MIGRATION_DEFINITIONS.strip().splitlines()[0] in migration_sql


def test_auth_schema_includes_oidc_identity_tables() -> None:
    assert "identity_provider" in AUTH_TABLES
    assert "user_identity" in AUTH_TABLES
    assert "DEFINE FIELD IF NOT EXISTS subject_key ON user_identity TYPE string" in (
        AUTH_SCHEMA_DEFINITIONS
    )
    assert "idx_user_identity_provider_subject" in AUTH_SCHEMA_DEFINITIONS


def test_auth_schema_includes_llm_usage_buckets() -> None:
    assert "llm_usage_buckets" in AUTH_TABLES
    assert "DEFINE FIELD IF NOT EXISTS bucket_key ON llm_usage_buckets TYPE string" in (
        AUTH_SCHEMA_DEFINITIONS
    )
    assert "idx_llm_usage_buckets_key" in AUTH_SCHEMA_DEFINITIONS
    assert "idx_llm_usage_buckets_subject" in AUTH_SCHEMA_DEFINITIONS


def test_auth_and_content_schema_include_deletion_lifecycle_fields() -> None:
    assert "DEFINE FIELD IF NOT EXISTS deleted_at ON users TYPE option<datetime>" in (
        AUTH_SCHEMA_DEFINITIONS
    )
    assert "DEFINE FIELD IF NOT EXISTS purge_after ON users TYPE option<datetime>" in (
        AUTH_SCHEMA_DEFINITIONS
    )
    assert "DEFINE FIELD IF NOT EXISTS deleted_at ON raw_captures TYPE option<datetime>" in (
        CONTENT_SCHEMA_DEFINITIONS
    )
    assert "DEFINE FIELD IF NOT EXISTS purge_after ON raw_captures TYPE option<datetime>" in (
        CONTENT_SCHEMA_DEFINITIONS
    )
    assert "idx_raw_captures_purge_after" in CONTENT_SCHEMA_DEFINITIONS


def test_content_table_permissions_are_versioned() -> None:
    migration_sql = "\n".join(
        statement
        for migration in _content_schema_migrations(url="memory://")
        for statement in migration.statements
    )

    assert "content_table_permissions" in [
        migration.name for migration in _content_schema_migrations(url="memory://")
    ]
    for table in CONTENT_TABLES:
        assert f"ALTER TABLE IF EXISTS {table} PERMISSIONS" in (
            CONTENT_PERMISSION_MIGRATION_DEFINITIONS
        )
    assert "WHERE organization_id = $token.org" in CONTENT_PERMISSION_MIGRATION_DEFINITIONS
    assert "OR organization_id = $auth.organization_id" in (
        CONTENT_PERMISSION_MIGRATION_DEFINITIONS
    )
    for table in ("system_settings", "telemetry_rollups"):
        assert f"ALTER TABLE IF EXISTS {table} PERMISSIONS NONE" in (
            CONTENT_PERMISSION_MIGRATION_DEFINITIONS
        )
    assert CONTENT_PERMISSION_MIGRATION_DEFINITIONS.strip().splitlines()[0] in migration_sql


def test_content_review_state_deferred_is_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration_sql = "\n".join(
        statement for migration in migrations for statement in migration.statements
    )

    assert "deferred" in CONTENT_REVIEW_STATE_DEFERRED_MIGRATION_DEFINITIONS
    assert "content_review_state_deferred" in [migration.name for migration in migrations]
    assert (
        CONTENT_REVIEW_STATE_DEFERRED_MIGRATION_DEFINITIONS.strip().splitlines()[0] in migration_sql
    )


def test_content_raw_capture_ingestion_fields_are_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration_sql = "\n".join(
        statement for migration in migrations for statement in migration.statements
    )

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 8
    assert "DEFINE FIELD IF NOT EXISTS embedding ON raw_captures" in (
        CONTENT_RAW_CAPTURE_INGESTION_MIGRATION_DEFINITIONS
    )
    assert "idx_raw_captures_org_dedupe" in (CONTENT_RAW_CAPTURE_INGESTION_MIGRATION_DEFINITIONS)
    assert "idx_raw_captures_embedding" in (CONTENT_RAW_CAPTURE_INGESTION_MIGRATION_DEFINITIONS)
    assert "content_raw_capture_ingestion_indexes" in [migration.name for migration in migrations]
    assert (
        CONTENT_RAW_CAPTURE_INGESTION_MIGRATION_DEFINITIONS.strip().splitlines()[0] in migration_sql
    )


def test_content_lineage_relation_tables_are_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration_sql = "\n".join(
        statement for migration in migrations for statement in migration.statements
    )

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 9
    assert "content_lineage_relation_tables" in [migration.name for migration in migrations]
    for table in CONTENT_RELATION_TABLES:
        assert f"DEFINE TABLE IF NOT EXISTS {table} SCHEMAFULL TYPE RELATION" in (
            CONTENT_SCHEMA_DEFINITIONS
        )
        assert f"DEFINE TABLE IF NOT EXISTS {table} SCHEMAFULL TYPE RELATION" in (
            CONTENT_LINEAGE_RELATION_MIGRATION_DEFINITIONS
        )
        assert f"ALTER TABLE IF EXISTS {table} PERMISSIONS" in (
            CONTENT_LINEAGE_RELATION_MIGRATION_DEFINITIONS
        )
    assert "IN raw_captures OUT source_imports ENFORCED" in (
        CONTENT_LINEAGE_RELATION_MIGRATION_DEFINITIONS
    )
    assert "IN document_chunks OUT crawled_documents ENFORCED" in (
        CONTENT_LINEAGE_RELATION_MIGRATION_DEFINITIONS
    )
    assert "IN raw_captures OUT raw_captures ENFORCED" in (
        CONTENT_LINEAGE_RELATION_MIGRATION_DEFINITIONS
    )
    assert "IN entity OUT document_chunks" in CONTENT_LINEAGE_RELATION_MIGRATION_DEFINITIONS
    assert CONTENT_LINEAGE_RELATION_MIGRATION_DEFINITIONS.strip().splitlines()[0] in migration_sql
    assert "content_extracted_into_relation_table" in [migration.name for migration in migrations]
    assert (
        CONTENT_EXTRACTED_INTO_RELATION_MIGRATION_DEFINITIONS.strip().splitlines()[0]
        in migration_sql
    )


def test_content_entity_anchors_are_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration_sql = "\n".join(
        statement for migration in migrations for statement in migration.statements
    )

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 13
    assert "entity" in CONTENT_TABLES
    assert "content_entity_anchors" in [migration.name for migration in migrations]
    assert "DEFINE TABLE IF NOT EXISTS entity SCHEMAFULL" in CONTENT_SCHEMA_DEFINITIONS
    assert "idx_content_entity_org_uuid" in CONTENT_SCHEMA_DEFINITIONS
    assert CONTENT_ENTITY_ANCHOR_MIGRATION_DEFINITIONS.strip().splitlines()[0] in migration_sql


def test_content_backup_legacy_include_cleanup_is_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration_sql = "\n".join(
        statement for migration in migrations for statement in migration.statements
    )

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 14
    assert "content_backup_full_org_archives" in [migration.name for migration in migrations]
    assert migration_sql.index("UPDATE backup_settings SET include_postgres = NONE") < (
        migration_sql.index("REMOVE FIELD IF EXISTS include_postgres ON TABLE backup_settings")
    )
    assert migration_sql.index("UPDATE backups SET include_postgres = NONE") < (
        migration_sql.index("REMOVE FIELD IF EXISTS include_postgres ON TABLE backups")
    )
    assert "REMOVE FIELD IF EXISTS include_postgres ON TABLE backup_settings" in migration_sql
    assert "REMOVE FIELD IF EXISTS include_postgres ON TABLE backups" in migration_sql
    assert "DEFINE FIELD OVERWRITE include_database_dump ON backup_settings" in migration_sql
    assert "UPDATE backup_settings SET include_database_dump = false, include_graph = true" in (
        migration_sql
    )


def test_content_lookup_indexes_are_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration_sql = "\n".join(
        statement for migration in migrations for statement in migration.statements
    )

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 15
    assert "content_lookup_indexes" in [migration.name for migration in migrations]
    for index_name in (
        "idx_crawl_sources_org_uuid",
        "idx_crawl_sources_org_status_created",
        "idx_crawled_documents_org_uuid",
        "idx_document_chunks_org_uuid",
    ):
        assert index_name in CONTENT_SCHEMA_DEFINITIONS
        assert index_name in CONTENT_LOOKUP_INDEX_MIGRATION_DEFINITIONS
        assert index_name in migration_sql


def test_content_usage_signals_are_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration_sql = "\n".join(
        statement for migration in migrations for statement in migration.statements
    )

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 16
    assert "memory_usage_events" in CONTENT_TABLES
    assert "content_usage_signals" in [migration.name for migration in migrations]
    for field in ("last_recalled_at", "last_used_at"):
        assert f"DEFINE FIELD IF NOT EXISTS {field} ON raw_captures" in (CONTENT_SCHEMA_DEFINITIONS)
        assert f"DEFINE FIELD IF NOT EXISTS {field} ON raw_captures" in (
            CONTENT_USAGE_SIGNAL_MIGRATION_DEFINITIONS
        )
    for field in ("retrieval_count", "citation_count"):
        assert f"DEFINE FIELD IF NOT EXISTS {field} ON raw_captures" in (CONTENT_SCHEMA_DEFINITIONS)
        assert f"DEFINE FIELD OVERWRITE {field} ON raw_captures TYPE option<int>" in (
            CONTENT_USAGE_SIGNAL_MIGRATION_DEFINITIONS
        )
        assert f"DEFINE FIELD OVERWRITE {field} ON raw_captures TYPE int" in (
            CONTENT_USAGE_SIGNAL_MIGRATION_DEFINITIONS
        )
    assert "DEFINE TABLE IF NOT EXISTS memory_usage_events SCHEMAFULL" in (
        CONTENT_SCHEMA_DEFINITIONS
    )
    assert "idx_memory_usage_events_dedupe" in CONTENT_SCHEMA_DEFINITIONS
    assert "ALTER TABLE IF EXISTS memory_usage_events PERMISSIONS" in (
        CONTENT_USAGE_SIGNAL_MIGRATION_DEFINITIONS
    )
    assert CONTENT_USAGE_SIGNAL_MIGRATION_DEFINITIONS.strip().splitlines()[0] in migration_sql
    assert "content_misled_usage_signal" in [migration.name for migration in migrations]
    assert "DEFINE FIELD IF NOT EXISTS misled_count ON raw_captures" in (CONTENT_SCHEMA_DEFINITIONS)
    assert CONTENT_MISLED_USAGE_SIGNAL_MIGRATION_DEFINITIONS.strip().splitlines()[0] in (
        migration_sql
    )


def test_content_source_import_receipt_arrays_are_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration_sql = "\n".join(
        statement for migration in migrations for statement in migration.statements
    )

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 17
    assert "content_source_import_receipt_arrays" in [migration.name for migration in migrations]
    for field in ("skipped_records", "errors"):
        assert f"DEFINE FIELD IF NOT EXISTS {field}.* ON source_imports" in (
            CONTENT_SCHEMA_DEFINITIONS
        )
        assert f"DEFINE FIELD OVERWRITE {field}.* ON source_imports" in (
            CONTENT_SOURCE_IMPORT_RECEIPT_MIGRATION_DEFINITIONS
        )
        assert f"DEFINE FIELD OVERWRITE {field}.* ON source_imports" in migration_sql


def test_content_raw_capture_lookup_indexes_are_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration_sql = "\n".join(
        statement for migration in migrations for statement in migration.statements
    )

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 18
    assert "content_raw_capture_lookup_indexes" in [migration.name for migration in migrations]
    for index_name in (
        "idx_raw_captures_dedupe_lookup",
        "idx_raw_captures_source_lookup",
    ):
        assert index_name in CONTENT_SCHEMA_DEFINITIONS
        assert index_name in CONTENT_RAW_CAPTURE_LOOKUP_MIGRATION_DEFINITIONS
        assert index_name in migration_sql


def test_content_lifecycle_review_split_is_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration = next(item for item in migrations if item.name == "content_lifecycle_review_split")
    migration_sql = "\n".join(migration.statements)

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 19
    assert CONTENT_LIFECYCLE_REVIEW_SPLIT_MIGRATION_DEFINITIONS.strip().splitlines()[0] in (
        migration_sql
    )
    assert "metadata.lifecycle_state = 'active'" in migration_sql
    assert "metadata.lifecycle_state = 'contested'" in migration_sql
    assert "metadata.lifecycle_flags = ['hidden']" in migration_sql
    assert "metadata.lifecycle_flags = ['redacted']" in migration_sql
    assert "metadata.lifecycle_flags = ['sensitive']" in migration_sql
    assert "metadata.memory_lifecycle = NONE" in migration_sql
    assert "metadata.prior_review_state" in migration_sql
    assert "metadata.review_state = review_state" in migration_sql
    assert "WHERE review_state NOT IN" in migration_sql


def test_content_memory_quality_metadata_is_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration = next(item for item in migrations if item.name == "content_memory_quality_metadata")
    migration_sql = "\n".join(migration.statements)

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 20
    assert "type::is::number(metadata.retention_importance)" in migration_sql
    assert "type::is::number(metadata.promotion_confidence)" in migration_sql
    assert "metadata.memory_importance = metadata.importance" in migration_sql
    assert "metadata.reflection_confidence = metadata.confidence" in migration_sql
    assert CONTENT_MEMORY_QUALITY_METADATA_MIGRATION_DEFINITIONS.strip().splitlines()[0] in (
        migration_sql
    )


def test_content_memory_quality_metadata_renders_server_type_predicates() -> None:
    migrations = _content_schema_migrations(url="ws://localhost:8000/rpc")
    migration = next(item for item in migrations if item.name == "content_memory_quality_metadata")
    migration_sql = "\n".join(migration.statements)

    assert "type::is_number(metadata.retention_importance)" in migration_sql
    assert "type::is::number(metadata.retention_importance)" not in migration_sql


def test_content_raw_capture_revision_is_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration = next(item for item in migrations if item.name == "content_raw_capture_revision")
    migration_sql = "\n".join(migration.statements)

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 21
    assert "DEFINE FIELD OVERWRITE revision ON raw_captures TYPE option<int>" in migration_sql
    assert "UPDATE raw_captures SET revision = 1" in migration_sql
    assert CONTENT_RAW_CAPTURE_REVISION_MIGRATION_DEFINITIONS.strip().splitlines()[0] in (
        migration_sql
    )


def test_content_source_import_revision_is_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration = next(item for item in migrations if item.name == "content_source_import_revision")
    migration_sql = "\n".join(migration.statements)

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 25
    assert migration.version == 25
    assert "DEFINE FIELD IF NOT EXISTS revision ON source_imports TYPE option<int>" in (
        migration_sql
    )
    assert "UPDATE source_imports SET revision = 0 WHERE revision = NONE" in migration_sql
    assert "DEFINE FIELD OVERWRITE revision ON source_imports TYPE int DEFAULT 0" in migration_sql
    assert "DEFINE FIELD IF NOT EXISTS revision ON source_imports TYPE int DEFAULT 0" in (
        CONTENT_SCHEMA_DEFINITIONS
    )
    assert CONTENT_SOURCE_IMPORT_REVISION_MIGRATION_DEFINITIONS.strip().splitlines()[0] in (
        migration_sql
    )


def test_content_raw_capture_required_fields_have_terminal_repair() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration = next(
        item for item in migrations if item.name == "content_raw_capture_required_field_repair"
    )
    migration_sql = "\n".join(migration.statements)

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 23
    for field in ("revision", "retrieval_count", "citation_count", "misled_count"):
        assert f"DEFINE FIELD OVERWRITE {field} ON raw_captures TYPE option<int>" in migration_sql
        assert f"DEFINE FIELD OVERWRITE {field} ON raw_captures TYPE int" in migration_sql
    assert "metadata.retrieval_count" in migration_sql
    assert "metadata.citation_count" in migration_sql
    assert "metadata.misled_count" in migration_sql
    assert CONTENT_RAW_CAPTURE_REQUIRED_FIELD_REPAIR_DEFINITIONS.strip().splitlines()[0] in (
        migration_sql
    )


def test_raw_capture_changefeed_cursor_is_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration_sql = "\n".join(
        statement for migration in migrations for statement in migration.statements
    )

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 10
    assert "raw_capture_changefeed_cursor" in [migration.name for migration in migrations]
    assert "DEFINE TABLE IF NOT EXISTS raw_captures SCHEMAFULL CHANGEFEED 7d;" in (
        CONTENT_SCHEMA_DEFINITIONS
    )
    assert "ALTER TABLE IF EXISTS raw_captures CHANGEFEED 7d" in (
        CONTENT_RAW_CAPTURE_CHANGEFEED_MIGRATION_DEFINITIONS
    )
    assert "DEFINE TABLE IF NOT EXISTS content_changefeed_cursors SCHEMAFULL" in (
        CONTENT_SCHEMA_DEFINITIONS
    )
    assert "idx_content_changefeed_cursors_org_consumer" in (
        CONTENT_RAW_CAPTURE_CHANGEFEED_MIGRATION_DEFINITIONS
    )
    assert (
        CONTENT_RAW_CAPTURE_CHANGEFEED_MIGRATION_DEFINITIONS.strip().splitlines()[0]
        in migration_sql
    )


def test_content_highlight_snippets_and_code_analyzer_are_versioned() -> None:
    migrations = _content_schema_migrations(url="memory://")
    migration_sql = "\n".join(
        statement for migration in migrations for statement in migration.statements
    )
    migration_names = [migration.name for migration in migrations]

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 12
    assert "DEFINE ANALYZER IF NOT EXISTS code_analyzer" in CONTENT_ANALYZER_DEFINITIONS
    assert "idx_document_chunks_code_ft" in CONTENT_SCHEMA_DEFINITIONS
    assert "HIGHLIGHTS" in CONTENT_SCHEMA_DEFINITIONS
    assert "highlight_snippets_and_code_analyzer" in migration_names
    assert "DEFINE INDEX OVERWRITE idx_document_chunks_content_ft" in (
        CONTENT_HIGHLIGHT_SNIPPET_MIGRATION_DEFINITIONS
    )
    assert "DEFINE INDEX IF NOT EXISTS idx_document_chunks_code_ft" in (
        CONTENT_HIGHLIGHT_SNIPPET_MIGRATION_DEFINITIONS
    )
    for index_name in (
        "idx_crawl_sources_name_ft",
        "idx_crawled_documents_title_ft",
        "idx_crawled_documents_content_ft",
        "idx_document_chunks_content_ft",
        "idx_document_chunks_code_ft",
        "idx_raw_captures_title_ft",
        "idx_raw_captures_content_ft",
    ):
        assert any(
            statement.startswith("DEFINE INDEX")
            and index_name in statement
            and statement.endswith("CONCURRENTLY;")
            for statement in split_statements(CONTENT_HIGHLIGHT_SNIPPET_MIGRATION_DEFINITIONS)
        )
    assert "SEARCH ANALYZER code_analyzer BM25 HIGHLIGHTS" in migration_sql
    assert "FULLTEXT ANALYZER" not in migration_sql


@pytest.mark.asyncio
async def test_content_permissions_filter_record_users_by_org() -> None:
    namespace = "permissions_content"
    database = "content"
    db = AsyncSurreal("memory://")
    try:
        await db.use(namespace, database)
        await _define_record_access(db)
        await ask(
            db,
            """
            DEFINE TABLE crawl_sources SCHEMAFULL;
            DEFINE FIELD uuid ON crawl_sources TYPE string;
            DEFINE FIELD organization_id ON crawl_sources TYPE string;
            DEFINE FIELD name ON crawl_sources TYPE string;
            """,
        )
        await ask(
            db, _permission_statement(CONTENT_PERMISSION_MIGRATION_DEFINITIONS, "crawl_sources")
        )
        await ask(
            db,
            """
            CREATE crawl_sources CONTENT { uuid: 'source-a', organization_id: 'org-a', name: 'A' };
            CREATE crawl_sources CONTENT { uuid: 'source-b', organization_id: 'org-b', name: 'B' };
            """,
        )

        await db.authenticate(
            _record_access_token(
                namespace=namespace,
                database=database,
                organization_id="org-a",
            )
        )
        await db.use(namespace, database)
        visible = await ask(db, "SELECT name, organization_id FROM crawl_sources ORDER BY name;")
        denied_create = await ask(
            db,
            """
            CREATE crawl_sources CONTENT {
                uuid: 'source-denied',
                organization_id: 'org-b',
                name: 'denied'
            };
            """,
        )
    finally:
        await db.close()

    assert visible == [{"name": "A", "organization_id": "org-a"}]
    assert denied_create == []


@pytest.mark.asyncio
async def test_auth_permissions_filter_record_users_by_org() -> None:
    namespace = "permissions_auth"
    database = "auth"
    db = AsyncSurreal("memory://")
    try:
        await db.use(namespace, database)
        await _define_record_access(db)
        await ask(
            db,
            """
            DEFINE TABLE projects SCHEMAFULL;
            DEFINE FIELD uuid ON projects TYPE string;
            DEFINE FIELD organization_id ON projects TYPE string;
            DEFINE FIELD name ON projects TYPE string;
            DEFINE TABLE api_keys SCHEMAFULL;
            DEFINE FIELD uuid ON api_keys TYPE string;
            DEFINE FIELD organization_id ON api_keys TYPE string;
            """,
        )
        await ask(db, _permission_statement(AUTH_PERMISSION_MIGRATION_DEFINITIONS, "projects"))
        await ask(db, _permission_statement(AUTH_PERMISSION_MIGRATION_DEFINITIONS, "api_keys"))
        await ask(
            db,
            """
            CREATE projects CONTENT { uuid: 'project-a', organization_id: 'org-a', name: 'A' };
            CREATE projects CONTENT { uuid: 'project-b', organization_id: 'org-b', name: 'B' };
            CREATE api_keys CONTENT { uuid: 'api-key-a', organization_id: 'org-a' };
            """,
        )

        await db.authenticate(
            _record_access_token(
                namespace=namespace,
                database=database,
                organization_id="org-a",
            )
        )
        await db.use(namespace, database)
        visible_projects = await ask(
            db, "SELECT name, organization_id FROM projects ORDER BY name;"
        )
        denied_project_create = await ask(
            db,
            """
            CREATE projects CONTENT {
                uuid: 'project-denied',
                organization_id: 'org-b',
                name: 'denied'
            };
            """,
        )
        hidden_keys = await ask(db, "SELECT uuid FROM api_keys;")
    finally:
        await db.close()

    assert visible_projects == [{"name": "A", "organization_id": "org-a"}]
    assert denied_project_create == []
    assert hidden_keys == []


@pytest.mark.parametrize(
    "url",
    (
        "memory://",
        "mem://",
        "surrealkv:///tmp/sibyl",
        "surrealkv+versioned:///tmp/sibyl",
        "file:///tmp/sibyl",
    ),
)
def test_fulltext_indexes_render_with_embedded_search_syntax(url: str) -> None:
    rendered = render_fulltext_compatible_sql(CONTENT_SCHEMA_DEFINITIONS, url=url)

    assert "SEARCH ANALYZER" in rendered
    assert "FULLTEXT ANALYZER" not in rendered
    assert "SEARCH ANALYZER title_analyzer BM25 HIGHLIGHTS" in rendered


def test_fulltext_indexes_keep_remote_server_syntax() -> None:
    rendered = render_fulltext_compatible_sql(
        CONTENT_SCHEMA_DEFINITIONS, url="ws://surrealdb:8000/rpc"
    )

    assert "FULLTEXT ANALYZER" in rendered
    assert "SEARCH ANALYZER" not in rendered


def test_entity_fulltext_uses_top_level_description_and_content_indexes() -> None:
    assert "idx_entity_description_text_ft" in NODE_DEFINITIONS
    assert "idx_entity_content_text_ft" in NODE_DEFINITIONS
    assert "REMOVE INDEX IF EXISTS idx_entity_description_ft ON TABLE entity" in NODE_DEFINITIONS
    assert "REMOVE INDEX IF EXISTS idx_entity_content_ft ON TABLE entity" in NODE_DEFINITIONS
    assert "FIELDS description FULLTEXT" in NODE_DEFINITIONS
    assert "FIELDS content FULLTEXT" in NODE_DEFINITIONS
    assert "FIELDS attributes.description FULLTEXT" not in NODE_DEFINITIONS
    assert "FIELDS attributes.content FULLTEXT" not in NODE_DEFINITIONS
    assert "description = description ?? attributes.description" in NODE_DEFINITIONS
    assert "content = content ?? attributes.content" in NODE_DEFINITIONS
    assert NODE_DEFINITIONS.index("REMOVE INDEX IF EXISTS idx_entity_description_ft") < (
        NODE_DEFINITIONS.index("DEFINE INDEX IF NOT EXISTS idx_entity_description_text_ft")
    )
    assert NODE_DEFINITIONS.index("REMOVE INDEX IF EXISTS idx_entity_content_ft") < (
        NODE_DEFINITIONS.index("DEFINE INDEX IF NOT EXISTS idx_entity_content_text_ft")
    )


def test_graph_relation_tables_are_enforced() -> None:
    for relation in ("relates_to", "mentions"):
        assert f"DEFINE TABLE OVERWRITE {relation} SCHEMAFULL TYPE RELATION" in EDGE_DEFINITIONS

    assert "relates_to SCHEMAFULL TYPE RELATION IN entity OUT entity ENFORCED" in EDGE_DEFINITIONS
    assert "mentions SCHEMAFULL TYPE RELATION IN episode OUT entity ENFORCED" in EDGE_DEFINITIONS
    for relation in _DEAD_GRAPH_EDGES:
        assert f"DEFINE TABLE OVERWRITE {relation}" not in EDGE_DEFINITIONS


def test_graph_hnsw_indexes_use_configurable_defaults() -> None:
    assert "idx_entity_embedding" in NODE_DEFINITIONS
    assert "idx_community_embedding" not in NODE_DEFINITIONS
    assert "idx_relates_fact_embedding" in EDGE_DEFINITIONS
    assert "HNSW DIMENSION 1024 DIST COSINE TYPE F32 EFC 150 M 12" in NODE_DEFINITIONS
    assert "HNSW DIMENSION 1024 DIST COSINE TYPE F32 EFC 150 M 12" in EDGE_DEFINITIONS


def test_graph_relation_endpoint_indexes_match_hot_lookups() -> None:
    assert "DEFINE FIELD IF NOT EXISTS source_id ON mentions" in EDGE_DEFINITIONS
    assert "DEFINE FIELD IF NOT EXISTS target_id ON mentions" in EDGE_DEFINITIONS
    assert "idx_relates_source_created" in EDGE_DEFINITIONS
    assert "idx_relates_target_created" in EDGE_DEFINITIONS
    assert "idx_mentions_source_created" in EDGE_DEFINITIONS
    assert "idx_mentions_target_created" in EDGE_DEFINITIONS


def test_graph_relation_endpoint_backfill_is_versioned() -> None:
    assert "idx_relates_source_created" in RELATION_ENDPOINT_SCHEMA_DEFINITIONS
    assert "idx_mentions_source_created" in RELATION_ENDPOINT_SCHEMA_DEFINITIONS
    assert "UPDATE relates_to SET" in RELATION_ENDPOINT_BACKFILL_DEFINITIONS
    assert "source_id = in.uuid" in RELATION_ENDPOINT_BACKFILL_DEFINITIONS
    assert "target_id = out.uuid" in RELATION_ENDPOINT_BACKFILL_DEFINITIONS
    assert "source_id != in.uuid" in RELATION_ENDPOINT_BACKFILL_DEFINITIONS
    assert "target_id != out.uuid" in RELATION_ENDPOINT_BACKFILL_DEFINITIONS
    assert "UPDATE mentions SET" in RELATION_ENDPOINT_BACKFILL_DEFINITIONS
    migration_sql = "\n".join(
        statement for migration in GRAPH_SCHEMA_MIGRATIONS for statement in migration.statements
    )
    assert "UPDATE relates_to SET" in migration_sql
    assert "UPDATE mentions SET" in migration_sql


def test_dead_graph_object_removal_is_versioned() -> None:
    migration_sql = "\n".join(
        statement for migration in GRAPH_SCHEMA_MIGRATIONS for statement in migration.statements
    )

    for table in (*_DEAD_GRAPH_EDGES, *_DEAD_GRAPH_TABLES):
        assert f"REMOVE TABLE IF EXISTS {table}" in migration_sql


def test_entity_updated_at_datetime_migration_is_versioned() -> None:
    migration_sql = "\n".join(
        statement for migration in GRAPH_SCHEMA_MIGRATIONS for statement in migration.statements
    )

    assert "DEFINE FIELD IF NOT EXISTS updated_at ON entity TYPE option<datetime>" in (
        NODE_DEFINITIONS
    )
    assert "DEFINE FIELD OVERWRITE updated_at ON entity TYPE option<datetime>" in (
        ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS
    )
    assert "DEFINE FIELD IF NOT EXISTS parent_task_id ON entity TYPE option<string>" in (
        ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS
    )
    migration_statements = split_statements(ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS)
    assert any(
        statement.startswith("UPDATE (\n")
        and "SELECT VALUE id" in statement
        and "SET updated_at = type::datetime(updated_at)" in statement
        for statement in migration_statements
    )
    assert not any(
        statement.startswith("UPDATE entity SET updated_at = type::datetime")
        for statement in migration_statements
    )
    assert "type::datetime(updated_at)" in ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS
    assert "string::is::datetime(updated_at)" in ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS
    assert "!type::is::datetime(updated_at)" in ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS
    assert "DEFINE INDEX OVERWRITE idx_entity_group_updated" in (
        ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS
    )
    assert "CONCURRENTLY" in ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS
    assert "DEFINE FIELD OVERWRITE updated_at ON entity TYPE option<datetime>" in migration_sql


def test_graph_terminal_schema_repair_reconciles_updated_at_and_required_fields() -> None:
    migration = next(
        item for item in GRAPH_SCHEMA_MIGRATIONS if item.name == "entity_schema_drift_repair"
    )
    migration_sql = "\n".join(migration.statements)

    assert GRAPH_SCHEMA_CURRENT_VERSION >= 15
    assert "DEFINE FIELD OVERWRITE updated_at ON entity TYPE option<datetime>" in migration_sql
    assert "SELECT VALUE id" in migration_sql
    assert "SET updated_at = type::datetime(updated_at)" in migration_sql
    assert "DEFINE INDEX" not in migration_sql
    for field in ("revision", "retrieval_count", "citation_count", "misled_count"):
        assert f"DEFINE FIELD OVERWRITE {field} ON entity TYPE option<int>" in migration_sql
        assert f"DEFINE FIELD OVERWRITE {field} ON entity TYPE int" in migration_sql
    assert ENTITY_SCHEMA_DRIFT_REPAIR_DEFINITIONS.strip().splitlines()[0] in migration_sql


def test_graph_schema_renders_flat_type_predicates_for_server_runtime() -> None:
    rendered = render_surreal_compatible_sql(
        ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS,
        url="ws://localhost:8000/rpc",
    )

    assert "type::is_string(updated_at)" in rendered
    assert "string::is_datetime(updated_at)" in rendered
    assert "!type::is_datetime(updated_at)" in rendered


@pytest.mark.parametrize(
    "url",
    (
        "memory://",
        "mem://",
        "surrealkv:///tmp/sibyl",
        "surrealkv+versioned:///tmp/sibyl",
        "file:///tmp/sibyl",
    ),
)
def test_graph_schema_keeps_legacy_type_predicates_for_embedded_runtime(url: str) -> None:
    rendered = render_surreal_compatible_sql(
        ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS,
        url=url,
    )

    assert "type::is::string(updated_at)" in rendered
    assert "string::is::datetime(updated_at)" in rendered
    assert "!type::is::datetime(updated_at)" in rendered


def test_graph_schema_migrations_render_runtime_compatible_statements() -> None:
    migration_sql = "\n".join(
        statement
        for migration in _graph_schema_migrations(url="ws://localhost:8000/rpc")
        for statement in migration.statements
    )

    assert "type::is_string(updated_at)" in migration_sql
    assert "type::is::string(updated_at)" not in migration_sql
    assert "type::is_number(attributes.retention_importance)" in migration_sql
    assert "type::is::number(attributes.retention_importance)" not in migration_sql


def test_graph_index_prune_removes_constant_namespace_prefixes() -> None:
    current_schema = "\n".join((NODE_DEFINITIONS, EDGE_DEFINITIONS))
    migration_sql = "\n".join(
        statement for migration in GRAPH_SCHEMA_MIGRATIONS for statement in migration.statements
    )

    for old_index in (
        "idx_entity_group",
        "idx_entity_epic",
        "idx_entity_group_updated",
        "idx_entity_group_type_updated",
        "idx_entity_group_type_project_updated",
        "idx_entity_group_type_epic_updated",
        "idx_entity_group_type_parent_task_updated",
        "idx_entity_group_type_status_updated",
        "idx_entity_group_type_epic_status",
        "idx_entity_group_type_project_status",
        "idx_episode_group",
        "idx_relates_group",
        "idx_relates_group_source",
        "idx_relates_group_target",
        "idx_relates_group_name_source",
        "idx_relates_group_name_target",
        "idx_relates_group_source_target_name",
        "idx_relates_group_source_created",
        "idx_relates_group_target_created",
        "idx_relates_group_created",
        "idx_mentions_group",
        "idx_mentions_group_source",
        "idx_mentions_group_target",
        "idx_mentions_group_source_created",
        "idx_mentions_group_target_created",
    ):
        assert f"DEFINE INDEX IF NOT EXISTS {old_index}" not in current_schema
        assert f"REMOVE INDEX IF EXISTS {old_index}" in GRAPH_INDEX_PRUNE_DEFINITIONS

    for new_index in (
        "idx_entity_updated",
        "idx_entity_type_updated",
        "idx_entity_type_project_updated",
        "idx_entity_type_parent_task_updated",
        "idx_entity_type_status_updated",
        "idx_entity_type_project_status",
        "idx_relates_source_created",
        "idx_relates_target_created",
        "idx_mentions_source_created",
        "idx_mentions_target_created",
    ):
        assert f"DEFINE INDEX IF NOT EXISTS {new_index}" in current_schema
        assert f"DEFINE INDEX OVERWRITE {new_index}" in GRAPH_INDEX_PRUNE_DEFINITIONS

    assert "SET parent_task_id = epic_id" in PARENT_TASK_CANONICALIZATION_DEFINITIONS
    assert "DEFINE FIELD IF NOT EXISTS parent_task_id ON entity TYPE option<string>" in (
        PARENT_TASK_CANONICALIZATION_DEFINITIONS
    )
    assert "SET parent_task_id = attributes.parent_task_id" in (
        PARENT_TASK_CANONICALIZATION_DEFINITIONS
    )
    assert "SET parent_task_id = attributes.epic_id" in (PARENT_TASK_CANONICALIZATION_DEFINITIONS)
    assert "DEFINE INDEX OVERWRITE idx_entity_type_parent_task_updated" in migration_sql


def test_graph_enum_assertions_are_versioned() -> None:
    migration_sql = "\n".join(
        statement for migration in GRAPH_SCHEMA_MIGRATIONS for statement in migration.statements
    )

    assert "DEFINE FIELD OVERWRITE entity_type ON entity TYPE string" in (
        GRAPH_ENUM_ASSERTION_DEFINITIONS
    )
    assert "ASSERT $value IN ['pattern'" in GRAPH_ENUM_ASSERTION_DEFINITIONS
    assert "graph_enum_assertions" in [migration.name for migration in GRAPH_SCHEMA_MIGRATIONS]
    assert GRAPH_ENUM_ASSERTION_DEFINITIONS.strip().splitlines()[0] in migration_sql


def test_graph_enum_assertion_replay_admits_passage_entity_type() -> None:
    migration = next(
        item for item in GRAPH_SCHEMA_MIGRATIONS if item.name == "graph_enum_assertions_passage"
    )
    migration_sql = "\n".join(migration.statements)

    assert GRAPH_SCHEMA_CURRENT_VERSION >= 16
    assert migration.version == 16
    assert "DEFINE FIELD OVERWRITE entity_type ON entity TYPE string" in migration_sql
    assert f"'{EntityType.PASSAGE.value}'" in migration_sql
    for entity_type in EntityType:
        assert f"'{entity_type.value}'" in migration_sql


def test_graph_retrieval_key_columns_are_versioned_and_indexed() -> None:
    """The exact-match arm reads an index, so the migration must define one.

    Bootstrap DDL and the migration have to agree, because a fresh namespace
    takes the first path and an existing one takes the second; a field defined
    in only one of them is a column that exists on some tenants and not others.
    """
    migration = next(
        item for item in GRAPH_SCHEMA_MIGRATIONS if item.name == "entity_retrieval_keys_column"
    )
    migration_sql = "\n".join(migration.statements)

    assert GRAPH_SCHEMA_CURRENT_VERSION >= 18
    assert migration.version == 18
    for field in ("retrieval_keys", "retrieval_keys_normalized"):
        assert f"DEFINE FIELD OVERWRITE {field} ON entity TYPE option<array<string>>" in (
            migration_sql
        )
        assert f"DEFINE FIELD IF NOT EXISTS {field} ON entity TYPE option<array<string>>" in (
            NODE_DEFINITIONS
        )
    # The `.*` is what lets a planner serve a key lookup from this index: on
    # the bare array field a CONTAINSANY scans the table and a bare equality
    # matches nothing. SurrealDB 4.0.1 adds a `= NONE` branch to that lookup
    # that reads every row without keys, so the exact-key lane scans with
    # ANYINSIDE until the planner drops the branch; the definition stays so the
    # index read can come back without a migration.
    assert (
        "DEFINE INDEX OVERWRITE idx_entity_retrieval_keys "
        "ON entity FIELDS retrieval_keys_normalized.*" in migration_sql
    )
    assert (
        "DEFINE INDEX IF NOT EXISTS idx_entity_retrieval_keys "
        "ON entity FIELDS retrieval_keys_normalized.*" in NODE_DEFINITIONS
    )


def test_graph_label_index_is_element_indexed_and_versioned() -> None:
    """Label-filtered search reads idx_entity_labels, so its shape is the contract.

    On SurrealDB 3.2.3 an index on the bare array field answers CONTAINS with a
    full table scan and answers a bare equality with zero rows unless the WHERE
    clause happens to carry a second predicate. Only the element form
    (FIELDS labels.*) makes the filter index-served and correct on its own, and
    the migration must OVERWRITE because every pre-v19 namespace already holds
    the bare-array index under the same name.
    """
    migration = next(
        item for item in GRAPH_SCHEMA_MIGRATIONS if item.name == "entity_labels_element_index"
    )
    migration_sql = "\n".join(migration.statements)

    assert GRAPH_SCHEMA_CURRENT_VERSION >= 19
    assert migration.version == 19
    assert (
        "DEFINE INDEX OVERWRITE idx_entity_labels ON entity FIELDS labels.* CONCURRENTLY"
        in migration_sql
    )
    assert "DEFINE INDEX IF NOT EXISTS idx_entity_labels ON entity FIELDS labels.*" in (
        NODE_DEFINITIONS
    )


def test_graph_schema_current_version_matches_latest_migration() -> None:
    latest_migration_version = max(migration.version for migration in GRAPH_SCHEMA_MIGRATIONS)

    assert latest_migration_version == GRAPH_SCHEMA_CURRENT_VERSION


def test_relation_created_at_cursor_repair_is_versioned() -> None:
    migration = next(
        item for item in GRAPH_SCHEMA_MIGRATIONS if item.name == "relation_created_at_cursor"
    )
    migration_sql = "\n".join(migration.statements)

    assert GRAPH_SCHEMA_CURRENT_VERSION >= 20
    assert migration.version == 20
    for relation in ("relates_to", "mentions"):
        assert f"DEFINE FIELD OVERWRITE created_at ON {relation} TYPE option<datetime>" in (
            migration_sql
        )
        assert f"UPDATE {relation} SET created_at = time::now()" in migration_sql
        assert f"DEFINE FIELD OVERWRITE created_at ON {relation} TYPE datetime" in migration_sql
    assert "string::is::datetime(created_at)" in RELATION_CREATED_AT_CURSOR_MIGRATION_DEFINITIONS


def test_graph_entity_actor_attribution_fields_are_versioned() -> None:
    migration_sql = "\n".join(
        statement for migration in GRAPH_SCHEMA_MIGRATIONS for statement in migration.statements
    )

    assert "DEFINE FIELD IF NOT EXISTS created_by ON entity TYPE option<string>" in NODE_DEFINITIONS
    assert "DEFINE FIELD IF NOT EXISTS modified_by ON entity TYPE option<string>" in (
        NODE_DEFINITIONS
    )
    assert "UPDATE entity SET created_by = attributes.created_by" in (
        ENTITY_ACTOR_ATTRIBUTION_DEFINITIONS
    )
    assert "type::is::string(attributes.created_by)" in (ENTITY_ACTOR_ATTRIBUTION_DEFINITIONS)
    assert "UPDATE entity SET modified_by = attributes.modified_by" in (
        ENTITY_ACTOR_ATTRIBUTION_DEFINITIONS
    )
    assert "type::is::string(attributes.modified_by)" in (ENTITY_ACTOR_ATTRIBUTION_DEFINITIONS)
    assert "entity_actor_attribution" in [migration.name for migration in GRAPH_SCHEMA_MIGRATIONS]
    assert ENTITY_ACTOR_ATTRIBUTION_DEFINITIONS.strip().splitlines()[0] in migration_sql


def test_graph_entity_usage_signal_fields_are_versioned() -> None:
    migration_sql = "\n".join(
        statement for migration in GRAPH_SCHEMA_MIGRATIONS for statement in migration.statements
    )

    assert GRAPH_SCHEMA_CURRENT_VERSION >= 10
    assert "entity_usage_signals" in [migration.name for migration in GRAPH_SCHEMA_MIGRATIONS]
    for field in (
        "last_recalled_at",
        "last_used_at",
    ):
        assert f"DEFINE FIELD IF NOT EXISTS {field} ON entity" in NODE_DEFINITIONS
        assert f"DEFINE FIELD IF NOT EXISTS {field} ON entity" in (ENTITY_USAGE_SIGNAL_DEFINITIONS)
    for field in ("retrieval_count", "citation_count"):
        assert f"DEFINE FIELD IF NOT EXISTS {field} ON entity TYPE option<int>" in NODE_DEFINITIONS
        assert f"DEFINE FIELD OVERWRITE {field} ON entity TYPE option<int>" in (
            ENTITY_USAGE_SIGNAL_DEFINITIONS
        )
        assert f"DEFINE FIELD OVERWRITE {field} ON entity TYPE int" in (
            ENTITY_USAGE_SIGNAL_DEFINITIONS
        )
    assert "idx_entity_last_recalled" in NODE_DEFINITIONS
    assert "idx_entity_last_used" in NODE_DEFINITIONS
    assert "UPDATE entity SET" in ENTITY_USAGE_SIGNAL_DEFINITIONS
    assert ENTITY_USAGE_SIGNAL_DEFINITIONS.strip().splitlines()[0] in migration_sql
    assert "entity_misled_usage_signal" in [migration.name for migration in GRAPH_SCHEMA_MIGRATIONS]
    assert "DEFINE FIELD IF NOT EXISTS misled_count ON entity TYPE option<int>" in NODE_DEFINITIONS
    assert "DEFINE FIELD OVERWRITE misled_count ON entity TYPE option<int>" in (
        ENTITY_MISLED_USAGE_SIGNAL_DEFINITIONS
    )
    assert ENTITY_MISLED_USAGE_SIGNAL_DEFINITIONS.strip().splitlines()[0] in migration_sql
    assert "entity_required_field_repair" in [
        migration.name for migration in GRAPH_SCHEMA_MIGRATIONS
    ]
    assert ENTITY_REQUIRED_FIELD_REPAIR_DEFINITIONS.strip().splitlines()[0] in migration_sql


def test_graph_memory_quality_metadata_is_versioned() -> None:
    migration = next(
        item for item in GRAPH_SCHEMA_MIGRATIONS if item.name == "memory_quality_metadata"
    )
    migration_sql = "\n".join(migration.statements)

    assert GRAPH_SCHEMA_CURRENT_VERSION >= 11
    assert "type::is::number(attributes.retention_importance)" in migration_sql
    assert "type::is::number(attributes.promotion_confidence)" in migration_sql
    assert "attributes.memory_importance = attributes.importance" in migration_sql
    assert "attributes.projection_confidence = attributes.confidence" in migration_sql
    assert "UPDATE relates_to SET" in migration_sql
    assert MEMORY_QUALITY_METADATA_MIGRATION_DEFINITIONS.strip().splitlines()[0] in migration_sql


def test_graph_entity_revision_is_versioned() -> None:
    migration = next(item for item in GRAPH_SCHEMA_MIGRATIONS if item.name == "entity_revision")
    migration_sql = "\n".join(migration.statements)

    assert GRAPH_SCHEMA_CURRENT_VERSION >= 12
    assert "DEFINE FIELD OVERWRITE revision ON entity TYPE option<int>" in migration_sql
    assert "UPDATE entity SET revision = 1" in migration_sql
    assert "DEFINE FIELD OVERWRITE revision ON entity TYPE int" in migration_sql
    assert ENTITY_REVISION_MIGRATION_DEFINITIONS.strip().splitlines()[0] in migration_sql


def test_graph_relation_cleanup_covers_all_relation_tables() -> None:
    for relation in ("relates_to", "mentions"):
        assert f"DELETE FROM {relation}" in RELATION_EDGE_CLEANUP_DEFINITIONS
    for relation in _DEAD_GRAPH_EDGES:
        assert f"DELETE FROM {relation}" not in RELATION_EDGE_CLEANUP_DEFINITIONS

    assert "SELECT VALUE id FROM entity" in RELATION_EDGE_CLEANUP_DEFINITIONS
    assert "SELECT VALUE id FROM episode" in RELATION_EDGE_CLEANUP_DEFINITIONS
    assert "SELECT VALUE id FROM saga" not in RELATION_EDGE_CLEANUP_DEFINITIONS
    assert "SELECT VALUE id FROM community" not in RELATION_EDGE_CLEANUP_DEFINITIONS


def test_current_graph_maintenance_skips_orphan_cleanup() -> None:
    for relation in ("relates_to", "mentions", *_DEAD_GRAPH_EDGES):
        assert f"DELETE FROM {relation}" not in CURRENT_SCHEMA_MAINTENANCE_DEFINITIONS

    assert "SELECT VALUE id FROM entity" not in CURRENT_SCHEMA_MAINTENANCE_DEFINITIONS
    assert "UPDATE relates_to SET" not in CURRENT_SCHEMA_MAINTENANCE_DEFINITIONS
    assert "UPDATE mentions SET" not in CURRENT_SCHEMA_MAINTENANCE_DEFINITIONS


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("schema_version", "force"),
    [(0, False), (GRAPH_SCHEMA_CURRENT_VERSION, True)],
    ids=["lost_schema_version", "forced_rebuild"],
)
async def test_graph_bootstrap_cleans_relations_before_enforcement(
    schema_version: int, force: bool
) -> None:
    client = _RecordingSchemaClient(schema_version=schema_version)

    await bootstrap_schema(client, force=force)  # type: ignore[arg-type]

    for relation in ("relates_to", "mentions"):
        relation_define_index = next(
            index
            for index, statement in enumerate(client.calls)
            if f"DEFINE TABLE OVERWRITE {relation}" in statement
        )
        cleanup_index = next(
            index
            for index, statement in enumerate(client.calls)
            if f"DELETE FROM {relation}" in statement
        )
        assert cleanup_index < relation_define_index


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("present", "absent"), [("relates_to", "mentions"), ("mentions", "relates_to")]
)
async def test_graph_bootstrap_cleans_each_present_relation_table(
    present: str, absent: str
) -> None:
    client = _RecordingSchemaClient(missing_tables={absent})

    await bootstrap_schema(client)  # type: ignore[arg-type]

    assert any(f"DELETE FROM {present}" in statement for statement in client.calls)
    assert not any(f"DELETE FROM {absent}" in statement for statement in client.calls)
    assert client.schema_version == GRAPH_SCHEMA_CURRENT_VERSION


@pytest.mark.asyncio
@pytest.mark.parametrize("reset", [False, True])
async def test_graph_bootstrap_skips_relation_cleanup_when_tables_are_absent(
    reset: bool,
) -> None:
    client = _RecordingSchemaClient(missing_tables={"relates_to", "mentions"})

    await bootstrap_schema(client, reset=reset)  # type: ignore[arg-type]

    assert not any("DELETE FROM relates_to" in statement for statement in client.calls)
    assert not any("DELETE FROM mentions" in statement for statement in client.calls)
    assert not any("episodes = episodes ??" in statement for statement in client.calls)
    assert any("DEFINE TABLE OVERWRITE relates_to" in statement for statement in client.calls)
    assert any("DEFINE TABLE OVERWRITE mentions" in statement for statement in client.calls)
    assert client.schema_version == GRAPH_SCHEMA_CURRENT_VERSION


@pytest.mark.asyncio
async def test_graph_bootstrap_skips_maintenance_when_version_is_current() -> None:
    client = _RecordingSchemaClient(schema_version=GRAPH_SCHEMA_CURRENT_VERSION)

    await bootstrap_schema(client)  # type: ignore[arg-type]

    assert not any("$sibyl_schema_claimed" in statement for statement in client.calls)
    assert not any("REMOVE INDEX" in statement for statement in client.calls)
    assert not any("DEFINE TABLE IF NOT EXISTS entity" in statement for statement in client.calls)
    assert not any("UPDATE entity SET" in statement for statement in client.calls)
    assert not any("UPDATE relates_to SET" in statement for statement in client.calls)
    assert not any("UPDATE mentions SET" in statement for statement in client.calls)
    assert not any("DELETE FROM relates_to" in statement for statement in client.calls)
    assert not any("DELETE FROM mentions" in statement for statement in client.calls)


@pytest.mark.asyncio
async def test_graph_bootstrap_applies_migrations_without_full_rebuild() -> None:
    client = _RecordingSchemaClient(schema_version=2)

    await bootstrap_schema(client)  # type: ignore[arg-type]

    assert not any("DEFINE TABLE IF NOT EXISTS entity" in statement for statement in client.calls)
    assert not any("DEFINE TABLE OVERWRITE relates_to" in statement for statement in client.calls)
    assert any("idx_relates_source_created" in statement for statement in client.calls)
    assert any("idx_mentions_source_created" in statement for statement in client.calls)
    assert sum("UPDATE relates_to SET" in statement for statement in client.calls) == 11
    assert sum("UPDATE mentions SET" in statement for statement in client.calls) == 3
    for table in (*_DEAD_GRAPH_EDGES, *_DEAD_GRAPH_TABLES):
        assert any(f"REMOVE TABLE IF EXISTS {table}" in statement for statement in client.calls)
    assert not any("DELETE FROM relates_to" in statement for statement in client.calls)
    assert client.schema_version == GRAPH_SCHEMA_CURRENT_VERSION


@pytest.mark.asyncio
async def test_graph_bootstrap_applies_dead_graph_drop_without_full_rebuild() -> None:
    client = _RecordingSchemaClient(
        schema_version=3,
        missing_tables={*_DEAD_GRAPH_EDGES, *_DEAD_GRAPH_TABLES},
    )

    await bootstrap_schema(client)  # type: ignore[arg-type]

    assert not any("DEFINE TABLE IF NOT EXISTS entity" in statement for statement in client.calls)
    assert not any("DEFINE TABLE OVERWRITE relates_to" in statement for statement in client.calls)
    assert sum("UPDATE relates_to SET" in statement for statement in client.calls) == 10
    assert sum("UPDATE mentions SET" in statement for statement in client.calls) == 2
    for table in (*_DEAD_GRAPH_EDGES, *_DEAD_GRAPH_TABLES):
        assert any(f"REMOVE TABLE IF EXISTS {table}" in statement for statement in client.calls)
    assert client.schema_version == GRAPH_SCHEMA_CURRENT_VERSION


@pytest.mark.asyncio
@pytest.mark.parametrize("schema_version", [0, 3, 20])
async def test_graph_bootstrap_never_reads_dead_graph_tables(schema_version: int) -> None:
    # A 3.x server fails any read of a table v4 removed, and the client logs
    # every failed query as a warning, so bootstrap must not look at them.
    client = _RecordingSchemaClient(schema_version=schema_version)

    await bootstrap_schema(client)  # type: ignore[arg-type]

    for table in (*_DEAD_GRAPH_EDGES, *_DEAD_GRAPH_TABLES):
        assert not any(f"FROM {table}" in statement for statement in client.calls), (
            f"bootstrap read removed table {table}"
        )
    assert client.schema_version == GRAPH_SCHEMA_CURRENT_VERSION


@pytest.mark.asyncio
async def test_graph_bootstrap_force_rebuilds_when_current_schema_is_missing_relation() -> None:
    client = _RecordingSchemaClient(
        schema_version=GRAPH_SCHEMA_CURRENT_VERSION,
        missing_tables={"relates_to"},
    )

    await bootstrap_schema(client, force=True)  # type: ignore[arg-type]

    assert any("DEFINE TABLE IF NOT EXISTS entity" in statement for statement in client.calls)
    assert any("DEFINE TABLE OVERWRITE relates_to" in statement for statement in client.calls)


def test_graph_schema_version_table_is_schemafull() -> None:
    assert "DEFINE TABLE IF NOT EXISTS schema_version SCHEMAFULL;" in SCHEMA_VERSION_DEFINITIONS
    assert "DEFINE FIELD IF NOT EXISTS version ON schema_version TYPE int;" in (
        SCHEMA_VERSION_DEFINITIONS
    )
    assert "DEFINE FIELD IF NOT EXISTS migrations ON schema_version TYPE array<object>" in (
        SCHEMA_VERSION_DEFINITIONS
    )
    assert "DEFINE FIELD IF NOT EXISTS migrations.*.version ON schema_version TYPE int;" in (
        SCHEMA_VERSION_DEFINITIONS
    )
    assert "DEFINE FIELD IF NOT EXISTS migrations.*.name ON schema_version TYPE string;" in (
        SCHEMA_VERSION_DEFINITIONS
    )


@pytest.mark.asyncio
async def test_auth_bootstrap_continues_after_duplicate_unique_index() -> None:
    client = _RecordingSchemaClient("idx_users_uuid")

    await bootstrap_auth_schema(client)  # type: ignore[arg-type]

    assert any("idx_users_email" in statement for statement in client.calls)
    assert any(
        "DEFINE TABLE IF NOT EXISTS organizations" in statement for statement in client.calls
    )


@pytest.mark.asyncio
async def test_auth_bootstrap_allows_fresh_database_without_tables() -> None:
    client = _RecordingSchemaClient(missing_tables=set(AUTH_TABLES))

    await bootstrap_auth_schema(client)  # type: ignore[arg-type]

    assert client.schema_version == AUTH_SCHEMA_CURRENT_VERSION
    assert any(
        "DEFINE TABLE IF NOT EXISTS organization_members" in statement for statement in client.calls
    )


@pytest.mark.asyncio
async def test_content_bootstrap_continues_after_duplicate_unique_index() -> None:
    client = _RecordingSchemaClient("idx_raw_captures_uuid")
    client._url = "ws://127.0.0.1:8000/rpc"

    await bootstrap_content_schema(client)  # type: ignore[arg-type]

    assert any("idx_raw_captures_org" in statement for statement in client.calls)
    assert any(
        "DEFINE TABLE IF NOT EXISTS system_settings" in statement for statement in client.calls
    )


@pytest.mark.asyncio
async def test_content_bootstrap_allows_fresh_database_without_tables() -> None:
    client = _RecordingSchemaClient(missing_tables=set(CONTENT_TABLES))
    client._url = "ws://127.0.0.1:8000/rpc"

    await bootstrap_content_schema(client)  # type: ignore[arg-type]

    assert client.schema_version == CONTENT_SCHEMA_CURRENT_VERSION
    assert any(
        "DEFINE TABLE IF NOT EXISTS crawl_sources" in statement for statement in client.calls
    )


@pytest.mark.asyncio
async def test_auth_bootstrap_skips_schema_when_version_is_current() -> None:
    client = _RecordingSchemaClient(schema_version=AUTH_SCHEMA_CURRENT_VERSION)

    await bootstrap_auth_schema(client)  # type: ignore[arg-type]

    assert not any("DEFINE TABLE IF NOT EXISTS users" in statement for statement in client.calls)
    assert any("SELECT version FROM schema_version" in statement for statement in client.calls)


@pytest.mark.asyncio
async def test_auth_bootstrap_applies_legacy_index_cleanup_without_full_rebuild() -> None:
    client = _RecordingSchemaClient(schema_version=1)

    await bootstrap_auth_schema(client)  # type: ignore[arg-type]

    assert not any("DEFINE TABLE IF NOT EXISTS users" in statement for statement in client.calls)
    assert any(
        "DEFINE FIELD OVERWRITE token ON organization_invitations" in statement
        for statement in client.calls
    )
    assert any(
        "REMOVE INDEX IF EXISTS idx_organization_invitations_token" in statement
        for statement in client.calls
    )
    assert any(
        "REMOVE INDEX IF EXISTS idx_projects_org_slug" in statement for statement in client.calls
    )
    assert client.schema_version == AUTH_SCHEMA_CURRENT_VERSION


@pytest.mark.asyncio
async def test_auth_bootstrap_does_not_repeat_migrations_after_recording_version() -> None:
    client = _RecordingSchemaClient()

    await bootstrap_auth_schema(client)  # type: ignore[arg-type]
    first_call_count = len(client.calls)
    await bootstrap_auth_schema(client)  # type: ignore[arg-type]
    second_calls = client.calls[first_call_count:]

    assert client.schema_version == AUTH_SCHEMA_CURRENT_VERSION
    assert not any("DEFINE TABLE IF NOT EXISTS users" in statement for statement in second_calls)
    assert not any("REMOVE INDEX" in statement for statement in second_calls)


@pytest.mark.asyncio
async def test_content_bootstrap_skips_schema_when_version_is_current() -> None:
    client = _RecordingSchemaClient(schema_version=CONTENT_SCHEMA_CURRENT_VERSION)

    await bootstrap_content_schema(client)  # type: ignore[arg-type]

    assert not any(
        "DEFINE TABLE IF NOT EXISTS crawl_sources" in statement for statement in client.calls
    )
    assert any("SELECT version FROM schema_version" in statement for statement in client.calls)


@pytest.mark.asyncio
async def test_content_bootstrap_applies_ingestion_migration_from_v7() -> None:
    client = _RecordingSchemaClient(schema_version=7)

    await bootstrap_content_schema(client)  # type: ignore[arg-type]

    assert client.schema_version == CONTENT_SCHEMA_CURRENT_VERSION
    assert not any(
        "DEFINE TABLE IF NOT EXISTS crawl_sources" in statement for statement in client.calls
    )
    assert any(
        "DEFINE FIELD IF NOT EXISTS embedding ON raw_captures" in statement
        for statement in client.calls
    )
    assert any("idx_raw_captures_org_dedupe" in statement for statement in client.calls)
    assert any("idx_raw_captures_embedding" in statement for statement in client.calls)


@pytest.mark.asyncio
async def test_content_bootstrap_adds_artifacts_and_continuity_from_v62() -> None:
    client = _RecordingSchemaClient(schema_version=62)

    await bootstrap_content_schema(client)  # type: ignore[arg-type]

    assert client.schema_version == CONTENT_SCHEMA_CURRENT_VERSION
    migration = next(m for m in _content_schema_migrations(url="") if m.version == 63)
    for table in ("artifact_revisions", "continuity_subjects"):
        assert table in CONTENT_TABLES
        definition = f"DEFINE TABLE IF NOT EXISTS {table} SCHEMAFULL;"
        assert definition in CONTENT_SCHEMA_DEFINITIONS
        assert definition in migration.statements
        assert any(definition in statement for statement in client.calls)


@pytest.mark.asyncio
async def test_content_bootstrap_does_not_repeat_migrations_after_recording_version() -> None:
    client = _RecordingSchemaClient()

    await bootstrap_content_schema(client)  # type: ignore[arg-type]
    first_call_count = len(client.calls)
    await bootstrap_content_schema(client)  # type: ignore[arg-type]
    second_calls = client.calls[first_call_count:]

    assert client.schema_version == CONTENT_SCHEMA_CURRENT_VERSION
    assert not any(
        "DEFINE TABLE IF NOT EXISTS crawl_sources" in statement for statement in second_calls
    )


def _schemafull_define_pairing_gaps(text: str) -> list[str]:
    lines = text.splitlines()
    gaps: list[str] = []
    for index, line in enumerate(lines):
        match = re.match(r"^\s*DEFINE TABLE (?:IF NOT EXISTS|OVERWRITE) (\w+) SCHEMAFULL\b", line)
        if match is None:
            continue
        table = match.group(1)
        following = lines[index + 1].strip() if index + 1 < len(lines) else ""
        paired = re.fullmatch(
            rf"ALTER TABLE IF EXISTS {table}(?: TYPE RELATION [^;]+?)? SCHEMAFULL;"
            rf"|\{{content_schemafull_repair_statement\(['\"]{table}['\"]\)\}}",
            following,
        )
        if paired is None:
            gaps.append(f"{table} (line {index + 1})")
    return gaps


def _schema_source_texts() -> dict[str, str]:
    from sibyl_core.backends.surreal import auth_schema, content_schema, schema

    sources = {
        module.__name__: Path(str(module.__file__)).read_text(encoding="utf-8")
        for module in (content_schema, auth_schema, schema)
    }
    surql = Path(str(content_schema.__file__)).with_name("schemas") / "content" / "10_tables.surql"
    sources[surql.name] = surql.read_text(encoding="utf-8")
    return sources


def test_every_schemafull_define_is_paired_with_an_alter() -> None:
    """`DEFINE TABLE IF NOT EXISTS ... SCHEMAFULL` no-ops on an auto-created SCHEMALESS table.

    Without the paired ALTER the table stays SCHEMALESS forever, so any FLEXIBLE field in the
    same migration fails on every startup and blocks every later migration.
    """
    gaps = {
        name: found
        for name, text in _schema_source_texts().items()
        if (found := _schemafull_define_pairing_gaps(text))
    }

    assert not gaps, f"SCHEMAFULL DEFINE without paired ALTER: {gaps}"


def test_usage_signal_migration_pairs_define_with_alter() -> None:
    statements = split_statements(CONTENT_USAGE_SIGNAL_MIGRATION_DEFINITIONS)
    define_index = statements.index("DEFINE TABLE IF NOT EXISTS memory_usage_events SCHEMAFULL;")

    assert statements[define_index + 1] == "ALTER TABLE IF EXISTS memory_usage_events SCHEMAFULL;"
    flexible_index = next(
        index
        for index, statement in enumerate(statements)
        if "metadata ON memory_usage_events" in statement and "FLEXIBLE" in statement
    )
    assert define_index + 1 < flexible_index


def test_schemafull_repair_migrations_cover_every_table() -> None:
    repair = next(
        migration
        for migration in _content_schema_migrations(url="memory://")
        if migration.name == "content_schemafull_repair"
    )

    assert CONTENT_SCHEMA_CURRENT_VERSION >= 24
    assert repair.version == 24
    for table in CONTENT_TABLES:
        assert content_schemafull_repair_statement(table) in repair.statements

    auth_repair = next(
        migration
        for migration in AUTH_SCHEMA_MIGRATIONS
        if migration.name == "auth_schemafull_repair"
    )

    assert AUTH_SCHEMA_CURRENT_VERSION >= 6
    for table in AUTH_TABLES:
        assert f"ALTER TABLE IF EXISTS {table} SCHEMAFULL;" in auth_repair.statements


@pytest.mark.asyncio
async def test_usage_signal_migration_converts_auto_created_schemaless_table() -> None:
    """The exact scenario that deadlocked a live store.

    `memory_usage_events` is written by the usage service, which shipped ahead of the
    migration that defines it, so Surreal auto-created the table SCHEMALESS. The guarded
    DEFINE then no-ops and the table can never accept its FLEXIBLE metadata field.
    """
    db = AsyncSurreal("memory://")
    try:
        await db.use("schemafull_repair", "content")
        await pin_schema_compatibility_level(partial(ask, db), partial(ask, db))
        await ask(
            db,
            """
            CREATE memory_usage_events CONTENT {
                uuid: 'event-a',
                organization_id: 'org-a',
                session_key: 's',
                message_key: 'm',
                source_surface: 'recall',
                item_kind: 'raw_capture',
                item_id: 'item-a',
                signal_type: 'exposure',
                metadata: { nested: { depth: 2 } },
                event_at: d'2026-07-11T00:00:00Z',
                created_at: d'2026-07-11T00:00:00Z'
            };
            """,
        )
        before = await ask(db, "INFO FOR DB;")

        for statement in split_statements(CONTENT_USAGE_SIGNAL_MIGRATION_DEFINITIONS):
            if "memory_usage_events" not in statement:
                continue
            await ask(db, statement)

        after = await ask(db, "INFO FOR DB;")
        rows = await ask(db, "SELECT uuid, metadata FROM memory_usage_events;")
    finally:
        await db.close()

    assert "SCHEMALESS" in before["tables"]["memory_usage_events"]
    assert "SCHEMAFULL" in after["tables"]["memory_usage_events"]
    assert rows == [{"uuid": "event-a", "metadata": {"nested": {"depth": 2}}}]


@pytest.mark.asyncio
async def test_schemafull_repair_migration_converts_drifted_table() -> None:
    """Tables that drifted SCHEMALESS before the pairing shipped are healed by the sweep."""
    from sibyl_core.backends.surreal.content_schema import CONTENT_SCHEMAFULL_REPAIR_DEFINITIONS

    db = AsyncSurreal("memory://")
    try:
        await db.use("schemafull_sweep", "content")
        await ask(db, "CREATE entity CONTENT { uuid: 'entity-a', organization_id: 'org-a' };")
        before = await ask(db, "INFO FOR DB;")

        for statement in split_statements(CONTENT_SCHEMAFULL_REPAIR_DEFINITIONS):
            await ask(db, statement)

        after = await ask(db, "INFO FOR DB;")
        rows = await ask(db, "SELECT uuid FROM entity;")
    finally:
        await db.close()

    assert "SCHEMALESS" in before["tables"]["entity"]
    assert "SCHEMAFULL" in after["tables"]["entity"]
    assert rows == [{"uuid": "entity-a"}]


def test_relation_repair_alter_matches_the_relation_define() -> None:
    """The repair ALTER must promise exactly what the DEFINE promises.

    `ALTER TABLE ... SCHEMAFULL` alone fixes the schema mode but leaves an edge table
    RELATE auto-created as `TYPE ANY`, so the table would report itself repaired while
    its IN/OUT contract stayed absent.
    """
    schema = "\n".join(
        (
            CONTENT_SCHEMA_DEFINITIONS,
            CONTENT_LINEAGE_RELATION_MIGRATION_DEFINITIONS,
            CONTENT_EXTRACTED_INTO_RELATION_MIGRATION_DEFINITIONS,
        )
    )
    for table, clause in CONTENT_RELATION_SPECS.items():
        assert f"DEFINE TABLE IF NOT EXISTS {table} SCHEMAFULL {clause};" in schema
        assert content_schemafull_repair_statement(table) == (
            f"ALTER TABLE IF EXISTS {table} {clause} SCHEMAFULL;"
        )

    for table in CONTENT_TABLES:
        if table in CONTENT_RELATION_SPECS:
            continue
        assert content_schemafull_repair_statement(table) == (
            f"ALTER TABLE IF EXISTS {table} SCHEMAFULL;"
        )


@pytest.mark.asyncio
async def test_schemafull_repair_restores_relation_metadata_on_auto_created_edge() -> None:
    """RELATE auto-creates a missing edge table as TYPE ANY SCHEMALESS.

    A guarded DEFINE then no-ops against it forever, so the sweep is the only statement
    that can restore the relation contract on a store that already drifted.
    """
    from sibyl_core.backends.surreal.content_schema import CONTENT_SCHEMAFULL_REPAIR_DEFINITIONS

    db = AsyncSurreal("memory://")
    try:
        await db.use("relation_repair", "content")
        await ask(db, "CREATE raw_captures:one; CREATE source_imports:one;")
        await ask(db, "RELATE raw_captures:one->derived_from->source_imports:one SET uuid='e1';")
        before = await ask(db, "INFO FOR DB;")

        await ask(
            db,
            "DEFINE TABLE IF NOT EXISTS derived_from SCHEMAFULL "
            "TYPE RELATION IN raw_captures OUT source_imports ENFORCED;",
        )
        guarded = await ask(db, "INFO FOR DB;")

        for statement in split_statements(CONTENT_SCHEMAFULL_REPAIR_DEFINITIONS):
            await ask(db, statement)

        after = await ask(db, "INFO FOR DB;")
        rows = await ask(db, "SELECT uuid FROM derived_from;")
    finally:
        await db.close()

    assert "TYPE ANY SCHEMALESS" in before["tables"]["derived_from"]
    assert "TYPE ANY" in guarded["tables"]["derived_from"]
    assert (
        "TYPE RELATION IN raw_captures OUT source_imports ENFORCED"
        in (after["tables"]["derived_from"])
    )
    assert "SCHEMAFULL" in after["tables"]["derived_from"]
    assert rows == [{"uuid": "e1"}]


@pytest.mark.asyncio
async def test_auth_replay_identity_survives_bootstrap_and_distinguishes_database() -> None:
    db = AsyncSurreal("memory://")
    try:
        await db.use("identity_test", "first")
        await ask(db, AUTH_REPLAY_IDENTITY_MIGRATION_DEFINITIONS)
        first = await ask(db, "SELECT instance_id FROM server_identity:singleton;")
        assert UUID(first[0]["instance_id"])
        await ask(db, AUTH_REPLAY_IDENTITY_MIGRATION_DEFINITIONS)
        assert await ask(db, "SELECT instance_id FROM server_identity:singleton;") == first
        # Competing startup initializers must never replace an existing identity.
        insert = split_statements(AUTH_REPLAY_IDENTITY_MIGRATION_DEFINITIONS)[-1]
        await asyncio.gather(*(_execute_auth_schema_query(db.query, insert) for _ in range(8)))
        assert await ask(db, "SELECT instance_id FROM server_identity:singleton;") == first
        await db.use("identity_test", "replacement")
        statements = split_statements(AUTH_REPLAY_IDENTITY_MIGRATION_DEFINITIONS)
        for statement in statements[:-1]:
            await ask(db, statement)
        await asyncio.gather(*(_execute_auth_schema_query(db.query, insert) for _ in range(8)))
        replacement = await ask(db, "SELECT instance_id FROM server_identity:singleton;")
        assert replacement != first
    finally:
        await db.close()


def test_entity_vector_space_completion_index_is_versioned() -> None:
    from sibyl_core.backends.surreal.schema import ENTITY_VECTOR_SPACE_INDEX_DEFINITIONS

    migration = next(
        item for item in GRAPH_SCHEMA_MIGRATIONS if item.name == "entity_vector_space_index"
    )
    assert migration.version == 34
    assert migration.statements == tuple(split_statements(ENTITY_VECTOR_SPACE_INDEX_DEFINITIONS))
    assert ENTITY_VECTOR_SPACE_INDEX_DEFINITIONS in NODE_DEFINITIONS
    assert "FIELDS attributes.embedding_metadata.provider" in migration.statements[0]
    assert "attributes.embedding_metadata.model" in migration.statements[0]
    assert "attributes.embedding_metadata.dimensions, group_id" in migration.statements[0]


def test_entity_typed_vector_space_completion_index_is_versioned() -> None:
    from sibyl_core.backends.surreal.schema import ENTITY_TYPED_VECTOR_SPACE_INDEX_DEFINITIONS

    migration = next(
        item for item in GRAPH_SCHEMA_MIGRATIONS if item.name == "entity_typed_vector_space_index"
    )
    assert migration.version == 35
    assert migration.statements == tuple(
        split_statements(ENTITY_TYPED_VECTOR_SPACE_INDEX_DEFINITIONS)
    )
    assert ENTITY_TYPED_VECTOR_SPACE_INDEX_DEFINITIONS in NODE_DEFINITIONS
    assert "FIELDS entity_type, attributes.embedding_metadata.provider" in migration.statements[0]
    assert "attributes.embedding_metadata.model" in migration.statements[0]
    assert "attributes.embedding_metadata.dimensions, group_id" in migration.statements[0]
