"""Citing a memory tells the caller nothing about one they may not read.

Runs with real auth, content and graph stores on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import Request

import sibyl.mcp_tools.context as mcp_context
from sibyl.api.routes import (
    context as context_routes,
    memory as memory_routes,
    tasks as task_routes,
)
from sibyl.auth.api_key_common import api_key_memory_scope_key
from sibyl.auth.dependencies import get_current_user
from sibyl.mcp_tools.context import McpContext
from sibyl.mcp_tools.management import _manage_mcp_action
from sibyl.mcp_tools.memory import _reflect_mcp_memory
from sibyl.persistence.graph_runtime import get_entity_graph_runtime
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.surreal_content import get_raw_memory, remember_raw_memory
from sibyl_core.tools import usage_citation
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)

READABLE = ("decision_open", "raw_memory:mine")
HIDDEN = ("decision_secret", "decision_private", "decision_team", "raw_memory:theirs")
MISSING = ("decision_missing", "raw_memory:missing")


async def _signed_in_user(request: Request) -> object:
    return request.state.auth_context.user


@pytest.fixture
async def world(org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    for routes in (context_routes, memory_routes, task_routes):
        org.app.include_router(routes.router, prefix="/api")
    org.app.dependency_overrides[get_current_user] = _signed_in_user
    monkeypatch.setattr(
        usage_citation, "get_shared_surreal_content_client", AsyncMock(return_value=org.content)
    )
    runtime = await get_entity_graph_runtime(org.id)
    rows = {
        org.shared: (EntityType.PROJECT, {}),
        org.secret: (EntityType.PROJECT, {}),
        "task_1": (EntityType.TASK, {"project_id": org.shared, "status": "doing"}),
        "decision_open": (EntityType.DECISION, {"project_id": org.shared}),
        "decision_secret": (EntityType.DECISION, {"project_id": org.secret}),
        "decision_private": (
            EntityType.DECISION,
            {"memory_scope": "private", "principal_id": org.grace, "scope_key": org.grace},
        ),
        "decision_team": (EntityType.DECISION, {"memory_scope": "team", "scope_key": "team_1"}),
    }
    for entity_id, (kind, metadata) in rows.items():
        await runtime.entity_manager.create_direct(
            Entity(id=entity_id, entity_type=kind, name=entity_id, metadata=metadata),
            generate_embedding=False,
        )
    org.raw = {}
    for name, owner in (("mine", org.ada), ("theirs", org.grace)):
        memory = await remember_raw_memory(
            organization_id=org.id,
            principal_id=owner,
            source_id=name,
            raw_content=f"{name}: the queue was full.",
            title=name,
        )
        org.raw[name] = memory.id
    org.raw["missing"] = str(uuid4())
    return org


def _ids(world: SimpleNamespace, names: tuple[str, ...]) -> list[str]:
    return [
        f"raw_memory:{world.raw[name.removeprefix('raw_memory:')]}"
        if name.startswith("raw_memory:")
        else name
        for name in names
    ]


async def _citations(world: SimpleNamespace, name: str) -> int:
    if name.startswith("raw_memory:"):
        memory = await get_raw_memory(
            organization_id=world.id, memory_id=world.raw[name.removeprefix("raw_memory:")]
        )
        assert memory is not None
        return int(memory.metadata.get("citation_count") or 0)
    runtime = await get_entity_graph_runtime(world.id)
    row = await runtime.entity_manager.get(name)
    return int(row.metadata.get("citation_count") or 0)


async def _cite(
    world: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    surface: str,
    cited: list[str],
    **context: Any,
) -> dict[str, Any]:
    """The usage receipt Ada gets for these ids on one surface."""
    ctx = McpContext(org_id=world.id, user_id=world.ada, scopes=["mcp"], **context)
    monkeypatch.setattr(mcp_context, "require_context", AsyncMock(return_value=ctx))
    if surface == "mcp reflect":
        payload = await _reflect_mcp_memory(content="Decided: drain the queue.", cited_ids=cited)
        return payload["citation_usage"]
    if surface == "mcp complete_task":
        payload = await _manage_mcp_action(
            action="complete_task", entity_id="task_1", data={"cited_ids": cited}
        )
        return payload["data"]["citation_usage"]
    path, body = {
        "cite": ("/memory/cite", {}),
        "reflect": ("/context/reflect", {"content": "Decided: drain the queue."}),
        "complete": ("/tasks/task_1/complete", {}),
    }[surface]
    async with client_for(world, world.ada) as client:
        answer = await client.post(f"/api{path}", json={**body, "cited_ids": cited})
    assert answer.status_code == 200, answer.text
    payload = answer.json()
    if surface == "complete":
        return payload["data"]["citation_usage"]
    return payload["usage" if surface == "cite" else "citation_usage"]


@pytest.mark.parametrize(
    "surface", ["cite", "reflect", "complete", "mcp reflect", "mcp complete_task"]
)
async def test_a_cited_row_the_caller_cannot_read_looks_missing_and_is_not_counted(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    usage = await _cite(world, monkeypatch, surface, _ids(world, (*READABLE, *HIDDEN, *MISSING)))

    assert usage["stamped_count"] == len(READABLE)
    assert usage["exclusions"] == [
        {"cited_id": cited, "reason": "stamp_target_missing"}
        for cited in _ids(world, (*HIDDEN, *MISSING))
    ]
    assert [await _citations(world, name) for name in READABLE] == [1, 1]
    assert [await _citations(world, name) for name in HIDDEN] == [0, 0, 0, 0]


async def test_what_a_caller_may_cite_follows_their_teams_and_their_key(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    cited = _ids(world, ("decision_team", "raw_memory:mine"))

    usage = await _cite(
        world,
        monkeypatch,
        "mcp complete_task",
        cited,
        accessible_teams=frozenset({"team_1"}),
        api_key_memory_scope_keys=[
            api_key_memory_scope_key("project", world.shared),
            api_key_memory_scope_key("team", "team_1"),
        ],
    )

    assert usage["stamped_count"] == 1
    assert [exclusion["cited_id"] for exclusion in usage["exclusions"]] == cited[1:]
