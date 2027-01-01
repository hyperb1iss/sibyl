"""Startup recovery and manual syncs write crawl sources conditionally.

They read a source, ask the job broker whether a crawl still owns it, and only
then write. A crawl on another process can start or end in that window, so
the reset matches only a source still in progress under the job id that was
read, and a sync of a settled source writes its counts and nothing else.

A source can also be deleted in that window. No write brings it back.

The embedded engine runs every case; with SIBYL_LIVE_SURREAL_TESTS=1 and a
server SIBYL_SURREAL_URL the same cases run against a server.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from sibyl.persistence.content_common import (
    CrawledDocumentRecord,
    CrawlSourceRecord,
    DocumentChunkRecord,
)
from sibyl.persistence.surreal import content as surreal_content
from sibyl_core.backends.surreal import SurrealContentClient, bootstrap_content_schema
from sibyl_core.backends.surreal.url_schemes import is_embedded_surreal_url
from sibyl_core.models import CrawlStatus, SourceType

CREDENTIALS = {
    "username": os.environ.get("SIBYL_SURREAL_USERNAME", "root"),
    "password": os.environ.get("SIBYL_SURREAL_PASSWORD", "root"),
}


def _store_url(engine: str) -> str:
    if engine == "embedded":
        return "memory://"
    if os.environ.get("SIBYL_LIVE_SURREAL_TESTS") != "1":
        pytest.skip("live SurrealDB tests are disabled")
    url = os.environ.get("SIBYL_SURREAL_URL", "")
    if not url or is_embedded_surreal_url(url):
        pytest.skip("live SurrealDB tests require SIBYL_SURREAL_URL to point at a server")
    return url


@pytest.fixture(params=["embedded", "live"])
async def content_store(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SurrealContentClient]:
    url = _store_url(request.param)
    namespace = f"verify_crawl_writes_{uuid4().hex}"
    client = SurrealContentClient(url=url, namespace=namespace, **CREDENTIALS)
    await bootstrap_content_schema(client)

    @asynccontextmanager
    async def scope() -> AsyncIterator[SurrealContentClient]:
        yield client

    monkeypatch.setattr(surreal_content, "surreal_content_client", scope)
    try:
        yield client
    finally:
        if request.param == "live":
            with suppress(Exception):
                await client.execute_query(f"REMOVE NAMESPACE IF EXISTS {namespace};")
        await client.close()


async def _source(**fields: object) -> CrawlSourceRecord:
    source = await surreal_content.create_crawl_source_record(
        None,
        name="Docs",
        url=f"https://{uuid4().hex}.example.com",
        organization_id=uuid4(),
        source_type=SourceType.WEBSITE,
        description=None,
    )
    for name, value in fields.items():
        setattr(source, name, value)
    saved = await surreal_content.save_crawl_source_record(None, source=source)
    assert saved is not None
    return saved


async def _stored(source_id) -> CrawlSourceRecord:
    stored = await surreal_content.get_crawl_source_by_id(None, source_id=source_id)
    assert stored is not None
    return stored


async def _reset(source: CrawlSourceRecord, **overrides: object) -> CrawlSourceRecord | None:
    arguments: dict = {
        "source_id": source.id,
        "expected_job_id": source.current_job_id,
        "crawl_status": CrawlStatus.COMPLETED,
        "document_count": 4,
        "chunk_count": 12,
        "crawled_at": datetime(2026, 10, 10, 12, 0, tzinfo=UTC).replace(tzinfo=None),
    }
    arguments.update(overrides)
    return await surreal_content.reset_stuck_crawl_source(None, **arguments)


async def test_a_source_still_stuck_under_the_job_read_is_reset(
    content_store: SurrealContentClient,
) -> None:
    source = await _source(crawl_status=CrawlStatus.IN_PROGRESS, current_job_id="crawl:old")

    reset = await _reset(source)

    assert reset is not None
    stored = await _stored(source.id)
    assert stored.crawl_status == CrawlStatus.COMPLETED
    assert stored.current_job_id is None
    assert (stored.document_count, stored.chunk_count) == (4, 12)
    assert stored.last_crawled_at is not None


async def test_a_source_without_a_recorded_job_is_reset(
    content_store: SurrealContentClient,
) -> None:
    source = await _source(crawl_status=CrawlStatus.IN_PROGRESS, current_job_id=None)

    reset = await _reset(source, crawl_status=CrawlStatus.PENDING, document_count=0, chunk_count=0)

    assert reset is not None
    assert (await _stored(source.id)).crawl_status == CrawlStatus.PENDING


async def test_a_waiting_source_is_reset_with_the_reason(
    content_store: SurrealContentClient,
) -> None:
    source = await _source(crawl_status=CrawlStatus.PENDING, current_job_id=None)
    asked = {"crawl_status": CrawlStatus.FAILED, "last_error": "Nothing reads it."}

    assert await _reset(source, **asked) is None
    assert (await _stored(source.id)).crawl_status == CrawlStatus.PENDING

    assert await _reset(source, expected_status=CrawlStatus.PENDING, **asked) is not None
    stored = await _stored(source.id)
    assert (stored.crawl_status, stored.last_error) == (CrawlStatus.FAILED, "Nothing reads it.")


async def test_a_reset_without_a_reason_keeps_the_error(
    content_store: SurrealContentClient,
) -> None:
    source = await _source(crawl_status=CrawlStatus.IN_PROGRESS, last_error="One file failed.")

    assert await _reset(source) is not None

    assert (await _stored(source.id)).last_error == "One file failed."


async def test_a_crawl_that_claimed_the_source_since_keeps_it(
    content_store: SurrealContentClient,
) -> None:
    read = await _source(crawl_status=CrawlStatus.IN_PROGRESS, current_job_id="crawl:old")
    # Another process starts a new crawl after the source was read.
    await surreal_content.save_crawl_source_record(
        None, source=await _with(read, current_job_id="crawl:new")
    )

    assert await _reset(read) is None

    stored = await _stored(read.id)
    assert stored.crawl_status == CrawlStatus.IN_PROGRESS
    assert stored.current_job_id == "crawl:new"


async def test_a_crawl_that_ended_since_keeps_its_result(
    content_store: SurrealContentClient,
) -> None:
    read = await _source(crawl_status=CrawlStatus.IN_PROGRESS, current_job_id="crawl:old")
    await surreal_content.save_crawl_source_record(
        None,
        source=await _with(
            read, crawl_status=CrawlStatus.FAILED, current_job_id=None, last_error="fetch failed"
        ),
    )

    assert await _reset(read) is None

    stored = await _stored(read.id)
    assert stored.crawl_status == CrawlStatus.FAILED
    assert stored.last_error == "fetch failed"


async def test_a_count_update_leaves_status_and_job_alone(
    content_store: SurrealContentClient,
) -> None:
    source = await _source(crawl_status=CrawlStatus.IN_PROGRESS, current_job_id="crawl:live")

    updated = await surreal_content.update_crawl_source_counts(
        None, source_id=source.id, document_count=7, chunk_count=21
    )

    assert updated is not None
    stored = await _stored(source.id)
    assert (stored.document_count, stored.chunk_count) == (7, 21)
    assert stored.crawl_status == CrawlStatus.IN_PROGRESS
    assert stored.current_job_id == "crawl:live"


async def test_a_save_after_the_delete_does_not_bring_the_source_back(
    content_store: SurrealContentClient,
) -> None:
    """Whoever saves a source read it first, and it can be deleted in between."""
    read = await _source(crawl_status=CrawlStatus.IN_PROGRESS)
    assert await surreal_content.delete_crawl_source_record(
        None, source_id=read.id, organization_id=read.organization_id
    )

    assert await surreal_content.save_crawl_source_record(None, source=read) is None
    assert (
        await surreal_content.update_crawl_source_counts(
            None, source_id=read.id, document_count=7, chunk_count=21
        )
        is None
    )

    assert await surreal_content.get_crawl_source_by_id(None, source_id=read.id) is None


@pytest.mark.parametrize("source_goes", [False, True], ids=["source stays", "source goes"])
async def test_a_document_delete_changes_the_counts_of_a_source_that_exists(
    content_store: SurrealContentClient, monkeypatch: pytest.MonkeyPatch, source_goes: bool
) -> None:
    source = await _source(document_count=3, chunk_count=1)
    document = await surreal_content.save_crawled_document_record(
        None,
        document=CrawledDocumentRecord(
            source_id=source.id, organization_id=source.organization_id, url=f"{source.url}/a"
        ),
    )
    await surreal_content.save_document_chunks(
        None,
        chunks=[
            DocumentChunkRecord(document_id=document.id, chunk_index=index, content="Step")
            for index in range(2)
        ],
    )
    delete_rows = surreal_content._execute_raw_transaction

    async def as_the_source_goes(client: SurrealContentClient, query: str, **params: object):
        await delete_rows(client, query, **params)
        if source_goes:
            await surreal_content.delete_crawl_source_record(
                None, source_id=source.id, organization_id=source.organization_id
            )

    monkeypatch.setattr(surreal_content, "_execute_raw_transaction", as_the_source_goes)

    deleted = await surreal_content.delete_crawled_document_record(
        None, document_id=document.id, organization_id=source.organization_id
    )

    assert deleted is not None
    assert deleted[1] == 2
    stored = await surreal_content.get_crawl_source_by_id(None, source_id=source.id)
    if source_goes:
        assert stored is None
    else:
        assert stored is not None
        assert (stored.document_count, stored.chunk_count) == (2, 0)
        assert (stored.name, stored.url) == (source.name, source.url)


async def _with(source: CrawlSourceRecord, **fields: object) -> CrawlSourceRecord:
    changed = await _stored(source.id)
    for name, value in fields.items():
        setattr(changed, name, value)
    return changed
