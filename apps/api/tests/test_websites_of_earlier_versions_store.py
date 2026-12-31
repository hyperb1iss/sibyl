"""Websites that a version up to 1.11 crawled, after the upgrade.

Nothing reads a website anymore. What was crawled stays: it is listed, read,
linked, backed up and deleted like before, and a crawl that the earlier version
queued or left running ends in a state that says why.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from structlog.testing import capture_logs

from sibyl import jobs
from sibyl.api.event_types import WSEvent
from sibyl.api.routes import admin, crawler as crawler_routes
from sibyl.coordination import broker as broker_module
from sibyl.coordination._local.broker import LocalQueueBroker
from sibyl.coordination.broker import JobStatus
from sibyl.jobs import crawl as crawl_jobs
from sibyl.persistence import content_archive
from sibyl.persistence.content_common import (
    CrawledDocumentRecord,
    CrawlSourceRecord,
    DocumentChunkRecord,
)
from sibyl.persistence.surreal import content as surreal_content
from sibyl_core.models import CrawlStatus, SourceType
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)

NOT_READ = "Sibyl no longer reads websites."
# What a server of 1.11 put into the job for a crawl.
AS_1_11_ASKED = {"max_pages": 50, "max_depth": 2, "generate_embeddings": True}


@pytest.fixture
async def world(org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    org.app.include_router(crawler_routes.router, prefix="/api")
    org.broadcast = AsyncMock()
    monkeypatch.setattr(crawl_jobs, "_safe_broadcast", org.broadcast)
    org.broker = LocalQueueBroker(
        functions={"crawl_source": crawl_jobs.crawl_source, "sync_source": crawl_jobs.sync_source}
    )
    monkeypatch.setattr(broker_module, "get_broker", lambda: org.broker)
    return org


async def add_source(
    world: SimpleNamespace, *, pages: int = 0, **stored: object
) -> CrawlSourceRecord:
    """A website as 1.11 stored it, or another source when `stored` says so."""
    source = await surreal_content.create_crawl_source_record(
        None,
        name="Gate docs",
        url=f"https://docs.example.com/{uuid4().hex}",
        organization_id=UUID(world.id),
        source_type=stored.pop("source_type", SourceType.WEBSITE),
        description=None,
    )
    as_stored = {
        "crawl_depth": 3,
        "include_patterns": ["/guide/.*"],
        "favicon_url": "https://docs.example.com/favicon.ico",
        **stored,
    }
    for name, value in as_stored.items():
        setattr(source, name, value)
    for number in range(pages):
        page = await surreal_content.save_crawled_document_record(
            None,
            document=CrawledDocumentRecord(
                source_id=source.id,
                organization_id=source.organization_id,
                url=f"{source.url}/{number}",
                title=f"Gate {number}",
                content="Quasarwombat checks the gate.",
                raw_content="Quasarwombat checks the gate.",
                content_hash=uuid4().hex,
            ),
        )
        await surreal_content.save_document_chunks(
            None,
            chunks=[
                DocumentChunkRecord(
                    document_id=page.id,
                    organization_id=source.organization_id,
                    source_id=source.id,
                    chunk_index=0,
                    content="Quasarwombat checks the gate.",
                )
            ],
        )
    saved = await surreal_content.save_crawl_source_record(None, source=source)
    assert saved is not None
    return saved


async def stored_source(source: CrawlSourceRecord) -> CrawlSourceRecord:
    stored = await surreal_content.get_crawl_source_by_id(None, source_id=source.id)
    assert stored is not None
    return stored


async def test_a_crawled_website_is_listed_read_and_deleted(world: SimpleNamespace) -> None:
    source = await add_source(world, pages=2, crawl_status=CrawlStatus.COMPLETED)
    path = f"/api/sources/{source.id}"

    async with client_for(world, world.ada) as client:
        [listed] = (await client.get("/api/sources")).json()["sources"]
        pages = (await client.get(f"{path}/documents")).json()["documents"]
        page = (await client.get(f"/api/sources/documents/{pages[0]['id']}")).json()
        renamed = await client.patch(path, json={"name": "Old gate docs"})
        to_link = (await client.get("/api/sources/link-graph/status")).json()

        assert (listed["source_type"], listed["crawl_status"]) == ("website", "completed")
        assert sorted(page["title"] for page in pages) == ["Gate 0", "Gate 1"]
        assert page["markdown_content"] == "Quasarwombat checks the gate."
        assert renamed.json()["name"] == "Old gate docs"
        assert to_link["chunks_pending"] == 2
        assert (await stored_source(source)).favicon_url == source.favicon_url

        assert (await client.delete(path)).status_code == 200
        assert (await client.get(path)).status_code == 404


async def test_a_website_can_neither_be_read_again_nor_added(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    enqueue = AsyncMock()
    monkeypatch.setattr(jobs, "enqueue_crawl", enqueue)
    source = await add_source(world, pages=1, crawl_status=CrawlStatus.COMPLETED)

    async with client_for(world, world.ada) as client:
        again = await client.post(f"/api/sources/{source.id}/ingest", json={"max_pages": 50})
        new = [
            await client.post("/api/sources", json={"name": "Docs", **asked})
            for asked in (
                {"url": "https://docs.example.com"},
                {"url": "https://docs.example.com", "source_type": "website"},
                {"url": "file:///srv/docs", "source_type": "website"},
            )
        ]
        listed = (await client.get("/api/sources")).json()

    assert again.status_code == 400
    assert again.json()["detail"].startswith(NOT_READ)
    assert [answer.status_code for answer in new] == [422, 422, 422]
    assert all("folders on its server, not websites" in answer.text for answer in new)
    enqueue.assert_not_awaited()
    assert listed["total"] == 1


@pytest.mark.parametrize(
    ("before", "pages", "after", "why"),
    [
        (CrawlStatus.PENDING, 0, CrawlStatus.FAILED, "No page of this one was stored"),
        (CrawlStatus.IN_PROGRESS, 0, CrawlStatus.FAILED, "No page of this one was stored"),
        (CrawlStatus.IN_PROGRESS, 2, CrawlStatus.PARTIAL, "did not finish"),
        (CrawlStatus.COMPLETED, 2, CrawlStatus.COMPLETED, None),
        (CrawlStatus.PARTIAL, 2, CrawlStatus.PARTIAL, None),
    ],
)
async def test_a_crawl_that_1_11_queued_ends_and_says_why(
    world: SimpleNamespace,
    before: CrawlStatus,
    pages: int,
    after: CrawlStatus,
    why: str | None,
) -> None:
    source = await add_source(world, pages=pages, crawl_status=before, current_job_id="crawl:old")

    with capture_logs() as logs:
        result = await crawl_jobs.crawl_source(
            {}, str(source.id), organization_id=world.id, **AS_1_11_ASKED
        )

    stored = await stored_source(source)
    assert result == {"source_id": str(source.id), "skipped": "website"}
    assert (stored.crawl_status, stored.current_job_id) == (after, None)
    if why is None:
        assert stored.last_error is None
    else:
        assert stored.last_error.startswith(NOT_READ)
        assert why in stored.last_error
        assert (stored.document_count, stored.chunk_count) == (pages, pages)
    assert {entry["log_level"] for entry in logs} == {"info"}
    # The web app takes "reading" away when it hears this.
    world.broadcast.assert_awaited_once_with(WSEvent.CRAWL_COMPLETE, result, org_id=world.id)


async def test_a_sync_that_1_11_queued_ends_a_crawl_that_stopped(world: SimpleNamespace) -> None:
    source = await add_source(world, pages=1, crawl_status=CrawlStatus.IN_PROGRESS)

    await crawl_jobs.sync_source({}, str(source.id), organization_id=world.id)

    stored = await stored_source(source)
    assert stored.crawl_status == CrawlStatus.PARTIAL
    assert stored.last_error.startswith(NOT_READ)


async def test_a_server_that_starts_ends_the_crawls_of_websites(world: SimpleNamespace) -> None:
    """No job is left for them, so nothing else would."""
    waiting = await add_source(world, crawl_status=CrawlStatus.PENDING)
    running = await add_source(
        world, pages=1, crawl_status=CrawlStatus.IN_PROGRESS, current_job_id="crawl:gone"
    )
    crawled = await add_source(world, pages=1, crawl_status=CrawlStatus.COMPLETED)
    folder = await add_source(world, crawl_status=CrawlStatus.PENDING, source_type=SourceType.LOCAL)

    first = await admin.recover_stuck_sources()
    second = await admin.recover_stuck_sources()

    found = {
        name: await stored_source(source)
        for name, source in {
            "waiting": waiting,
            "running": running,
            "crawled": crawled,
            "folder": folder,
        }.items()
    }
    assert {name: source.crawl_status for name, source in found.items()} == {
        "waiting": CrawlStatus.FAILED,
        "running": CrawlStatus.PARTIAL,
        "crawled": CrawlStatus.COMPLETED,
        "folder": CrawlStatus.PENDING,
    }
    assert found["waiting"].last_error.startswith(NOT_READ)
    assert found["running"].last_error.startswith(NOT_READ)
    assert found["running"].current_job_id is None
    assert (first["recovered"], second["recovered"]) == (2, 0)


async def test_a_server_that_starts_leaves_a_queued_crawl_to_its_job(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await add_source(world, crawl_status=CrawlStatus.PENDING, current_job_id="crawl:old")
    queued = AsyncMock(return_value=SimpleNamespace(job_id="crawl:old", status=JobStatus.QUEUED))
    monkeypatch.setattr(world.broker, "get_job_status", queued)

    result = await admin.recover_stuck_sources()

    assert (result["recovered"], result["still_running"]) == (0, 1)
    assert (await stored_source(source)).crawl_status == CrawlStatus.PENDING


@pytest.mark.parametrize("asked", ["cancel", "sync"])
async def test_a_crawl_that_stopped_can_be_ended_by_hand(
    world: SimpleNamespace, asked: str
) -> None:
    source = await add_source(
        world, pages=1, crawl_status=CrawlStatus.IN_PROGRESS, current_job_id="crawl:gone"
    )

    async with client_for(world, world.ada) as client:
        answer = await client.post(f"/api/sources/{source.id}/{asked}")

    assert answer.status_code == 200, answer.text
    stored = await stored_source(source)
    assert (stored.crawl_status, stored.current_job_id) == (CrawlStatus.PARTIAL, None)
    assert stored.last_error.startswith(NOT_READ)


async def test_a_backup_with_a_website_is_restored(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = await add_source(world, pages=1, crawl_status=CrawlStatus.COMPLETED)
    before = await stored_source(source)

    async def with_the_store(work: Any, *args: Any, **how: Any) -> Any:
        """Export and restore close the client that they get, which here is the fixture's."""
        with monkeypatch.context() as patch:
            patch.setattr(world.content, "close", AsyncMock())
            patch.setattr(content_archive, "build_surreal_content_client", lambda: world.content)
            return await work(*args, **how)

    backup = await with_the_store(content_archive.export_content_archive_payload, world.id)
    async with client_for(world, world.ada) as client:
        assert (await client.delete(f"/api/sources/{source.id}")).status_code == 200
        restored = await with_the_store(content_archive.restore_content_archive_payload, backup)
        assert restored.success, restored.errors
        pages = (await client.get(f"/api/sources/{source.id}/documents")).json()["documents"]

    assert await stored_source(source) == before
    assert [page["title"] for page in pages] == ["Gate 0"]
