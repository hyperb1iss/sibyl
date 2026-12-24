"""What a task may be tied to: an epic of its own project, and tasks its author can read.

Both are settled before the task is written, so a refusal leaves nothing
behind. Runs with real auth, content and graph stores on the embedded engine
and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import Request

from sibyl.api.routes import tasks as task_routes
from sibyl.auth.dependencies import get_current_user
from sibyl.persistence.graph_runtime import get_task_graph_runtime
from sibyl_core.models.entities import Entity, EntityType
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)


async def _signed_in_user(request: Request) -> object:
    return request.state.auth_context.user


async def _store(world: SimpleNamespace, kind: EntityType, project: str, **fields: str) -> str:
    entity_id = fields.pop("id", None) or f"{kind.value}_{uuid4().hex[:12]}"
    runtime = await get_task_graph_runtime(world.id)
    return await runtime.entity_manager.create_direct(
        Entity(
            id=entity_id,
            entity_type=kind,
            name=entity_id,
            metadata={"project_id": project, "status": "todo", **fields},
        ),
        generate_embedding=False,
    )


async def _tasks(world: SimpleNamespace) -> dict[str, dict[str, object]]:
    runtime = await get_task_graph_runtime(world.id)
    rows = await runtime.entity_manager.list_by_type(EntityType.TASK, limit=50)
    return {row.id: {"revision": row.revision, **row.metadata} for row in rows}


@pytest.fixture
async def world(org: SimpleNamespace) -> SimpleNamespace:
    org.app.include_router(task_routes.router, prefix="/api")
    org.app.dependency_overrides[get_current_user] = _signed_in_user
    for project in (org.shared, org.other, org.secret):
        await _store(org, EntityType.PROJECT, project, id=project)
    org.task = await _store(org, EntityType.TASK, org.shared)
    org.hidden_task = await _store(org, EntityType.TASK, org.secret)
    org.epic = await _store(org, EntityType.EPIC, org.shared)
    org.other_epic = await _store(org, EntityType.EPIC, org.other)
    return org


async def test_a_dependency_that_is_missing_or_hidden_creates_no_task(
    world: SimpleNamespace,
) -> None:
    before = await _tasks(world)
    body = {"title": "Retry the payment", "project_id": world.shared}
    async with client_for(world, world.ada) as client:
        missing = await client.post(
            "/api/tasks", json=body | {"depends_on": [world.task, "task_missing"]}
        )
        hidden = await client.post("/api/tasks", json=body | {"depends_on": [world.hidden_task]})
        after_refusals = await _tasks(world)
        created = await client.post("/api/tasks", json=body | {"depends_on": [world.task]})

    assert missing.status_code == 404, missing.text
    assert "task_missing" in missing.text
    assert hidden.status_code in {403, 404}, hidden.text
    assert after_refusals == before
    assert created.status_code == 200, created.text


@pytest.mark.parametrize("sync", ["true", "false"])
async def test_a_dependency_that_is_missing_leaves_an_updated_task_alone(
    world: SimpleNamespace, sync: str
) -> None:
    before = await _tasks(world)
    async with client_for(world, world.ada) as client:
        refused = await client.patch(
            f"/api/tasks/{world.task}",
            params={"sync": sync},
            json={"priority": "high", "add_depends_on": ["task_missing"]},
        )

    assert refused.status_code == 404, refused.text
    assert await _tasks(world) == before


async def test_a_task_cannot_join_an_epic_of_another_project(world: SimpleNamespace) -> None:
    before = await _tasks(world)
    body = {"title": "Retry the payment", "project_id": world.shared}
    async with client_for(world, world.ada) as client:
        created = await client.post("/api/tasks", json=body | {"epic_id": world.other_epic})
        moved = await client.patch(
            f"/api/tasks/{world.task}", params={"sync": "true"}, json={"epic_id": world.other_epic}
        )
        queued = await client.patch(f"/api/tasks/{world.task}", json={"epic_id": world.other_epic})
        after_refusals = await _tasks(world)
        joined = await client.patch(
            f"/api/tasks/{world.task}", params={"sync": "true"}, json={"epic_id": world.epic}
        )

    for refused in (created, moved, queued):
        assert refused.status_code == 400, refused.text
        assert "belongs to another project" in refused.text
    assert after_refusals == before
    assert joined.status_code == 200, joined.text
