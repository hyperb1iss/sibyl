"""What a browser is told when something changes.

An event reaches every connection of the organization, so the words of a memory
or a task may not be in it, whoever announced the change. The jobs run for real
on the embedded engine, and on a live server with SIBYL_LIVE_SURREAL_TESTS=1.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sibyl.api import pubsub, websocket as websocket_module
from sibyl.api.event_types import EVENT_FIELDS, WSEvent
from sibyl.api.websocket import ConnectionManager, broadcast_event, local_broadcast
from sibyl.coordination._local.events import LocalEventBus
from sibyl.jobs import entities as entity_jobs, pending, queue as job_queue
from sibyl_core.models.entities import Episode
from sibyl_core.models.tasks import Task, TaskStatus
from tests.test_jobs_entities import _policy_payload
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)

SECRET = "Acquisition target is Initech"


class OpenPage:
    """A colleague's connection: what the bus carries and what the page receives."""

    def __init__(self) -> None:
        self.manager = ConnectionManager()
        self.bus = LocalEventBus()
        self.published: list[dict[str, Any]] = []
        self._received: list[dict[str, Any]] = []

    async def open(self, org_id: str) -> None:
        async def record(event: str, data: dict[str, Any], _org_id: str | None) -> None:
            self.published.append({"event": event, "data": data})

        await self.bus.subscribe(record)
        await self.bus.subscribe(local_broadcast)
        socket = MagicMock(accept=AsyncMock(), close=AsyncMock())
        socket.send_json = AsyncMock(side_effect=self._received.append)
        await self.manager.connect(socket, org_id=org_id)

    async def received(self) -> list[dict[str, Any]]:
        await self.manager.flush()
        return [{"event": m["event"], "data": m["data"]} for m in self._received]


@pytest.fixture
async def page(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[OpenPage]:
    page = OpenPage()
    monkeypatch.setattr(pubsub, "get_pubsub", lambda: page.bus)
    monkeypatch.setattr(websocket_module, "get_manager", lambda: page.manager)
    monkeypatch.setattr(websocket_module, "_pubsub_enabled", True)
    monkeypatch.setattr(entity_jobs, "log_memory_audit_event", AsyncMock())
    monkeypatch.setattr(pending, "clear_pending", AsyncMock())
    monkeypatch.setattr(pending, "process_pending_operations", AsyncMock(return_value=[]))
    monkeypatch.setattr(job_queue, "enqueue_entity_embedding_backfill", AsyncMock(return_value="j"))
    yield page
    await page.manager.shutdown()


async def test_a_private_memory_written_by_a_job_is_announced_without_its_name(
    org: SimpleNamespace, page: OpenPage
) -> None:
    await page.open(org.id)
    memory = Episode(
        id="episode_private",
        name=SECRET,
        content=f"{SECRET}, the board voted 5-2",
        metadata={"memory_scope": "private", "principal_id": org.ada},
    )

    await entity_jobs.create_entity(
        {}, memory.model_dump(mode="json"), "episode", org.id, generate_embeddings=False
    )

    created = {"event": "entity_created", "data": {"id": memory.id, "entity_type": "episode"}}
    assert created in await page.received()
    assert SECRET not in str(await page.received())
    assert SECRET not in str(page.published)


async def test_a_task_changed_by_a_job_is_announced_by_field_names_only(
    org: SimpleNamespace, page: OpenPage
) -> None:
    await page.open(org.id)
    task = Task(
        id="task_private",
        title=SECRET,
        description=SECRET,
        project_id=org.shared,
        status=TaskStatus.DONE,
        learnings=SECRET,
    )
    stored = task.model_dump(mode="json")
    policy = _policy_payload(org.shared, org.id)
    await entity_jobs.create_entity({}, stored, "task", org.id, generate_embeddings=False)

    await entity_jobs.update_task(
        {}, task.id, {"learnings": SECRET, "blocker_reason": SECRET}, org.id
    )
    await entity_jobs.create_learning_episode({}, stored, org.id, policy_context=policy)
    await entity_jobs.create_learning_procedure({}, stored, org.id, policy_context=policy)

    received = await page.received()
    assert {
        "event": "entity_updated",
        "data": {
            "id": task.id,
            "entity_type": "task",
            "action": "update_task",
            "fields": ["learnings", "blocker_reason"],
        },
    } in received
    announced = [m["data"].get("entity_type") for m in received if m["event"] == "entity_created"]
    assert announced == ["task", "episode", "procedure"]
    assert SECRET not in str(received)
    assert SECRET not in str(page.published)


@pytest.mark.parametrize("over_the_bus", [True, False])
@pytest.mark.parametrize("event", list(WSEvent))
async def test_no_event_carries_prose_whoever_sends_it(
    event: WSEvent, over_the_bus: bool, page: OpenPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    await page.open("org-1")
    prose = ("name", "title", "description", "content", "summary", "metadata", "learnings")
    leaks = dict.fromkeys((*prose, "blocker", "reason", "source_name", "archive_path"), SECRET)
    monkeypatch.setattr(websocket_module, "_pubsub_enabled", over_the_bus)

    await broadcast_event(event, {"id": "row", **leaks}, org_id="org-1")

    (message,) = await page.received()
    assert SECRET not in str(message)
    assert set(message["data"]) <= EVENT_FIELDS[event]
