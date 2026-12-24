"""Crawler API endpoints for documentation ingestion.

Provides REST API for:
- Managing crawl sources
- Triggering crawl jobs
- Listing crawled documents
- Crawler health and stats
"""

import re
from dataclasses import asdict
from datetime import UTC, datetime
from urllib.parse import urlparse
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, HTTPException

from sibyl.api.event_types import WSEvent
from sibyl.api.schemas import (
    CrawlDocumentListResponse,
    CrawlDocumentResponse,
    CrawlHealthResponse,
    CrawlIngestRequest,
    CrawlIngestResponse,
    CrawlSourceCreate,
    CrawlSourceListResponse,
    CrawlSourceResponse,
    CrawlSourceUpdate,
    CrawlStatsResponse,
    LinkGraphRequest,
    LinkGraphResponse,
    LinkGraphSourceStatus as LinkGraphSourceStatusResponse,
    LinkGraphStatusResponse,
)
from sibyl.api.websocket import broadcast_event
from sibyl.auth.dependencies import (
    get_current_organization,
    require_org_role,
    require_unbound_credential,
)
from sibyl.coordination.broker import live_crawl_job_id
from sibyl.crawler.service import SourceAlreadyExistsError
from sibyl.persistence.content_common import (
    CrawledDocumentRecord,
    CrawlSourceRecord,
)
from sibyl.persistence.content_runtime import (
    count_remaining_unlinked_chunks,
    create_crawl_source_record,
    delete_crawl_source_record,
    delete_crawled_document_record,
    get_content_read_session,
    get_crawl_stats_payload,
    get_crawled_document_for_org,
    get_link_graph_status_payload,
    get_org_crawl_source,
    get_source_sync_counts,
    list_crawl_sources_for_org,
    list_crawled_documents_for_org,
    list_document_chunks,
    list_source_document_ids,
    list_source_documents_page,
    list_sources_for_graph_linking,
    list_unlinked_source_chunks,
    reset_stuck_crawl_source,
    save_crawl_source_record,
    update_crawl_source_counts,
)
from sibyl_core.auth import AuthOrganization, OrganizationRole
from sibyl_core.models import CrawlStatus, SourceType
from sibyl_core.network import decode_safe_fetch_body, safe_fetch

log = structlog.get_logger()


def _utcnow_naive() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _enum_value(value: object) -> str:
    enum_value = getattr(value, "value", None)
    return str(enum_value if enum_value is not None else value)


async def _get_org_source(
    session: object, source_id: str, org: AuthOrganization
) -> CrawlSourceRecord:
    """Get a source and verify it belongs to the organization.

    Args:
        session: Database session
        source_id: Source UUID string
        org: Current organization

    Returns:
        The source record if found and owned by org

    Raises:
        HTTPException: 404 if not found or not owned by org
    """
    source = await get_org_crawl_source(
        session,
        source_id=_row_id(source_id, "Source"),
        organization_id=org.id,
    )
    if not source:
        raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")
    return source


router = APIRouter(
    prefix="/sources",
    tags=["sources"],
    dependencies=[
        Depends(
            require_org_role(
                OrganizationRole.OWNER,
                OrganizationRole.ADMIN,
                OrganizationRole.MEMBER,
            )
        ),
    ],
)


# A crawl source belongs to the organization, and every project reads its pages.
_UNBOUND_SOURCES = [Depends(require_unbound_credential("Changing documentation sources"))]


def _row_id(value: str, kind: str) -> UUID:
    """The row an ID names. One that cannot be an ID names nothing, so it is not found."""
    try:
        return UUID(value)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"{kind} not found: {value}") from None


def _crawl_status(value: str) -> CrawlStatus:
    try:
        return CrawlStatus(value)
    except ValueError:
        known = ", ".join(status.value for status in CrawlStatus)
        raise HTTPException(
            status_code=400, detail=f"Unknown status: {value}. Use one of: {known}"
        ) from None


def _source_to_response(source: CrawlSourceRecord) -> CrawlSourceResponse:
    """Convert source record to response schema."""
    return CrawlSourceResponse(
        id=str(source.id),
        name=source.name,
        url=source.url,
        source_type=_enum_value(source.source_type),
        description=source.description,
        crawl_depth=source.crawl_depth,
        crawl_status=_enum_value(source.crawl_status),
        document_count=source.document_count,
        chunk_count=source.chunk_count,
        last_crawled_at=source.last_crawled_at,
        last_error=source.last_error,
        created_at=source.created_at,
        include_patterns=source.include_patterns or [],
        exclude_patterns=source.exclude_patterns or [],
    )


def _document_to_response(doc: CrawledDocumentRecord) -> CrawlDocumentResponse:
    """Convert document record to response schema."""
    return CrawlDocumentResponse(
        id=str(doc.id),
        source_id=str(doc.source_id),
        url=doc.url,
        title=doc.title,
        word_count=doc.word_count,
        has_code=doc.has_code,
        is_index=doc.is_index,
        depth=doc.depth,
        crawled_at=doc.crawled_at,
        headings=doc.headings or [],
        code_languages=doc.code_languages or [],
    )


# =============================================================================
# Stats & Health (MUST come before /{source_id} routes)
# =============================================================================


@router.get("/stats", response_model=CrawlStatsResponse)
async def get_stats(
    org: AuthOrganization = Depends(get_current_organization),
) -> CrawlStatsResponse:
    """Get crawler statistics for the current organization."""
    async with get_content_read_session() as session:
        stats = await get_crawl_stats_payload(session, organization_id=org.id)

    return CrawlStatsResponse(
        total_sources=stats.total_sources,
        total_documents=stats.total_documents,
        total_chunks=stats.total_chunks,
        chunks_with_embeddings=stats.chunks_with_embeddings,
        sources_by_status=stats.sources_by_status,
    )


@router.get("/health", response_model=CrawlHealthResponse)
async def get_health() -> CrawlHealthResponse:
    """Check crawler system health."""
    # Check Crawl4AI availability
    crawl4ai_available = False
    try:
        from crawl4ai import AsyncWebCrawler  # noqa: F401

        crawl4ai_available = True
    except ImportError:
        pass

    return CrawlHealthResponse(
        relational_backend_enabled=False,
        relational_backend_healthy=True,
        relational_backend_version=None,
        vector_extension_version=None,
        crawl4ai_available=crawl4ai_available,
        error=None,
    )


# =============================================================================
# Documents (MUST come before /{source_id} routes)
# =============================================================================


@router.get("/documents", response_model=CrawlDocumentListResponse)
async def list_documents(
    limit: int = 50,
    offset: int = 0,
    org: AuthOrganization = Depends(get_current_organization),
) -> CrawlDocumentListResponse:
    """List crawled documents for the current organization."""
    async with get_content_read_session() as session:
        documents, total = await list_crawled_documents_for_org(
            session,
            organization_id=org.id,
            limit=limit,
            offset=offset,
        )

    return CrawlDocumentListResponse(
        documents=[_document_to_response(d) for d in documents],
        total=total,
    )


@router.get("/documents/{document_id}", response_model=CrawlDocumentResponse)
async def get_document(
    document_id: str,
    org: AuthOrganization = Depends(get_current_organization),
) -> CrawlDocumentResponse:
    """Get a crawled document by ID with full content (org-scoped)."""
    # Strip 'doc:' prefix if present
    uuid_str = document_id.removeprefix("doc:")
    async with get_content_read_session() as session:
        doc = await get_crawled_document_for_org(
            session,
            document_id=_row_id(uuid_str, "Document"),
            organization_id=org.id,
        )
        if not doc:
            raise HTTPException(status_code=404, detail=f"Document not found: {document_id}")

        # Detail view includes raw_content
        response = _document_to_response(doc)
        response.raw_content = doc.raw_content

        # Fetch chunks and assemble markdown content
        chunks = await list_document_chunks(session, document_id=doc.id)
        if chunks:
            response.markdown_content = "\n\n".join(c.content for c in chunks)

        return response


@router.delete("/documents/{document_id}", dependencies=_UNBOUND_SOURCES)
async def delete_document(
    document_id: str,
    org: AuthOrganization = Depends(get_current_organization),
) -> dict[str, object]:
    """Delete a crawled document, its chunks and its place in the graph (org-scoped)."""
    from sibyl.crawler.graph_integration import remove_documents_from_graph

    document_uuid = _row_id(document_id, "Document")
    async with get_content_read_session() as session:
        document = await get_crawled_document_for_org(
            session, document_id=document_uuid, organization_id=org.id
        )
        if document is None:
            raise HTTPException(status_code=404, detail=f"Document not found: {document_id}")

        # The graph goes first, so a delete that stops halfway can be repeated.
        await remove_documents_from_graph(str(org.id), [document_uuid])
        deleted = await delete_crawled_document_record(
            session,
            document_id=document_uuid,
            organization_id=org.id,
        )
        if deleted is None:
            raise HTTPException(status_code=404, detail=f"Document not found: {document_id}")
        _doc, chunks_deleted = deleted
        # A crawl still reading this document can have written to the graph in between.
        await remove_documents_from_graph(str(org.id), [document_uuid])

        log.info(
            "Deleted document",
            document_id=document_id,
            chunks_deleted=chunks_deleted,
        )

    await broadcast_event(
        WSEvent.ENTITY_DELETED,
        {"entity_type": "crawled_document", "id": document_id},
        org_id=str(org.id),
    )
    return {"deleted": document_id, "chunks_deleted": chunks_deleted}


# =============================================================================
# URL Preview
# =============================================================================


@router.get("/preview")
async def preview_url(url: str) -> dict[str, str | None]:
    """Fetch metadata from a URL to help with source naming.

    Returns the page title and suggested name for use when creating a source.
    """
    try:
        parsed = urlparse(url)
        if not parsed.scheme or not parsed.netloc:
            raise HTTPException(status_code=400, detail="Invalid URL")

        response = await safe_fetch(
            url,
            max_bytes=50_000,
            timeout=10.0,
            user_agent="Sibyl/1.0",
            accept="text/html,*/*;q=0.1",
        )
        if response.status_code >= 400:
            log.warning("URL preview failed", url=url, status=response.status_code)
            return {
                "url": url,
                "title": None,
                "suggested_name": parsed.netloc,
                "domain": parsed.netloc,
                "error": f"HTTP {response.status_code}",
            }

        html = decode_safe_fetch_body(response.body, response.headers, max_bytes=50_000)[:50000]

        # Extract title
        title_match = re.search(r"<title[^>]*>([^<]+)</title>", html, re.IGNORECASE)
        title = title_match.group(1).strip() if title_match else None

        # Clean up title for use as name
        suggested_name = None
        if title:
            # Remove common suffixes like "| Company" or "- Docs"
            suggested_name = re.sub(
                r"\s*[\|\-\u2013\u2014]\s*[^|\-\u2013\u2014]+$", "", title
            ).strip()
            # If still too generic, use domain + title
            if len(suggested_name) < 3:
                suggested_name = f"{parsed.netloc} - {title}"

        return {
            "url": url,
            "title": title,
            "suggested_name": suggested_name or parsed.netloc,
            "domain": parsed.netloc,
        }

    except Exception as e:
        log.warning("URL preview failed", url=url, error=str(e))
        return {
            "url": url,
            "title": None,
            "suggested_name": urlparse(url).netloc,
            "domain": urlparse(url).netloc,
            "error": "Failed to preview URL",
        }


# =============================================================================
# Source CRUD
# =============================================================================


@router.post("", response_model=CrawlSourceResponse, dependencies=_UNBOUND_SOURCES)
async def create_source(
    request: CrawlSourceCreate,
    org: AuthOrganization = Depends(get_current_organization),
) -> CrawlSourceResponse:
    """Create a new crawl source."""
    try:
        async with get_content_read_session() as session:
            source = await create_crawl_source_record(
                session,
                name=request.name,
                url=request.url,
                organization_id=org.id,
                source_type=SourceType(request.source_type),
                description=request.description,
                crawl_depth=request.crawl_depth,
                include_patterns=request.include_patterns,
                exclude_patterns=request.exclude_patterns,
            )
    except SourceAlreadyExistsError as exc:
        raise HTTPException(
            status_code=409, detail=f"Source with URL {request.url} already exists"
        ) from exc

    response = _source_to_response(source)

    await broadcast_event(
        WSEvent.ENTITY_CREATED,
        {"entity_type": "crawl_source", "id": str(source.id)},
        org_id=str(org.id),
    )
    return response


@router.get("", response_model=CrawlSourceListResponse)
async def list_sources(
    status: str | None = None,
    limit: int = 50,
    org: AuthOrganization = Depends(get_current_organization),
) -> CrawlSourceListResponse:
    """List crawl sources for the current organization."""
    async with get_content_read_session() as session:
        sources, total = await list_crawl_sources_for_org(
            session,
            organization_id=org.id,
            status=_crawl_status(status) if status else None,
            limit=limit,
        )

    return CrawlSourceListResponse(
        sources=[_source_to_response(source) for source in sources],
        total=total,
    )


@router.get("/link-graph/status", response_model=LinkGraphStatusResponse)
async def get_link_graph_status(
    org: AuthOrganization = Depends(get_current_organization),
) -> LinkGraphStatusResponse:
    """Get status of pending graph linking work (org-scoped).

    Shows how many chunks still need entity extraction per source.
    """
    async with get_content_read_session() as session:
        status = await get_link_graph_status_payload(session, organization_id=org.id)

    return LinkGraphStatusResponse(
        total_chunks=status.total_chunks,
        chunks_with_entities=status.chunks_with_entities,
        chunks_pending=status.chunks_pending,
        sources=[LinkGraphSourceStatusResponse(**asdict(source)) for source in status.sources],
    )


@router.post("/link-graph", response_model=LinkGraphResponse, dependencies=_UNBOUND_SOURCES)
async def link_all_sources_to_graph(
    request: LinkGraphRequest,
    org: AuthOrganization = Depends(get_current_organization),
) -> LinkGraphResponse:
    """Extract entities from all source chunks and link to knowledge graph.

    Processes chunks that haven't been entity-linked yet (has_entities=False).
    Uses LLM to extract entities and matches them to existing graph entities.
    """
    return await _process_graph_linking(
        source_id=None, request=request, organization_id=str(org.id)
    )


@router.get("/{source_id}", response_model=CrawlSourceResponse)
async def get_source(
    source_id: str,
    org: AuthOrganization = Depends(get_current_organization),
) -> CrawlSourceResponse:
    """Get a crawl source by ID (org-scoped)."""
    async with get_content_read_session() as session:
        source = await _get_org_source(session, source_id, org)
        return _source_to_response(source)


@router.patch("/{source_id}", response_model=CrawlSourceResponse, dependencies=_UNBOUND_SOURCES)
async def update_source(
    source_id: str,
    request: CrawlSourceUpdate,
    org: AuthOrganization = Depends(get_current_organization),
) -> CrawlSourceResponse:
    """Update a crawl source (org-scoped)."""
    async with get_content_read_session() as session:
        source = await _get_org_source(session, source_id, org)

        # Update fields if provided
        update_data = request.model_dump(exclude_unset=True)
        for field, value in update_data.items():
            setattr(source, field, value)

        source = await save_crawl_source_record(session, source=source)
        if source is None:
            raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")

        log.info("Updated crawl source", id=str(source.id), fields=list(update_data.keys()))

        response = _source_to_response(source)

    await broadcast_event(
        WSEvent.ENTITY_UPDATED,
        {"entity_type": "crawl_source", "id": str(source.id)},
        org_id=str(org.id),
    )
    return response


@router.delete("/{source_id}", dependencies=_UNBOUND_SOURCES)
async def delete_source(
    source_id: str,
    org: AuthOrganization = Depends(get_current_organization),
) -> dict[str, object]:
    """Delete a crawl source with its documents and their place in the graph (org-scoped)."""
    from sibyl.crawler.graph_integration import remove_documents_from_graph

    async with get_content_read_session() as session:
        source = await _get_org_source(session, source_id, org)

        # The graph goes first, so a delete that stops halfway can be repeated.
        document_ids = await list_source_document_ids(session, source_id=source.id)
        await remove_documents_from_graph(str(org.id), document_ids)
        deleted = await delete_crawl_source_record(
            session,
            source_id=source.id,
            organization_id=org.id,
        )
        if deleted is None:
            raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")
        # A crawl still reading can have added documents, or written to the graph, in between.
        source, document_ids = deleted
        await remove_documents_from_graph(str(org.id), document_ids)

        log.info("Deleted crawl source", id=source_id, name=source.name)

    await broadcast_event(
        WSEvent.ENTITY_DELETED,
        {"entity_type": "crawl_source", "id": source_id},
        org_id=str(org.id),
    )
    return {"deleted": True, "id": source_id}


# =============================================================================
# Ingestion (via arq job queue)
# =============================================================================


@router.post(
    "/{source_id}/ingest", response_model=CrawlIngestResponse, dependencies=_UNBOUND_SOURCES
)
async def ingest_source(
    source_id: str,
    request: CrawlIngestRequest,
    org: AuthOrganization = Depends(get_current_organization),
) -> CrawlIngestResponse:
    """Start crawling a source via job queue (org-scoped).

    Jobs are processed by the arq worker for reliability and persistence.
    Run the worker with: uv run arq sibyl.jobs.WorkerSettings
    """
    from sibyl.jobs import enqueue_crawl

    # Verify source exists and belongs to org
    async with get_content_read_session() as session:
        source = await _get_org_source(session, source_id, org)

        # Check if already crawling
        if source.crawl_status == CrawlStatus.IN_PROGRESS:
            return CrawlIngestResponse(
                source_id=source_id,
                status="already_running",
                message="Crawl already in progress for this source",
            )

        source_name = source.name

    # Enqueue the crawl job (force=True clears old results for re-crawl)
    try:
        job_id = await enqueue_crawl(
            source_id,
            organization_id=str(org.id),
            max_pages=request.max_pages,
            max_depth=request.max_depth,
            generate_embeddings=request.generate_embeddings,
            force=True,
        )

        # Save job_id to source for cancellation support
        async with get_content_read_session() as session:
            source = await get_org_crawl_source(
                session,
                source_id=UUID(source_id),
                organization_id=org.id,
            )
            if source is not None:
                source.current_job_id = job_id
                await save_crawl_source_record(session, source=source)

        log.info(
            "Enqueued crawl job",
            source_id=source_id,
            job_id=job_id,
            max_pages=request.max_pages,
        )

        return CrawlIngestResponse(
            source_id=source_id,
            job_id=job_id,
            status="queued",
            message=f"Crawl job queued for {source_name}",
        )

    except Exception as e:
        log.exception("Failed to enqueue crawl job", source_id=source_id, error=str(e))
        raise HTTPException(
            status_code=503,
            detail="Failed to enqueue job. Is the job queue available?",
        ) from e


@router.get("/{source_id}/status")
async def get_ingestion_status(
    source_id: str,
    org: AuthOrganization = Depends(get_current_organization),
) -> dict[str, object]:
    """Get crawl status for a source (org-scoped).

    Returns both the source's crawl_status and any active job status.
    """
    # Get source status from DB (org-scoped)
    async with get_content_read_session() as session:
        source = await _get_org_source(session, source_id, org)

        return {
            "source_id": source_id,
            "crawl_status": _enum_value(source.crawl_status),
            "current_job_id": source.current_job_id,
            "document_count": source.document_count,
            "chunk_count": source.chunk_count,
            "last_crawled_at": source.last_crawled_at.isoformat()
            if source.last_crawled_at
            else None,
            "last_error": source.last_error,
        }


@router.post(
    "/{source_id}/cancel", response_model=CrawlIngestResponse, dependencies=_UNBOUND_SOURCES
)
async def cancel_crawl(
    source_id: str,
    org: AuthOrganization = Depends(get_current_organization),
) -> CrawlIngestResponse:
    """Cancel an in-progress crawl for a source (org-scoped).

    Cancels the job if running and resets the source status.
    """
    from sibyl.jobs.queue import cancel_job

    async with get_content_read_session() as session:
        source = await _get_org_source(session, source_id, org)

        # Check if there's a job to cancel
        job_id = source.current_job_id
        if not job_id:
            return CrawlIngestResponse(
                source_id=source_id,
                status="no_job",
                message="No active crawl job to cancel",
            )

        # Try to cancel the job
        try:
            cancelled = await cancel_job(job_id)
        except Exception as e:
            log.warning("Failed to cancel job", job_id=job_id, error=str(e))
            cancelled = False

        # Reset source status regardless of cancel result
        source.crawl_status = CrawlStatus.PENDING
        source.current_job_id = None
        await save_crawl_source_record(session, source=source)

        log.info(
            "Cancelled crawl",
            source_id=source_id,
            job_id=job_id,
            job_cancelled=cancelled,
        )

        await broadcast_event(
            WSEvent.ENTITY_UPDATED,
            {"entity_type": "crawl_source", "id": source_id},
            org_id=str(org.id),
        )

        return CrawlIngestResponse(
            source_id=source_id,
            job_id=job_id,
            status="cancelled",
            message=f"Crawl cancelled for {source.name}",
        )


@router.post("/{source_id}/sync", dependencies=_UNBOUND_SOURCES)
async def sync_source(
    source_id: str,
    org: AuthOrganization = Depends(get_current_organization),
) -> dict[str, object]:
    """Sync source stats from actual document/chunk counts (org-scoped).

    Useful for fixing stuck sources or after manual data changes.
    Recalculates document_count, chunk_count, and fixes status if stuck.

    A crawl that a job still owns (queued, deferred or running on any worker)
    is not stuck: it writes its own counts and status when it ends, and a sync
    now would reset it mid-run. That answers 409 instead, so the caller can
    cancel the crawl or sync once it finishes.
    """
    async with get_content_read_session() as session:
        source = await _get_org_source(session, source_id, org)

        try:
            live_job_id = await live_crawl_job_id(source.id, recorded_job_id=source.current_job_id)
        except Exception as e:
            log.warning("Crawl job status unavailable for sync", source_id=source_id, error=str(e))
            raise HTTPException(
                status_code=503,
                detail="Cannot tell whether a crawl is still running. Is the job queue available?",
            ) from e
        if live_job_id is not None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"A crawl is still running for this source (job {live_job_id}). It "
                    "updates the counts and status when it finishes; cancel it or sync after."
                ),
            )

        actual_doc_count, actual_chunk_count = await get_source_sync_counts(
            session,
            source_id=UUID(source_id),
        )

        old_status = source.crawl_status
        old_doc_count = source.document_count
        old_chunk_count = source.chunk_count
        if old_status == CrawlStatus.IN_PROGRESS:
            # Stuck: completed if it stored documents, otherwise back to pending.
            # The reset matches only if no crawl claimed the source meanwhile.
            completed = actual_doc_count > 0
            synced = await reset_stuck_crawl_source(
                session,
                source_id=source.id,
                expected_job_id=source.current_job_id,
                crawl_status=CrawlStatus.COMPLETED if completed else CrawlStatus.PENDING,
                document_count=actual_doc_count,
                chunk_count=actual_chunk_count,
                crawled_at=_utcnow_naive() if completed else None,
            )
            if synced is None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        "A crawl started or finished for this source while it was "
                        "syncing; sync again once it is done."
                    ),
                )
        else:
            # Only the counts change, so a crawl that starts now keeps its status.
            synced = await update_crawl_source_counts(
                session,
                source_id=source.id,
                document_count=actual_doc_count,
                chunk_count=actual_chunk_count,
            )
            if synced is None:
                raise HTTPException(status_code=404, detail="Source not found")
        source = synced

        # Capture values before session closes
        new_status = source.crawl_status

        log.info(
            "Synced source stats",
            source_id=source_id,
            old_status=_enum_value(old_status),
            new_status=_enum_value(new_status),
            old_doc_count=old_doc_count,
            new_doc_count=actual_doc_count,
            old_chunk_count=old_chunk_count,
            new_chunk_count=actual_chunk_count,
        )

    await broadcast_event(
        WSEvent.ENTITY_UPDATED,
        {"entity_type": "crawl_source", "id": source_id},
        org_id=str(org.id),
    )

    return {
        "source_id": source_id,
        "synced": True,
        "document_count": actual_doc_count,
        "chunk_count": actual_chunk_count,
        "status": _enum_value(new_status),
        "changes": {
            "status": f"{_enum_value(old_status)} -> {_enum_value(new_status)}"
            if old_status != new_status
            else None,
            "document_count": f"{old_doc_count} -> {actual_doc_count}"
            if old_doc_count != actual_doc_count
            else None,
            "chunk_count": f"{old_chunk_count} -> {actual_chunk_count}"
            if old_chunk_count != actual_chunk_count
            else None,
        },
    }


# =============================================================================
# Graph Integration
# =============================================================================


@router.post(
    "/{source_id}/link-graph", response_model=LinkGraphResponse, dependencies=_UNBOUND_SOURCES
)
async def link_source_to_graph(
    source_id: str,
    request: LinkGraphRequest,
    org: AuthOrganization = Depends(get_current_organization),
) -> LinkGraphResponse:
    """Extract entities from source chunks and link to knowledge graph.

    Processes chunks that haven't been entity-linked yet (has_entities=False).
    Uses LLM to extract entities and matches them to existing graph entities.
    """
    return await _process_graph_linking(
        source_id=source_id, request=request, organization_id=str(org.id)
    )


async def _process_graph_linking(
    source_id: str | None,
    request: LinkGraphRequest,
    organization_id: str,
) -> LinkGraphResponse:
    """Internal function to process graph linking for one or all sources."""
    from sibyl.crawler.graph_integration import create_graph_integration_service

    source_uuid = _row_id(source_id, "Source") if source_id else None

    # Initialize integration service
    try:
        integration = await create_graph_integration_service(
            organization_id,
            create_new_entities=request.create_new_entities,
        )
    except ValueError as e:
        log.warning("Entity extraction configuration error", error=str(e))
        raise HTTPException(
            status_code=503,
            detail="Entity extraction not configured",
        ) from e
    except Exception as e:
        log.warning("Failed to connect to graph", error=str(e))
        raise HTTPException(status_code=503, detail="Graph service unavailable") from e

    org_uuid = UUID(organization_id)

    # Get sources to process (org-scoped)
    async with get_content_read_session() as session:
        sources = await list_sources_for_graph_linking(
            session,
            organization_id=org_uuid,
            source_id=source_uuid,
        )
        if source_id and not sources:
            raise HTTPException(status_code=404, detail=f"Source not found: {source_id}")

        if not sources:
            return LinkGraphResponse(
                source_id=source_id,
                status="no_sources",
                message="No sources found to process",
            )

        total_chunks = 0
        total_extracted = 0
        total_linked = 0
        total_created = 0
        sources_processed = []

        for source in sources:
            # Get unprocessed chunks for this source
            chunks = await list_unlinked_source_chunks(
                session,
                source_id=source.id,
                limit=request.batch_size * 10,
            )

            if not chunks:
                continue

            sources_processed.append(source.name)

            if request.dry_run:
                total_chunks += len(chunks)
                continue

            # Process in batches
            for i in range(0, len(chunks), request.batch_size):
                batch = chunks[i : i + request.batch_size]
                stats = await integration.process_chunks(batch, source.name)
                total_chunks += len(batch)
                total_extracted += stats.entities_extracted
                total_linked += stats.entities_linked
                total_created += stats.new_entities_created

    # Count remaining unprocessed chunks
    async with get_content_read_session() as session:
        chunks_remaining = await count_remaining_unlinked_chunks(
            session,
            organization_id=org_uuid,
            source_id=source_uuid,
        )

    if request.dry_run:
        return LinkGraphResponse(
            source_id=source_id,
            status="dry_run",
            chunks_processed=total_chunks,
            chunks_remaining=chunks_remaining,
            new_entities_created=0,
            sources_processed=sources_processed,
            message=f"Would process {total_chunks} chunks from {len(sources_processed)} source(s)",
        )

    if total_chunks == 0:
        return LinkGraphResponse(
            source_id=source_id,
            status="no_chunks",
            chunks_remaining=chunks_remaining,
            message="No unprocessed chunks found",
        )

    await broadcast_event(
        WSEvent.GRAPH_UPDATED,
        {
            "chunks_processed": total_chunks,
            "new_entities_created": total_created,
        },
        org_id=str(org_uuid),
    )

    message = f"Processed {total_chunks} chunks, extracted {total_extracted} entities"
    if total_created > 0:
        message += f", created {total_created} new graph entities"

    return LinkGraphResponse(
        source_id=source_id,
        status="completed",
        chunks_processed=total_chunks,
        chunks_remaining=chunks_remaining,
        entities_extracted=total_extracted,
        entities_linked=total_linked,
        new_entities_created=total_created,
        sources_processed=sources_processed,
        message=message,
    )


@router.get("/{source_id}/documents", response_model=CrawlDocumentListResponse)
async def list_source_documents(
    source_id: str,
    limit: int = 50,
    offset: int = 0,
    org: AuthOrganization = Depends(get_current_organization),
) -> CrawlDocumentListResponse:
    """List documents for a source."""
    async with get_content_read_session() as session:
        await _get_org_source(session, source_id, org)
        documents, total = await list_source_documents_page(
            session,
            source_id=UUID(source_id),
            limit=limit,
            offset=offset,
        )

    return CrawlDocumentListResponse(
        documents=[_document_to_response(d) for d in documents],
        total=total,
    )
