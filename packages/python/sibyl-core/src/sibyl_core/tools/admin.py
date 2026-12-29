"""Admin tools for Sibyl.

Provides maintenance and diagnostic capabilities.
"""

import asyncio
import json
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import structlog
from pydantic import ValidationError

from sibyl_core.auth.memory_policy import (
    server_provenance_metadata,
    stamp_memory_scope_metadata,
    work_item_actor_metadata,
)
from sibyl_core.config import settings
from sibyl_core.migrate.legacy_graph_archive import (
    episode_from_payload as _episode_from_payload,
)
from sibyl_core.migrate.legacy_graph_archive import (
    mention_from_payload as _mention_from_payload,
)
from sibyl_core.models.entities import (
    ConfigFile,
    Entity,
    EntityType,
    Episode,
    KnowledgeSource,
    Language,
    Pattern,
    Procedure,
    Relationship,
    RelationshipType,
    Rule,
    SlashCommand,
    Template,
    Tool,
    Topic,
)
from sibyl_core.models.memory_scope import MemoryScope
from sibyl_core.models.sources import Community, Document, Source
from sibyl_core.models.tasks import Epic, ErrorPattern, Milestone, Note, Project, Task, Team

if TYPE_CHECKING:
    from sibyl_core.migrate.archive_stream import GraphArchiveCapture
    from sibyl_core.services.source_archive_store import WithheldTexts

log = structlog.get_logger()

type EntityModel = type[Entity]


async def get_graph_client():
    from sibyl_core.services import get_graph_client as _service_get_graph_client

    return await _service_get_graph_client()


async def get_graph_runtime(group_id: str):
    from sibyl_core.services import get_graph_runtime as _service_get_graph_runtime

    return await _service_get_graph_runtime(group_id)


async def count_entities_by_type(entity_manager: Any) -> dict[str, int]:
    from sibyl_core.services import count_entities_by_type as _count_entities_by_type

    return await _count_entities_by_type(entity_manager)


BACKFILL_PAGE_SIZE = 1000


@dataclass
class HealthStatus:
    """Server health status."""

    status: str  # "healthy", "degraded", "unhealthy"
    server_name: str
    uptime_seconds: float
    graph_connected: bool
    entity_counts: dict[str, int] = field(default_factory=dict)
    search_latency_ms: float | None = None
    last_sync: datetime | None = None
    errors: list[str] = field(default_factory=list)


@dataclass
class ServerState:
    """Tracks server runtime state."""

    start_time: float | None = None


# Singleton instance for server state
_state = ServerState()


def mark_server_started() -> None:
    """Mark the server as started for uptime tracking."""
    _state.start_time = time.time()


async def health_check(*, organization_id: str | None = None) -> HealthStatus:
    """Check server health and return status.

    Performs health checks on:
    - Graph database connectivity
    - Entity counts by type (if organization_id provided)
    - Search latency (if organization_id provided)

    Args:
        organization_id: Organization ID for graph operations. If None, only basic
                        connectivity is checked.

    Returns:
        HealthStatus with current server state.
    """
    log.info("Performing health check")

    errors: list[str] = []
    graph_connected = False
    entity_counts: dict[str, int] = {}
    search_latency_ms: float | None = None

    # Calculate uptime
    uptime = 0.0
    if _state.start_time is not None:
        uptime = time.time() - _state.start_time

    try:
        if organization_id:
            runtime = await get_graph_runtime(organization_id)
            entity_manager = runtime.entity_manager
            graph_connected = True
            for entity_type in EntityType:
                entity_counts[entity_type.value] = -1

            try:
                entity_counts = await count_entities_by_type(entity_manager)
            except Exception as e:
                errors.append(f"Entity count query failed: {e}")

            # Test search latency
            try:
                start = time.time()
                await entity_manager.search(
                    query="test", entity_types=[EntityType.PATTERN], limit=1
                )
                search_latency_ms = (time.time() - start) * 1000
            except Exception as e:
                errors.append(f"Search latency test failed: {e}")
        else:
            await get_graph_client()
            graph_connected = True

    except Exception as e:
        errors.append(f"Graph connection failed: {e}")

    # Determine overall status
    if not graph_connected:
        status = "unhealthy"
    elif errors:
        status = "degraded"
    else:
        status = "healthy"

    return HealthStatus(
        status=status,
        server_name=settings.server_name,
        uptime_seconds=uptime,
        graph_connected=graph_connected,
        entity_counts=entity_counts,
        search_latency_ms=search_latency_ms,
        last_sync=None,  # TODO: Track last sync time
        errors=errors,
    )


async def get_stats(*, organization_id: str | None = None) -> dict[str, object]:
    """Get detailed statistics about the knowledge graph.

    Args:
        organization_id: Organization ID for graph operations. If None, returns minimal stats.

    Returns:
        Dictionary with graph statistics.
    """
    log.info("Getting graph stats")

    stats: dict[str, object] = {
        "timestamp": datetime.now(UTC).isoformat(),
        "entities": {},
        "relationships": {},
        "storage": {},
    }

    if not organization_id:
        return stats

    try:
        runtime = await get_graph_runtime(organization_id)

        entity_stats = await count_entities_by_type(runtime.entity_manager)

        stats["entities"] = entity_stats
        stats["total_entities"] = sum(entity_stats.values())

        # TODO: Add relationship stats from the native relationship manager
        # TODO: Add native graph storage stats

        return stats

    except Exception as e:
        log.error("Failed to get stats", error=str(e))
        return {
            "error": str(e),
            "timestamp": datetime.now(UTC).isoformat(),
        }


@dataclass
class BackupData:
    """Graph backup data structure."""

    version: str
    created_at: str
    organization_id: str
    entity_count: int
    relationship_count: int
    entities: list[dict]
    relationships: list[dict]
    episode_count: int = 0
    mention_count: int = 0
    episodes: list[dict] = field(default_factory=list)
    mentions: list[dict] = field(default_factory=list)
    source_integrity: dict[str, Any] | None = None
    lineage_validation: list[dict[str, str]] = field(default_factory=list)


@dataclass
class BackupResult:
    """Result of a backup operation."""

    success: bool
    entity_count: int
    relationship_count: int
    backup_data: BackupData | None
    message: str
    duration_seconds: float
    episode_count: int = 0
    mention_count: int = 0


@dataclass
class RestoreResult:
    """Result of a restore operation."""

    success: bool
    entities_restored: int
    relationships_restored: int
    entities_skipped: int
    relationships_skipped: int
    errors: list[str]
    duration_seconds: float
    episodes_restored: int = 0
    episodes_skipped: int = 0
    mentions_restored: int = 0
    mentions_skipped: int = 0
    integrity_conflicts: list[dict[str, str]] = field(default_factory=list)
    quarantined: list[dict[str, str]] = field(default_factory=list)


# Export every entity type that can participate in graph edges.
BACKUP_ENTITY_TYPES = list(EntityType)


ENTITY_RESTORE_MODELS: dict[EntityType, EntityModel] = {
    EntityType.PATTERN: Pattern,
    EntityType.RULE: Rule,
    EntityType.TEMPLATE: Template,
    EntityType.TOOL: Tool,
    EntityType.LANGUAGE: Language,
    EntityType.TOPIC: Topic,
    EntityType.EPISODE: Episode,
    EntityType.KNOWLEDGE_SOURCE: KnowledgeSource,
    EntityType.CONFIG_FILE: ConfigFile,
    EntityType.SLASH_COMMAND: SlashCommand,
    EntityType.PROCEDURE: Procedure,
    EntityType.PROJECT: Project,
    EntityType.EPIC: Epic,
    EntityType.TASK: Task,
    EntityType.TEAM: Team,
    EntityType.ERROR_PATTERN: ErrorPattern,
    EntityType.MILESTONE: Milestone,
    EntityType.SOURCE: Source,
    EntityType.DOCUMENT: Document,
    EntityType.COMMUNITY: Community,
    EntityType.NOTE: Note,
}


def _entity_restore_model(entity_type: EntityType) -> EntityModel:
    return ENTITY_RESTORE_MODELS.get(entity_type, Entity)


def _normalized_backup_metadata(metadata: Any) -> dict[str, Any]:
    """Put a restored row's owner metadata through the shared write stamp.

    A restore rebuilds entities from a request body, so it is the one write
    path whose owner triple is not resolved from an authenticated caller. It
    keeps the ownership the backup recorded (losing that would make a restore
    cycle destroy every private memory's owner) but it may not introduce
    shapes no write can produce: a private row carrying a second owner channel
    in scope_key, or owner fields with no scope at all, which looks owned while
    the rule reads it through its project or its author.

    Capture provenance is carried over for the same reason ownership is. It
    names the raw capture a row was projected from, and a correction resolves
    its targets by querying it, so a restored row that lost it is a row no
    future correction can reach: the memory retires and its restored graph copy
    keeps ranking. The strip exists to stop a caller from planting the key on
    somebody else's row, and a backup is the server's own record of a write it
    already performed rather than a caller naming a row, which is the same
    distinction that lets the capture pipeline re-attach it.

    Backups of older rows can hold a second copy of the metadata inside it, and
    it can be the only place that names the project or the owner. It is merged
    the way a read does, because the writer leaves such a copy out.
    """
    from sibyl_core.services.graph_records import metadata_with_its_copy

    fields: dict[str, Any] = (
        dict(metadata_with_its_copy(metadata)) if isinstance(metadata, dict) else {}
    )
    scope = fields.get("memory_scope")
    scope_key = fields.get("scope_key")
    principal_id = fields.get("principal_id")
    if str(scope or "") == MemoryScope.PRIVATE.value:
        # On a private row scope_key is an owner channel, not an audience, and
        # the stamp drops it. Resolving the owner the way a read does —
        # principal_id or scope_key — carries it into the channel that
        # survives, so a row owned only through scope_key stays readable by
        # its owner instead of becoming readable by nobody.
        principal_id = principal_id or scope_key
    stamped = stamp_memory_scope_metadata(
        fields,
        memory_scope=scope,
        scope_key=scope_key,
        principal_id=principal_id,
    )
    stamped.update(server_provenance_metadata(fields))
    # Who completed or last edited a task is the server's own record too.
    stamped.update(work_item_actor_metadata(fields))
    return stamped


def _entity_from_backup_data(entity_data: dict[str, Any]) -> Entity:
    payload = dict(entity_data)
    payload["metadata"] = _normalized_backup_metadata(payload.get("metadata"))
    entity_type = EntityType(str(payload.get("entity_type") or EntityType.TOPIC.value))
    model = _entity_restore_model(entity_type)
    if model in {Task, Project, Epic} and "title" not in payload:
        payload["title"] = str(payload.get("name") or "")
    try:
        return model.model_validate(payload)
    except ValidationError:
        if model is Entity:
            raise
        return Entity.model_validate(payload)


async def _list_backup_entities(
    *,
    organization_id: str,
    client: Any,
    entity_manager: Any,
) -> list[Entity]:
    entities: list[Entity] = []
    offset = 0
    while True:
        batch = await entity_manager.list_all(
            limit=BACKFILL_PAGE_SIZE,
            offset=offset,
            include_archived=True,
        )
        if not batch:
            break
        entities.extend(batch)
        if len(batch) < BACKFILL_PAGE_SIZE:
            break
        offset += len(batch)
    return entities


async def create_backup(*, organization_id: str) -> BackupResult:
    """Create a backup of all graph data for an organization, held in memory.

    The graph is captured through ``capture_graph_backup``, so a server reads
    it in pages, and only the finished document is loaded whole.

    Args:
        organization_id: Organization UUID to backup.

    Returns:
        BackupResult with backup data or error information.
    """
    log.info("Creating backup", organization_id=organization_id)
    start_time = time.time()

    try:
        with tempfile.TemporaryDirectory(prefix="sibyl-graph-backup-") as workdir:
            document_path = Path(workdir) / "graph.json"
            capture = await capture_graph_backup(
                organization_id=organization_id, workdir=Path(workdir)
            )
            try:
                await asyncio.to_thread(capture.write, document_path, capture.standalone_report)
            finally:
                capture.close()
            backup_data = BackupData(**json.loads(document_path.read_bytes()))

        duration = time.time() - start_time
        log.info(
            "Backup created",
            entities=backup_data.entity_count,
            relationships=backup_data.relationship_count,
            episodes=backup_data.episode_count,
            mentions=backup_data.mention_count,
            duration=duration,
        )

        return BackupResult(
            success=True,
            entity_count=backup_data.entity_count,
            relationship_count=backup_data.relationship_count,
            backup_data=backup_data,
            message=(
                "Backup created: "
                f"{backup_data.entity_count} entities, "
                f"{backup_data.relationship_count} relationships, "
                f"{backup_data.episode_count} episodes, "
                f"{backup_data.mention_count} mentions"
            ),
            duration_seconds=duration,
            episode_count=backup_data.episode_count,
            mention_count=backup_data.mention_count,
        )

    except Exception as e:
        log.exception("Backup failed", error=str(e))
        return BackupResult(
            success=False,
            entity_count=0,
            relationship_count=0,
            backup_data=None,
            message=f"Backup failed: {e}",
            duration_seconds=time.time() - start_time,
            episode_count=0,
            mention_count=0,
        )


async def capture_graph_backup(*, organization_id: str, workdir: Path) -> "GraphArchiveCapture":
    """Capture an organization's graph through a disk spool in ``workdir``.

    The graph is read in pages inside one read transaction, so neither
    SurrealDB nor this process holds the whole graph. An embedded engine has
    no client-side transactions and is read in one statement.
    """
    from sibyl_core.memory_pipeline.observations import SourceKind
    from sibyl_core.migrate.archive_stream import (
        GraphArchiveCapture,
        PageReader,
        read_graph_capture,
    )
    from sibyl_core.services.source_archive_store import read_source_archive_snapshot

    runtime = await get_graph_runtime(organization_id)
    client = runtime.client
    capture = GraphArchiveCapture(organization_id, workdir)
    try:
        async with client.read_snapshot() as execute:
            if execute is None:
                capture.unpaged_scheme = client.url_scheme
                capture.add_snapshot(
                    await read_source_archive_snapshot(
                        client.execute_query,
                        kind=SourceKind.GRAPH_ENTITY,
                        organizations=[organization_id],
                        include_graph_auxiliary=True,
                    )
                )
            else:
                await read_graph_capture(capture, PageReader(execute))
        capture.finish()
    except BaseException:
        capture.close()
        raise
    log.info(
        "Graph backup captured",
        entities=capture.entity_count,
        relationships=capture.relationship_count,
    )
    return capture


async def _reopen_graph_embedding_plane(driver: Any, organization_id: str) -> None:
    """Send the embedding sweep back over a graph a restore just rewrote.

    Restored vectors either name their model or arrive unverified; a plane
    whose last pass finished would otherwise skip them until the verify
    interval lapses. A failure only delays the sweep, so it never fails the
    restore.
    """
    from sibyl_core.backends.surreal.schema_embedding_states import REOPEN_EMBEDDING_STATES

    try:
        await driver.execute_query(REOPEN_EMBEDDING_STATES, organizations=[organization_id])
    except Exception as exc:
        log.warning(
            "graph_restore_embedding_reopen_failed",
            organization_id=organization_id,
            error_type=type(exc).__name__,
        )


async def _with_their_texts(graph: Any, entries: list[str]) -> list[dict[str, Any]]:
    """What the graph says now of these entries, if they have the text of a raw memory."""
    from sibyl_core.backends.surreal.in_clumps import clumped
    from sibyl_core.backends.surreal.records import normalize_records

    lookup, ids = clumped(
        "SELECT uuid, attributes.raw_memory_id AS text, attributes.memory_scope AS memory_scope, "
        "attributes.scope_key AS scope_key, attributes.principal_id AS principal_id "
        "FROM entity WHERE uuid IN $entries",
        "entries",
        entries,
    )
    rows = normalize_records(await graph.execute_query(f"RETURN {lookup};", **ids))
    return [row for row in rows if row.get("text")]


async def _raw_memories(
    organization_id: str, texts: set[str], *, clean: bool
) -> tuple[dict[str, dict[str, Any]], "WithheldTexts"]:
    """Whose these texts are, and what `withheld_since` says about them.

    A later text that is gone was deleted, or was only newer than the backup if
    this is a restore with --clean. A content store without a schema has none.
    """
    from sibyl_core.backends.surreal.in_clumps import clumped
    from sibyl_core.backends.surreal.records import normalize_records
    from sibyl_core.services.content_client import (
        content_schema_version_at_least,
        surreal_content_client,
    )
    from sibyl_core.services.source_archive_store import WithheldTexts, withheld_since

    async with surreal_content_client() as content:
        if not await content_schema_version_at_least(content, 1):
            return {}, WithheldTexts()
        lookup, ids = clumped(
            "SELECT uuid, principal_id, memory_scope, scope_key FROM raw_captures "
            "WHERE uuid IN $texts",
            "texts",
            sorted(texts),
        )
        rows = normalize_records(await content.execute_query(f"RETURN {lookup};", **ids))
        withheld = await withheld_since(
            content.execute_query, texts, organizations=[organization_id], gone=not clean
        )
    return {str(row["uuid"]): row for row in rows}, withheld


async def _taken_back_since(
    graph: Any, organization_id: str, made_from: dict[str, str], *, clean: bool
) -> tuple[set[str], set[str]]:
    """Those of these entries that count as hidden, and those that stay as they are.

    Hidden is one whose present text is withheld. The entry itself may not say so
    yet, when the correction was interrupted, and with an earlier text it would
    never be found again. So is one that isn't there, when a later one of its text
    from the backup is withheld. When the graph is new, only the texts know of
    that. An entry that shows another text by now stays, if the one from the
    backup is withheld or led to a withheld one.
    """
    from sibyl_core.services.source_archive_store import restore_batches

    hidden: set[str] = set()
    left_alone: set[str] = set()
    for batch in restore_batches(list(made_from)):
        has = {entry["uuid"]: str(entry["text"]) for entry in await _with_their_texts(graph, batch)}
        texts = {made_from[entry] for entry in batch} | set(has.values())
        _, withheld = await _raw_memories(organization_id, texts, clean=clean)
        for entry in batch:
            was, now = made_from[entry], has.get(entry)
            if now in withheld.texts or (now is None and was in withheld.before):
                hidden.add(entry)
            elif now not in (None, was) and was in withheld.texts | withheld.before:
                left_alone.add(entry)
    return hidden, left_alone


async def _closed_by_a_revise(
    graph: Any, organization_id: str, entries: list[str]
) -> tuple[set[str], dict[str, set[str]]]:
    """Those of these entries that a revise closed, and the revised memories of each.

    The first set has those that nobody gets for no other reason. One that is
    hidden itself isn't in it, and neither is one that is also made from a memory
    that was hidden or deleted.
    """
    from sibyl_core.backends.surreal.in_clumps import clumped
    from sibyl_core.backends.surreal.records import normalize_records
    from sibyl_core.memory_pipeline.lifecycle import (
        graph_metadata_recallable,
        raw_memory_lifecycle_recallable,
    )
    from sibyl_core.memory_pipeline.source_lifecycle import (
        CORRECTION_BLOCKERS_KEY,
        correction_blocked,
    )
    from sibyl_core.services.graph_records import _entity_from_row
    from sibyl_core.services.memory_source_validation import captures_behind
    from sibyl_core.services.source_archive_store import restore_batches

    closed: dict[str, dict[str, Any]] = {}
    for batch in restore_batches(entries):
        lookup, ids = clumped(
            "SELECT * OMIT content, embedding, name_embedding FROM entity "
            f"WHERE uuid IN $entries AND attributes.{CORRECTION_BLOCKERS_KEY} != NONE",
            "entries",
            batch,
        )
        rows = normalize_records(await graph.execute_query(f"RETURN {lookup};", **ids))
        for metadata, uuid in ((_entity_from_row(row).metadata, str(row["uuid"])) for row in rows):
            if correction_blocked(metadata) and isinstance(metadata[CORRECTION_BLOCKERS_KEY], dict):
                closed[uuid] = metadata
    memories = await captures_behind(
        organization_id, {root for it in closed.values() for root in it[CORRECTION_BLOCKERS_KEY]}
    )
    shown = {
        name
        for name, memory in memories.items()
        if memory.deleted_at is None and raw_memory_lifecycle_recallable(memory)
    }

    reopened: set[str] = set()
    closed_by: dict[str, set[str]] = {}
    for uuid, metadata in closed.items():
        blockers = metadata[CORRECTION_BLOCKERS_KEY]
        others = {root: state for root, state in blockers.items() if root not in shown}
        if graph_metadata_recallable({**metadata, CORRECTION_BLOCKERS_KEY: others}):
            reopened.add(uuid)
        closed_by[uuid] = {
            root
            for root in blockers.keys() & shown
            if correction_blocked({CORRECTION_BLOCKERS_KEY: {root: blockers[root]}})
        }
    return reopened, closed_by


def _with_integrity(
    backup_data: BackupData, organization_id: str
) -> tuple[BackupData, dict[str, Any] | None, set[str]]:
    """A backup with the proof of its entries, and those that an old one can't prove."""
    from dataclasses import asdict

    from sibyl_core.memory_pipeline.observations import SourceKind
    from sibyl_core.migrate.archive_lineage import seal_archive_lineage
    from sibyl_core.migrate.legacy_source_archive import build_legacy_source_archive
    from sibyl_core.services.graph_entity_store import _entity_record

    if backup_data.version == "3.0":
        sealed, _, _ = seal_archive_lineage(asdict(backup_data), None)
        assert sealed is not None
        backup_data = BackupData(**sealed)
        return backup_data, backup_data.source_integrity, set()
    if backup_data.source_integrity is not None:
        raise ValueError("legacy graph payload cannot carry unrecognized integrity")
    records = [
        dict(_entity_record(_entity_from_backup_data(row), group_id=organization_id))
        for row in backup_data.entities
    ]
    integrity, unavailable_ids = build_legacy_source_archive(
        records, kind=SourceKind.GRAPH_ENTITY, organizations=[organization_id]
    )
    return backup_data, integrity, unavailable_ids


def _texts_in(integrity: dict[str, Any] | None) -> dict[str, str]:
    """The raw memory that each entry of a backup has its text from."""
    return {
        row["record"]["uuid"]: str(text)
        for row in (integrity or {}).get("source_rows", [])
        if (text := (row["record"].get("attributes") or {}).get("raw_memory_id"))
    }


@dataclass(frozen=True)
class WhatStays:
    """What a restore with --clean leaves as it is on the server."""

    # Entries that count as hidden, and those that keep the text they have.
    taken_back: set[str]
    left_alone: set[str]
    # Entries that go back with a memory, because only its revise closed them.
    reopened: set[str]
    # The raw memories behind every entry that stays.
    captures: set[str]


async def what_stays(backup_data: BackupData, *, organization_id: str) -> WhatStays:
    """Decide which entries a restore with --clean leaves alone, and what they are made from.

    Content is restored first and can't ask later: it would have deleted by then
    what those entries need, and brought back values that the answer depends on.
    So this is asked once, before either is written, and both halves go by it.
    """
    from sibyl_core.memory_pipeline.observations import SourceKind
    from sibyl_core.memory_pipeline.source_lifecycle import correction_event, made_from_older_text
    from sibyl_core.services.graph_records import _entity_from_row
    from sibyl_core.services.memory_source_validation import captures_behind
    from sibyl_core.services.source_archive_store import captures_named_by, plan_source_restore

    _, integrity, _ = _with_integrity(backup_data, organization_id)
    driver = (await get_graph_runtime(organization_id)).client
    taken_back, left_alone = await _taken_back_since(
        driver, organization_id, _texts_in(integrity), clean=True
    )
    records = [row["record"] for row in (integrity or {}).get("source_rows", [])]
    reopened, closed_by = await _closed_by_a_revise(
        driver, organization_id, [record["uuid"] for record in records]
    )
    # One that is newer than the backup has no earlier text there to go back to.
    in_backup = {name for record in records for name in captures_named_by(record)}
    closed_by = {uuid: names & in_backup for uuid, names in closed_by.items()}
    while True:
        plan = await plan_source_restore(
            driver.execute_query,
            integrity,
            kind=SourceKind.GRAPH_ENTITY,
            organizations=[organization_id],
            skip_existing=False,
            taken_back=taken_back,
            left_alone=left_alone,
            reopened=reopened,
            closed_by=closed_by,
            clean=True,
        )
        behind = await captures_behind(organization_id, plan.still_named)
        now = {name: correction_event(memory, blocking=False) for name, memory in behind.items()}
        going_back = set(plan.restored) - left_alone
        # A memory that was revised and stays would leave these with its older text.
        outdated = {
            record["uuid"]
            for record in records
            if record["uuid"] in going_back
            and any(
                made_from_older_text(_entity_from_row(record).metadata, now[name])
                for name in captures_named_by(record) & now.keys()
            )
        }
        if not outdated:
            return WhatStays(taken_back, left_alone, reopened, set(behind))
        left_alone |= outdated


async def organizations_with_raw_memories() -> list[str]:
    from sibyl_core.backends.surreal.records import normalize_records
    from sibyl_core.services.content_client import surreal_content_client

    async with surreal_content_client() as content:
        rows = await content.execute_query(
            "SELECT organization_id FROM raw_captures GROUP BY organization_id;"
        )
    return [str(row["organization_id"]) for row in normalize_records(rows)]


async def behind_every_entry(organization_id: str) -> set[str]:
    """The raw memories that the entries of a graph are made from which isn't restored.

    All of its entries stay as they are, and so does what they are made from.
    """
    from sibyl_core.services.memory_source_validation import captures_behind
    from sibyl_core.services.source_archive_store import captures_of_entries

    driver = (await get_graph_runtime(organization_id)).client
    named = await captures_of_entries(driver.execute_query, organization_id)
    return set(await captures_behind(organization_id, named))


async def _settle_texts(
    graph: Any, organization_id: str, entries: list[str], *, since: datetime, clean: bool
) -> list[str]:
    """Bring corrections and texts in line with the entries as they are after a restore.

    Corrections come first: a restored row can be older than the last one, so the
    server takes each to its rows again. Then an entry that has an earlier text
    again is found by it. If the process ends in between, the corrections are due
    and the text is still kept back. The other way round it could be found while
    nobody knows of a correction that its entry lacks. The same restore run again
    does the rest, because the graph is asked and not what this run wrote. Each is
    tried whatever became of the other. Returns what a failure leaves undone.
    """
    from sibyl_core.backends.surreal.schema_correction_due import mark_corrected_captures
    from sibyl_core.services.content_client import (
        content_schema_version_at_least,
        surreal_content_client,
    )
    from sibyl_core.services.content_raw_persistence import mark_texts_replaced, replaced_by
    from sibyl_core.services.source_archive_store import restore_batches, told

    async def have_corrections_finished() -> None:
        async with surreal_content_client() as content:
            # A new store has no memories, and an older one gets its marks in the upgrade.
            if await content_schema_version_at_least(content, 64):
                await mark_corrected_captures(content.execute_query, [organization_id])

    async def recall_current_texts() -> None:
        for batch in restore_batches(entries):
            there = await _with_their_texts(graph, batch)
            texts, withheld = await _raw_memories(
                organization_id, {str(entry["text"]) for entry in there}, clean=clean
            )
            current = [
                text
                for entry in there
                if (text := str(entry["text"])) in texts.keys() - withheld.before
                # An entry that fewer people read than the text says nothing about it to the others.
                and (not entry.get("memory_scope") or replaced_by(texts[text], entry)[0])
            ]
            # A later mark is from a save during the restore.
            await mark_texts_replaced(organization_id, {}, current=current, before=since)

    undone = []
    for settle, event, left in (
        (
            have_corrections_finished,
            "graph_restore_corrections_not_marked",
            "corrections that are newer than the backup were not applied to the restored rows; "
            "running the same restore again does that",
        ),
        (
            recall_current_texts,
            "graph_restore_texts_not_recalled",
            "earlier texts that entries have again still count as replaced, so a search can miss "
            "those entries; running the same restore again changes that",
        ),
    ):
        try:
            await settle()
        except Exception as exc:
            log.warning(event, organization_id=organization_id, error_type=type(exc).__name__)
            undone.append(f"{left}: {told(exc)}")
    return undone


async def _forget_undone_edits(runtime: Any, integrity: dict[str, Any] | None) -> list[str]:
    """Take away what quotes a later text of an entry that has an earlier one again.

    The graph is asked here too, so this can be done by the next run as well.
    """
    from sibyl_core.projection.memory import PROJECTABLE_ENTITY_TYPES
    from sibyl_core.services.memory_lineage import forget_undone_edits
    from sibyl_core.services.source_archive_store import told

    try:
        rows = [row["record"] for row in (integrity or {}).get("source_rows", [])]
        await forget_undone_edits(
            runtime, [row["uuid"] for row in rows if row["entity_type"] in PROJECTABLE_ENTITY_TYPES]
        )
    except Exception as exc:
        log.warning("graph_restore_undone_edits_stay", error_type=type(exc).__name__)
        return [
            "links and names from later texts of restored entries are still to be "
            f"cleaned up; running the same restore again does that: {told(exc)}"
        ]
    return []


async def restore_backup(
    backup_data: BackupData,
    *,
    organization_id: str,
    skip_existing: bool = True,
    clean: bool = False,
    stays: WhatStays | None = None,
) -> RestoreResult:
    """Restore graph data from a backup.

    Args:
        backup_data: The backup data to restore.
        organization_id: Organization UUID to restore into.
        skip_existing: If True, skip entities/relationships that already exist.
        stays: What `what_stays` said before the content was restored.

    Returns:
        RestoreResult with restore statistics.
    """
    log.info(
        "Restoring backup",
        organization_id=organization_id,
        entities=backup_data.entity_count,
        relationships=backup_data.relationship_count,
        episodes=backup_data.episode_count,
        mentions=backup_data.mention_count,
    )
    start_time = time.time()

    errors: list[str] = []
    entities_restored = 0
    entities_skipped = 0
    relationships_restored = 0
    relationships_skipped = 0
    episodes_restored = 0
    episodes_skipped = 0
    mentions_restored = 0
    mentions_skipped = 0
    integrity_conflicts: list[dict[str, str]] = []
    quarantined: list[dict[str, str]] = []
    writing = False

    try:
        from sibyl_core.memory_pipeline.observations import SourceKind
        from sibyl_core.migrate.archive import (
            normalize_mention_payloads,
            normalize_relationship_payloads,
        )
        from sibyl_core.migrate.graph_companion_restore import (
            apply_companions,
            plan_companions,
            prepare_companion_restore,
            without_links_of,
        )
        from sibyl_core.migrate.graph_companions import relationship_from_archive
        from sibyl_core.services.source_archive_store import (
            apply_source_restore,
            check_unique_writes,
            plan_source_restore,
        )

        # Validate the entire payload before any source or companion can change.
        episodes = [
            _episode_from_payload(row, organization_id=organization_id)
            for row in backup_data.episodes
        ]
        relationships = [
            relationship_from_archive(row)
            for row in normalize_relationship_payloads(backup_data.relationships)
        ]
        mentions = [
            _mention_from_payload(row, organization_id=organization_id)
            for row in normalize_mention_payloads(backup_data.mentions)
        ]
        backup_data, integrity, unavailable_ids = _with_integrity(backup_data, organization_id)
        if backup_data.version == "3.0":
            quarantined = [
                row for row in backup_data.lineage_validation if row.get("status") == "quarantined"
            ]
        companions = prepare_companion_restore(
            organization_id=organization_id,
            episodes=episodes,
            relationships=relationships,
            mentions=mentions,
        )
        runtime = await get_graph_runtime(organization_id)
        driver = runtime.client
        made_from = _texts_in(integrity)
        taken_back, left_alone = (
            (stays.taken_back, stays.left_alone)
            if stays is not None
            else await _taken_back_since(driver, organization_id, made_from, clean=clean)
        )
        # Every write is decided, and every refusal raised, before the first
        # one is sent. The writes then go out in bounded transactions.
        plan = await plan_source_restore(
            driver.execute_query,
            integrity,
            kind=SourceKind.GRAPH_ENTITY,
            organizations=[organization_id],
            skip_existing=skip_existing,
            taken_back=taken_back,
            left_alone=left_alone,
            reopened=stays.reopened if stays is not None else set(),
            clean=clean,
            clean_graph_auxiliary=clean,
        )
        companions = without_links_of(
            companions,
            {identity for _, identity in plan.staying},
            {identity for _, identity in plan.drawn_here},
            clean=clean,
        )
        # A save from here on stops the restore of its entry, or comes after it.
        planned_at = datetime.now(UTC)
        companion_writes = await plan_companions(
            driver,
            companions,
            skip_existing=skip_existing,
            clean=clean,
            entities={identity for _, identity in plan.present} - plan.gone,
            retired=plan.gone,
        )
        await check_unique_writes(
            driver.execute_query,
            [*plan.unique_writes, *companion_writes.unique_writes],
            vacated=plan.vacated,
        )
        writing = True
        await apply_source_restore(driver.execute_query, plan)
        await apply_companions(driver, companion_writes)
        companion_counts = companion_writes.counts
        restored_ids = plan.restored
        await _reopen_graph_embedding_plane(driver, organization_id)
        entities_restored = len(restored_ids)
        entities_skipped = backup_data.entity_count - entities_restored
        integrity_conflicts = plan.conflicts
        quarantined.extend(
            {
                "source_id": identity,
                "reason": "unverifiable_legacy_lineage",
                "repair": "reauthor_under_new_capture_identity",
            }
            for identity in restored_ids
            if identity in unavailable_ids
        )
        episodes_restored = companion_counts.episodes_restored
        episodes_skipped = companion_counts.episodes_skipped
        relationships_restored = companion_counts.relationships_restored
        relationships_skipped = len(relationships) - relationships_restored
        mentions_restored = companion_counts.mentions_restored
        mentions_skipped = companion_counts.mentions_skipped
    except Exception as e:
        log.exception("Restore failed", error=str(e))
        from sibyl_core.services.source_archive_store import interrupted_restore, told

        errors.append(interrupted_restore(e) if writing else f"nothing was written: {told(e)}")

    if writing:
        but = "" if errors else "the graph was restored, but "
        undone = await _settle_texts(
            driver, organization_id, list(made_from), since=planned_at, clean=clean
        )
        # A clean restore deletes what the backup doesn't have.
        if not errors and not clean:
            undone += await _forget_undone_edits(runtime, integrity)
        errors += [but + left for left in undone]

    duration = time.time() - start_time
    log.info(
        "Restore ended",
        entities_restored=entities_restored,
        entities_skipped=entities_skipped,
        relationships_restored=relationships_restored,
        relationships_skipped=relationships_skipped,
        episodes_restored=episodes_restored,
        episodes_skipped=episodes_skipped,
        mentions_restored=mentions_restored,
        mentions_skipped=mentions_skipped,
        errors=len(errors),
        duration=duration,
    )
    return RestoreResult(
        success=not errors,
        entities_restored=entities_restored,
        relationships_restored=relationships_restored,
        entities_skipped=entities_skipped,
        relationships_skipped=relationships_skipped,
        errors=errors[:50],  # Limit error list
        duration_seconds=duration,
        episodes_restored=episodes_restored,
        episodes_skipped=episodes_skipped,
        mentions_restored=mentions_restored,
        mentions_skipped=mentions_skipped,
        integrity_conflicts=integrity_conflicts,
        quarantined=quarantined,
    )


@dataclass
class BackfillResult:
    """Result of a relationship backfill operation."""

    success: bool
    relationships_created: int
    tasks_without_project: int
    tasks_already_linked: int
    errors: list[str]
    duration_seconds: float


async def backfill_task_project_relationships(
    *,
    organization_id: str,
    dry_run: bool = False,
) -> BackfillResult:
    """Backfill BELONGS_TO relationships for tasks with project_id in metadata.

    Finds tasks that have a project_id in their metadata but no BELONGS_TO
    relationship edge to that project, and creates the missing edges.

    Args:
        organization_id: Organization UUID to process.
        dry_run: If True, only report what would be done without making changes.

    Returns:
        BackfillResult with statistics about what was processed/created.
    """
    log.info(
        "Backfilling task->project relationships",
        organization_id=organization_id,
        dry_run=dry_run,
    )
    start_time = time.time()

    errors: list[str] = []
    relationships_created = 0
    tasks_without_project = 0
    tasks_already_linked = 0

    try:
        runtime = await get_graph_runtime(organization_id)
        entity_manager = runtime.entity_manager
        relationship_manager = runtime.relationship_manager

        # Get all tasks in pages so large organizations are fully processed.
        tasks: list[Entity] = []
        task_offset = 0
        while True:
            batch = await entity_manager.list_by_type(
                EntityType.TASK,
                limit=BACKFILL_PAGE_SIZE,
                offset=task_offset,
            )
            if not batch:
                break

            tasks.extend(batch)
            task_offset += BACKFILL_PAGE_SIZE

            if len(batch) < BACKFILL_PAGE_SIZE:
                break

        log.info("Found tasks to process", count=len(tasks))

        # Get all projects for validation.
        project_ids: set[str] = set()
        project_offset = 0
        while True:
            projects = await entity_manager.list_by_type(
                EntityType.PROJECT,
                limit=BACKFILL_PAGE_SIZE,
                offset=project_offset,
                include_archived=True,
            )
            if not projects:
                break

            project_ids.update(p.id for p in projects)
            project_offset += BACKFILL_PAGE_SIZE

            if len(projects) < BACKFILL_PAGE_SIZE:
                break

        log.info("Found projects", count=len(project_ids))

        for task in tasks:
            task_id = task.id
            project_id = task.metadata.get("project_id") if task.metadata else None

            if not project_id:
                tasks_without_project += 1
                continue

            # Validate project exists
            if project_id not in project_ids:
                errors.append(f"Task {task_id}: project {project_id} not found")
                continue

            # Check if BELONGS_TO relationship already exists
            existing_rels = await relationship_manager.get_for_entity(task_id, direction="outgoing")
            has_belongs_to = any(
                r.target_id == project_id and r.relationship_type == RelationshipType.BELONGS_TO
                for r in existing_rels
            )

            if has_belongs_to:
                tasks_already_linked += 1
                continue

            # Create the missing relationship
            if dry_run:
                log.info("Would create BELONGS_TO", task=task_id, project=project_id)
                relationships_created += 1
            else:
                try:
                    rel = Relationship(
                        id=f"rel_{task_id}_belongs_to_{project_id}",
                        source_id=task_id,
                        target_id=project_id,
                        relationship_type=RelationshipType.BELONGS_TO,
                        metadata={"backfilled": True, "created_at": datetime.now(UTC).isoformat()},
                    )
                    await relationship_manager.create(rel)
                    relationships_created += 1
                    log.info("Created BELONGS_TO", task=task_id, project=project_id)
                except Exception as e:
                    errors.append(f"Task {task_id}: {e}")

        duration = time.time() - start_time
        log.info(
            "Backfill completed",
            relationships_created=relationships_created,
            tasks_without_project=tasks_without_project,
            tasks_already_linked=tasks_already_linked,
            errors=len(errors),
            duration=duration,
            dry_run=dry_run,
        )

        return BackfillResult(
            success=len(errors) == 0,
            relationships_created=relationships_created,
            tasks_without_project=tasks_without_project,
            tasks_already_linked=tasks_already_linked,
            errors=errors[:50],
            duration_seconds=duration,
        )

    except Exception as e:
        log.exception("Backfill failed", error=str(e))
        return BackfillResult(
            success=False,
            relationships_created=relationships_created,
            tasks_without_project=tasks_without_project,
            tasks_already_linked=tasks_already_linked,
            errors=[str(e), *errors[:49]],
            duration_seconds=time.time() - start_time,
        )


@dataclass
class ProjectIdBackfillResult:
    """Result of project_id property backfill."""

    success: bool
    nodes_updated: int
    nodes_already_set: int
    nodes_without_project_rel: int
    errors: list[str]
    duration_seconds: float


async def backfill_project_id_from_relationships(
    *,
    organization_id: str,
    dry_run: bool = False,
) -> ProjectIdBackfillResult:
    """Backfill project_id property on nodes based on BELONGS_TO relationships.

    Finds nodes that have BELONGS_TO relationships to projects but are missing
    the project_id property, and sets it based on the relationship target.

    Args:
        organization_id: Organization UUID to process.
        dry_run: If True, only report what would be done without making changes.

    Returns:
        ProjectIdBackfillResult with statistics about what was processed/updated.
    """
    log.info(
        "backfill_project_id_start",
        organization_id=organization_id,
        dry_run=dry_run,
    )
    start_time = time.time()

    errors: list[str] = []
    nodes_updated = 0
    nodes_already_set = 0
    nodes_without_project_rel = 0

    try:
        runtime = await get_graph_runtime(organization_id)
        entity_manager = runtime.entity_manager
        relationship_manager = runtime.relationship_manager

        project_ids: set[str] = set()
        project_offset = 0
        while True:
            projects = await entity_manager.list_by_type(
                EntityType.PROJECT,
                limit=BACKFILL_PAGE_SIZE,
                offset=project_offset,
                include_archived=True,
            )
            if not projects:
                break
            project_offset += len(projects)
            project_ids.update(
                str(project.id) for project in projects if getattr(project, "id", None)
            )

        updates_needed: list[tuple[str, str, str]] = []
        entity_offset = 0
        while True:
            entities = await entity_manager.list_all(
                limit=BACKFILL_PAGE_SIZE,
                offset=entity_offset,
                include_archived=True,
            )
            if not entities:
                break

            entity_offset += len(entities)
            for entity in entities:
                node_id = getattr(entity, "id", None)
                if not node_id:
                    continue

                metadata = getattr(entity, "metadata", None)
                metadata = metadata if isinstance(metadata, dict) else {}
                project_id = getattr(entity, "project_id", None) or metadata.get("project_id")
                if project_id:
                    nodes_already_set += 1
                    continue

                relationships = await relationship_manager.get_for_entity(
                    str(node_id),
                    relationship_types=[RelationshipType.BELONGS_TO],
                    direction="outgoing",
                )
                relationship_project_id = next(
                    (
                        relationship.target_id
                        for relationship in relationships
                        if relationship.target_id in project_ids
                    ),
                    None,
                )

                if relationship_project_id:
                    updates_needed.append(
                        (
                            str(node_id),
                            str(relationship_project_id),
                            str(getattr(entity, "name", "") or ""),
                        )
                    )
                else:
                    nodes_without_project_rel += 1

        log.info("backfill_nodes_found", count=len(updates_needed))

        if dry_run:
            for node_id, project_id, node_name in updates_needed:
                log.info(
                    "backfill_would_update",
                    node_id=node_id,
                    node_name=node_name,
                    project_id=project_id,
                )
            nodes_updated = len(updates_needed)
        else:
            for node_id, project_id, node_name in updates_needed:
                try:
                    await entity_manager.update(node_id, {"project_id": project_id})
                    nodes_updated += 1
                    log.debug(
                        "backfill_node_updated",
                        node_id=node_id,
                        node_name=node_name,
                        project_id=project_id,
                    )
                except Exception as e:
                    errors.append(f"Node {node_id}: {e}")

        if not dry_run:
            nodes_already_set += nodes_updated

        duration = time.time() - start_time
        log.info(
            "backfill_project_id_complete",
            nodes_updated=nodes_updated,
            nodes_already_set=nodes_already_set,
            nodes_without_project_rel=nodes_without_project_rel,
            errors=len(errors),
            duration=duration,
            dry_run=dry_run,
        )

        return ProjectIdBackfillResult(
            success=len(errors) == 0,
            nodes_updated=nodes_updated,
            nodes_already_set=nodes_already_set,
            nodes_without_project_rel=nodes_without_project_rel,
            errors=errors[:50],
            duration_seconds=duration,
        )

    except Exception as e:
        log.exception("backfill_project_id_failed", error=str(e))
        return ProjectIdBackfillResult(
            success=False,
            nodes_updated=nodes_updated,
            nodes_already_set=nodes_already_set,
            nodes_without_project_rel=nodes_without_project_rel,
            errors=[str(e), *errors[:49]],
            duration_seconds=time.time() - start_time,
        )


# =============================================================================
# Episode -> Task Relationship Backfill
# =============================================================================


@dataclass
class EpisodeRelationshipBackfillResult:
    """Result of episode -> task relationship backfill."""

    success: bool
    relationships_created: int
    episodes_already_linked: int
    episodes_without_task: int
    errors: list[str]
    duration_seconds: float


async def backfill_episode_task_relationships(
    *,
    organization_id: str,
    dry_run: bool = False,
) -> EpisodeRelationshipBackfillResult:
    """Backfill RELATED_TO relationships from episodes to their referenced tasks.

    Finds episode nodes that have a task_id in their metadata but no
    relationship to that task, and creates RELATED_TO edges.

    Args:
        organization_id: The organization UUID.
        dry_run: If True, only report what would be done without making changes.

    Returns:
        EpisodeRelationshipBackfillResult with counts and any errors.
    """
    import json
    import time

    start_time = time.time()
    relationships_created = 0
    episodes_already_linked = 0
    episodes_without_task = 0
    errors: list[str] = []

    log.info(
        "backfill_episode_task_start",
        organization_id=organization_id,
        dry_run=dry_run,
    )

    try:
        runtime = await get_graph_runtime(organization_id)
        entity_manager = runtime.entity_manager
        relationship_manager = runtime.relationship_manager

        # Parse metadata and collect episodes with task references
        episodes_to_link: list[tuple[str, str]] = []  # (episode_id, task_id)
        offset = 0
        while True:
            episodes = await entity_manager.list_by_type(
                EntityType.EPISODE,
                limit=BACKFILL_PAGE_SIZE,
                offset=offset,
                include_archived=True,
            )
            if not episodes:
                break

            offset += len(episodes)
            for episode in episodes:
                metadata_raw = getattr(episode, "metadata", None)
                if not metadata_raw:
                    continue

                try:
                    metadata = (
                        json.loads(metadata_raw) if isinstance(metadata_raw, str) else metadata_raw
                    )
                except (json.JSONDecodeError, TypeError):
                    continue

                if not isinstance(metadata, dict):
                    continue

                task_id = metadata.get("task_id")
                if task_id and getattr(episode, "id", None):
                    episodes_to_link.append((str(episode.id), str(task_id)))

        log.info("backfill_episodes_with_task_ref", count=len(episodes_to_link))

        # Check which ones need relationships created
        for episode_id, task_id in episodes_to_link:
            relationships = await relationship_manager.get_for_entity(
                episode_id,
                direction="both",
            )
            has_rel = any(
                (relationship.source_id == episode_id and relationship.target_id == task_id)
                or (relationship.source_id == task_id and relationship.target_id == episode_id)
                for relationship in relationships
            )

            if has_rel:
                episodes_already_linked += 1
                continue

            task = await entity_manager.get(task_id)
            if not task:
                episodes_without_task += 1
                continue

            # Create the relationship
            if dry_run:
                log.debug(
                    "would_create_episode_task_rel",
                    episode_id=episode_id,
                    task_id=task_id,
                )
            else:
                try:
                    await relationship_manager.create(
                        Relationship(
                            id=f"rel_{uuid4().hex}",
                            relationship_type=RelationshipType.RELATED_TO,
                            source_id=episode_id,
                            target_id=task_id,
                            metadata={"backfilled": True},
                            created_at=datetime.now(UTC),
                        )
                    )
                    log.debug(
                        "created_episode_task_rel",
                        episode_id=episode_id,
                        task_id=task_id,
                    )
                except Exception as e:
                    errors.append(f"Failed to link {episode_id} -> {task_id}: {e}")
                    continue

            relationships_created += 1

        duration = time.time() - start_time
        log.info(
            "backfill_episode_task_complete",
            relationships_created=relationships_created,
            episodes_already_linked=episodes_already_linked,
            episodes_without_task=episodes_without_task,
            errors=len(errors),
            duration=duration,
            dry_run=dry_run,
        )

        return EpisodeRelationshipBackfillResult(
            success=not errors,
            relationships_created=relationships_created,
            episodes_already_linked=episodes_already_linked,
            episodes_without_task=episodes_without_task,
            errors=errors[:50],
            duration_seconds=duration,
        )

    except Exception as e:
        log.exception("backfill_episode_task_failed", error=str(e))
        return EpisodeRelationshipBackfillResult(
            success=False,
            relationships_created=relationships_created,
            episodes_already_linked=episodes_already_linked,
            episodes_without_task=episodes_without_task,
            errors=[str(e), *errors[:49]],
            duration_seconds=time.time() - start_time,
        )


@dataclass
class DenormalizedFieldsBackfillResult:
    """Result of denormalizing metadata fields onto the entity row."""

    success: bool
    entities_scanned: int
    entities_updated: int
    entities_already_set: int
    errors: list[str]
    duration_seconds: float


# Fields that filtered list queries expect at the top level of the entity row.
# When metadata has them but the row doesn't, the optimized SurrealDB filter
# misses the entity (issue surfaced during the 2026-05-05 task audit).
_DENORMALIZED_FIELDS = (
    "project_id",
    "epic_id",
    "task_id",
    "status",
    "priority",
    "complexity",
    "feature",
    "tags",
)


async def backfill_denormalized_fields(
    *,
    organization_id: str,
    dry_run: bool = False,
) -> DenormalizedFieldsBackfillResult:
    """Re-write entity rows so denormalized fields match metadata.

    Older task/epic rows store filter fields only inside ``attributes.metadata``.
    The optimized SurrealDB list query filters on top-level columns and skips
    them, leaving rows invisible to ``sibyl task list`` until they get touched
    by an update. This walks every entity, finds rows where any field in
    ``_DENORMALIZED_FIELDS`` is present in metadata but not at the top level,
    and re-saves them so ``_collect_properties`` repopulates the columns.

    Detection compares the raw SurrealDB row columns against the parsed
    ``attributes.metadata`` JSON — not the hydrated Entity model, which
    auto-populates ``project_id``/``epic_id``/etc. from metadata even when the
    row column is empty.
    """
    import json

    log.info(
        "backfill_denormalized_fields_start",
        organization_id=organization_id,
        dry_run=dry_run,
    )
    start_time = time.time()

    errors: list[str] = []
    entities_scanned = 0
    entities_updated = 0
    entities_already_set = 0

    def _row_value_missing(value: Any) -> bool:
        return value is None or value == "" or value == []

    try:
        from sibyl_core.services.graph_common import normalize_graph_records

        runtime = await get_graph_runtime(organization_id)
        entity_manager = runtime.entity_manager
        client = runtime.client

        offset = 0
        while True:
            rows = normalize_graph_records(
                await client.execute_query(
                    """
                    SELECT uuid,
                           attributes.metadata AS metadata,
                           project_id,
                           epic_id,
                           task_id,
                           status,
                           priority,
                           complexity,
                           feature,
                           tags,
                           updated_at,
                           created_at
                    FROM entity
                    WHERE group_id = $group_id
                    ORDER BY updated_at DESC, created_at DESC, uuid DESC
                    LIMIT $limit START $offset;
                    """,
                    group_id=organization_id,
                    limit=BACKFILL_PAGE_SIZE,
                    offset=offset,
                )
            )
            if not rows:
                break
            offset += len(rows)
            entities_scanned += len(rows)

            for row in rows:
                entity_id = row.get("uuid")
                if not entity_id:
                    continue

                raw_metadata = row.get("metadata")
                if isinstance(raw_metadata, str):
                    try:
                        metadata = json.loads(raw_metadata)
                    except json.JSONDecodeError:
                        metadata = {}
                elif isinstance(raw_metadata, dict):
                    metadata = raw_metadata
                else:
                    metadata = {}

                missing = {
                    field_name: metadata[field_name]
                    for field_name in _DENORMALIZED_FIELDS
                    if metadata.get(field_name) is not None
                    and _row_value_missing(row.get(field_name))
                }
                if not missing:
                    entities_already_set += 1
                    continue

                if dry_run:
                    entities_updated += 1
                    log.info(
                        "backfill_would_denormalize",
                        entity_id=entity_id,
                        missing=list(missing.keys()),
                    )
                    continue

                try:
                    await entity_manager.update(entity_id, missing)
                    entities_updated += 1
                except Exception as exc:
                    errors.append(f"{entity_id}: {exc}")
                    log.warning(
                        "backfill_denormalize_failed",
                        entity_id=entity_id,
                        error=str(exc),
                    )

        duration = time.time() - start_time
        log.info(
            "backfill_denormalized_fields_complete",
            entities_scanned=entities_scanned,
            entities_updated=entities_updated,
            entities_already_set=entities_already_set,
            errors=len(errors),
            duration=duration,
            dry_run=dry_run,
        )

        return DenormalizedFieldsBackfillResult(
            success=not errors,
            entities_scanned=entities_scanned,
            entities_updated=entities_updated,
            entities_already_set=entities_already_set,
            errors=errors[:50],
            duration_seconds=duration,
        )
    except Exception as exc:
        log.exception("backfill_denormalized_fields_failed", error=str(exc))
        return DenormalizedFieldsBackfillResult(
            success=False,
            entities_scanned=entities_scanned,
            entities_updated=entities_updated,
            entities_already_set=entities_already_set,
            errors=[str(exc), *errors[:49]],
            duration_seconds=time.time() - start_time,
        )
