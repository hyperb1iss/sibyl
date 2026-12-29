"""SurrealDB schema bootstrap for Sibyl's knowledge graph."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, cast

import structlog

from sibyl_core.backends.surreal.index_engine import (
    INDEX_ENGINE_FIELD,
    index_engine_current,
    index_engine_of,
    index_readiness_step,
    settle_database_indexes,
)
from sibyl_core.backends.surreal.schema_archive_phases import (
    ARCHIVE_PHASE_STATEMENTS,
    ARCHIVE_PHASE_TABLES,
)
from sibyl_core.backends.surreal.schema_derivations import (
    DERIVATION_DEFINITIONS,
    migrate_derivation_target_index,
)
from sibyl_core.backends.surreal.schema_embedding_states import (
    EMBEDDING_STATE_DEFINITIONS,
    EMBEDDING_STATES_TABLE,
    REOPEN_EMBEDDING_STATES,
    snapshot_graph_embedding_evidence,
)
from sibyl_core.backends.surreal.schema_helpers import (
    execute_schema_statement,
    execute_schema_statements,
    split_statements,
)
from sibyl_core.backends.surreal.schema_index_recovery import ensure_owned_concurrent_index
from sibyl_core.backends.surreal.schema_invariants import fetch_table_definitions
from sibyl_core.backends.surreal.schema_lifecycle_repair import (
    LIFECYCLE_REPAIR_FIELDS,
    migrate_lifecycle_repair,
)
from sibyl_core.backends.surreal.schema_operational_omission import (
    CLEAR_OMISSION_EVENT,
    OPERATIONAL_OMISSION_STATEMENTS,
)
from sibyl_core.backends.surreal.schema_operational_relationships import (
    OPERATIONAL_RELATIONSHIP_DEFINITIONS,
)
from sibyl_core.backends.surreal.schema_ownership import (
    SchemaOwnership,
    try_acquire_schema_ownership,
)
from sibyl_core.backends.surreal.schema_source_integrity import (
    installed_source_events,
    migrate_graph_source_integrity,
    prepare_source_integrity_upgrade,
    source_derivation_event,
)
from sibyl_core.backends.surreal.schema_source_states import (
    SOURCE_STATE_DEFINITIONS,
    migrate_graph_source_states,
    retire_source_states,
    source_state_event,
)
from sibyl_core.backends.surreal.schema_source_witness import SOURCE_STATE_WITNESS_DEFINITION
from sibyl_core.backends.surreal.schema_version import (
    GRAPH_SCHEMA_CURRENT_VERSION,
    GRAPH_SCHEMA_NAME,
    SCHEMA_VERSION_TABLE,
    ConcurrentIndexDefinition,
    SchemaMigration,
    _validate_identifier,
    apply_schema_migrations,
    ensure_schema_version_table,
    get_schema_embedding_dimension,
    get_schema_embedding_rebuild_dimension,
    get_schema_version,
    pin_schema_compatibility_level,
    record_schema_version,
    schema_version_record_query,
)
from sibyl_core.backends.surreal.schema_work_item_columns import (
    canonicalize_entity_work_item_columns,
)
from sibyl_core.backends.surreal.url_schemes import is_embedded_surreal_url
from sibyl_core.config import core_config
from sibyl_core.memory_pipeline.observations import SourceKind
from sibyl_core.models.entities import EntityType

if TYPE_CHECKING:
    from typing import Any

    from sibyl_core.backends.surreal.protocols import SchemaDriver

logger = structlog.get_logger()


def _object_mapping(value: object) -> Mapping[object, object] | None:
    if not isinstance(value, Mapping):
        return None
    return cast(Mapping[object, object], value)


def _index_names_from_info(value: object) -> list[str]:
    info_map = _object_mapping(value)
    if info_map is None:
        return []
    indexes = _object_mapping(info_map.get("indexes"))
    if indexes is None:
        return []
    return [str(index_name) for index_name in indexes]


# Graph node embeddings are configured separately from the OpenAI chunk embedder.
# Default is 1024-dim; override via SIBYL_GRAPH_EMBEDDING_DIMENSIONS.
EMBEDDING_DIM = core_config.graph_embedding_dimensions
HNSW_EFC = core_config.graph_hnsw_efc
HNSW_M = core_config.graph_hnsw_m
_GRAPH_ENTITY_TYPE_VALUES = tuple(entity_type.value for entity_type in EntityType)


def _surql_string_array(values: tuple[str, ...]) -> str:
    return "[" + ", ".join(f"'{value}'" for value in values) + "]"


ANALYZER_DEFINITIONS = """
DEFINE ANALYZER IF NOT EXISTS name_analyzer
    TOKENIZERS blank, class
    FILTERS lowercase, ascii, snowball(english);

DEFINE ANALYZER IF NOT EXISTS content_analyzer
    TOKENIZERS blank, class
    FILTERS lowercase, ascii, snowball(english);
"""


ENTITY_VECTOR_SPACE_INDEX_DEFINITIONS = """
DEFINE INDEX IF NOT EXISTS idx_entity_vector_space ON entity
    FIELDS attributes.embedding_metadata.provider, attributes.embedding_metadata.model,
        attributes.embedding_metadata.dimensions, group_id;
"""


ENTITY_TYPED_VECTOR_SPACE_INDEX_DEFINITIONS = """
DEFINE INDEX IF NOT EXISTS idx_entity_typed_vector_space ON entity
    FIELDS entity_type, attributes.embedding_metadata.provider,
        attributes.embedding_metadata.model, attributes.embedding_metadata.dimensions, group_id;
"""

NODE_DEFINITIONS = f"""
DEFINE TABLE IF NOT EXISTS entity SCHEMAFULL;
ALTER TABLE IF EXISTS entity SCHEMAFULL;
DEFINE FIELD IF NOT EXISTS uuid ON entity TYPE string;
DEFINE FIELD IF NOT EXISTS name ON entity TYPE string;
DEFINE FIELD IF NOT EXISTS entity_type ON entity TYPE string;
DEFINE FIELD IF NOT EXISTS summary ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS description ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS content ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS labels ON entity TYPE array<string> DEFAULT [];
DEFINE FIELD IF NOT EXISTS attributes ON entity TYPE object FLEXIBLE DEFAULT {{}};
DEFINE FIELD IF NOT EXISTS group_id ON entity TYPE string;
DEFINE FIELD IF NOT EXISTS created_at ON entity TYPE datetime DEFAULT time::now();
DEFINE FIELD IF NOT EXISTS updated_at ON entity TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS created_by ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS modified_by ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS revision ON entity TYPE option<int> DEFAULT 1;
DEFINE FIELD IF NOT EXISTS last_recalled_at ON entity TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS last_used_at ON entity TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS retrieval_count ON entity TYPE option<int> DEFAULT 0;
DEFINE FIELD IF NOT EXISTS citation_count ON entity TYPE option<int> DEFAULT 0;
DEFINE FIELD IF NOT EXISTS misled_count ON entity TYPE option<int> DEFAULT 0;
DEFINE FIELD IF NOT EXISTS project_id ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS epic_id ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS parent_task_id ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS task_id ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS status ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS priority ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS complexity ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS feature ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS tags ON entity TYPE option<array<string>>;
DEFINE FIELD IF NOT EXISTS memory_scope ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS retrieval_keys ON entity TYPE option<array<string>>;
DEFINE FIELD IF NOT EXISTS retrieval_keys_normalized ON entity TYPE option<array<string>>;
DEFINE FIELD IF NOT EXISTS name_embedding ON entity TYPE option<array<float, {EMBEDDING_DIM}>>;

DEFINE INDEX IF NOT EXISTS idx_entity_uuid ON entity FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_entity_raw_sources ON entity FIELDS attributes.raw_source_ids.*;
DEFINE INDEX IF NOT EXISTS idx_entity_raw_memory ON entity FIELDS attributes.raw_memory_id;
DEFINE INDEX IF NOT EXISTS idx_entity_review_capture ON entity FIELDS attributes.review_capture_id;
DEFINE INDEX IF NOT EXISTS idx_entity_projection_parent ON entity FIELDS attributes.parent_entity_id;
DEFINE INDEX IF NOT EXISTS idx_entity_projection_source ON entity FIELDS attributes.source_entity_id;
DEFINE INDEX IF NOT EXISTS idx_entity_type ON entity FIELDS entity_type;
DEFINE INDEX IF NOT EXISTS idx_entity_labels ON entity FIELDS labels.*;
DEFINE INDEX IF NOT EXISTS idx_entity_project ON entity FIELDS project_id;
DEFINE INDEX IF NOT EXISTS idx_entity_parent_task ON entity FIELDS parent_task_id;
DEFINE INDEX IF NOT EXISTS idx_entity_task ON entity FIELDS task_id;
DEFINE INDEX IF NOT EXISTS idx_entity_status ON entity FIELDS status;
DEFINE INDEX IF NOT EXISTS idx_entity_memory_scope ON entity FIELDS memory_scope;
DEFINE INDEX IF NOT EXISTS idx_entity_retrieval_keys ON entity FIELDS retrieval_keys_normalized.*;
DEFINE INDEX IF NOT EXISTS idx_entity_priority ON entity FIELDS priority;
DEFINE INDEX IF NOT EXISTS idx_entity_updated ON entity FIELDS updated_at, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_entity_last_recalled ON entity FIELDS last_recalled_at, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_entity_last_used ON entity FIELDS last_used_at, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_entity_type_updated ON entity FIELDS entity_type, updated_at, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_entity_type_project_updated ON entity FIELDS entity_type, project_id, updated_at, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_entity_type_parent_task_updated ON entity FIELDS entity_type, parent_task_id, updated_at, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_entity_type_status_updated ON entity FIELDS entity_type, status, updated_at, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_entity_type_project_status ON entity FIELDS entity_type, project_id, status;
DEFINE INDEX IF NOT EXISTS idx_entity_name_ft ON entity FIELDS name FULLTEXT ANALYZER name_analyzer BM25;
DEFINE INDEX IF NOT EXISTS idx_entity_summary_ft ON entity FIELDS summary FULLTEXT ANALYZER content_analyzer BM25;
REMOVE INDEX IF EXISTS idx_entity_description_ft ON TABLE entity;
REMOVE INDEX IF EXISTS idx_entity_content_ft ON TABLE entity;
UPDATE entity SET
    description = description ?? attributes.description,
    content = content ?? attributes.content
WHERE description = NONE OR content = NONE;

DEFINE INDEX IF NOT EXISTS idx_entity_description_text_ft ON entity FIELDS description FULLTEXT ANALYZER content_analyzer BM25;
DEFINE INDEX IF NOT EXISTS idx_entity_content_text_ft ON entity FIELDS content FULLTEXT ANALYZER content_analyzer BM25;
DEFINE INDEX IF NOT EXISTS idx_entity_embedding ON entity FIELDS name_embedding
    HNSW DIMENSION {EMBEDDING_DIM} DIST COSINE TYPE F32 EFC {HNSW_EFC} M {HNSW_M};

{ENTITY_VECTOR_SPACE_INDEX_DEFINITIONS}
{ENTITY_TYPED_VECTOR_SPACE_INDEX_DEFINITIONS}

DEFINE TABLE IF NOT EXISTS episode SCHEMAFULL;
ALTER TABLE IF EXISTS episode SCHEMAFULL;
DEFINE FIELD IF NOT EXISTS uuid ON episode TYPE string;
DEFINE FIELD IF NOT EXISTS name ON episode TYPE string;
DEFINE FIELD IF NOT EXISTS source ON episode TYPE string;
DEFINE FIELD IF NOT EXISTS source_description ON episode TYPE option<string>;
DEFINE FIELD IF NOT EXISTS content ON episode TYPE string;
DEFINE FIELD IF NOT EXISTS labels ON episode TYPE array<string> DEFAULT [];
DEFINE FIELD IF NOT EXISTS group_id ON episode TYPE string;
DEFINE FIELD IF NOT EXISTS created_at ON episode TYPE datetime DEFAULT time::now();
DEFINE FIELD IF NOT EXISTS valid_at ON episode TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS entity_edges ON episode TYPE array<string> DEFAULT [];
DEFINE FIELD IF NOT EXISTS project_id ON episode TYPE option<string>;

DEFINE INDEX IF NOT EXISTS idx_episode_uuid ON episode FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_episode_created ON episode FIELDS created_at;
DEFINE INDEX IF NOT EXISTS idx_episode_content_ft ON episode FIELDS content FULLTEXT ANALYZER content_analyzer BM25;
"""


RELATION_EDGE_CLEANUP_DEFINITIONS = """
DELETE FROM relates_to
WHERE in NOT IN (SELECT VALUE id FROM entity)
   OR out NOT IN (SELECT VALUE id FROM entity);

UPDATE relates_to SET
    episodes = episodes ?? [],
    attributes = attributes ?? {}
WHERE episodes = NONE OR attributes = NONE;

DELETE FROM mentions
WHERE in NOT IN (SELECT VALUE id FROM episode)
   OR out NOT IN (SELECT VALUE id FROM entity);
"""


EDGE_DEFINITIONS = f"""
DEFINE TABLE OVERWRITE relates_to SCHEMAFULL TYPE RELATION IN entity OUT entity ENFORCED;
ALTER TABLE IF EXISTS relates_to SCHEMAFULL;
DEFINE FIELD IF NOT EXISTS uuid ON relates_to TYPE string;
DEFINE FIELD IF NOT EXISTS name ON relates_to TYPE string;
DEFINE FIELD IF NOT EXISTS fact ON relates_to TYPE string;
DEFINE FIELD IF NOT EXISTS fact_embedding ON relates_to TYPE option<array<float, {EMBEDDING_DIM}>>;
DEFINE FIELD IF NOT EXISTS group_id ON relates_to TYPE string;
DEFINE FIELD IF NOT EXISTS source_id ON relates_to TYPE option<string>;
DEFINE FIELD IF NOT EXISTS target_id ON relates_to TYPE option<string>;
DEFINE FIELD IF NOT EXISTS episodes ON relates_to TYPE array<string> DEFAULT [];
DEFINE FIELD IF NOT EXISTS attributes ON relates_to TYPE object FLEXIBLE DEFAULT {{}};
DEFINE FIELD IF NOT EXISTS created_at ON relates_to TYPE datetime DEFAULT time::now();
DEFINE FIELD IF NOT EXISTS expired_at ON relates_to TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS valid_at ON relates_to TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS invalid_at ON relates_to TYPE option<datetime>;

DEFINE INDEX IF NOT EXISTS idx_relates_uuid ON relates_to FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_relates_source ON relates_to FIELDS source_id;
DEFINE INDEX IF NOT EXISTS idx_relates_target ON relates_to FIELDS target_id;
DEFINE INDEX IF NOT EXISTS idx_relates_name_source ON relates_to FIELDS name, source_id;
DEFINE INDEX IF NOT EXISTS idx_relates_name_target ON relates_to FIELDS name, target_id;
DEFINE INDEX IF NOT EXISTS idx_relates_source_target_name ON relates_to FIELDS source_id, target_id, name;
DEFINE INDEX IF NOT EXISTS idx_relates_source_created ON relates_to FIELDS source_id, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_relates_target_created ON relates_to FIELDS target_id, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_relates_created ON relates_to FIELDS created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_relates_fact_ft ON relates_to FIELDS fact FULLTEXT ANALYZER content_analyzer BM25;
DEFINE INDEX IF NOT EXISTS idx_relates_fact_embedding ON relates_to FIELDS fact_embedding
    HNSW DIMENSION {EMBEDDING_DIM} DIST COSINE TYPE F32 EFC {HNSW_EFC} M {HNSW_M};

DEFINE TABLE OVERWRITE mentions SCHEMAFULL TYPE RELATION IN episode OUT entity ENFORCED;
ALTER TABLE IF EXISTS mentions SCHEMAFULL;
DEFINE FIELD IF NOT EXISTS uuid ON mentions TYPE string;
DEFINE FIELD IF NOT EXISTS group_id ON mentions TYPE string;
DEFINE FIELD IF NOT EXISTS source_id ON mentions TYPE option<string>;
DEFINE FIELD IF NOT EXISTS target_id ON mentions TYPE option<string>;
DEFINE FIELD IF NOT EXISTS created_at ON mentions TYPE datetime DEFAULT time::now();

DEFINE INDEX IF NOT EXISTS idx_mentions_uuid ON mentions FIELDS uuid UNIQUE;
DEFINE INDEX IF NOT EXISTS idx_mentions_source ON mentions FIELDS source_id;
DEFINE INDEX IF NOT EXISTS idx_mentions_target ON mentions FIELDS target_id;
DEFINE INDEX IF NOT EXISTS idx_mentions_source_created ON mentions FIELDS source_id, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_mentions_target_created ON mentions FIELDS target_id, created_at, uuid;
"""


ENTITY_DENORMALIZATION_MAINTENANCE_DEFINITIONS = """
UPDATE entity SET
    description = description ?? attributes.description,
    content = content ?? attributes.content
WHERE description = NONE OR content = NONE;
"""


RELATION_ENDPOINT_SCHEMA_DEFINITIONS = """
DEFINE FIELD IF NOT EXISTS source_id ON mentions TYPE option<string>;
DEFINE FIELD IF NOT EXISTS target_id ON mentions TYPE option<string>;

DEFINE INDEX IF NOT EXISTS idx_relates_source_created ON relates_to FIELDS source_id, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_relates_target_created ON relates_to FIELDS target_id, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_mentions_source ON mentions FIELDS source_id;
DEFINE INDEX IF NOT EXISTS idx_mentions_target ON mentions FIELDS target_id;
DEFINE INDEX IF NOT EXISTS idx_mentions_source_created ON mentions FIELDS source_id, created_at, uuid;
DEFINE INDEX IF NOT EXISTS idx_mentions_target_created ON mentions FIELDS target_id, created_at, uuid;
"""


RELATION_ENDPOINT_BACKFILL_DEFINITIONS = """
UPDATE relates_to SET
    source_id = in.uuid,
    target_id = out.uuid
WHERE source_id = NONE
    OR target_id = NONE
    OR source_id != in.uuid
    OR target_id != out.uuid;

UPDATE mentions SET
    source_id = in.uuid,
    target_id = out.uuid
WHERE source_id = NONE
    OR target_id = NONE
    OR source_id != in.uuid
    OR target_id != out.uuid;
"""


RELATION_CREATED_AT_CURSOR_MIGRATION_DEFINITIONS = """
DEFINE FIELD OVERWRITE created_at ON relates_to TYPE option<datetime>;
UPDATE (
    SELECT VALUE id
    FROM relates_to
    WHERE type::is::string(created_at)
        AND string::is::datetime(created_at)
) SET created_at = type::datetime(created_at);
UPDATE relates_to SET created_at = time::now()
    WHERE created_at = NONE
        OR !type::is::datetime(created_at);
DEFINE FIELD OVERWRITE created_at ON relates_to TYPE datetime DEFAULT time::now();

DEFINE FIELD OVERWRITE created_at ON mentions TYPE option<datetime>;
UPDATE (
    SELECT VALUE id
    FROM mentions
    WHERE type::is::string(created_at)
        AND string::is::datetime(created_at)
) SET created_at = type::datetime(created_at);
UPDATE mentions SET created_at = time::now()
    WHERE created_at = NONE
        OR !type::is::datetime(created_at);
DEFINE FIELD OVERWRITE created_at ON mentions TYPE datetime DEFAULT time::now();
"""


ENTITY_UPDATED_AT_DATETIME_FIELD_REPAIR_DEFINITIONS = """
DEFINE FIELD OVERWRITE updated_at ON entity TYPE option<datetime>;
UPDATE (
    SELECT VALUE id
    FROM entity
    WHERE type::is::string(updated_at)
        AND string::is::datetime(updated_at)
) SET updated_at = type::datetime(updated_at);
UPDATE entity SET updated_at = NONE
    WHERE updated_at != NONE
        AND !type::is::datetime(updated_at);
"""


ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS = f"""
DEFINE FIELD IF NOT EXISTS parent_task_id ON entity TYPE option<string>;
{ENTITY_UPDATED_AT_DATETIME_FIELD_REPAIR_DEFINITIONS}
DEFINE INDEX OVERWRITE idx_entity_group_updated
    ON entity FIELDS group_id, updated_at, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_entity_group_type_updated
    ON entity FIELDS group_id, entity_type, updated_at, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_entity_group_type_project_updated
    ON entity FIELDS group_id, entity_type, project_id, updated_at, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_entity_group_type_epic_updated
    ON entity FIELDS group_id, entity_type, epic_id, updated_at, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_entity_group_type_parent_task_updated
    ON entity FIELDS group_id, entity_type, parent_task_id, updated_at, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_entity_group_type_status_updated
    ON entity FIELDS group_id, entity_type, status, updated_at, created_at, uuid CONCURRENTLY;
"""


PARENT_TASK_CANONICALIZATION_DEFINITIONS = """
DEFINE FIELD IF NOT EXISTS parent_task_id ON entity TYPE option<string>;

UPDATE entity SET parent_task_id = epic_id
WHERE entity_type = 'task'
    AND (parent_task_id = NONE OR parent_task_id = '')
    AND epic_id != NONE
    AND epic_id != '';

UPDATE entity SET parent_task_id = attributes.parent_task_id
WHERE entity_type = 'task'
    AND (parent_task_id = NONE OR parent_task_id = '')
    AND attributes.parent_task_id != NONE
    AND attributes.parent_task_id != '';

UPDATE entity SET parent_task_id = attributes.epic_id
WHERE entity_type = 'task'
    AND (parent_task_id = NONE OR parent_task_id = '')
    AND attributes.epic_id != NONE
    AND attributes.epic_id != '';
"""


# Work-item listings filter on these columns with exact predicates so the
# planner can use the (entity_type, project_id, ...) compound indexes; the
# former "column or missing" branches walked every row of the type. Rows
# written before the columns existed may still carry the value only in
# attributes, so promote it once, the way parent_task_id was at version 7.
ENTITY_WORK_ITEM_COLUMN_CANONICALIZATION_DEFINITIONS = "\n".join(
    f"""
UPDATE entity SET {column} = attributes.{column}
WHERE ({column} = NONE OR {column} = '')
    AND type::is::string(attributes.{column})
    AND attributes.{column} != '';
"""
    for column in ("project_id", "epic_id", "status", "priority", "complexity", "feature")
)


# Exact-name search (`name = $name`) had no index and scanned the whole
# entity table on every /api/search that lacked an exact fulltext hit.
ENTITY_NAME_INDEX_DEFINITIONS = """
DEFINE INDEX IF NOT EXISTS idx_entity_name ON entity FIELDS name;
"""


GRAPH_INDEX_PRUNE_DEFINITIONS = """
REMOVE INDEX IF EXISTS idx_entity_group ON TABLE entity;
REMOVE INDEX IF EXISTS idx_entity_epic ON TABLE entity;
REMOVE INDEX IF EXISTS idx_entity_group_updated ON TABLE entity;
REMOVE INDEX IF EXISTS idx_entity_group_type_updated ON TABLE entity;
REMOVE INDEX IF EXISTS idx_entity_group_type_project_updated ON TABLE entity;
REMOVE INDEX IF EXISTS idx_entity_group_type_epic_updated ON TABLE entity;
REMOVE INDEX IF EXISTS idx_entity_group_type_parent_task_updated ON TABLE entity;
REMOVE INDEX IF EXISTS idx_entity_group_type_status_updated ON TABLE entity;
REMOVE INDEX IF EXISTS idx_entity_group_type_epic_status ON TABLE entity;
REMOVE INDEX IF EXISTS idx_entity_group_type_project_status ON TABLE entity;
REMOVE INDEX IF EXISTS idx_episode_group ON TABLE episode;
REMOVE INDEX IF EXISTS idx_relates_group ON TABLE relates_to;
REMOVE INDEX IF EXISTS idx_relates_group_source ON TABLE relates_to;
REMOVE INDEX IF EXISTS idx_relates_group_target ON TABLE relates_to;
REMOVE INDEX IF EXISTS idx_relates_group_name_source ON TABLE relates_to;
REMOVE INDEX IF EXISTS idx_relates_group_name_target ON TABLE relates_to;
REMOVE INDEX IF EXISTS idx_relates_group_source_target_name ON TABLE relates_to;
REMOVE INDEX IF EXISTS idx_relates_group_source_created ON TABLE relates_to;
REMOVE INDEX IF EXISTS idx_relates_group_target_created ON TABLE relates_to;
REMOVE INDEX IF EXISTS idx_relates_group_created ON TABLE relates_to;
REMOVE INDEX IF EXISTS idx_mentions_group ON TABLE mentions;
REMOVE INDEX IF EXISTS idx_mentions_group_source ON TABLE mentions;
REMOVE INDEX IF EXISTS idx_mentions_group_target ON TABLE mentions;
REMOVE INDEX IF EXISTS idx_mentions_group_source_created ON TABLE mentions;
REMOVE INDEX IF EXISTS idx_mentions_group_target_created ON TABLE mentions;

DEFINE INDEX OVERWRITE idx_entity_updated
    ON entity FIELDS updated_at, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_entity_type_updated
    ON entity FIELDS entity_type, updated_at, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_entity_type_project_updated
    ON entity FIELDS entity_type, project_id, updated_at, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_entity_type_parent_task_updated
    ON entity FIELDS entity_type, parent_task_id, updated_at, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_entity_type_status_updated
    ON entity FIELDS entity_type, status, updated_at, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_entity_type_project_status
    ON entity FIELDS entity_type, project_id, status CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_relates_source
    ON relates_to FIELDS source_id CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_relates_target
    ON relates_to FIELDS target_id CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_relates_name_source
    ON relates_to FIELDS name, source_id CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_relates_name_target
    ON relates_to FIELDS name, target_id CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_relates_source_target_name
    ON relates_to FIELDS source_id, target_id, name CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_relates_source_created
    ON relates_to FIELDS source_id, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_relates_target_created
    ON relates_to FIELDS target_id, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_relates_created
    ON relates_to FIELDS created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_mentions_source
    ON mentions FIELDS source_id CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_mentions_target
    ON mentions FIELDS target_id CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_mentions_source_created
    ON mentions FIELDS source_id, created_at, uuid CONCURRENTLY;
DEFINE INDEX OVERWRITE idx_mentions_target_created
    ON mentions FIELDS target_id, created_at, uuid CONCURRENTLY;
"""


GRAPH_ENUM_ASSERTION_DEFINITIONS = f"""
DEFINE FIELD OVERWRITE entity_type ON entity TYPE string
    ASSERT $value IN {_surql_string_array(_GRAPH_ENTITY_TYPE_VALUES)};
"""


ENTITY_ACTOR_ATTRIBUTION_DEFINITIONS = """
DEFINE FIELD IF NOT EXISTS created_by ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS modified_by ON entity TYPE option<string>;
UPDATE entity SET created_by = attributes.created_by
WHERE created_by = NONE
    AND attributes.created_by != NONE
    AND type::is::string(attributes.created_by)
    AND attributes.created_by != '';
UPDATE entity SET modified_by = attributes.modified_by
WHERE modified_by = NONE
    AND attributes.modified_by != NONE
    AND type::is::string(attributes.modified_by)
    AND attributes.modified_by != '';
"""

# Pending migrations may leave these optional; the terminal repair restores strict ints.
ENTITY_REQUIRED_FIELD_OPTIONAL_DEFINITIONS = """
DEFINE FIELD OVERWRITE revision ON entity TYPE option<int> DEFAULT 1;
DEFINE FIELD OVERWRITE retrieval_count ON entity TYPE option<int> DEFAULT 0;
DEFINE FIELD OVERWRITE citation_count ON entity TYPE option<int> DEFAULT 0;
DEFINE FIELD OVERWRITE misled_count ON entity TYPE option<int> DEFAULT 0;
"""

ENTITY_USAGE_SIGNAL_DEFINITIONS = f"""
{ENTITY_REQUIRED_FIELD_OPTIONAL_DEFINITIONS}
DEFINE FIELD IF NOT EXISTS last_recalled_at ON entity TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS last_used_at ON entity TYPE option<datetime>;
UPDATE entity SET
    retrieval_count = retrieval_count ?? attributes.retrieval_count ?? 0,
    citation_count = citation_count ?? attributes.citation_count ?? 0
WHERE retrieval_count = NONE OR citation_count = NONE;
DEFINE FIELD OVERWRITE retrieval_count ON entity TYPE int DEFAULT 0;
DEFINE FIELD OVERWRITE citation_count ON entity TYPE int DEFAULT 0;
DEFINE INDEX IF NOT EXISTS idx_entity_last_recalled
    ON entity FIELDS last_recalled_at, created_at, uuid CONCURRENTLY;
DEFINE INDEX IF NOT EXISTS idx_entity_last_used
    ON entity FIELDS last_used_at, created_at, uuid CONCURRENTLY;
UPDATE entity SET last_recalled_at = attributes.last_recalled_at
WHERE last_recalled_at = NONE
    AND attributes.last_recalled_at != NONE;
UPDATE entity SET last_used_at = attributes.last_used_at
WHERE last_used_at = NONE
    AND attributes.last_used_at != NONE;
UPDATE entity SET retrieval_count = attributes.retrieval_count ?? 0
WHERE retrieval_count = 0
    AND attributes.retrieval_count != NONE;
UPDATE entity SET citation_count = attributes.citation_count ?? 0
WHERE citation_count = 0
    AND attributes.citation_count != NONE;
"""

MEMORY_QUALITY_METADATA_MIGRATION_DEFINITIONS = """
UPDATE entity SET attributes.importance = attributes.retention_importance
WHERE attributes.importance = NONE
    AND type::is::number(attributes.retention_importance);
UPDATE entity SET attributes.importance = attributes.memory_importance
WHERE attributes.importance = NONE
    AND type::is::number(attributes.memory_importance);
UPDATE entity SET attributes.confidence = attributes.promotion_confidence
WHERE attributes.confidence = NONE
    AND type::is::number(attributes.promotion_confidence);
UPDATE entity SET attributes.confidence = attributes.reflection_confidence
WHERE attributes.confidence = NONE
    AND type::is::number(attributes.reflection_confidence);
UPDATE entity SET attributes.confidence = attributes.projection_confidence
WHERE attributes.confidence = NONE
    AND type::is::number(attributes.projection_confidence);
UPDATE entity SET attributes.confidence = attributes.share_confidence
WHERE attributes.confidence = NONE
    AND type::is::number(attributes.share_confidence);
UPDATE entity SET
    attributes.retention_importance = attributes.importance,
    attributes.memory_importance = attributes.importance
WHERE type::is::number(attributes.importance);
UPDATE entity SET
    attributes.promotion_confidence = attributes.confidence,
    attributes.reflection_confidence = attributes.confidence,
    attributes.projection_confidence = attributes.confidence,
    attributes.share_confidence = attributes.confidence
WHERE type::is::number(attributes.confidence);
UPDATE relates_to SET attributes.importance = attributes.retention_importance
WHERE attributes.importance = NONE
    AND type::is::number(attributes.retention_importance);
UPDATE relates_to SET attributes.importance = attributes.memory_importance
WHERE attributes.importance = NONE
    AND type::is::number(attributes.memory_importance);
UPDATE relates_to SET attributes.confidence = attributes.promotion_confidence
WHERE attributes.confidence = NONE
    AND type::is::number(attributes.promotion_confidence);
UPDATE relates_to SET attributes.confidence = attributes.reflection_confidence
WHERE attributes.confidence = NONE
    AND type::is::number(attributes.reflection_confidence);
UPDATE relates_to SET attributes.confidence = attributes.projection_confidence
WHERE attributes.confidence = NONE
    AND type::is::number(attributes.projection_confidence);
UPDATE relates_to SET attributes.confidence = attributes.share_confidence
WHERE attributes.confidence = NONE
    AND type::is::number(attributes.share_confidence);
UPDATE relates_to SET
    attributes.retention_importance = attributes.importance,
    attributes.memory_importance = attributes.importance
WHERE type::is::number(attributes.importance);
UPDATE relates_to SET
    attributes.promotion_confidence = attributes.confidence,
    attributes.reflection_confidence = attributes.confidence,
    attributes.projection_confidence = attributes.confidence,
    attributes.share_confidence = attributes.confidence
WHERE type::is::number(attributes.confidence);
"""

ENTITY_REVISION_MIGRATION_DEFINITIONS = """
DEFINE FIELD OVERWRITE revision ON entity TYPE option<int> DEFAULT 1;
UPDATE entity SET revision = 1 WHERE revision = NONE OR revision < 1;
DEFINE FIELD OVERWRITE revision ON entity TYPE int DEFAULT 1 ASSERT $value >= 1;
"""

ENTITY_MISLED_USAGE_SIGNAL_DEFINITIONS = """
DEFINE FIELD OVERWRITE misled_count ON entity TYPE option<int> DEFAULT 0;
UPDATE entity SET misled_count = misled_count ?? attributes.misled_count ?? 0
WHERE misled_count = NONE;
DEFINE FIELD OVERWRITE misled_count ON entity TYPE int DEFAULT 0;
UPDATE entity SET misled_count = attributes.misled_count ?? 0
WHERE misled_count = 0
    AND attributes.misled_count != NONE;
"""

ENTITY_MEMORY_SCOPE_COLUMN_DEFINITIONS = """
DEFINE FIELD OVERWRITE memory_scope ON entity TYPE option<string>;
DEFINE INDEX IF NOT EXISTS idx_entity_memory_scope ON entity FIELDS memory_scope;
UPDATE entity SET memory_scope = attributes.memory_scope
WHERE memory_scope = NONE
    AND attributes.memory_scope != NONE;
"""

# The index is on `.*`, the array's elements, rather than on the array itself.
# The distinction is not cosmetic on SurrealDB 3.2.3: an index on the bare array
# field answers a set-membership read with a full table scan, and answers a bare
# equality with zero rows unless the WHERE clause happens to carry another
# predicate. Indexing the elements makes CONTAINS and CONTAINSANY index-served
# and correct on their own. OVERWRITE rather than IF NOT EXISTS so a namespace
# that already ran an earlier build of this migration gets the element index
# instead of silently keeping the one that scans.
ENTITY_RETRIEVAL_KEYS_COLUMN_DEFINITIONS = """
DEFINE FIELD OVERWRITE retrieval_keys ON entity TYPE option<array<string>>;
DEFINE FIELD OVERWRITE retrieval_keys_normalized ON entity TYPE option<array<string>>;
DEFINE INDEX OVERWRITE idx_entity_retrieval_keys ON entity FIELDS retrieval_keys_normalized.*;
"""

# Rebuilding indexes rewrites rows under the strict schema. Restore missing
# canonical field declarations before a rebuild can discard existing values.
ENTITY_SOURCE_LINEAGE_INDEX_DEFINITIONS = f"""
DEFINE FIELD IF NOT EXISTS uuid ON entity TYPE string;
DEFINE FIELD IF NOT EXISTS name ON entity TYPE string;
DEFINE FIELD IF NOT EXISTS entity_type ON entity TYPE string;
DEFINE FIELD IF NOT EXISTS summary ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS description ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS content ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS labels ON entity TYPE array<string> DEFAULT [];
DEFINE FIELD IF NOT EXISTS attributes ON entity TYPE object FLEXIBLE DEFAULT {{}};
DEFINE FIELD IF NOT EXISTS group_id ON entity TYPE string;
DEFINE FIELD IF NOT EXISTS created_at ON entity TYPE datetime DEFAULT time::now();
DEFINE FIELD IF NOT EXISTS updated_at ON entity TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS created_by ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS modified_by ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS revision ON entity TYPE option<int> DEFAULT 1;
DEFINE FIELD IF NOT EXISTS last_recalled_at ON entity TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS last_used_at ON entity TYPE option<datetime>;
DEFINE FIELD IF NOT EXISTS retrieval_count ON entity TYPE option<int> DEFAULT 0;
DEFINE FIELD IF NOT EXISTS citation_count ON entity TYPE option<int> DEFAULT 0;
DEFINE FIELD IF NOT EXISTS misled_count ON entity TYPE option<int> DEFAULT 0;
DEFINE FIELD IF NOT EXISTS project_id ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS epic_id ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS parent_task_id ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS task_id ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS status ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS priority ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS complexity ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS feature ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS tags ON entity TYPE option<array<string>>;
DEFINE FIELD IF NOT EXISTS memory_scope ON entity TYPE option<string>;
DEFINE FIELD IF NOT EXISTS retrieval_keys ON entity TYPE option<array<string>>;
DEFINE FIELD IF NOT EXISTS retrieval_keys_normalized ON entity TYPE option<array<string>>;
DEFINE FIELD IF NOT EXISTS name_embedding ON entity TYPE option<array<float, {EMBEDDING_DIM}>>;
DEFINE INDEX IF NOT EXISTS idx_entity_raw_sources ON entity FIELDS attributes.raw_source_ids.*;
DEFINE INDEX IF NOT EXISTS idx_entity_raw_memory ON entity FIELDS attributes.raw_memory_id;
DEFINE INDEX IF NOT EXISTS idx_entity_review_capture ON entity FIELDS attributes.review_capture_id;
DEFINE INDEX IF NOT EXISTS idx_entity_projection_parent ON entity FIELDS attributes.parent_entity_id;
DEFINE INDEX IF NOT EXISTS idx_entity_projection_source ON entity FIELDS attributes.source_entity_id;
"""

# Same element-vs-array distinction as idx_entity_retrieval_keys above: the
# bare-array shape answers CONTAINS with a table scan and bare equality with
# zero rows on SurrealDB 3.2.3. OVERWRITE converts the index every existing
# namespace already has; CONCURRENTLY because every row carries labels, and a
# single-transaction rebuild fails on RocksDB once the table is large.
ENTITY_LABELS_ELEMENT_INDEX_DEFINITIONS = """
DEFINE INDEX OVERWRITE idx_entity_labels ON entity FIELDS labels.* CONCURRENTLY;
"""

ENTITY_REQUIRED_FIELD_REPAIR_DEFINITIONS = f"""
{ENTITY_REQUIRED_FIELD_OPTIONAL_DEFINITIONS}
UPDATE entity SET revision = 1 WHERE revision = NONE OR revision < 1;
UPDATE entity SET
    retrieval_count = retrieval_count ?? attributes.retrieval_count ?? 0,
    citation_count = citation_count ?? attributes.citation_count ?? 0,
    misled_count = misled_count ?? attributes.misled_count ?? 0
WHERE retrieval_count = NONE OR citation_count = NONE OR misled_count = NONE;
UPDATE entity SET retrieval_count = attributes.retrieval_count ?? 0
WHERE retrieval_count = 0
    AND attributes.retrieval_count != NONE;
UPDATE entity SET citation_count = attributes.citation_count ?? 0
WHERE citation_count = 0
    AND attributes.citation_count != NONE;
UPDATE entity SET misled_count = attributes.misled_count ?? 0
WHERE misled_count = 0
    AND attributes.misled_count != NONE;
DEFINE FIELD OVERWRITE revision ON entity TYPE int DEFAULT 1 ASSERT $value >= 1;
DEFINE FIELD OVERWRITE retrieval_count ON entity TYPE int DEFAULT 0;
DEFINE FIELD OVERWRITE citation_count ON entity TYPE int DEFAULT 0;
DEFINE FIELD OVERWRITE misled_count ON entity TYPE int DEFAULT 0;
"""

ENTITY_SCHEMA_DRIFT_REPAIR_DEFINITIONS = f"""
{ENTITY_REQUIRED_FIELD_OPTIONAL_DEFINITIONS}
{ENTITY_UPDATED_AT_DATETIME_FIELD_REPAIR_DEFINITIONS}
{ENTITY_REQUIRED_FIELD_REPAIR_DEFINITIONS}
"""


CURRENT_SCHEMA_MAINTENANCE_DEFINITIONS = ENTITY_DENORMALIZATION_MAINTENANCE_DEFINITIONS


GRAPH_TABLES = ("entity", "episode", *ARCHIVE_PHASE_TABLES)
GRAPH_EDGES = ("relates_to", "mentions")
GRAPH_SCHEMA_MIGRATIONS = (
    SchemaMigration(
        version=2,
        name="graph_schema_bootstrap",
    ),
    SchemaMigration(
        version=3,
        name="relation_endpoint_denormalization",
        statements=tuple(
            split_statements(
                RELATION_ENDPOINT_SCHEMA_DEFINITIONS + "\n" + RELATION_ENDPOINT_BACKFILL_DEFINITIONS
            )
        ),
    ),
    SchemaMigration(
        version=4,
        name="drop_dead_graph_objects",
        statements=(
            "REMOVE TABLE IF EXISTS has_episode;",
            "REMOVE TABLE IF EXISTS next_episode;",
            "REMOVE TABLE IF EXISTS has_member;",
            "REMOVE TABLE IF EXISTS community;",
            "REMOVE TABLE IF EXISTS saga;",
        ),
    ),
    SchemaMigration(
        version=5,
        name="entity_updated_at_datetime",
        statements=tuple(split_statements(ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS)),
    ),
    SchemaMigration(
        version=6,
        name="relation_endpoint_mirror_backfill",
        statements=tuple(split_statements(RELATION_ENDPOINT_BACKFILL_DEFINITIONS)),
    ),
    SchemaMigration(
        version=7,
        name="graph_index_prune",
        statements=tuple(
            split_statements(
                PARENT_TASK_CANONICALIZATION_DEFINITIONS + "\n" + GRAPH_INDEX_PRUNE_DEFINITIONS
            )
        ),
    ),
    SchemaMigration(
        version=8,
        name="graph_enum_assertions",
        statements=tuple(split_statements(GRAPH_ENUM_ASSERTION_DEFINITIONS)),
    ),
    SchemaMigration(
        version=9,
        name="entity_actor_attribution",
        statements=tuple(split_statements(ENTITY_ACTOR_ATTRIBUTION_DEFINITIONS)),
    ),
    SchemaMigration(
        version=10,
        name="entity_usage_signals",
        statements=tuple(split_statements(ENTITY_USAGE_SIGNAL_DEFINITIONS)),
    ),
    SchemaMigration(
        version=11,
        name="memory_quality_metadata",
        statements=tuple(
            split_statements(
                ENTITY_REQUIRED_FIELD_OPTIONAL_DEFINITIONS
                + "\n"
                + MEMORY_QUALITY_METADATA_MIGRATION_DEFINITIONS
            )
        ),
    ),
    SchemaMigration(
        version=12,
        name="entity_revision",
        statements=tuple(
            split_statements(
                ENTITY_REQUIRED_FIELD_OPTIONAL_DEFINITIONS
                + "\n"
                + ENTITY_REVISION_MIGRATION_DEFINITIONS
            )
        ),
    ),
    SchemaMigration(
        version=13,
        name="entity_misled_usage_signal",
        statements=tuple(
            split_statements(
                ENTITY_REQUIRED_FIELD_OPTIONAL_DEFINITIONS
                + "\n"
                + ENTITY_MISLED_USAGE_SIGNAL_DEFINITIONS
            )
        ),
    ),
    SchemaMigration(
        version=14,
        name="entity_required_field_repair",
        statements=tuple(split_statements(ENTITY_REQUIRED_FIELD_REPAIR_DEFINITIONS)),
    ),
    SchemaMigration(
        version=15,
        name="entity_schema_drift_repair",
        statements=tuple(split_statements(ENTITY_SCHEMA_DRIFT_REPAIR_DEFINITIONS)),
    ),
    # The enum allow-list renders from EntityType, so widening it only reaches an
    # existing database when a new version replays the assertion.
    SchemaMigration(
        version=16,
        name="graph_enum_assertions_passage",
        statements=tuple(split_statements(GRAPH_ENUM_ASSERTION_DEFINITIONS)),
    ),
    # Promotes the scope every stamped row already carries in attributes into a
    # column, so a query can filter on it and so its ABSENCE becomes a fact
    # rather than an ambiguity. Backfills in-namespace only; rows that never
    # carried an attributes stamp stay NONE and are handled separately.
    SchemaMigration(
        version=17,
        name="entity_memory_scope_column",
        statements=tuple(split_statements(ENTITY_MEMORY_SCOPE_COLUMN_DEFINITIONS)),
    ),
    # Writer-declared exact-match keys. The column carries the writer's casing
    # for display and its normalized twin carries the indexed match form; the
    # exact-match retrieval arm reads the index, which a metadata bag could
    # never offer. No backfill: no row predates the field, because the write
    # path that can declare a key ships with this version.
    SchemaMigration(
        version=18,
        name="entity_retrieval_keys_column",
        statements=tuple(split_statements(ENTITY_RETRIEVAL_KEYS_COLUMN_DEFINITIONS)),
    ),
    # Converts the label index to element form on namespaces that bootstrapped
    # before the FIELDS labels.* fix; label-filtered search reads this index.
    SchemaMigration(
        version=19,
        name="entity_labels_element_index",
        statements=tuple(split_statements(ENTITY_LABELS_ELEMENT_INDEX_DEFINITIONS)),
    ),
    # Defaults do not repair rows created before a field definition. Normalize
    # every relation cursor before lifecycle keyset scans can depend on it.
    SchemaMigration(
        version=20,
        name="relation_created_at_cursor",
        statements=tuple(split_statements(RELATION_CREATED_AT_CURSOR_MIGRATION_DEFINITIONS)),
    ),
    SchemaMigration(
        version=21,
        name="entity_source_lineage_indexes",
        statements=tuple(split_statements(ENTITY_SOURCE_LINEAGE_INDEX_DEFINITIONS)),
    ),
    SchemaMigration(
        version=22,
        name="entity_lifecycle_repair_index",
    ),
    SchemaMigration(
        version=23,
        name="entity_lifecycle_repair_key_batches",
        statements=tuple(split_statements(LIFECYCLE_REPAIR_FIELDS)),
        action=migrate_lifecycle_repair,
    ),
    SchemaMigration(
        version=24,
        name="graph_source_states",
        statements=(
            *split_statements(SOURCE_STATE_DEFINITIONS),
            source_state_event(SourceKind.GRAPH_ENTITY),
        ),
        action=migrate_graph_source_states,
    ),
    SchemaMigration(
        version=25,
        name="graph_observation_associations",
        statements=(
            *split_statements(DERIVATION_DEFINITIONS),
            source_state_event(SourceKind.GRAPH_ENTITY, retire_derivations=True).replace(
                "DEFINE EVENT IF NOT EXISTS", "DEFINE EVENT OVERWRITE"
            ),
        ),
    ),
    SchemaMigration(
        version=26, name="graph_source_integrity", action=migrate_graph_source_integrity
    ),
    SchemaMigration(
        version=27,
        name="graph_source_write_witness",
        statements=tuple(split_statements(SOURCE_STATE_WITNESS_DEFINITION)),
    ),
    SchemaMigration(
        version=28,
        name="graph_operational_relationship_sources",
        statements=tuple(split_statements(OPERATIONAL_RELATIONSHIP_DEFINITIONS)),
    ),
    SchemaMigration(
        version=29,
        name="graph_operational_omission_receipts",
        statements=OPERATIONAL_OMISSION_STATEMENTS,
    ),
    SchemaMigration(
        version=30,
        name="graph_reflection_embedding_candidates",
        statements=(
            "DEFINE INDEX IF NOT EXISTS idx_entity_reflection_candidate_uuid ON entity "
            "FIELDS attributes.reflection_identity.purpose, derivation_required, uuid;",
        ),
    ),
    SchemaMigration(
        version=31,
        name="graph_embedding_sweep_states",
        statements=tuple(split_statements(EMBEDDING_STATE_DEFINITIONS)),
        action=snapshot_graph_embedding_evidence,
    ),
    SchemaMigration(
        version=32,
        name="graph_archive_phase_receipts",
        statements=ARCHIVE_PHASE_STATEMENTS,
    ),
    SchemaMigration(
        version=33,
        name="graph_derivation_source_witness",
        statements=(source_derivation_event(SourceKind.GRAPH_ENTITY),),
    ),
    SchemaMigration(
        version=34,
        name="entity_vector_space_index",
        statements=tuple(split_statements(ENTITY_VECTOR_SPACE_INDEX_DEFINITIONS)),
    ),
    SchemaMigration(
        version=35,
        name="entity_typed_vector_space_index",
        statements=tuple(split_statements(ENTITY_TYPED_VECTOR_SPACE_INDEX_DEFINITIONS)),
    ),
    SchemaMigration(
        version=36,
        name="entity_work_item_column_canonicalization",
        statements=tuple(split_statements(ENTITY_WORK_ITEM_COLUMN_CANONICALIZATION_DEFINITIONS)),
        action=canonicalize_entity_work_item_columns,
    ),
    SchemaMigration(
        version=37,
        name="entity_name_index",
        statements=tuple(split_statements(ENTITY_NAME_INDEX_DEFINITIONS)),
    ),
    SchemaMigration(
        version=38,
        name="graph_derivation_target_index",
        action=migrate_derivation_target_index,
    ),
    SchemaMigration(
        version=39,
        name="graph_event_lookups",
        # The events as they were read a whole table for every association
        # written and every entry deleted.
        statements=(*installed_source_events(SourceKind.GRAPH_ENTITY), CLEAR_OMISSION_EVENT),
    ),
)


def _graph_schema_migrations(
    *, url: str, ownership: SchemaOwnership | None = None, group_id: str | None = None
) -> tuple[SchemaMigration, ...]:
    return tuple(
        SchemaMigration(
            version=migration.version,
            name=migration.name,
            statements=tuple(
                render_surreal_compatible_sql(statement, url=url)
                for statement in migration.statements
            ),
            action=(
                partial(
                    migrate_lifecycle_repair,
                    concurrent=not is_embedded_surreal_url(url),
                    ownership=ownership,
                )
                if migration.action is migrate_lifecycle_repair
                else partial(
                    migrate_derivation_target_index,
                    concurrent=not is_embedded_surreal_url(url),
                    ownership=ownership,
                )
                if migration.action is migrate_derivation_target_index
                else partial(migrate_graph_source_states, ownership=ownership)
                if migration.action is migrate_graph_source_states
                else partial(migrate_graph_source_integrity, ownership=ownership)
                if migration.action is migrate_graph_source_integrity
                else partial(
                    snapshot_graph_embedding_evidence, group_id=group_id, ownership=ownership
                )
                if migration.action is snapshot_graph_embedding_evidence
                else migration.action
            ),
        )
        for migration in GRAPH_SCHEMA_MIGRATIONS
    )


_REBUILD_UNVERIFIED_STAMP = (
    "{provider: 'unverified', model: 'unverified', dimensions: 0, origin: 'dimension_rebuild'}"
)


@dataclass(frozen=True, slots=True)
class EmbeddingVectorField:
    """A vector field whose dimension is baked into both its type and its HNSW index."""

    table: str
    field: str
    index: str

    def field_redefinition(self, dimension: int) -> str:
        return (
            f"DEFINE FIELD OVERWRITE {self.field} ON {self.table} "
            f"TYPE option<array<float, {dimension}>>;"
        )

    def clear_statement(self) -> str:
        # A cleared vector keeps a stamp, so the embedding sweep regenerates it.
        # Rows from before vectors were stamped would otherwise end with neither
        # vector nor stamp, which the sweep reads as intentionally lexical.
        return (
            f"UPDATE {self.table} SET {self.field} = NONE, "
            "attributes.embedding_metadata = attributes.embedding_metadata ?? "
            f"{_REBUILD_UNVERIFIED_STAMP} WHERE {self.field} != NONE;"
        )

    def index_definition(self, dimension: int) -> ConcurrentIndexDefinition:
        return ConcurrentIndexDefinition(
            name=self.index,
            table=self.table,
            definition=(
                f"DEFINE INDEX {self.index} ON {self.table} FIELDS {self.field} "
                f"HNSW DIMENSION {dimension} DIST COSINE TYPE F32 EFC {HNSW_EFC} M {HNSW_M}"
            ),
        )


EMBEDDING_VECTOR_FIELDS = (
    EmbeddingVectorField(table="entity", field="name_embedding", index="idx_entity_embedding"),
    EmbeddingVectorField(
        table="relates_to", field="fact_embedding", index="idx_relates_fact_embedding"
    ),
)


async def rebuild_embedding_indexes_for_dimension(
    driver: SchemaDriver,
    *,
    dimension: int,
    ownership: SchemaOwnership | None = None,
) -> None:
    """Resize every HNSW vector field/index to ``dimension`` and record the new size.

    Old-dimension vectors violate the resized ``array<float, N>`` field constraint, so each
    field is cleared before its type is redefined; embeddings regenerate on the next write
    (write-time dimension validation keeps only correctly-sized vectors from then on).
    """
    if not driver.group_id:
        msg = "rebuild_embedding_indexes_for_dimension requires driver.clone(group_id) first"
        raise ValueError(msg)

    if ownership is None:
        async with _graph_schema_ownership(driver) as acquired:
            await ensure_schema_version_table(acquired.mutate, group_id=driver.group_id)
            await rebuild_embedding_indexes_for_dimension(
                driver, dimension=dimension, ownership=acquired
            )
        return

    await ownership.mutate(
        "UPDATE schema_version:graph SET embedding_rebuild_dimension = $dimension RETURN NONE;",
        dimension=dimension,
    )
    for vector_field in EMBEDDING_VECTOR_FIELDS:
        await execute_schema_statement(
            ownership.mutate,
            vector_field.clear_statement(),
            scope="graph_embedding_dimension_rebuild",
            group_id=driver.group_id,
        )
        await execute_schema_statement(
            ownership.mutate,
            vector_field.field_redefinition(dimension),
            scope="graph_embedding_dimension_rebuild",
            group_id=driver.group_id,
        )
        definition = vector_field.index_definition(dimension)
        if _store_supports_concurrent_rebuild(driver._url):
            await ensure_owned_concurrent_index(ownership, definition, rebuild=True)
        else:
            await ownership.mutate(
                f"REMOVE INDEX IF EXISTS {definition.name} ON {definition.table};\n"
                f"{definition.definition};"
            )
    # Every vector is gone, so the sweep's finished-pass marker no longer holds.
    if EMBEDDING_STATES_TABLE in await fetch_table_definitions(ownership.read):
        await ownership.mutate(REOPEN_EMBEDDING_STATES, organizations=[driver.group_id])

    await record_schema_version(
        ownership.mutate,
        version=GRAPH_SCHEMA_CURRENT_VERSION,
        migrations=list(GRAPH_SCHEMA_MIGRATIONS),
        embedding_dimension=dimension,
    )
    logger.info(
        "surreal_schema_embedding_dimension_rebuilt",
        group_id=driver.group_id,
        embedding_dimension=dimension,
    )


def _store_supports_concurrent_rebuild(url: str) -> bool:
    return not is_embedded_surreal_url(url)


async def _reconcile_embedding_dimension(driver: SchemaDriver, ownership: SchemaOwnership) -> None:
    pending = await get_schema_embedding_rebuild_dimension(ownership.read)
    if pending is not None:
        await rebuild_embedding_indexes_for_dimension(
            driver, dimension=EMBEDDING_DIM, ownership=ownership
        )
        return
    recorded = await get_schema_embedding_dimension(ownership.read)
    if recorded is None:
        await record_schema_version(
            ownership.mutate,
            version=GRAPH_SCHEMA_CURRENT_VERSION,
            migrations=list(GRAPH_SCHEMA_MIGRATIONS),
            embedding_dimension=EMBEDDING_DIM,
        )
        return
    if recorded == EMBEDDING_DIM:
        return
    if not _store_supports_concurrent_rebuild(driver._url):
        logger.warning(
            "surreal_schema_embedding_dimension_rebuild_skipped",
            group_id=driver.group_id,
            recorded_dimension=recorded,
            configured_dimension=EMBEDDING_DIM,
            reason="embedded_store",
        )
        return
    logger.warning(
        "surreal_schema_embedding_dimension_drift",
        group_id=driver.group_id,
        recorded_dimension=recorded,
        configured_dimension=EMBEDDING_DIM,
    )
    await rebuild_embedding_indexes_for_dimension(
        driver, dimension=EMBEDDING_DIM, ownership=ownership
    )


def _relation_cleanup_table(statement: str) -> str | None:
    normalized = statement.lstrip().lower()
    for table in GRAPH_EDGES:
        if normalized.startswith((f"delete from {table}", f"update {table}")):
            return table
    return None


def _is_missing_table_error(error: Exception) -> bool:
    message = str(error).lower()
    return "the table" in message and "does not exist" in message


async def _assert_graph_migrations_safe(
    driver: SchemaDriver,
    *,
    current_version: int,
    ownership: SchemaOwnership | None = None,
) -> None:
    if current_version >= 8:
        return

    invalid_entity_type = await _first_invalid_graph_enum_value(
        driver,
        table="entity",
        field="entity_type",
        allowed=_GRAPH_ENTITY_TYPE_VALUES,
        ownership=ownership,
    )
    if invalid_entity_type is not None:
        raise RuntimeError(
            "Cannot migrate entity.entity_type enum assertion: "
            f"invalid existing value {invalid_entity_type!r}"
        )


async def _first_invalid_graph_enum_value(
    driver: SchemaDriver,
    *,
    table: str,
    field: str,
    allowed: tuple[str, ...],
    ownership: SchemaOwnership | None = None,
) -> str | None:
    _validate_identifier(table)
    _validate_identifier(field)
    try:
        execute = ownership.read if ownership is not None else driver.execute_query
        result = await execute(
            f"""
            SELECT {field}
            FROM {table}
            GROUP BY {field};
            """
        )
    except Exception as exc:
        if _is_missing_table_error(exc):
            return None
        raise
    rows = result if isinstance(result, list) else []
    allowed_values = set(allowed)
    for row in rows:
        row_map = _object_mapping(row)
        if row_map is None:
            continue
        value = row_map.get(field)
        if value in {None, ""}:
            return "" if value == "" else "NONE"
        normalized = str(value)
        if normalized not in allowed_values:
            return normalized
    return None


def render_fulltext_compatible_sql(sql: str, *, url: str) -> str:
    if is_embedded_surreal_url(url):
        return sql.replace("FULLTEXT ANALYZER", "SEARCH ANALYZER")
    return sql


def render_surreal_compatible_sql(sql: str, *, url: str) -> str:
    rendered = render_fulltext_compatible_sql(sql, url=url)
    if not is_embedded_surreal_url(url):
        rendered = (
            rendered.replace("type::is::string", "type::is_string")
            .replace("type::is::object", "type::is_object")
            .replace("type::is::array", "type::is_array")
            .replace("type::is::int", "type::is_int")
            .replace("type::is::number", "type::is_number")
            .replace("type::is::datetime", "type::is_datetime")
            .replace("string::is::datetime", "string::is_datetime")
        )
    return rendered


async def _renew_schema_ownership(ownership: SchemaOwnership) -> None:
    while True:
        await asyncio.sleep(ownership.lease_seconds / 3)
        await ownership.heartbeat()


@asynccontextmanager
async def _graph_schema_ownership(driver: SchemaDriver) -> AsyncGenerator[SchemaOwnership]:
    async with driver.schema_lease_executor() as lease_execute:
        ownership = await try_acquire_schema_ownership(
            lease_execute,
            mutation_execute=driver.execute_query,
            renew_after_operation=is_embedded_surreal_url(driver._url),
        )
        while ownership is None:
            await asyncio.sleep(0.2)
            active = await lease_execute(
                "SELECT owner FROM schema_lease:graph WHERE deadline > time::now();"
            )
            if not isinstance(active, list):
                raise TypeError("schema ownership wait expected a record list")
            if not active:
                ownership = await try_acquire_schema_ownership(
                    lease_execute,
                    initialize=False,
                    mutation_execute=driver.execute_query,
                    renew_after_operation=is_embedded_surreal_url(driver._url),
                )
        try:
            try:
                async with asyncio.TaskGroup() as tasks:
                    renewal = (
                        tasks.create_task(_renew_schema_ownership(ownership))
                        if _store_supports_concurrent_rebuild(driver._url)
                        else None
                    )
                    try:
                        yield ownership
                    finally:
                        if renewal is not None:
                            renewal.cancel()
            except BaseExceptionGroup as exc:
                if len(exc.exceptions) == 1:
                    raise exc.exceptions[0] from None
                raise
        except BaseException:
            try:
                await ownership.release()
            except Exception as exc:
                logger.warning(
                    "surreal_schema_lease_release_failed",
                    group_id=getattr(driver, "group_id", None),
                    error_type=type(exc).__name__,
                )
            raise
        else:
            await ownership.release()


@asynccontextmanager
async def hold_schema_ownership(client: object) -> AsyncGenerator[SchemaOwnership]:
    """Hold one database's schema lease, as the graph bootstrap does, for any scoped client."""
    async with _graph_schema_ownership(cast("SchemaDriver", client)) as ownership:
        yield ownership


async def _server_index_engine(driver: SchemaDriver) -> int | None:
    """The server's index engine; the embedded engine is SurrealDB 2.x and is not asked."""
    if is_embedded_surreal_url(driver._url):
        return None
    return index_engine_of(await driver.execute_query("INFO FOR DB;"))


async def _graph_schema_is_current(driver: SchemaDriver) -> bool:
    try:
        result = await driver.execute_query(
            schema_version_record_query(GRAPH_SCHEMA_NAME, f"version, {INDEX_ENGINE_FIELD}")
        )
        record = result[0] if isinstance(result, list) and result else None
        record = record if isinstance(record, Mapping) else {}
        version = record.get("version")
        if not isinstance(version, int | float) or version < GRAPH_SCHEMA_CURRENT_VERSION:
            return False
        # A database written before its 4.x server is not current until its
        # indexes are rebuilt. A marked one costs nothing more; an unmarked
        # one on a 3.x server or the embedded engine costs one INFO FOR DB.
        if (
            not index_engine_current(record.get(INDEX_ENGINE_FIELD))
            and await _server_index_engine(driver) is not None
        ):
            return False
        if await get_schema_embedding_dimension(driver.execute_query) != EMBEDDING_DIM:
            return False
        if await get_schema_embedding_rebuild_dimension(driver.execute_query) is not None:
            return False
        active = await driver.execute_query(
            "SELECT owner FROM schema_lease:graph WHERE deadline > time::now();"
        )
    except Exception as exc:
        if _is_missing_table_error(exc):
            return False
        raise
    return not active


async def bootstrap_schema(
    driver: SchemaDriver,
    *,
    reset: bool = False,
    force: bool = False,
) -> None:
    if not driver.group_id:
        msg = "bootstrap_schema requires driver.clone(group_id) first"
        raise ValueError(msg)

    if not reset and not force and await _graph_schema_is_current(driver):
        return
    async with _graph_schema_ownership(driver) as ownership:
        await _bootstrap_owned_schema(driver, ownership, reset=reset, force=force)


async def _bootstrap_owned_schema(
    driver: SchemaDriver,
    ownership: SchemaOwnership,
    *,
    reset: bool,
    force: bool,
) -> None:
    # A reset rebuilds every table from nothing; otherwise a database written
    # before its 4.x server has every index rebuilt before anything reads it.
    async with index_readiness_step(f"graph {driver.group_id}"):
        info = await pin_schema_compatibility_level(ownership.read, ownership.mutate)
        index_engine = (
            index_engine_of(info)
            if reset
            else await settle_database_indexes(
                cast("Any", driver), name=GRAPH_SCHEMA_NAME, info=info, ownership=ownership
            )
        )
    await prepare_source_integrity_upgrade(ownership.read, ownership=ownership)
    current_version = 0
    if reset:
        await retire_source_states(ownership.mutate, kind=SourceKind.GRAPH_ENTITY)
        for table in (*GRAPH_EDGES, *GRAPH_TABLES):
            await ownership.mutate(f"REMOVE TABLE IF EXISTS {table};")
        await ownership.mutate(f"REMOVE TABLE IF EXISTS {SCHEMA_VERSION_TABLE};")
        await ownership.mutate(f"REMOVE TABLE IF EXISTS {EMBEDDING_STATES_TABLE};")
    else:
        await ensure_schema_version_table(ownership.mutate, group_id=driver.group_id)
        current_version = await get_schema_version(ownership.read)
        if current_version >= GRAPH_SCHEMA_CURRENT_VERSION:
            if not force:
                await _reconcile_embedding_dimension(driver, ownership)
                return
        elif current_version > 0 and not force:
            await _assert_graph_migrations_safe(
                driver, current_version=current_version, ownership=ownership
            )
            await apply_schema_migrations(
                ownership.read,
                _graph_schema_migrations(
                    url=driver._url, ownership=ownership, group_id=driver.group_id
                ),
                group_id=driver.group_id,
                ownership=ownership,
                index_engine=index_engine,
            )
            await _reconcile_embedding_dimension(driver, ownership)
            return

    for block in (
        ANALYZER_DEFINITIONS,
        render_surreal_compatible_sql(NODE_DEFINITIONS, url=driver._url),
    ):
        await _execute_graph_schema_block(driver, block, ownership=ownership)
    # Orphaned edges must be gone before EDGE_DEFINITIONS enforces relation
    # endpoints. A 3.x server fails DELETE and UPDATE on a missing table with
    # NotFound, so each relation table is cleaned only when INFO FOR DB lists
    # it. A new namespace or a reset has neither table and skips the cleanup.
    present_tables = await fetch_table_definitions(ownership.read)
    for statement in split_statements(RELATION_EDGE_CLEANUP_DEFINITIONS):
        if _relation_cleanup_table(statement) in present_tables:
            await execute_schema_statement(
                ownership.mutate, statement, scope="graph", group_id=driver.group_id
            )
    await _execute_graph_schema_block(
        driver,
        render_surreal_compatible_sql(EDGE_DEFINITIONS, url=driver._url),
        ownership=ownership,
    )
    if force and not reset and current_version >= 23:
        for statement in split_statements(LIFECYCLE_REPAIR_FIELDS):
            await execute_schema_statement(
                ownership.mutate, statement, scope="graph", group_id=driver.group_id
            )
        await migrate_lifecycle_repair(
            ownership.read,
            concurrent=not is_embedded_surreal_url(driver._url),
            resume=False,
            ownership=ownership,
        )
    await apply_schema_migrations(
        ownership.read,
        _graph_schema_migrations(url=driver._url, ownership=ownership, group_id=driver.group_id),
        group_id=driver.group_id,
        ownership=ownership,
        index_engine=index_engine,
    )
    await _reconcile_embedding_dimension(driver, ownership)


async def _execute_graph_schema_block(
    driver: SchemaDriver,
    block: str,
    *,
    ownership: SchemaOwnership,
) -> None:
    await execute_schema_statements(
        ownership.mutate,
        split_statements(block),
        scope="graph",
        group_id=driver.group_id,
        batch_execute=ownership.mutate,
    )


async def drop_all_indexes(
    driver: SchemaDriver, *, ownership: SchemaOwnership | None = None
) -> None:
    if not driver.group_id:
        return
    if ownership is None:
        async with _graph_schema_ownership(driver) as acquired:
            await drop_all_indexes(driver, ownership=acquired)
        return

    for table in (*GRAPH_TABLES, *GRAPH_EDGES):
        info = await ownership.read(f"INFO FOR TABLE {table};")
        index_names = _index_names_from_info(info)
        if not index_names and isinstance(info, list) and info:
            index_names = _index_names_from_info(info[0])

        for index_name in index_names:
            _validate_identifier(index_name)
            await ownership.mutate(f"REMOVE INDEX IF EXISTS {index_name} ON TABLE {table};")


__all__ = [
    "ANALYZER_DEFINITIONS",
    "EDGE_DEFINITIONS",
    "EMBEDDING_DIM",
    "EMBEDDING_VECTOR_FIELDS",
    "ENTITY_ACTOR_ATTRIBUTION_DEFINITIONS",
    "ENTITY_LABELS_ELEMENT_INDEX_DEFINITIONS",
    "ENTITY_MEMORY_SCOPE_COLUMN_DEFINITIONS",
    "ENTITY_MISLED_USAGE_SIGNAL_DEFINITIONS",
    "ENTITY_NAME_INDEX_DEFINITIONS",
    "ENTITY_REQUIRED_FIELD_OPTIONAL_DEFINITIONS",
    "ENTITY_REQUIRED_FIELD_REPAIR_DEFINITIONS",
    "ENTITY_RETRIEVAL_KEYS_COLUMN_DEFINITIONS",
    "ENTITY_REVISION_MIGRATION_DEFINITIONS",
    "ENTITY_SCHEMA_DRIFT_REPAIR_DEFINITIONS",
    "ENTITY_TYPED_VECTOR_SPACE_INDEX_DEFINITIONS",
    "ENTITY_UPDATED_AT_DATETIME_FIELD_REPAIR_DEFINITIONS",
    "ENTITY_UPDATED_AT_DATETIME_MIGRATION_DEFINITIONS",
    "ENTITY_USAGE_SIGNAL_DEFINITIONS",
    "ENTITY_VECTOR_SPACE_INDEX_DEFINITIONS",
    "ENTITY_WORK_ITEM_COLUMN_CANONICALIZATION_DEFINITIONS",
    "GRAPH_EDGES",
    "GRAPH_ENUM_ASSERTION_DEFINITIONS",
    "GRAPH_INDEX_PRUNE_DEFINITIONS",
    "GRAPH_SCHEMA_MIGRATIONS",
    "GRAPH_TABLES",
    "MEMORY_QUALITY_METADATA_MIGRATION_DEFINITIONS",
    "NODE_DEFINITIONS",
    "PARENT_TASK_CANONICALIZATION_DEFINITIONS",
    "RELATION_CREATED_AT_CURSOR_MIGRATION_DEFINITIONS",
    "RELATION_EDGE_CLEANUP_DEFINITIONS",
    "EmbeddingVectorField",
    "_graph_schema_migrations",
    "bootstrap_schema",
    "drop_all_indexes",
    "rebuild_embedding_indexes_for_dimension",
    "render_fulltext_compatible_sql",
    "render_surreal_compatible_sql",
]
