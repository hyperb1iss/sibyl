"""Admin endpoints for health, stats, backup, restore, and audit."""

import csv
import io
import json
from datetime import UTC, datetime
from time import perf_counter
from typing import Any, Literal, cast
from uuid import UUID, uuid4

import httpx
import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from pydantic_core import to_jsonable_python
from surrealdb.data.types.datetime import Datetime as SurrealDatetime

from sibyl.api.decorators import handle_workflow_errors
from sibyl.api.schemas import (
    AdminAuditEventResponse,
    AdminAuditListResponse,
    BackfillRequest,
    BackfillResponse,
    BackupDataSchema,
    BackupResponse,
    DebugQueryRequest,
    DebugQueryResponse,
    DevStatusResponse,
    HealthResponse,
    ProjectRecordBackfillItem,
    ProjectRecordBackfillRequest,
    ProjectRecordBackfillResponse,
    RestoreRequest,
    RestoreResponse,
    StatsResponse,
)
from sibyl.auth.dependencies import (
    get_current_organization,
    get_current_user,
    require_org_role,
    require_unbound_credential,
)
from sibyl.config import settings
from sibyl.coordination import get_coordination_health
from sibyl.coordination.broker import live_crawl_job_id
from sibyl.persistence.auth_runtime import (
    create_project_record,
    get_project_record_by_graph_id,
    list_audit_events,
    log_audit_event,
)
from sibyl.persistence.content_common import state_of_unfinished_crawl
from sibyl.persistence.content_runtime import (
    get_content_read_session,
    get_source_sync_counts,
    list_crawl_sources,
    reset_stuck_crawl_source,
)
from sibyl_core.audit import audit_event_action, audit_event_details, audit_event_resource
from sibyl_core.auth import AuthOrganization, AuthUser, OrganizationRole
from sibyl_core.backends.surreal.url_schemes import (
    redact_surreal_url,
    safe_error_detail,
    surreal_http_base_url,
    surreal_url_credentials,
)
from sibyl_core.config import settings as core_settings
from sibyl_core.models import CrawlStatus, Entity, SourceType
from sibyl_core.models.entities import EntityType
from sibyl_core.utils import fingerprint_text
from sibyl_core.utils.query import query_tokens, upper_query_tokens

log = structlog.get_logger()

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    # No router-level auth - endpoints specify their own requirements
)

# Role sets for different permission levels
_READ_ROLES = (OrganizationRole.OWNER, OrganizationRole.ADMIN, OrganizationRole.MEMBER)
_ADMIN_ROLES = (OrganizationRole.OWNER, OrganizationRole.ADMIN)

# These act on every project in the organization at once, or read across them,
# so a key narrowed to some projects or memory spaces cannot run them.
_UNBOUND_BACKUP = Depends(require_unbound_credential("Backup and restore"))
_UNBOUND_BACKFILL = Depends(require_unbound_credential("An organization-wide backfill"))
_UNBOUND_AUDIT = Depends(require_unbound_credential("Reading the audit log"))
_UNBOUND_DEBUG = Depends(require_unbound_credential("Debugging the server"))


def _audit_event_response(row: dict[str, object]) -> AdminAuditEventResponse:
    return AdminAuditEventResponse(
        id=str(row.get("uuid") or ""),
        organization_id=str(row["organization_id"]) if row.get("organization_id") else None,
        user_id=str(row["user_id"]) if row.get("user_id") else None,
        actor_kind=str(row["actor_kind"]) if row.get("actor_kind") else None,
        action=audit_event_action(row),
        resource=audit_event_resource(row),
        ip_address=str(row["ip_address"]) if row.get("ip_address") else None,
        user_agent=str(row["user_agent"]) if row.get("user_agent") else None,
        details=audit_event_details(row),
        created_at=row.get("created_at") if isinstance(row.get("created_at"), datetime) else None,
    )


def _audit_filename(extension: str) -> str:
    timestamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    return f"sibyl-audit-{timestamp}.{extension}"


def _audit_csv_response(events: list[AdminAuditEventResponse]) -> Response:
    output = io.StringIO()
    writer = csv.DictWriter(
        output,
        fieldnames=[
            "created_at",
            "action",
            "user_id",
            "actor_kind",
            "organization_id",
            "resource",
            "ip_address",
            "user_agent",
            "details",
        ],
    )
    writer.writeheader()
    for event in events:
        writer.writerow(
            {
                "created_at": event.created_at.isoformat() if event.created_at else "",
                "action": event.action,
                "user_id": event.user_id or "",
                "actor_kind": event.actor_kind or "",
                "organization_id": event.organization_id or "",
                "resource": event.resource or "",
                "ip_address": event.ip_address or "",
                "user_agent": event.user_agent or "",
                "details": json.dumps(event.details, sort_keys=True, default=str),
            }
        )
    return Response(
        output.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{_audit_filename("csv")}"'},
    )


async def get_graph_stats_payload(group_id: str) -> dict[str, object]:
    from sibyl.persistence.graph_runtime import get_graph_stats_payload as service

    return await service(group_id)


def peek_graph_stats_payload(group_id: str) -> dict[str, object] | None:
    from sibyl.persistence.graph_runtime import peek_graph_stats_payload as service

    return service(group_id)


async def execute_debug_query(
    cypher: str,
    group_id: str,
    **params: object,
) -> list[dict[str, object]]:
    if _debug_query_uses_content_runtime(cypher):
        _validate_content_debug_query(cypher)
        from sibyl.persistence.content_runtime import execute_debug_query as service

        return await service(
            cypher,
            organization_id=group_id,
            group_id=group_id,
            org_id=group_id,
            **params,
        )

    from sibyl.persistence.graph_runtime import execute_debug_query as service

    return await service(cypher, group_id=group_id, **params)


def _debug_json_fallback(value: object) -> object:
    if isinstance(value, SurrealDatetime):
        return value.dt
    return str(value)


def _json_safe_debug_rows(rows: list[dict[str, object]]) -> list[dict[str, Any]]:
    return cast(
        "list[dict[str, Any]]",
        to_jsonable_python(rows, fallback=_debug_json_fallback),
    )


def _surreal_http_base_url() -> str | None:
    # A transport value for requests only: it keeps the path prefix, which
    # can carry a secret, so it is never returned in a response.
    return surreal_http_base_url(settings.resolved_surreal_url)


def _parse_surreal_metric_names(body: str) -> list[str]:
    names: set[str] = set()
    for line in body.splitlines():
        if not line or line.startswith("#"):
            continue
        metric = line.split(maxsplit=1)[0].split("{", 1)[0]
        if metric:
            names.add(metric)
    return sorted(names)


def _surreal_metrics_sample(metric_names: list[str]) -> dict[str, bool]:
    interesting = (
        "surrealdb_statement_total",
        "surrealdb_transaction_conflicts_total",
        "surrealdb_statement_duration_seconds",
        "surrealdb_query_duration_seconds",
        "surrealdb_http_request_duration_seconds",
        "surrealdb_session_active",
        "surrealdb_live_query_active",
    )
    available = set(metric_names)
    return {
        name: name in available or any(metric.startswith(f"{name}_") for metric in available)
        for name in interesting
    }


_EMBEDDING_SWEEP_STATUS_FIELDS = (
    "legacy_decision",
    "legacy_basis",
    "legacy_warning",
    "legacy_notice",
    "legacy_provisional",
    "deferred_age_seconds",
    "active_metadata",
    "complete_metadata",
    "complete_at",
    "lease_until",
    "last_run",
)
_EMBEDDING_SCHEMA_PENDING_STATE = "awaiting_schema_upgrade"
_EMBEDDING_AWAITING_EVIDENCE_STATE = "awaiting_evidence"


def _embedding_plane_state(state: dict[str, Any]) -> str:
    """Complete only for the model the plane is swept toward now.

    A plane waiting for other organizations to publish their evidence says
    so. A plane that adopted unstamped vectors with no evidence of their
    model never reads complete: it reports the warning until an operator
    re-embeds it, because a provider switch in the same deploy would look
    identical. A plane handed rows that lost their vector keeps its model and
    loses its completion time, and reads sweeping until they have one.
    """
    from sibyl_core.embeddings.provenance import same_vector_identity

    last_run = state.get("last_run")
    last_status = last_run.get("status") if isinstance(last_run, dict) else None
    if last_status in {"skipped_dimension_mismatch", "provider_failing", "store_failing"}:
        return str(last_status)
    if not state.get("legacy_decision") and state.get("legacy_deferred_at"):
        return _EMBEDDING_AWAITING_EVIDENCE_STATE
    if state.get("legacy_warning"):
        return str(state["legacy_warning"])
    if state.get("legacy_notice"):
        return str(state["legacy_notice"])
    if state.get("complete_at") and same_vector_identity(
        state.get("complete_metadata"), state.get("active_metadata")
    ):
        return "complete"
    return "sweeping"


async def get_embedding_sweep_status(
    organization_id: str, *, deployment_admin: bool = False
) -> dict[str, object]:
    """Each embedding plane's persisted sweep state, for the status dashboard.

    A plane that has not been swept yet reports ``{"state": "not_started"}``,
    one whose namespace has not run the sweep's migration reports
    ``awaiting_schema_upgrade``, and one waiting on other organizations'
    evidence says how many it waits on. Only a deployment admin sees which
    organizations those are: an organization owner may not learn other
    tenants' identifiers. A store that cannot be read reports the error type
    instead of failing the dashboard.
    """
    from sibyl.persistence.surreal.content import surreal_content_client
    from sibyl_core.backends.surreal.schema_embedding_states import embedding_sweep_schema_ready
    from sibyl_core.services import content_client
    from sibyl_core.services.document_embedding_sweep import DOCUMENT_CHUNK_EMBEDDING_PLANE
    from sibyl_core.services.embedding_evidence import read_evidence_wait
    from sibyl_core.services.embedding_sweep import read_embedding_sweep_state
    from sibyl_core.services.graph_embedding_sweep import GRAPH_EMBEDDING_PLANE
    from sibyl_core.services.graph_runtime import get_graph_client

    async def graph_state() -> dict[str, Any] | None:
        client = await get_graph_client(organization_id)
        if not await embedding_sweep_schema_ready(client.execute_query, graph=True):
            return None
        return await read_embedding_sweep_state(
            GRAPH_EMBEDDING_PLANE, organization_id, client.execute_query
        )

    async def chunk_state() -> dict[str, Any] | None:
        async with surreal_content_client() as client:

            async def execute(query: str, **params: object) -> object:
                return await content_client.select_many(client, query, **params)

            if not await embedding_sweep_schema_ready(execute, graph=False):
                return None
            return await read_embedding_sweep_state(
                DOCUMENT_CHUNK_EMBEDDING_PLANE, organization_id, execute
            )

    async def evidence_wait() -> dict[str, Any]:
        try:
            async with surreal_content_client() as client:
                return await read_evidence_wait(
                    lambda query, **params: content_client.select_many(client, query, **params)
                )
        except Exception:
            return {}

    status: dict[str, object] = {}
    for plane, read in (
        (GRAPH_EMBEDDING_PLANE, graph_state),
        (DOCUMENT_CHUNK_EMBEDDING_PLANE, chunk_state),
    ):
        try:
            state = await read()
        except Exception as exc:
            status[plane] = {"state": "unavailable", "error_type": type(exc).__name__}
            continue
        if state is None:
            status[plane] = {"state": _EMBEDDING_SCHEMA_PENDING_STATE}
            continue
        if not state:
            status[plane] = {"state": "not_started"}
            continue
        entry: dict[str, Any] = {
            "state": _embedding_plane_state(state),
            **{key: state.get(key) for key in _EMBEDDING_SWEEP_STATUS_FIELDS},
        }
        if entry["state"] == _EMBEDDING_AWAITING_EVIDENCE_STATE:
            wait = await evidence_wait()
            entry["waiting_on_count"] = wait.get("count") or 0
            if deployment_admin:
                entry["waiting_on_organizations"] = wait.get("organizations") or []
            # A plane waits at most the configured bound, then settles on the
            # evidence published so far.
            bound = core_settings.embedding_sweep_evidence_wait_seconds
            age = state.get("deferred_age_seconds")
            entry["evidence_wait_seconds"] = bound
            if isinstance(age, int | float):
                entry["settles_in_seconds"] = max(0, round(bound - age))
        status[plane] = jsonable_encoder(entry, custom_encoder={SurrealDatetime: str})
    return status


async def get_surreal_observability_status() -> dict[str, object]:
    base_url = _surreal_http_base_url()
    # What the payload shows: scheme, host, and port only.
    display_url = redact_surreal_url(base_url) if base_url is not None else None
    status: dict[str, object] = {
        "configured": base_url is not None,
        "base_url": display_url,
        "health_http_status": None,
        "metrics_http_status": None,
        "metrics_available": False,
        "metric_count": 0,
        "metrics_sample": {},
        "error": None,
    }
    if base_url is None:
        return status

    auth: tuple[str, str] | None = surreal_url_credentials(settings.resolved_surreal_url)
    password = settings.surreal_password.get_secret_value()
    if settings.surreal_username and password:
        auth = (settings.surreal_username, password)

    try:
        async with httpx.AsyncClient(timeout=2.0) as client:
            # Credentials go to both requests: once they left the URL, an
            # authenticated /health would otherwise start answering 401.
            health_response = await client.get(f"{base_url}/health", auth=auth)
            status["health_http_status"] = health_response.status_code

            metrics_response = await client.get(f"{base_url}/metrics", auth=auth)
            status["metrics_http_status"] = metrics_response.status_code
            if metrics_response.status_code == 200:
                metric_names = _parse_surreal_metric_names(metrics_response.text)
                status["metrics_available"] = True
                status["metric_count"] = len(metric_names)
                status["metrics_sample"] = _surreal_metrics_sample(metric_names)
    except Exception as exc:
        # An HTTP error message can quote the request URL, path included.
        detail = safe_error_detail(exc, base_url) and safe_error_detail(
            exc, settings.resolved_surreal_url
        )
        status["error"] = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
    return status


@router.get(
    "/health",
    response_model=HealthResponse,
    dependencies=[Depends(require_org_role(*_READ_ROLES))],
)
async def health(
    org: AuthOrganization = Depends(get_current_organization),
) -> HealthResponse:
    """Get server health status.

    Polled every 30 s by every open dashboard, so this proves the graph
    answers with a readiness probe rather than a count of every row. The
    type counts ride along only when the stats memo already holds them.
    """
    try:
        from sibyl_core.tools.core import get_health

        health_data = await get_health(organization_id=str(org.id), include_entity_counts=False)
        stats_data = peek_graph_stats_payload(str(org.id)) or {}
        entity_counts = stats_data.get("entity_counts")

        return HealthResponse(
            status=health_data.get("status", "unknown"),
            server_name=health_data.get("server_name", "sibyl"),
            uptime_seconds=health_data.get("uptime_seconds", 0),
            graph_connected=health_data.get("graph_connected", False),
            entity_counts=entity_counts if isinstance(entity_counts, dict) else {},
            errors=health_data.get("errors", []),
        )

    except Exception as e:
        log.exception("health_check_failed", error=str(e))
        return HealthResponse(
            status="unhealthy",
            server_name="sibyl",
            uptime_seconds=0,
            graph_connected=False,
            entity_counts={},
            errors=[str(e)],
        )


@router.post(
    "/write-test",
    dependencies=[Depends(require_org_role(*_READ_ROLES))],
)
async def write_test(
    org: AuthOrganization = Depends(get_current_organization),
    user: AuthUser = Depends(get_current_user),
) -> dict[str, str]:
    """Perform a short-lived graph write used by `sibyl doctor`."""
    probe_id = f"doctor_{uuid4().hex}"
    try:
        from sibyl.persistence.graph_runtime import execute_surreal_graph_query

        rows = await execute_surreal_graph_query(
            str(org.id),
            """
            CREATE sibyl_doctor_probe SET
                probe_id = $probe_id,
                group_id = $group_id,
                user_id = $user_id,
                created_at = time::now();
            DELETE sibyl_doctor_probe
                WHERE probe_id = $probe_id AND group_id = $org_group_id
                RETURN BEFORE;
            """,
            probe_id=probe_id,
            org_group_id=str(org.id),
            user_id=str(user.id),
        )
        if rows is None:
            raise RuntimeError("active graph runtime does not expose SurrealDB writes")
        return {"status": "ok", "probe_id": probe_id}
    except Exception as exc:
        log.exception("doctor_write_test_failed", org_id=str(org.id), error=str(exc))
        raise HTTPException(status_code=503, detail="Write probe failed") from exc


@router.get(
    "/stats",
    response_model=StatsResponse,
    dependencies=[Depends(require_org_role(*_READ_ROLES))],
)
@handle_workflow_errors("stats")
async def stats(
    org: AuthOrganization = Depends(get_current_organization),
) -> StatsResponse:
    """Get knowledge graph statistics."""
    stats_data = await get_graph_stats_payload(str(org.id))

    return StatsResponse(
        entity_counts=stats_data.get("entity_counts", {}),
        total_entities=stats_data.get("total_entities", 0),
    )


@router.get(
    "/audit",
    response_model=AdminAuditListResponse,
    dependencies=[Depends(require_org_role(*_ADMIN_ROLES)), _UNBOUND_AUDIT],
)
async def list_admin_audit(
    org: AuthOrganization = Depends(get_current_organization),
    user_id: str | None = Query(default=None, description="Filter by actor user ID"),
    action: str | None = Query(default=None, description="Filter by audit action"),
    resource: str | None = Query(default=None, description="Filter by resource label or ID"),
    start_time: datetime | None = Query(default=None, description="Inclusive start time"),
    end_time: datetime | None = Query(default=None, description="Inclusive end time"),
    limit: int = Query(default=50, ge=1, le=200, description="Maximum audit events"),
    offset: int = Query(default=0, ge=0, description="Pagination offset"),
) -> AdminAuditListResponse:
    rows, total = await list_audit_events(
        organization_id=org.id,
        user_id=user_id,
        action=action,
        resource=resource,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        offset=offset,
    )
    return AdminAuditListResponse(
        events=[_audit_event_response(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
        has_more=total > offset + len(rows),
    )


@router.get(
    "/audit/export",
    dependencies=[Depends(require_org_role(*_ADMIN_ROLES)), _UNBOUND_AUDIT],
)
async def export_admin_audit(
    org: AuthOrganization = Depends(get_current_organization),
    export_format: Literal["csv", "json"] = Query(
        default="csv",
        alias="format",
        description="Export format",
    ),
    user_id: str | None = Query(default=None, description="Filter by actor user ID"),
    action: str | None = Query(default=None, description="Filter by audit action"),
    resource: str | None = Query(default=None, description="Filter by resource label or ID"),
    start_time: datetime | None = Query(default=None, description="Inclusive start time"),
    end_time: datetime | None = Query(default=None, description="Inclusive end time"),
    limit: int = Query(default=1000, ge=1, le=5000, description="Maximum exported events"),
) -> Response:
    rows, total = await list_audit_events(
        organization_id=org.id,
        user_id=user_id,
        action=action,
        resource=resource,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        offset=0,
    )
    events = [_audit_event_response(row) for row in rows]
    payload = AdminAuditListResponse(
        events=events,
        total=total,
        limit=limit,
        offset=0,
        has_more=total > len(rows),
    )
    if export_format == "csv":
        return _audit_csv_response(events)
    return JSONResponse(
        jsonable_encoder(payload),
        headers={"Content-Disposition": f'attachment; filename="{_audit_filename("json")}"'},
    )


# === Backup/Restore Endpoints ===


@router.post(
    "/backup",
    response_model=BackupResponse,
    dependencies=[Depends(require_org_role(*_ADMIN_ROLES)), _UNBOUND_BACKUP],
)
@handle_workflow_errors("backup")
async def create_backup(
    org: AuthOrganization = Depends(get_current_organization),
) -> BackupResponse:
    """Create a backup of all graph data for the organization.

    Returns JSON backup data that can be saved to a file or stored.
    """
    from sibyl_core.tools.admin import create_backup as do_backup

    result = await do_backup(organization_id=str(org.id))

    if not result.success or result.backup_data is None:
        raise HTTPException(status_code=500, detail=result.message)

    # Convert dataclass to schema
    backup_schema = BackupDataSchema(
        version=result.backup_data.version,
        created_at=result.backup_data.created_at,
        organization_id=result.backup_data.organization_id,
        entity_count=result.backup_data.entity_count,
        relationship_count=result.backup_data.relationship_count,
        entities=result.backup_data.entities,
        relationships=result.backup_data.relationships,
        episode_count=result.backup_data.episode_count,
        mention_count=result.backup_data.mention_count,
        episodes=result.backup_data.episodes,
        mentions=result.backup_data.mentions,
        source_integrity=result.backup_data.source_integrity,
        lineage_validation=result.backup_data.lineage_validation,
    )

    return BackupResponse(
        success=True,
        entity_count=result.entity_count,
        relationship_count=result.relationship_count,
        message=result.message,
        duration_seconds=result.duration_seconds,
        backup_data=backup_schema,
    )


@router.post(
    "/restore",
    response_model=RestoreResponse,
    dependencies=[Depends(require_org_role(*_ADMIN_ROLES)), _UNBOUND_BACKUP],
)
@handle_workflow_errors("restore")
async def restore_backup_endpoint(
    request: RestoreRequest,
    org: AuthOrganization = Depends(get_current_organization),
) -> RestoreResponse:
    """Restore graph data from a backup.

    Restores entities and relationships from backup JSON.
    By default, skips entities that already exist.
    """
    from sibyl.services.scope_backfill_notice import log_scope_backfill_notice
    from sibyl_core.tools.admin import BackupData, restore_backup as do_restore

    # Convert schema to dataclass
    backup_data = BackupData(
        version=request.backup_data.version,
        created_at=request.backup_data.created_at,
        organization_id=request.backup_data.organization_id,
        entity_count=request.backup_data.entity_count,
        relationship_count=request.backup_data.relationship_count,
        entities=request.backup_data.entities,
        relationships=request.backup_data.relationships,
        episode_count=request.backup_data.episode_count,
        mention_count=request.backup_data.mention_count,
        episodes=request.backup_data.episodes,
        mentions=request.backup_data.mentions,
        source_integrity=request.backup_data.source_integrity,
        lineage_validation=request.backup_data.lineage_validation,
    )

    result = await do_restore(
        backup_data,
        organization_id=str(org.id),
        skip_existing=request.skip_existing,
    )
    await log_scope_backfill_notice(str(org.id))

    return RestoreResponse(
        success=result.success,
        entities_restored=result.entities_restored,
        relationships_restored=result.relationships_restored,
        entities_skipped=result.entities_skipped,
        relationships_skipped=result.relationships_skipped,
        errors=result.errors,
        duration_seconds=result.duration_seconds,
        integrity_conflicts=result.integrity_conflicts,
        quarantined=result.quarantined,
    )


# === Backfill Endpoint ===


@router.post(
    "/backfill/task-project-relationships",
    response_model=BackfillResponse,
    dependencies=[Depends(require_org_role(*_ADMIN_ROLES)), _UNBOUND_BACKFILL],
)
@handle_workflow_errors("backfill")
async def backfill_task_relationships(
    request: BackfillRequest,
    org: AuthOrganization = Depends(get_current_organization),
) -> BackfillResponse:
    """Backfill missing BELONGS_TO relationships between tasks and projects.

    Finds tasks that have a project_id in metadata but no corresponding
    BELONGS_TO relationship edge, and creates the missing edges.

    Use dry_run=true to preview what would be created.
    """
    from sibyl_core.tools.admin import backfill_task_project_relationships

    result = await backfill_task_project_relationships(
        organization_id=str(org.id),
        dry_run=request.dry_run,
    )

    return BackfillResponse(
        success=result.success,
        relationships_created=result.relationships_created,
        tasks_without_project=result.tasks_without_project,
        tasks_already_linked=result.tasks_already_linked,
        errors=result.errors,
        duration_seconds=result.duration_seconds,
        dry_run=request.dry_run,
    )


async def list_graph_projects_for_record_backfill(group_id: str) -> list[Entity]:
    from sibyl.persistence.graph_runtime import get_entity_graph_runtime

    runtime = await get_entity_graph_runtime(group_id)
    projects: list[Entity] = []
    offset = 0
    page_size = 1000
    while True:
        batch = await runtime.entity_manager.list_by_type(
            EntityType.PROJECT,
            limit=page_size,
            offset=offset,
            include_archived=True,
        )
        if not batch:
            return projects
        projects.extend(batch)
        offset += page_size


def _is_archived_project(entity: Entity) -> bool:
    return str((entity.metadata or {}).get("status") or "").lower() == "archived"


async def _project_record_exists(*, organization_id: UUID, graph_project_id: str) -> bool:
    try:
        await get_project_record_by_graph_id(
            organization_id=organization_id,
            graph_project_id=graph_project_id,
        )
    except HTTPException as exc:
        if exc.status_code == 404:
            return False
        raise
    return True


@router.post(
    "/backfill/project-records",
    response_model=ProjectRecordBackfillResponse,
    dependencies=[Depends(require_org_role(*_ADMIN_ROLES)), _UNBOUND_BACKFILL],
)
async def backfill_project_records(
    backfill_request: ProjectRecordBackfillRequest,
    request: Request,
    org: AuthOrganization = Depends(get_current_organization),
    user: AuthUser = Depends(get_current_user),
) -> ProjectRecordBackfillResponse:
    """Backfill missing auth project records from graph project entities."""
    started_at = perf_counter()
    items: list[ProjectRecordBackfillItem] = []
    errors: list[str] = []

    try:
        projects = await list_graph_projects_for_record_backfill(str(org.id))
        for project in projects:
            graph_project_id = str(project.id or "").strip()
            if not graph_project_id:
                items.append(
                    ProjectRecordBackfillItem(
                        graph_project_id="",
                        status="skipped",
                        reason="missing_graph_project_id",
                    )
                )
                continue
            if _is_archived_project(project):
                items.append(
                    ProjectRecordBackfillItem(
                        graph_project_id=graph_project_id,
                        status="skipped",
                        reason="archived_project",
                    )
                )
                continue

            try:
                if await _project_record_exists(
                    organization_id=org.id,
                    graph_project_id=graph_project_id,
                ):
                    items.append(
                        ProjectRecordBackfillItem(
                            graph_project_id=graph_project_id,
                            status="existing",
                        )
                    )
                    continue

                if backfill_request.dry_run:
                    items.append(
                        ProjectRecordBackfillItem(
                            graph_project_id=graph_project_id,
                            status="would_create",
                        )
                    )
                    continue

                await create_project_record(
                    organization_id=org.id,
                    owner_user_id=user.id,
                    graph_project_id=graph_project_id,
                    name=project.name,
                    description=project.description,
                )
                items.append(
                    ProjectRecordBackfillItem(
                        graph_project_id=graph_project_id,
                        status="created",
                    )
                )
            except Exception as exc:
                errors.append(f"{graph_project_id}: {type(exc).__name__}")
                items.append(
                    ProjectRecordBackfillItem(
                        graph_project_id=graph_project_id,
                        status="failed",
                        reason=type(exc).__name__,
                    )
                )

        created_ids = [
            item.graph_project_id
            for item in items
            if item.status == "created" and item.graph_project_id
        ]
        if created_ids:
            await log_audit_event(
                action="project_records.backfill",
                user_id=user.id,
                organization_id=org.id,
                request=request,
                details={
                    "created_project_ids": created_ids,
                    "created": len(created_ids),
                    "dry_run": backfill_request.dry_run,
                },
            )
    except Exception as exc:
        log.exception("project_record_backfill_failed", error=str(exc))
        raise HTTPException(
            status_code=500,
            detail="Project record backfill failed. Please try again.",
        ) from exc

    statuses = ("existing", "would_create", "created", "skipped", "failed")
    counts = {status: sum(1 for item in items if item.status == status) for status in statuses}
    return ProjectRecordBackfillResponse(
        success=not errors,
        dry_run=backfill_request.dry_run,
        existing=counts["existing"],
        would_create=counts["would_create"],
        created=counts["created"],
        skipped=counts["skipped"],
        failed=counts["failed"],
        projects=items,
        errors=errors,
        duration_seconds=perf_counter() - started_at,
    )


# === Debug Query Endpoint ===

# OWNER role only for debug queries
_OWNER_ONLY = (OrganizationRole.OWNER,)
_CONTENT_DEBUG_TABLES = {
    "API_IDEMPOTENCY_RECORDS",
    "CRAWL_SOURCES",
    "CRAWLED_DOCUMENTS",
    "DOCUMENT_CHUNKS",
    "MEMORY_USAGE_EVENTS",
    "RAW_CAPTURES",
    "SOURCE_IMPORTS",
}
_CONTENT_DEBUG_TABLE_NAMES = {table.lower() for table in _CONTENT_DEBUG_TABLES}


def _query_tokens(query: str) -> set[str]:
    return upper_query_tokens(query)


def _skip_query_literal(query: str, index: int) -> int:
    quote = query[index]
    length = len(query)
    index += 1

    while index < length:
        current = query[index]
        if current == "\\":
            index += 2
            continue
        if current == quote:
            if index + 1 < length and query[index + 1] == quote:
                index += 2
                continue
            index += 1
            break
        index += 1
    return index


def _skip_query_comment(query: str, index: int) -> int:
    length = len(query)
    next_char = query[index + 1] if index + 1 < length else ""
    if query[index] == "/" and next_char == "*":
        index += 2
        while index + 1 < length and not (query[index] == "*" and query[index + 1] == "/"):
            index += 1
        return min(index + 2, length)
    index += 2
    while index < length and query[index] not in "\r\n":
        index += 1
    return index


def _skip_query_separators(query: str, index: int) -> int:
    length = len(query)
    while index < length:
        next_char = query[index + 1] if index + 1 < length else ""
        if query[index].isspace():
            index += 1
            continue
        if (
            (query[index] == "/" and next_char == "*")
            or (query[index] == "/" and next_char == "/")
            or (query[index] == "-" and next_char == "-")
        ):
            index = _skip_query_comment(query, index)
            continue
        break
    return index


def _has_identifier_boundary(query: str, start: int, end: int) -> bool:
    before = query[start - 1] if start > 0 else ""
    after = query[end] if end < len(query) else ""
    return not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_")


def _read_query_string_value(query: str, index: int) -> tuple[str, int] | None:
    quote = query[index]
    length = len(query)
    value: list[str] = []
    index += 1

    while index < length:
        current = query[index]
        if current == "\\":
            if index + 1 < length:
                value.append(query[index + 1])
                index += 2
                continue
            return None
        if current == quote:
            if index + 1 < length and query[index + 1] == quote:
                value.append(quote)
                index += 2
                continue
            index += 1
            return "".join(value), index
        index += 1
        value.append(current)
    return None


def _query_has_dynamic_content_table(query: str) -> bool:
    lower_query = query.lower()
    index = 0
    length = len(query)

    while index < length:
        char = query[index]
        next_char = query[index + 1] if index + 1 < length else ""
        if char in {"'", '"', "`"}:
            index = _skip_query_literal(query, index)
            continue
        if (char == "/" and next_char == "*") or (char == "-" and next_char == "-"):
            index = _skip_query_comment(query, index)
            continue
        if char == "/" and next_char == "/":
            index = _skip_query_comment(query, index)
            continue

        if lower_query.startswith("type", index) and _has_identifier_boundary(
            query, index, index + 4
        ):
            cursor = _skip_query_separators(query, index + 4)
            if not lower_query.startswith("::", cursor):
                index += 1
                continue
            cursor = _skip_query_separators(query, cursor + 2)
            if not lower_query.startswith("table", cursor) or not _has_identifier_boundary(
                query, cursor, cursor + 5
            ):
                index += 1
                continue
            cursor = _skip_query_separators(query, cursor + 5)
            if cursor >= length or query[cursor] != "(":
                index += 1
                continue
            cursor = _skip_query_separators(query, cursor + 1)
            if cursor >= length or query[cursor] not in {"'", '"'}:
                index += 1
                continue
            parsed = _read_query_string_value(query, cursor)
            if parsed is not None and parsed[0].lower() in _CONTENT_DEBUG_TABLE_NAMES:
                return True

        index += 1

    return False


def _debug_query_uses_content_runtime(query: str) -> bool:
    return bool(
        _query_tokens(query) & _CONTENT_DEBUG_TABLES or _query_has_dynamic_content_table(query)
    )


def _validate_content_debug_query(query: str) -> None:
    if _query_has_dynamic_content_table(query):
        msg = "Content debug queries must select from a literal content table"
        raise ValueError(msg)

    content_table_tokens = [
        token.upper() for token in query_tokens(query) if token.upper() in _CONTENT_DEBUG_TABLES
    ]
    if len(content_table_tokens) != 1:
        msg = "Content debug queries must inspect one content table at a time"
        raise ValueError(msg)


def _debug_params_for_org(params: dict[str, Any], *, group_id: str) -> dict[str, Any]:
    sanitized = dict(params)
    for key in ("group_id", "organization_id", "org_id"):
        supplied = sanitized.pop(key, None)
        if supplied is not None and str(supplied) != group_id:
            raise HTTPException(
                status_code=400,
                detail=f"{key} must match the current organization",
            )
    return sanitized


_GRAPH_DEBUG_FORBIDDEN_TOKENS = frozenset(
    {
        "ALTER",
        "BEGIN",
        "CALL",
        "CANCEL",
        "COMMIT",
        "CREATE",
        "DEFINE",
        "DELETE",
        "DROP",
        "INFO",
        "INSERT",
        "KILL",
        "LIVE",
        "MATCH",
        "MERGE",
        "REBUILD",
        "RELATE",
        "REMOVE",
        "SLEEP",
        "SET",
        "THROW",
        "UNWIND",
        "USE",
        "UPSERT",
        "UPDATE",
    }
)


def _query_has_additional_statement(query: str) -> bool:
    index = 0
    length = len(query)
    while index < length:
        char = query[index]
        next_char = query[index + 1] if index + 1 < length else ""
        if char in {"'", '"', "`"}:
            index = _skip_query_literal(query, index)
            continue
        if (char == "/" and next_char == "*") or (char == "-" and next_char == "-"):
            index = _skip_query_comment(query, index)
            continue
        if char == "/" and next_char == "/":
            index = _skip_query_comment(query, index)
            continue
        if char == ";":
            return _skip_query_separators(query, index + 1) < length
        index += 1
    return False


# Read-only SurrealQL function namespaces a debug SELECT may call. http:: is
# absent because it performs network egress, and function:: because it runs
# arbitrary embedded scripts; everything listed only computes over its inputs.
_GRAPH_DEBUG_ALLOWED_FUNCTION_NAMESPACES = frozenset(
    {
        "array",
        "bytes",
        "crypto",
        "duration",
        "encoding",
        "geo",
        "math",
        "meta",
        "object",
        "parse",
        "rand",
        "record",
        "session",
        "string",
        "time",
        "type",
        "vector",
    }
)


def _query_disallowed_namespace_call(query: str) -> bool:
    index = 0
    length = len(query)
    while index < length:
        char = query[index]
        next_char = query[index + 1] if index + 1 < length else ""
        if char in {"'", '"', "`"}:
            index = _skip_query_literal(query, index)
            continue
        if (char == "/" and next_char == "*") or (char == "-" and next_char == "-"):
            index = _skip_query_comment(query, index)
            continue
        if char == "/" and next_char == "/":
            index = _skip_query_comment(query, index)
            continue
        if char == ":" and next_char == ":":
            # Walk back over the full chain (string::semver::compare walks a
            # nested separator back to its root) and judge the root namespace.
            end = index
            start = end
            while start > 0:
                prev = query[start - 1]
                if prev.isalnum() or prev == "_":
                    start -= 1
                elif start >= 2 and query[start - 2 : start] == "::":
                    start -= 2
                else:
                    break
            namespace = query[start:end].lower()
            root = namespace.split("::", 1)[0] if namespace else ""
            if root not in _GRAPH_DEBUG_ALLOWED_FUNCTION_NAMESPACES:
                return True
            index += 2
            continue
        index += 1
    return False


def _is_supported_debug_dialect(query: str) -> bool:
    tokens = [token.upper() for token in query_tokens(query)]
    return (
        bool(tokens)
        and tokens[0] == "SELECT"
        and not _query_has_additional_statement(query)
        and not _query_disallowed_namespace_call(query)
        and set(tokens).isdisjoint(_GRAPH_DEBUG_FORBIDDEN_TOKENS)
    )


@router.post(
    "/debug/query",
    response_model=DebugQueryResponse,
    dependencies=[Depends(require_org_role(*_OWNER_ONLY)), _UNBOUND_DEBUG],
)
async def debug_query(
    request: DebugQueryRequest,
    org: AuthOrganization = Depends(get_current_organization),
) -> DebugQueryResponse:
    """Execute a read-only graph query for debugging.

    Allows direct graph inspection for development and troubleshooting.
    Only read-only queries are permitted.

    Requires organization OWNER role.
    """
    if not _is_supported_debug_dialect(request.cypher):
        raise HTTPException(
            status_code=400,
            detail="Surreal runtime debug queries must use a single read-only SELECT",
        )

    group_id = str(org.id)
    params = _debug_params_for_org(request.params, group_id=group_id)
    try:
        rows = await execute_debug_query(
            request.cypher,
            group_id=group_id,
            **params,
        )
        safe_rows = _json_safe_debug_rows(rows)

        return DebugQueryResponse(
            rows=safe_rows,
            row_count=len(safe_rows),
        )

    except Exception as e:
        log.exception(
            "debug_query_failed",
            error_type=type(e).__name__,
            query_hash=fingerprint_text(request.cypher),
        )
        return DebugQueryResponse(
            error=str(e),
            rows=[],
            row_count=0,
        )


# === Dev Status Dashboard ===


@router.get(
    "/dev-status",
    response_model=DevStatusResponse,
    dependencies=[Depends(require_org_role(*_OWNER_ONLY)), _UNBOUND_DEBUG],
)
async def dev_status(
    org: AuthOrganization = Depends(get_current_organization),
    user: AuthUser = Depends(get_current_user),
) -> DevStatusResponse:
    """Get comprehensive developer status dashboard.

    Aggregates health checks from all components:
    - API server health
    - Worker process status
    - Active graph runtime connectivity
    - Job queue health
    - Recent error logs, for the server's administrator only

    Requires organization OWNER role.
    """
    from sibyl_core.logging import LogBuffer
    from sibyl_core.tools.core import get_health

    # Get health and stats
    try:
        health = await get_health(organization_id=str(org.id), include_entity_counts=False)
        api_healthy = health.get("status") == "healthy"
        graph_healthy = health.get("graph_connected", False)
        uptime = health.get("uptime_seconds", 0)
    except Exception:
        api_healthy = True  # If we got here, API is up
        graph_healthy = False
        uptime = 0

    # Get entity count
    try:
        stats = await get_graph_stats_payload(str(org.id))
        entity_count = stats.get("total_entities", 0)
    except Exception:
        entity_count = 0

    coordination = await get_coordination_health()
    queue_healthy = coordination.get("queue_healthy", False)
    queue_depth = coordination.get("queue_depth", 0)
    worker_healthy = coordination.get("worker_healthy", False)

    # The buffer holds every organization's entries, so an owner may not read it.
    deployment_admin = user.is_admin is True
    recent_errors = (
        [entry.to_dict() for entry in LogBuffer.get().tail(n=10, level="error")]
        if deployment_admin
        else None
    )
    surreal_observability = await get_surreal_observability_status()
    embedding_sweep = await get_embedding_sweep_status(
        str(org.id), deployment_admin=deployment_admin
    )

    return DevStatusResponse(
        api_healthy=api_healthy,
        worker_healthy=worker_healthy,
        graph_healthy=graph_healthy,
        queue_healthy=queue_healthy,
        coordination_backend=coordination.get("backend", "unknown"),
        coordination_status=coordination.get("status", "unknown"),
        coordination_durable=coordination.get("durable", False),
        coordination_error=coordination.get("error"),
        uptime_seconds=uptime,
        entity_count=entity_count,
        queue_depth=queue_depth,
        recent_errors=recent_errors,
        surreal_observability=surreal_observability,
        embedding_sweep=embedding_sweep,
    )


# === Startup Recovery ===


async def recover_stuck_sources() -> dict[str, Any]:
    """Recover sources left IN_PROGRESS by a crawl job that no longer exists.

    Runs on every API start. With several replicas and a separate worker, a
    replica starting during a rolling deploy must not reset crawls a worker is
    still running, so a source is only recovered once the job broker reports
    no queued or running job for it. A single process starts with an empty
    in-process broker, so there every IN_PROGRESS source is recovered.

    A website that waits for a crawl is recovered too. Servers up to 1.11
    crawled websites, and this one doesn't, so it would wait for ever.

    Returns:
        Dict with counts of recovered sources and of sources still owned by a
        live job (``still_running``)
    """
    recovered = 0
    completed = 0
    reset_to_pending = 0
    still_running = 0

    try:
        async with get_content_read_session() as session:
            unfinished = await list_crawl_sources(
                session,
                status=CrawlStatus.IN_PROGRESS,
                limit=None,
            )
            waiting = await list_crawl_sources(session, status=CrawlStatus.PENDING, limit=None)
            unfinished += [s for s in waiting if s.source_type != SourceType.LOCAL]

            if not unfinished:
                log.info("No stuck sources found during startup recovery")
                return {
                    "recovered": 0,
                    "completed": 0,
                    "reset_to_pending": 0,
                    "still_running": 0,
                }

            for source in unfinished:
                try:
                    live_job_id = await live_crawl_job_id(
                        source.id, recorded_job_id=source.current_job_id
                    )
                except Exception as exc:
                    log.warning(
                        "Skipped crawl recovery: job broker unavailable",
                        sources=len(unfinished) - recovered - still_running,
                        error=str(exc),
                    )
                    break

                if live_job_id is not None:
                    still_running += 1
                    log.info(
                        "Source crawl still owned by a live job",
                        source_name=source.name,
                        job_id=live_job_id,
                    )
                    continue

                doc_count, chunk_count = await get_source_sync_counts(session, source_id=source.id)
                new_status, last_error = state_of_unfinished_crawl(source, doc_count)
                reset = await reset_stuck_crawl_source(
                    session,
                    source_id=source.id,
                    expected_job_id=source.current_job_id,
                    expected_status=source.crawl_status,
                    crawl_status=new_status,
                    last_error=last_error,
                    document_count=doc_count,
                    chunk_count=chunk_count,
                )
                if reset is None:
                    # A crawl started or ended since the source was read; it owns it.
                    still_running += 1
                    log.info("Source changed during startup recovery", source_name=source.name)
                    continue

                if new_status == CrawlStatus.COMPLETED:
                    completed += 1
                elif new_status == CrawlStatus.PENDING:
                    reset_to_pending += 1
                log.warning(
                    "Recovered orphaned source",
                    source_name=source.name,
                    old_status=source.crawl_status.value,
                    new_status=new_status.value,
                    doc_count=doc_count,
                )
                recovered += 1

        log.info(
            "Startup recovery complete",
            recovered=recovered,
            completed=completed,
            reset_to_pending=reset_to_pending,
            still_running=still_running,
        )
    except Exception as exc:
        log.exception("Startup recovery failed", error=str(exc))

    return {
        "recovered": recovered,
        "completed": completed,
        "reset_to_pending": reset_to_pending,
        "still_running": still_running,
    }
