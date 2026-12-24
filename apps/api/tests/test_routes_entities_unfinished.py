"""A create that breaks off is not a refusal: the caller keeps it and sends it again.

Runs with real auth, content and graph stores on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import Request
from websockets.exceptions import ConnectionClosedError

import sibyl.mcp_tools.context as mcp_context
from sibyl.api.routes import (
    entities as entity_routes,
    epics as epic_routes,
    memory as memory_routes,
)
from sibyl.auth.dependencies import get_current_user
from sibyl.mcp_tools.context import McpContext
from sibyl.mcp_tools.memory import _remember_mcp_memory
from sibyl.persistence.graph_runtime import get_entity_graph_runtime
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_relationships import RelationshipManager
from sibyl_core.tools.responses import AddResponse
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)


async def _signed_in_user(request: Request) -> object:
    return request.state.auth_context.user


@pytest.fixture
async def world(org: SimpleNamespace) -> SimpleNamespace:
    org.app.include_router(entity_routes.router, prefix="/api")
    org.app.include_router(epic_routes.router, prefix="/api")
    org.app.include_router(memory_routes.router, prefix="/api")
    org.app.dependency_overrides[get_current_user] = _signed_in_user
    runtime = await get_entity_graph_runtime(org.id)
    await runtime.entity_manager.create_direct(
        Entity(id=org.shared, entity_type=EntityType.PROJECT, name="Shared"),
        generate_embedding=False,
    )
    return org


async def _create(
    world: SimpleNamespace, user: str, key: str | None = None, **body: object
) -> httpx.Response:
    async with client_for(world, user) as client:
        return await client.post(
            "/api/entities",
            params={"sync": "true"},
            headers={"Idempotency-Key": key} if key else {},
            json={
                "name": "Close the pool",
                "content": "Close the pool before the loop.",
                "entity_type": "pattern",
                "defer_embeddings": True,
                "skip_conflicts": True,
                **body,
            },
        )


async def _patterns(world: SimpleNamespace) -> list[Entity]:
    runtime = await get_entity_graph_runtime(world.id)
    return await runtime.entity_manager.list_by_type(EntityType.PATTERN, limit=50)


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionClosedError(None, None),
        RuntimeError("index record already exists"),
        ValueError("duplicate frame"),
    ],
    ids=["connection", "already-exists-text", "value-error"],
)
async def test_a_create_that_breaks_off_after_the_row_is_finished_by_its_retry(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    write_edges = RelationshipManager.create_direct_bulk
    monkeypatch.setattr(RelationshipManager, "create_direct_bulk", AsyncMock(side_effect=failure))
    key = uuid4().hex
    project = {"metadata": {"project_id": world.shared}}

    broken = await _create(world, world.ada, key, **project)
    left_behind = await _patterns(world)
    monkeypatch.setattr(RelationshipManager, "create_direct_bulk", write_edges)
    retried = await _create(world, world.ada, key, **project)
    replayed = await _create(world, world.ada, key, **project)

    assert broken.status_code == 500, broken.text
    assert len(left_behind) == 1
    assert retried.status_code == 201, retried.text
    assert replayed.json() == retried.json()
    assert (
        [row.id for row in await _patterns(world)] == [left_behind[0].id] == [retried.json()["id"]]
    )
    runtime = await get_entity_graph_runtime(world.id)
    edges = await runtime.relationship_manager.get_for_entity(left_behind[0].id)
    assert world.shared in {edge.target_id for edge in edges}


async def test_a_retry_after_a_broken_create_still_projects_its_raw_memory(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with client_for(world, world.ada) as client:
        raw = await client.post(
            "/api/memory/raw",
            json={
                "raw_content": "Close the pool before the loop.",
                "title": "Close the pool",
                "memory_scope": "project",
                "scope_key": world.shared,
                "project_id": world.shared,
            },
        )
    assert raw.status_code == 200, raw.text
    remembered = {
        "metadata": {
            "project_id": world.shared,
            "memory_scope": "project",
            "scope_key": world.shared,
            "capture_mode": "remember",
            "raw_memory_id": raw.json()["id"],
        }
    }
    key = uuid4().hex
    write_edges = RelationshipManager.create_direct_bulk
    lost = AsyncMock(side_effect=ConnectionClosedError(None, None))
    monkeypatch.setattr(RelationshipManager, "create_direct_bulk", lost)

    broken = await _create(world, world.ada, key, **remembered)
    monkeypatch.setattr(RelationshipManager, "create_direct_bulk", write_edges)
    retried = await _create(world, world.ada, key, **remembered)

    assert broken.status_code == 500, broken.text
    assert retried.status_code == 201, retried.text
    assert retried.json()["metadata"]["raw_memory_id"] == raw.json()["id"]
    assert [row.id for row in await _patterns(world)] == [retried.json()["id"]]


async def test_a_refused_create_is_still_a_client_error(world: SimpleNamespace) -> None:
    epic = {"entity_type": "epic", "metadata": {"project_id": world.shared}}
    first = await _create(world, world.ada, **epic)
    taken = await _create(world, world.grace, **epic)
    homeless = await _create(world, world.ada, entity_type="task")

    assert first.status_code == 201, first.text
    assert taken.status_code == 409, taken.text
    assert taken.json()["detail"]["error"] == "constraint_violation"
    assert homeless.status_code == 400, homeless.text


async def test_a_lost_connection_is_not_a_missing_epic_or_a_taken_name(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(EntityManager, "get", AsyncMock(side_effect=ValueError("bad frame")))
    async with client_for(world, world.ada) as client:
        epic = await client.post("/api/epics/epic_1/start")
        row = {"name": "A", "content": "A", "entity_type": "pattern", "skip_conflicts": True}
        # The app under test has no handler for it; the server answers 500.
        with pytest.raises(ValueError, match="bad frame"):
            await client.post("/api/entities/bulk", json={"entities": [row]})

    assert epic.status_code == 500, epic.text


async def test_a_remember_that_breaks_off_runs_again_under_its_key(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = McpContext(org_id=world.id, user_id=world.ada, scopes=["mcp"])
    answers = [
        AddResponse(
            success=False,
            id=None,
            message="The write did not finish",
            timestamp=None,
            failure="unfinished",
        ),
        AddResponse(success=True, id="decision_1", message="Added", timestamp=None),
    ]
    add = AsyncMock(side_effect=answers)
    monkeypatch.setattr(mcp_context, "require_context", AsyncMock(return_value=ctx))
    monkeypatch.setattr("sibyl_core.tools.core.add", add)
    remember = {
        "title": "Use receipts",
        "content": "Agent writes need durable proof.",
        "kind": "decision",
        "domain": None,
        "project": world.shared,
        "tags": None,
        "related_to": None,
        "active_task": False,
        "idempotency_key": uuid4().hex,
    }

    broken = await _remember_mcp_memory(**remember)
    finished = await _remember_mcp_memory(**remember)
    replayed = await _remember_mcp_memory(**remember)

    assert (broken["success"], broken["message"]) == (False, "The write did not finish")
    assert (finished["success"], finished["id"]) == (True, "decision_1")
    assert finished["raw_memory_id"] == broken["raw_memory_id"]
    assert replayed["id"] == "decision_1"
    assert replayed["mutation_receipt"]["replayed"] is True
    assert add.await_count == 2
    saved = await world.content.execute_query(
        "SELECT uuid FROM raw_captures WHERE organization_id = $org;", org=str(UUID(world.id))
    )
    assert len(saved) == 1
