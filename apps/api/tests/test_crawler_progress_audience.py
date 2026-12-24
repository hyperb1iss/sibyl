"""Crawl progress names the pages being read, so only the source's organization hears it."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from sibyl.api import websocket
from sibyl.api.websocket import ConnectionManager
from sibyl.crawler import service as crawler_service
from sibyl.crawler.service import CrawlerService
from sibyl.persistence.content_common import CrawlSourceRecord


async def _connect(manager: ConnectionManager, org_id: str) -> list[dict]:
    received: list[dict] = []

    async def send_json(message: dict) -> None:
        received.append(message)

    await manager.connect(MagicMock(accept=AsyncMock(), send_json=send_json), org_id=org_id)
    return received


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["deep crawl", "discovered links"])
async def test_only_the_sources_organization_hears_its_crawl(
    monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    page = "https://docs.example.com/internal/roadmap"
    manager = ConnectionManager()
    monkeypatch.setattr(websocket, "_manager", manager)
    monkeypatch.setattr(websocket, "_pubsub_enabled", False)
    monkeypatch.setattr(crawler_service, "_save_source_update", AsyncMock())
    source = CrawlSourceRecord(organization_id=uuid4(), name="Docs", url="https://docs.example.com")
    owners = await _connect(manager, str(source.organization_id))
    strangers = await _connect(manager, str(uuid4()))
    crawler = CrawlerService()
    crawler._crawler = MagicMock(
        arun=AsyncMock(
            return_value=SimpleNamespace(
                success=True, url=page, markdown="# Roadmap", html="", links={}, metadata={}
            )
        )
    )

    documents = (
        crawler.crawl_source(source)
        if route == "deep crawl"
        else crawler._crawl_discovered_links(source, [page])
    )
    try:
        assert [document.url async for document in documents] == [page]
        await manager.flush()
    finally:
        await manager.shutdown()

    assert [message["data"]["current_url"] for message in owners] == [page]
    assert strangers == []
