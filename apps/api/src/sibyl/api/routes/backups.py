"""Backup management API endpoints.

Provides REST API for:
- Turning an organization's automatic backups on and off
- Triggering backups
- Listing and managing backup archives
- Downloading backup archives
"""

import asyncio
from typing import Annotated, Any

import structlog
from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from sibyl.api.routes.jobs import job_visible_to_org
from sibyl.auth.dependencies import (
    get_current_organization,
    get_current_user,
    require_org_admin,
    require_unbound_credential,
)
from sibyl.backup_archives import (
    SHARED_ARCHIVE_STORE_REMEDIATION,
    backup_archive_store,
    backup_archives_shared,
)
from sibyl.backup_ids import generate_backup_id
from sibyl.config import settings
from sibyl.persistence.backups_common import (
    BackupRuntimeOptions,
    BackupSettingsRecord,
    resolve_backup_runtime_options,
)
from sibyl.persistence.backups_runtime import (
    attach_backup_job as attach_backup_job_record,
    create_backup_record,
    delete_backup_record,
    get_backup as get_backup_record,
    get_backup_settings as load_backup_settings,
    list_backups as list_backup_records,
    update_backup_settings as save_backup_settings,
)
from sibyl_core.auth import AuthOrganization, AuthUser
from sibyl_core.backends.archive_store import (
    RangeNotSatisfiable,
    archive_name,
    parse_byte_range,
)

log = structlog.get_logger()

_COMPLETED_BACKUP_STATUS = "completed"


def _backup_runtime_options(
    *,
    include_database_dump: bool | None,
    include_graph: bool | None,
) -> BackupRuntimeOptions:
    return resolve_backup_runtime_options(
        include_database_dump=include_database_dump,
        include_graph=include_graph,
    )


def _backup_settings_response(stored: BackupSettingsRecord) -> "BackupSettingsResponse":
    options = _backup_runtime_options(
        include_database_dump=stored.include_database_dump,
        include_graph=stored.include_graph,
    )
    scheduled = settings.backup_enabled and backup_archives_shared()
    return BackupSettingsResponse(
        enabled=stored.enabled,
        schedule=settings.backup_schedule if scheduled else None,
        retention_days=settings.backup_retention_days,
        include_database_dump=options.include_database_dump,
        include_graph=options.include_graph,
        database_dump_supported=options.database_dump_supported,
        archive_contents=list(options.archive_contents),
        last_backup_at=stored.last_backup_at.isoformat() if stored.last_backup_at else None,
        last_backup_id=stored.last_backup_id,
    )


# Every backup holds the whole organization, reads included, so no route here
# is open to a key narrowed to some projects or memory spaces.
router = APIRouter(
    prefix="/backups",
    tags=["backups"],
    dependencies=[
        Depends(require_org_admin()),
        Depends(require_unbound_credential("Backup management")),
    ],
)


# =============================================================================
# Request/Response Models
# =============================================================================


class BackupSettingsUpdate(BaseModel):
    """Request to update backup settings.

    The schedule and the retention belong to the server's configuration, so
    a request that names either is refused rather than quietly dropped.
    """

    model_config = ConfigDict(extra="forbid")

    enabled: bool | None = None
    include_database_dump: bool | None = Field(
        default=None,
        description="Deprecated compatibility no-op; backups include the full org archive",
    )
    include_graph: bool | None = Field(
        default=None,
        description="Deprecated compatibility no-op; backups include the full org archive",
    )


class BackupSettingsResponse(BaseModel):
    """Backup configuration settings response."""

    enabled: bool = Field(
        description="Whether the server's scheduled backups include this organization"
    )
    schedule: str | None = Field(
        description=(
            "The server's cron schedule (SIBYL_BACKUP_SCHEDULE); null when it runs no "
            "scheduled backups"
        )
    )
    retention_days: int = Field(
        description="Days the server keeps an archive (SIBYL_BACKUP_RETENTION_DAYS)"
    )
    include_database_dump: bool
    include_graph: bool
    database_dump_supported: bool
    archive_contents: list[str]
    last_backup_at: str | None
    last_backup_id: str | None


class CreateBackupRequest(BaseModel):
    """Request to create a new backup."""

    include_database_dump: bool | None = Field(
        default=None,
        description="Deprecated compatibility no-op; backups include the full org archive",
    )
    include_graph: bool | None = Field(
        default=None,
        description="Deprecated compatibility no-op; backups include the full org archive",
    )


class CreateBackupResponse(BaseModel):
    """Response after creating a backup job."""

    id: str
    backup_id: str
    job_id: str
    status: str
    message: str
    archive_contents: list[str]


class BackupInfo(BaseModel):
    """Information about a backup archive."""

    id: str
    backup_id: str
    status: str
    filename: str | None
    size_bytes: int
    entity_count: int
    relationship_count: int
    duration_seconds: float
    triggered_by: str | None
    created_at: str
    started_at: str | None
    completed_at: str | None
    error: str | None = None


class BackupListResponse(BaseModel):
    """Response containing list of backups."""

    backups: list[BackupInfo]
    total: int


class CleanupRequest(BaseModel):
    """Request to run backup cleanup."""

    retention_days: int | None = Field(
        default=None,
        ge=1,
        le=365,
        description="Days to keep, in place of the server's SIBYL_BACKUP_RETENTION_DAYS",
    )


class CleanupResponse(BaseModel):
    """Response after queueing cleanup job."""

    job_id: str
    message: str


# =============================================================================
# Settings Endpoints
# =============================================================================


@router.get("/settings")
async def get_backup_settings(
    org: AuthOrganization = Depends(get_current_organization),
) -> BackupSettingsResponse:
    """Get the organization's backup settings and the server's schedule and retention."""
    return _backup_settings_response(await load_backup_settings(org.id))


@router.patch("/settings")
async def update_backup_settings(
    request: BackupSettingsUpdate,
    org: AuthOrganization = Depends(get_current_organization),
) -> BackupSettingsResponse:
    """Turn the organization's automatic backups on or off."""
    stored = await save_backup_settings(
        org.id,
        enabled=request.enabled,
        include_database_dump=request.include_database_dump,
        include_graph=request.include_graph,
    )

    log.info(
        "backup_settings_updated",
        organization_id=str(org.id),
        enabled=stored.enabled,
    )

    return _backup_settings_response(stored)


# =============================================================================
# Backup CRUD Endpoints
# =============================================================================


@router.post("")
async def create_backup(
    request: CreateBackupRequest,
    org: AuthOrganization = Depends(get_current_organization),
    user: AuthUser = Depends(get_current_user),
) -> CreateBackupResponse:
    """Trigger a new backup job.

    Creates a compressed archive containing:
    - auth.json when auth runs on SurrealDB
    - content.json when content runs on SurrealDB
    - graph.json with the organization knowledge graph
    - metadata.json with checksums

    Returns a job ID that can be used to track progress.
    """
    if not backup_archives_shared():
        # A worker would write the archive to its own disk, where no API
        # process can serve it and a restart discards it.
        raise HTTPException(
            status_code=409,
            detail={
                "error": "backup_archive_store_not_shared",
                "message": (
                    "Backups need an archive store every API and worker process shares, "
                    "and this deployment has none."
                ),
                "remediation": SHARED_ARCHIVE_STORE_REMEDIATION,
            },
        )
    options = _backup_runtime_options(
        include_database_dump=request.include_database_dump,
        include_graph=request.include_graph,
    )
    backup_id = generate_backup_id(str(org.id))
    backup = await create_backup_record(
        org_id=org.id,
        backup_id=backup_id,
        include_database_dump=options.include_database_dump,
        include_graph=options.include_graph,
        created_by_user_id=user.id if user else None,
    )

    log.info(
        "backup_requested",
        backup_id=backup_id,
        organization_id=str(org.id),
        include_database_dump=options.include_database_dump,
        include_graph=options.include_graph,
        archive_contents=list(options.archive_contents),
    )

    from sibyl.jobs.queue import enqueue_backup

    job_id = await enqueue_backup(
        str(org.id),
        include_database_dump=options.include_database_dump,
        include_graph=options.include_graph,
        backup_id=backup_id,
    )
    backup = await attach_backup_job_record(backup.id, job_id)

    return CreateBackupResponse(
        id=str(backup.id),
        backup_id=backup_id,
        job_id=job_id,
        status=backup.status,
        message="Backup job queued successfully",
        archive_contents=list(options.archive_contents),
    )


@router.get("")
async def list_backups(
    org: AuthOrganization = Depends(get_current_organization),
    limit: int = 50,
    offset: int = 0,
) -> BackupListResponse:
    """List all backup archives for the organization.

    Returns backups sorted by creation time (newest first).
    """
    results = await list_backup_records(org.id, limit=limit, offset=offset)

    return BackupListResponse(
        backups=[
            BackupInfo(
                id=str(backup.id),
                backup_id=backup.backup_id,
                status=backup.status,
                filename=backup.filename,
                size_bytes=backup.size_bytes,
                entity_count=backup.entity_count,
                relationship_count=backup.relationship_count,
                duration_seconds=backup.duration_seconds,
                triggered_by=backup.triggered_by,
                created_at=backup.created_at.isoformat() if backup.created_at else "",
                started_at=backup.started_at.isoformat() if backup.started_at else None,
                completed_at=backup.completed_at.isoformat() if backup.completed_at else None,
                error=backup.error,
            )
            for backup in results.backups
        ],
        total=results.total,
    )


@router.post("/cleanup")
async def run_cleanup(
    request: CleanupRequest,
    org: AuthOrganization = Depends(get_current_organization),
) -> CleanupResponse:
    """Trigger a backup cleanup job.

    Removes this organization's backup archives older than the retention
    period; other organizations' archives are never touched. While the
    organization is backed up on schedule, its newest good backup stays.
    """
    log.info(
        "backup_cleanup_requested",
        organization_id=str(org.id),
        retention_days=request.retention_days,
    )

    from sibyl.jobs.queue import enqueue_backup_cleanup

    job_id = await enqueue_backup_cleanup(
        retention_days=request.retention_days, organization_id=str(org.id)
    )

    return CleanupResponse(
        job_id=job_id,
        message="Cleanup job queued successfully",
    )


@router.get("/{backup_id}")
async def get_backup_details(
    backup_id: str,
    org: AuthOrganization = Depends(get_current_organization),
) -> BackupInfo:
    """Get detailed information about a specific backup."""
    backup = await get_backup_record(org.id, backup_id)

    return BackupInfo(
        id=str(backup.id),
        backup_id=backup.backup_id,
        status=backup.status,
        filename=backup.filename,
        size_bytes=backup.size_bytes,
        entity_count=backup.entity_count,
        relationship_count=backup.relationship_count,
        duration_seconds=backup.duration_seconds,
        triggered_by=backup.triggered_by,
        created_at=backup.created_at.isoformat() if backup.created_at else "",
        started_at=backup.started_at.isoformat() if backup.started_at else None,
        completed_at=backup.completed_at.isoformat() if backup.completed_at else None,
        error=backup.error,
    )


def _archive_store_error(action: str, error: OSError) -> HTTPException:
    # Every store reports an outage as ArchiveStoreUnavailable, an OSError;
    # any other OSError reaching here is the same condition, never a 500.
    log.warning("backup_archive_store_failed", action=action, error=str(error))
    return HTTPException(status_code=503, detail="Backup archive store is unavailable")


@router.get("/{backup_id}/download")
async def download_backup(
    backup_id: str,
    org: AuthOrganization = Depends(get_current_organization),
    range_header: Annotated[str | None, Header(alias="range")] = None,
) -> StreamingResponse:
    """Download a backup archive.

    Streams the .tar.gz from the shared archive store, so any API replica
    serves an archive whichever process wrote it. A single ``Range: bytes=``
    request is answered with 206 and that part, so an interrupted download
    can resume; archives never change once published.
    """
    backup = await get_backup_record(org.id, backup_id)

    if backup.status != _COMPLETED_BACKUP_STATUS:
        raise HTTPException(
            status_code=400,
            detail=f"Backup not ready for download (status: {backup.status})",
        )

    name = archive_name(backup.backup_id)
    byte_range = parse_byte_range(range_header)
    try:
        reader = await asyncio.to_thread(backup_archive_store().open, name, byte_range)
    except RangeNotSatisfiable as error:
        raise HTTPException(
            status_code=416,
            detail="Requested range is not satisfiable",
            headers={"Content-Range": f"bytes */{error.total}"}
            if error.total is not None
            else None,
        ) from None
    except OSError as error:
        raise _archive_store_error("download", error) from error
    if reader is None:
        raise HTTPException(status_code=404, detail="Backup archive not found in the archive store")

    headers = {
        "Accept-Ranges": "bytes",
        "Content-Disposition": f'attachment; filename="{name}"',
        "Content-Length": str(reader.size),
    }
    # A store that answers a range with the whole archive gets a plain 200.
    if reader.partial:
        last = reader.start + reader.size - 1
        headers["Content-Range"] = f"bytes {reader.start}-{last}/{reader.total}"
    # Chunks are read on the thread pool as the client consumes them; the
    # background close also releases the archive when the client goes away.
    return StreamingResponse(
        reader.chunks(),
        status_code=206 if reader.partial else 200,
        media_type="application/gzip",
        headers=headers,
        background=BackgroundTask(reader.close),
    )


@router.delete("/{backup_id}")
async def delete_backup(
    backup_id: str,
    org: AuthOrganization = Depends(get_current_organization),
) -> dict[str, Any]:
    """Delete a specific backup archive.

    This action cannot be undone.
    """
    backup = await get_backup_record(org.id, backup_id)

    log.info("backup_delete_requested", backup_id=backup_id, organization_id=str(org.id))

    # The record goes only once the archive is gone, so a store outage leaves
    # the backup listed for a retry instead of orphaning its archive.
    try:
        await asyncio.to_thread(backup_archive_store().delete, archive_name(backup.backup_id))
    except OSError as error:
        raise _archive_store_error("delete", error) from error
    await delete_backup_record(org.id, backup.backup_id)

    return {"deleted": True, "backup_id": backup_id}


@router.get("/jobs/{job_id}")
async def get_backup_job_status(
    job_id: str,
    org: AuthOrganization = Depends(get_current_organization),
) -> dict[str, Any]:
    """Get status of a backup job.

    Returns job status, result (if complete), or error (if failed).
    """
    from sibyl.coordination.broker import JobStatus
    from sibyl.jobs.queue import get_job_status

    info = await get_job_status(job_id)

    # An id the queue never held and an id belonging to another org answer
    # identically, so the route cannot be used to probe for foreign job ids.
    if info.status == JobStatus.NOT_FOUND or not await job_visible_to_org(info, org=org):
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")

    return {
        "job_id": info.job_id,
        "function": info.function,
        "status": info.status.value,
        "enqueue_time": info.enqueue_time.isoformat() if info.enqueue_time else None,
        "start_time": info.start_time.isoformat() if info.start_time else None,
        "finish_time": info.finish_time.isoformat() if info.finish_time else None,
        "result": info.result,
        "error": info.error,
    }
