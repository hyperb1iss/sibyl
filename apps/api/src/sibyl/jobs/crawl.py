"""Read and sync jobs for documentation sources.

These jobs read folders of Markdown and synchronize sources in the background.
"""

import time
from typing import Any
from uuid import UUID

import structlog

from sibyl.api.event_types import WSEvent
from sibyl.coordination.broker import live_crawl_job_id
from sibyl.persistence.content_common import (
    CrawlSourceRecord,
    state_of_unfinished_crawl,
)
from sibyl.persistence.content_runtime import (
    get_content_read_session,
    get_crawl_source_by_id,
    get_source_sync_counts,
    reset_stuck_crawl_source,
    save_crawl_source_record,
    update_crawl_source_counts,
)
from sibyl_core.backends.surreal.records import utcnow
from sibyl_core.models import CrawlStatus, SourceType
from sibyl_core.observability import elapsed_ms, telemetry_registry

log = structlog.get_logger()

# A worker ends any job after WorkerSettings.job_timeout, without a word to the
# source. Reading stops a little earlier, so that the source can say what happened.
READ_TIME_LIMIT_SECONDS = 55 * 60


async def _safe_broadcast(event: str, data: dict[str, Any], *, org_id: str) -> None:
    """Broadcast event via Redis pub/sub (worker runs in separate process)."""
    try:
        from sibyl.api.pubsub import publish_event

        await publish_event(event, data, org_id=org_id)
    except Exception:
        log.debug("Broadcast failed (Redis unavailable)", event=event)


async def crawl_source(
    ctx: dict[str, Any],  # noqa: ARG001
    source_id: str,
    *,
    organization_id: str | None = None,
    generate_embeddings: bool = True,
    max_pages: int | None = None,  # noqa: ARG001
    max_depth: int | None = None,  # noqa: ARG001
) -> dict[str, Any]:
    """Read the folder of a documentation source.

    This is the main job that:
    1. Fetches source from DB
    2. Runs the ingestion pipeline
    3. Updates source status
    4. Returns stats

    A source can be deleted while its crawl waits or runs. The crawl then ends
    early and finishes: nothing failed, and it never writes the source back.

    Args:
        ctx: arq context
        source_id: UUID of source to read
        generate_embeddings: Whether to generate embeddings
        max_pages: Sent by servers up to 1.11 and no longer used
        max_depth: Sent by servers up to 1.11 and no longer used

    Returns:
        Dict with crawl stats
    """
    from sibyl.crawler import IngestionPipeline

    started_at = time.perf_counter()
    log.info("Starting crawl job", source_id=source_id)

    async with get_content_read_session() as session:
        source = await get_crawl_source_by_id(session, source_id=UUID(source_id))
        if source is not None and source.source_type != SourceType.LOCAL:
            return await _end_website_crawl(session, source)
        if source is not None:
            source.crawl_status = CrawlStatus.IN_PROGRESS
            source.last_error = None
            source = await save_crawl_source_record(session, source=source)
        if source is None:
            log.info("Crawl skipped: its source was deleted", source_id=source_id)
            return {"source_id": source_id, "skipped": "source_deleted"}
        source_name = source.name
        organization_id = str(source.organization_id)

    # Broadcast start event
    await _safe_broadcast(
        WSEvent.CRAWL_STARTED,
        {
            "source_id": source_id,
            "source_name": source_name,
        },
        org_id=organization_id,
    )

    # Progress callback: update DB + broadcast after each document
    async def on_progress(stats: Any, chunks_added: int) -> None:
        """Update source stats and broadcast progress after each document."""
        async with get_content_read_session() as session:
            await update_crawl_source_counts(
                session,
                source_id=UUID(source_id),
                document_count=stats.documents_stored,
                chunk_count=stats.chunks_created,
            )

        await _safe_broadcast(
            WSEvent.CRAWL_PROGRESS,
            {
                "source_id": source_id,
                "source_name": source_name,
                "documents_crawled": stats.documents_crawled,
                "documents_stored": stats.documents_stored,
                "chunks_created": stats.chunks_created,
                "chunks_added": chunks_added,
                "errors": stats.errors,
            },
            org_id=organization_id,
        )

    # Run ingestion
    try:
        pipeline = IngestionPipeline(organization_id, generate_embeddings=generate_embeddings)
        await pipeline.start()
        stats = await pipeline.ingest_source(
            source, on_progress=on_progress, time_limit=READ_TIME_LIMIT_SECONDS
        )
        if stats.stopped and not stats.documents_stored:
            status = CrawlStatus.FAILED
        elif stats.stopped or stats.errors:
            status = CrawlStatus.PARTIAL
        else:
            status = CrawlStatus.COMPLETED

        # Update source with results
        async with get_content_read_session() as session:
            db_source = await get_crawl_source_by_id(session, source_id=UUID(source_id))
            if db_source:
                db_source.crawl_status = status
                db_source.last_error = stats.stopped[:1000] if stats.stopped else None
                db_source.current_job_id = None  # Clear job ID on completion
                db_source.last_crawled_at = utcnow()
                # The stats only know this run, which skips files from earlier ones.
                (
                    db_source.document_count,
                    db_source.chunk_count,
                ) = await get_source_sync_counts(session, source_id=db_source.id)
                await save_crawl_source_record(session, source=db_source)

        result = {
            "source_id": source_id,
            "source_name": source_name,
            "documents_crawled": stats.documents_crawled,
            "documents_stored": stats.documents_stored,
            "chunks_created": stats.chunks_created,
            "embeddings_generated": stats.embeddings_generated,
            "errors": stats.errors,
            "duration_seconds": stats.duration_seconds,
        }

        # Broadcast completion
        await _safe_broadcast(WSEvent.CRAWL_COMPLETE, result, org_id=organization_id)
        telemetry_registry().record_crawler_run(
            status="ok" if status == CrawlStatus.COMPLETED else "partial",
            duration_ms=stats.duration_seconds * 1000,
            documents=stats.documents_stored,
            chunks=stats.chunks_created,
            errors=stats.errors,
        )

        log.info("Crawl job complete", **result)
        return result

    except Exception as e:
        # Update source with error
        async with get_content_read_session() as session:
            db_source = await get_crawl_source_by_id(session, source_id=UUID(source_id))
            if db_source:
                db_source.crawl_status = CrawlStatus.FAILED
                db_source.current_job_id = None  # Clear job on failure
                db_source.last_error = str(e)[:1000]
                await save_crawl_source_record(session, source=db_source)

        await _safe_broadcast(
            WSEvent.CRAWL_COMPLETE,
            {"source_id": source_id, "error": str(e)},
            org_id=organization_id,
        )

        log.exception("Crawl job failed", source_id=source_id)
        telemetry_registry().record_crawler_run(
            status="error",
            duration_ms=elapsed_ms(started_at),
            errors=1,
        )
        raise


async def _end_website_crawl(session: object, source: CrawlSourceRecord) -> dict[str, Any]:
    """End a crawl that a server up to 1.11 queued for a website. Nothing is read.

    A website that was crawled before keeps the status of that crawl.
    """
    if source.crawl_status in {CrawlStatus.PENDING, CrawlStatus.IN_PROGRESS}:
        source.document_count, source.chunk_count = await get_source_sync_counts(
            session, source_id=source.id
        )
        source.crawl_status, source.last_error = state_of_unfinished_crawl(
            source, source.document_count
        )
    source.current_job_id = None
    await save_crawl_source_record(session, source=source)

    log.info("Crawl skipped: Sibyl no longer reads websites", source_id=str(source.id))
    result = {"source_id": str(source.id), "skipped": "website"}
    await _safe_broadcast(WSEvent.CRAWL_COMPLETE, result, org_id=str(source.organization_id))
    return result


async def sync_source(
    ctx: dict[str, Any],  # noqa: ARG001
    source_id: str,
    *,
    organization_id: str | None = None,
) -> dict[str, Any]:
    """Sync source stats from actual data.

    Recalculates document_count, chunk_count, and fixes status. A crawl a job
    still owns is left alone: it writes its own counts and status when it
    ends, and resetting it here would clobber it mid-run on whichever worker
    holds it. The sync then returns ``skipped`` with that job's id.

    Args:
        ctx: arq context
        source_id: UUID of source to sync

    Returns:
        Dict with sync results
    """
    started_at = time.perf_counter()
    log.info("Starting sync job", source_id=source_id)

    source_uuid = UUID(source_id)
    async with get_content_read_session() as session:
        source = await get_crawl_source_by_id(session, source_id=source_uuid)
        if not source:
            raise ValueError(f"Source not found: {source_id}")
        organization_id = str(source.organization_id)

        live_job_id = await live_crawl_job_id(source_uuid, recorded_job_id=source.current_job_id)
        if live_job_id is not None:
            log.info("Sync skipped: crawl still running", source_id=source_id, job_id=live_job_id)
            return {
                "source_id": source_id,
                "skipped": "crawl_running",
                "job_id": live_job_id,
                "status": source.crawl_status.value,
            }

        doc_count, chunk_count = await get_source_sync_counts(session, source_id=source_uuid)

        old_status = source.crawl_status
        old_doc_count = source.document_count
        old_chunk_count = source.chunk_count

        if old_status == CrawlStatus.IN_PROGRESS:
            # The reset matches only if no crawl claimed the source meanwhile.
            status, last_error = state_of_unfinished_crawl(source, doc_count)
            synced = await reset_stuck_crawl_source(
                session,
                source_id=source_uuid,
                expected_job_id=source.current_job_id,
                crawl_status=status,
                last_error=last_error,
                document_count=doc_count,
                chunk_count=chunk_count,
                crawled_at=utcnow() if doc_count else None,
            )
            if synced is None:
                log.info("Sync skipped: a crawl claimed the source", source_id=source_id)
                return {
                    "source_id": source_id,
                    "skipped": "crawl_running",
                    "job_id": None,
                    "status": old_status.value,
                }
        else:
            synced = await update_crawl_source_counts(
                session,
                source_id=source_uuid,
                document_count=doc_count,
                chunk_count=chunk_count,
            )
            if synced is None:
                raise ValueError(f"Source not found: {source_id}")
        source = synced

        result = {
            "source_id": source_id,
            "document_count": doc_count,
            "chunk_count": chunk_count,
            "status": source.crawl_status.value,
            "changes": {
                "status": f"{old_status.value} -> {source.crawl_status.value}"
                if old_status != source.crawl_status
                else None,
                "document_count": f"{old_doc_count} -> {doc_count}"
                if old_doc_count != doc_count
                else None,
                "chunk_count": f"{old_chunk_count} -> {chunk_count}"
                if old_chunk_count != chunk_count
                else None,
            },
        }

    log.info("Sync job complete", **result)
    await _safe_broadcast(WSEvent.CRAWL_SYNC_COMPLETE, result, org_id=organization_id)
    telemetry_registry().record_crawler_run(
        status="sync",
        duration_ms=elapsed_ms(started_at),
        documents=doc_count,
        chunks=chunk_count,
    )
    return result
