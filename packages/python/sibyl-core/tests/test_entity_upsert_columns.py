"""A rewrite moves a promoted column exactly when it moves the attribute.

Lists and counts filter on the columns while a single read shows the
attributes, so a write that touches one and not the other hides a row.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import uuid4

import pytest

from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.graph import EntityManager, SurrealGraphClient, prepare_graph_schema

PROMOTED = {
    "project_id": "project_1",
    "epic_id": "epic_1",
    "parent_task_id": "epic_1",
    "task_id": "task_0",
    "status": "doing",
    "priority": "high",
    "complexity": "simple",
    "feature": "checkout",
    "tags": ["billing"],
}


@pytest.fixture
async def manager() -> AsyncIterator[EntityManager]:
    group_id = str(uuid4())
    client = SurrealGraphClient(group_id=group_id, url="memory://")
    await client.connect()
    try:
        await prepare_graph_schema(client)
        yield EntityManager(client, group_id=group_id)
    finally:
        await client.close()


async def _write(manager: EntityManager, metadata: dict[str, object]) -> None:
    await manager.create_direct(
        Entity(
            id="task_1",
            entity_type=EntityType.TASK,
            name="Retry the payment",
            metadata=metadata,
        ),
        generate_embedding=False,
    )


async def _columns(manager: EntityManager) -> dict[str, object]:
    rows = await manager._client.execute_query(
        f"SELECT {', '.join(PROMOTED)} FROM entity WHERE uuid = 'task_1'"
    )
    return {key: rows[0].get(key) for key in PROMOTED}


@pytest.mark.asyncio
async def test_a_rewrite_that_leaves_a_key_out_keeps_its_column(manager: EntityManager) -> None:
    await _write(manager, dict(PROMOTED))

    await _write(manager, {"reviewed": True})

    stored = await manager.get("task_1")
    assert {key: stored.metadata.get(key) for key in PROMOTED} == PROMOTED
    assert await _columns(manager) == PROMOTED
    listed = await manager.list_by_type(EntityType.TASK, project_id="project_1", status="doing")
    assert [entity.id for entity in listed] == ["task_1"]


@pytest.mark.asyncio
async def test_a_rewrite_that_names_none_clears_the_column(manager: EntityManager) -> None:
    await _write(manager, dict(PROMOTED))

    await _write(manager, dict.fromkeys(PROMOTED))

    stored = await manager.get("task_1")
    assert not any(stored.metadata.get(key) for key in PROMOTED)
    assert not any((await _columns(manager)).values())
