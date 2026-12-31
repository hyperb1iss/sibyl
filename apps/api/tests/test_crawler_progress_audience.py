"""Reading a source is news for its own organization and for no other."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import pytest

from sibyl.api import pubsub, websocket
from sibyl.api.websocket import ConnectionManager, local_broadcast
from sibyl.coordination._local.events import LocalEventBus
from sibyl.crawler import local, pipeline
from sibyl.crawler.graph_integration import IntegrationStats
from sibyl.jobs import crawl as crawl_jobs
from sibyl.persistence.surreal import content as surreal_content
from sibyl_core.models import SourceType
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)


async def _connect(manager: ConnectionManager, org_id: str) -> list[dict]:
    received: list[dict] = []

    async def send_json(message: dict) -> None:
        received.append(message)

    await manager.connect(MagicMock(accept=AsyncMock(), send_json=send_json), org_id=org_id)
    return received


async def test_only_the_sources_organization_hears_that_it_is_read(
    org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "roadmap.md").write_text("# Roadmap\n\nShip the gate.", encoding="utf-8")
    monkeypatch.setattr(local.settings, "source_import_dir", tmp_path)
    graph = SimpleNamespace(
        get_entity_manager=lambda: None, process_chunks=AsyncMock(return_value=IntegrationStats())
    )
    monkeypatch.setattr(pipeline, "create_graph_integration_service", AsyncMock(return_value=graph))
    manager = ConnectionManager()
    bus = LocalEventBus()
    await bus.subscribe(local_broadcast)
    monkeypatch.setattr(pubsub, "get_pubsub", lambda: bus)
    monkeypatch.setattr(websocket, "_manager", manager)
    source = await surreal_content.create_crawl_source_record(
        None,
        name="Handbook",
        url=f"file://{tmp_path}",
        organization_id=UUID(org.id),
        source_type=SourceType.LOCAL,
        description=None,
    )
    owners = await _connect(manager, org.id)
    strangers = await _connect(manager, org.other_org)

    try:
        await crawl_jobs.crawl_source({}, str(source.id), generate_embeddings=False)
        await manager.flush()
    finally:
        await manager.shutdown()

    assert [message["event"] for message in owners] == [
        "crawl_started",
        "crawl_progress",
        "crawl_complete",
    ]
    assert {message["data"]["source_id"] for message in owners} == {str(source.id)}
    assert strangers == []
