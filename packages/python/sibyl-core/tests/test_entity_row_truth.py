"""What a row says about itself is the same in a list, in a read and in its columns.

Lists and counts filter on the promoted columns while a single read shows the
attributes, so a write that touches one and not the other hides a row. The
revision is kept once, on the row, because a guarded write compares with it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.graph import (
    EntityManager,
    GraphRuntime,
    RelationshipManager,
    SurrealGraphClient,
    prepare_graph_schema,
)
from sibyl_core.tools.explore import explore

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


@pytest.mark.asyncio
async def test_a_listed_revision_is_the_one_a_guarded_update_expects(
    manager: EntityManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = GraphRuntime(
        client=manager._client,
        entity_manager=manager,
        relationship_manager=RelationshipManager(manager._client, group_id=manager._group_id),
    )
    monkeypatch.setattr(
        "sibyl_core.tools.explore.get_graph_runtime", AsyncMock(return_value=runtime)
    )
    await _write(manager, dict(PROMOTED))
    # Rows written before the copy was dropped still carry one.
    await manager._client.execute_query(
        "UPDATE entity SET attributes.revision = 1 WHERE uuid = 'task_1'"
    )
    await manager.update("task_1", {"priority": "low"})
    receipt = await manager.update("task_1", {"priority": "critical"})
    assert receipt is not None

    listed = await explore(
        mode="list",
        types=["task"],
        organization_id=manager._group_id,
        accessible_projects={"project_1"},
    )
    shown = await manager.get("task_1")

    [entry] = listed.entities
    assert entry.revision == shown.revision == receipt.revision == 3
    assert "revision" not in entry.metadata
    assert "revision" not in shown.metadata
    assert await manager.update("task_1", {"priority": "high"}, expected_revision=entry.revision)
