"""One stored value that is out of bounds must not fail the lists it is in.

A task's title has a limit, and much of a row is free-form metadata. The tests
store what the limit forbids or what no field expects, beside a row that is
fine, and ask for both the way people do. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import httpx
import pytest

from sibyl.api.app import create_api_app
from sibyl.api.routes import (
    activity as activity_routes,
    graph as graph_routes,
    session as session_routes,
)
from sibyl.mcp_tools import context as mcp_context, management
from sibyl_core.errors import WriteRefusedError
from sibyl_core.models.entities import Entity, EntityType
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_task_notes_store import store, world as world  # noqa: PLC0414

LONG = "Quasarwombat " + "x" * 240


@pytest.fixture
async def app(world: SimpleNamespace) -> SimpleNamespace:
    for routes in (graph_routes, session_routes, activity_routes):
        world.app.include_router(routes.router, prefix="/api")
    world.app.exception_handlers[WriteRefusedError] = create_api_app().exception_handlers[
        WriteRefusedError
    ]
    return world


async def call(
    app: SimpleNamespace, method: str, path: str, user: str | None = None, **request: Any
) -> httpx.Response:
    async with client_for(app, user or app.ada) as client:
        return await client.request(method, f"/api{path}", **request)


async def work_item(app: SimpleNamespace, kind: EntityType) -> str:
    return await store(
        app,
        Entity(
            id=f"{kind.value}_{uuid4().hex[:12]}",
            entity_type=kind,
            name="Fix the packet loss",
            created_by=app.ada,
            metadata={"project_id": app.shared},
        ),
    )


async def spoil(app: SimpleNamespace, entity_id: str, change: str) -> None:
    """Put a value on a stored row that no writer would put there today."""
    await app.graph.client.execute_query(
        f"UPDATE entity SET {change} WHERE uuid = $uuid;",  # noqa: S608
        uuid=entity_id,
        long=LONG,
        body="Quasarwombat words. " * 3500,
        unclosed="[" * 5000,
        deep='{"deep": ' + "[" * 300 + "]" * 300 + "}",
    )


async def assert_shown_everywhere(app: SimpleNamespace, kind: str, *entity_ids: str) -> None:
    listed = {"entity_type": kind}
    explored = {"mode": "list", "types": [kind], "project": app.shared}
    for method, path, request in (
        *(("GET", f"/entities/{entity_id}", {}) for entity_id in entity_ids),
        ("GET", "/activity/team", {}),
        ("GET", "/entities", {}),
        ("GET", "/entities", {"params": listed}),
        ("GET", "/entities", {"params": {**listed, "search": "fix the packet loss"}}),
        ("POST", "/search/explore", {"json": explored}),
        ("POST", "/search", {"json": {"query": "fix the packet loss"}}),
        ("GET", "/graph/nodes", {}),
        ("GET", "/graph/full", {}),
    ):
        answer = await call(app, method, path, **request)
        assert answer.status_code == 200, (path, request, answer.text)
        wanted = [path.rsplit("/", 1)[1]] if path.startswith("/entities/") else entity_ids
        assert [i for i in wanted if i not in answer.text] == [], (path, request)


@pytest.mark.parametrize("column", ["name", "attributes.title"])
async def test_a_stored_title_over_the_limit_breaks_nothing(
    app: SimpleNamespace, column: str
) -> None:
    fine, long = [await work_item(app, EntityType.TASK) for _ in range(2)]
    await spoil(app, long, f"{column} = $long")

    await assert_shown_everywhere(app, "task", fine, long)

    # It can still be worked on, moved with its title sent back, renamed and deleted.
    for task in (fine, long):
        started = await call(app, "POST", f"/tasks/{task}/start")
        assert started.status_code == 200, started.text
    bundle = await call(app, "GET", "/session/bundle", params={"project_id": app.shared})
    assert (fine in bundle.text, long in bundle.text) == (True, True)
    page = await call(app, "GET", f"/entities/{app.shared}", params={"include_summary": True})
    assert (fine in page.text, long in page.text) == (True, True)
    returned = {"title": LONG, "project_id": app.other}
    moved = await call(app, "PATCH", f"/entities/{long}", json={"metadata": returned})
    assert moved.status_code == 200, moved.text
    assert moved.json()["metadata"]["project_id"] == app.other

    renamed = await call(app, "PATCH", f"/tasks/{long}?sync=true", json={"title": "Shorter"})
    assert renamed.status_code == 200, renamed.text
    assert (await call(app, "GET", f"/entities/{long}")).json()["name"] == "Shorter"
    deleted = await call(app, "DELETE", f"/entities/{long}", user=app.owen)
    assert deleted.status_code == 204, deleted.text


@pytest.mark.parametrize(
    ("kind", "change"),
    [
        ("epic", "name = $long, attributes.title = $long"),
        ("procedure", "attributes.steps = [{description: 'no title'}, {order: 1, title: 'Go'}]"),
        ("procedure", "attributes.steps = 5"),
        ("task", "attributes.task_order = math::inf"),
        ("task", "attributes.tags = 7"),
        ("task", "attributes.assignees = 'bob', attributes.due_date = 'soon'"),
        ("task", "status = 'someday', attributes.status = 'someday'"),
        ("decision", "attributes.tags = 'one'"),
        ("decision", "attributes.languages = 'py', attributes.category = 5"),
        ("decision", "content = $body"),
        ("decision", "attributes.metadata = $unclosed"),
        ("task", "attributes.metadata = $deep"),
    ],
)
async def test_a_stored_value_that_no_field_expects_breaks_nothing(
    app: SimpleNamespace, kind: str, change: str
) -> None:
    fine, odd = [await work_item(app, EntityType(kind)) for _ in range(2)]
    await spoil(app, odd, change)

    await assert_shown_everywhere(app, kind, fine, odd)
    edited = await call(app, "PATCH", f"/entities/{odd}", json={"metadata": {"feature": "queues"}})
    assert edited.status_code == 200, edited.text


async def test_no_request_gives_a_task_a_title_over_the_limit(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def ada(**_: object) -> mcp_context.McpContext:
        authority = await mcp_context._resolve_principal_authority(
            user_id=app.ada, org_id=app.id, scopes=None
        )
        return mcp_context.McpContext(org_id=app.id, user_id=app.ada, authority=authority)

    monkeypatch.setattr(mcp_context, "require_context", ada)
    task = await work_item(app, EntityType.TASK)
    refused = [
        await call(app, "PATCH", f"/tasks/{task}", json={"title": LONG}),
        await call(app, "PATCH", f"/entities/{task}", json={"name": LONG}),
        await call(app, "PATCH", f"/entities/{task}", json={"metadata": {"title": LONG}}),
    ]
    for answer in refused:
        assert answer.status_code in (400, 422), answer.text
        assert "200 characters" in answer.text
    result = await management._manage_mcp_action(
        action="update_task", entity_id=task, data={"title": LONG}
    )
    assert (result["success"], "200 characters" in result["message"]) == (False, True)

    stored = await app.graph.entity_manager.get(task)
    assert stored.name == stored.title == "Fix the packet loss"
