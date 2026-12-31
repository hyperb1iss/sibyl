"""Request and response models of documentation sources."""

import re
from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field


def _compiles(pattern: str) -> str:
    try:
        re.compile(pattern)
    except (re.error, OverflowError, RecursionError) as exc:
        raise ValueError(f"{pattern!r} is not a regular expression: {exc}") from exc
    return pattern


PathPattern = Annotated[str, AfterValidator(_compiles)]


class CrawlSourceCreate(BaseModel):
    """Add a folder of Markdown on the server as a source."""

    name: str = Field(..., description="Human-readable name")
    url: str = Field(..., description="Path of the folder on the server, or its file:// address")
    source_type: str = Field(default="local", description="Always `local`, a folder")
    description: str | None = Field(default=None, description="Optional description")
    include_patterns: list[PathPattern] = Field(
        default_factory=list, description="Read only files whose path matches one of these (regex)"
    )
    exclude_patterns: list[PathPattern] = Field(
        default_factory=list, description="Skip files whose path matches one of these (regex)"
    )


class CrawlSourceUpdate(BaseModel):
    """Update a crawl source."""

    name: str | None = Field(default=None, description="Human-readable name")
    description: str | None = Field(default=None, description="Optional description")
    include_patterns: list[PathPattern] | None = Field(
        default=None, description="Read only files whose path matches one of these (regex)"
    )
    exclude_patterns: list[PathPattern] | None = Field(
        default=None, description="Skip files whose path matches one of these (regex)"
    )


class CrawlSourceResponse(BaseModel):
    """Crawl source with status."""

    id: str
    name: str
    url: str
    source_type: str
    description: str | None = None
    crawl_status: str  # pending, in_progress, completed, failed, partial
    document_count: int
    chunk_count: int
    last_crawled_at: datetime | None = None
    last_error: str | None = None
    created_at: datetime
    include_patterns: list[str] = Field(default_factory=list)
    exclude_patterns: list[str] = Field(default_factory=list)


class CrawlSourceListResponse(BaseModel):
    """List of crawl sources."""

    sources: list[CrawlSourceResponse]
    total: int


class CrawlDocumentResponse(BaseModel):
    """Crawled document summary."""

    id: str
    source_id: str
    url: str
    title: str
    word_count: int
    has_code: bool
    is_index: bool
    depth: int
    crawled_at: datetime
    headings: list[str] = Field(default_factory=list)
    code_languages: list[str] = Field(default_factory=list)
    # Only populated in detail view, not list view
    raw_content: str | None = None
    markdown_content: str | None = None  # Assembled from chunks


class CrawlDocumentListResponse(BaseModel):
    """List of crawled documents."""

    documents: list[CrawlDocumentResponse]
    total: int


class CrawlIngestRequest(BaseModel):
    """Request to read the folder of a source."""

    generate_embeddings: bool = Field(default=True, description="Generate embeddings for chunks")


class CrawlIngestResponse(BaseModel):
    """Response from starting or cancelling a read."""

    source_id: str
    job_id: str | None = None  # Job ID for cancellation
    status: str  # queued, already_running, cancelled
    message: str


class CrawlStatsResponse(BaseModel):
    """Source statistics."""

    total_sources: int
    total_documents: int
    total_chunks: int
    chunks_with_embeddings: int
    sources_by_status: dict[str, int]


class LinkGraphRequest(BaseModel):
    """Request to link document chunks to the knowledge graph."""

    batch_size: int = Field(default=50, ge=1, le=200, description="Chunks per batch")
    dry_run: bool = Field(default=False, description="Preview without processing")
    create_new_entities: bool = Field(
        default=False,
        description="Create graph entities for unlinked extractions",
    )


class LinkGraphResponse(BaseModel):
    """Response from graph linking operation."""

    source_id: str | None = None  # None if processing all sources
    status: str  # completed, dry_run, error, no_chunks
    chunks_processed: int = 0
    chunks_remaining: int = 0  # Unprocessed chunks still pending
    entities_extracted: int = 0
    entities_linked: int = 0
    new_entities_created: int = 0
    sources_processed: list[str] = Field(default_factory=list)
    message: str | None = None
    error: str | None = None


class LinkGraphSourceStatus(BaseModel):
    """Pending graph-linking work for a single source."""

    source_id: str
    name: str
    pending: int


class LinkGraphStatusResponse(BaseModel):
    """Status of pending graph linking work."""

    total_chunks: int = 0
    chunks_with_entities: int = 0
    chunks_pending: int = 0
    sources: list[LinkGraphSourceStatus] = Field(default_factory=list)
