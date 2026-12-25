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
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from sibyl.api.app import create_api_app
from sibyl.api.routes import (
    activity as activity_routes,
    graph as graph_routes,
    memory_raw as memory_routes,
    metrics as metrics_routes,
    resolve as resolve_routes,
    session as session_routes,
)
from sibyl.mcp_tools import context as mcp_context, management, memory as mcp_memory
from sibyl_core.errors import WriteRefusedError
from sibyl_core.models.entities import Entity, EntityType
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_task_notes_store import (
    store,
    stored_ids,
    world as world,  # noqa: PLC0414
)

LONG = "Quasarwombat " + "x" * 240
# Metadata that statements compare, group by or change the case of, with values
# of every other type.
COMPARED = ("status", "priority", "tags", "assignees", "epic_id", "due_date", "completed_at")
NO_TEXT = (5, True, ["done"], {"a": 1})
COLUMNS = {"status", "priority", "tags", "epic_id", "project_id"}


@pytest.fixture
async def app(world: SimpleNamespace) -> SimpleNamespace:
    for routes in (
        graph_routes,
        session_routes,
        activity_routes,
        metrics_routes,
        resolve_routes,
        memory_routes,
    ):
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


async def act_over_mcp(app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, user: str) -> None:
    async def caller(**_: object) -> mcp_context.McpContext:
        authority = await mcp_context._resolve_principal_authority(
            user_id=user, org_id=app.id, scopes=None
        )
        return mcp_context.McpContext(
            org_id=app.id,
            user_id=user,
            org_role=authority.org_role.value,
            accessible_teams=authority.accessible_teams,
            accessible_delegations=authority.accessible_delegations,
            authority=authority,
        )

    monkeypatch.setattr(mcp_context, "require_context", caller)


async def act_as_ada_over_mcp(app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    await act_over_mcp(app, monkeypatch, app.ada)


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


async def store_with(app: SimpleNamespace, kind: str, **metadata: object) -> str:
    """Store a row whose metadata only a restore or an import could have written."""
    row = await work_item(app, EntityType(kind))
    for field, value in metadata.items():
        # A column of the same name would be read in place of the value.
        column = f", {field} = NONE" if field in COLUMNS else ""
        await app.graph.client.execute_query(
            f"UPDATE entity SET attributes.{field} = $value{column} WHERE uuid = $uuid;",  # noqa: S608
            uuid=row,
            value=value,
        )
    return row


def lists(app: SimpleNamespace, kind: str) -> list[tuple[str, str, dict[str, Any]]]:
    """The reads that show every row of a project, the way the web app and agents ask."""
    explored = {"mode": "list", "types": [kind], "project": app.shared, "limit": 100}
    return [
        ("GET", "/entities", {"params": {"page_size": 100}}),
        ("GET", "/entities", {"params": {"entity_type": kind, "page_size": 100}}),
        ("POST", "/search/explore", {"json": explored}),
        ("GET", "/graph/full", {}),
        ("GET", "/graph/map", {}),
        ("GET", "/activity/team", {}),
    ]


def other_reads(app: SimpleNamespace, kind: str) -> list[tuple[str, str, dict[str, Any]]]:
    listed = {"entity_type": kind, "include_summary": True}
    return [
        ("GET", "/entities", {"params": {**listed, "search": "fix the packet loss"}}),
        ("GET", "/entities", {"params": {**listed, "status": "done"}}),
        ("GET", f"/entities/{app.shared}", {"params": {"include_summary": True}}),
        ("POST", "/search", {"json": {"query": "fix the packet loss"}}),
        ("GET", "/session/bundle", {"params": {"project_ids": app.shared}}),
        ("GET", "/metrics", {}),
        ("GET", f"/metrics/projects/{app.shared}", {}),
        ("GET", f"/resolve/{kind}_", {}),
    ]


@pytest.mark.parametrize("kind", ["task", "epic", "decision"])
async def test_no_type_of_value_in_a_compared_field_breaks_a_read(
    app: SimpleNamespace, kind: str
) -> None:
    rows = [
        await store_with(app, kind, **{field: value}) for field in COMPARED for value in NO_TEXT
    ]

    for method, path, request in lists(app, kind):
        answer = await call(app, method, path, **request)
        assert answer.status_code == 200, (path, request, answer.text)
        assert [row for row in rows if row not in answer.text] == [], (path, request)
    for method, path, request in other_reads(app, kind):
        answer = await call(app, method, path, **request)
        assert answer.status_code == 200, (path, request, answer.text)
    for row in rows:
        assert (await call(app, "GET", f"/entities/{row}")).status_code == 200
    # When this statement fails, the page is slow but still answers.
    assert await metrics_routes._load_surreal_task_rollups(app.id) is not None


async def test_a_row_whose_project_is_no_text_is_shown_to_nobody(app: SimpleNamespace) -> None:
    """Read as no project, it would be open to its writer, who may not be in the real one."""
    for kind in ("decision", "task"):
        fine = await work_item(app, EntityType(kind))
        rows = [
            await store_with(app, kind, project_id=value)
            for value in ([], {}, False, 0, 5, [app.shared], {"id": app.shared})
        ]
        for user in (app.ada, app.owen):
            for row in rows:
                hers = {"json": {"name": "Hers now"}}
                for method, request in (("GET", {}), ("PATCH", hers), ("DELETE", {})):
                    answer = await call(app, method, f"/entities/{row}", user=user, **request)
                    assert answer.status_code == 404, (method, row, answer.text)
            for method, path, request in (*lists(app, kind), *other_reads(app, kind)):
                answer = await call(app, method, path, user=user, **request)
                assert answer.status_code == 200, (path, request, answer.text)
                assert [row for row in rows if row in answer.text] == [], (path, request)
        assert (await call(app, "GET", f"/entities/{fine}")).status_code == 200


async def test_a_row_whose_old_metadata_cannot_be_read_does_not_look_open(
    app: SimpleNamespace,
) -> None:
    """The text in the row still names who could read it, and nothing else does.

    Ada wrote the rows, and would read them if they named nobody.
    """
    odd = r'"odd": "\ud83d"}'
    private = f'{{"memory_scope": "private", "principal_id": "{app.ada}", {odd}'
    for kind in ("decision", "task"):
        rows = [
            await store_with(app, kind, metadata=private),
            await store_with(app, kind, metadata=private, project_id=None),
            await store_with(
                app, kind, metadata=f'{{"project_id": "{app.other}", {odd}', project_id=None
            ),
        ]
        for user in (app.ada, app.owen):
            for row in rows:
                hers = {"json": {"name": "Hers now"}}
                for method, request in (("GET", {}), ("PATCH", hers), ("DELETE", {})):
                    answer = await call(app, method, f"/entities/{row}", user=user, **request)
                    assert answer.status_code == 404, (method, row, answer.text)
            for method, path, request in (*lists(app, kind), *other_reads(app, kind)):
                answer = await call(app, method, path, user=user, **request)
                assert answer.status_code == 200, (path, request, answer.text)
                assert [row for row in rows if row in answer.text] == [], (path, request)


@pytest.mark.parametrize("size", [50_000, 50_001])
async def test_content_has_its_limit_when_it_is_added_and_when_it_is_edited(
    app: SimpleNamespace, size: int
) -> None:
    row = await work_item(app, EntityType.DECISION)
    body = {"content": "x" * size}
    new = {"name": "Full", "entity_type": "decision", **body}
    project = {"metadata": {"project_id": app.shared}}
    answers = [
        await call(app, "PATCH", f"/entities/{row}", json=body),
        await call(app, "POST", "/entities", json={**new, **project}),
    ]
    assert [answer.status_code < 300 for answer in answers] == [size == 50_000] * 2, [
        answer.text[:300] for answer in answers
    ]


@pytest.mark.parametrize("project", [[], {}, 0, 5, ["project"]])
async def test_no_write_takes_a_project_that_is_no_text(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, project: object
) -> None:
    await act_as_ada_over_mcp(app, monkeypatch)
    row = await work_item(app, EntityType.DECISION)
    before = await stored_ids(app)
    odd = {"name": "Odd", "content": "Quasarwombat", "metadata": {"project_id": project}}
    fine = {"name": "Fine", "content": "Quasarwombat"}
    for method, path, body in (
        ("POST", "/entities?sync=true", odd),
        ("POST", "/entities/bulk", {"entities": [fine, odd]}),
        ("PATCH", f"/entities/{row}", {"metadata": odd["metadata"]}),
        ("POST", "/memory/raw", {"raw_content": "Quasarwombat", "metadata": odd["metadata"]}),
    ):
        answer = await call(app, method, path, json=body)
        assert (answer.status_code, "metadata.project_id must be text" in answer.text) == (
            422,
            True,
        ), (path, answer.text)

    tools = MCPServer("test")
    mcp_memory.register_memory_tools(tools)
    said = {"title": "Odd", "content": "Quasarwombat", "metadata": odd["metadata"]}
    said["project"] = app.shared
    added = await tools.call_tool("add", said)
    assert "metadata.project_id must be text" in str(added)
    with pytest.raises(ToolError, match=r"metadata\.project_id must be text"):
        await tools.call_tool("remember", said)

    assert await stored_ids(app) == before
    captures = await app.content.execute_query("SELECT uuid FROM raw_captures;")
    assert captures == []
    assert (await call(app, "GET", f"/entities/{row}")).json()["metadata"]["project_id"] == (
        app.shared
    )


async def test_an_entry_with_an_empty_project_has_none(app: SimpleNamespace) -> None:
    created = await call(
        app,
        "POST",
        "/entities?sync=true",
        json={"name": "No project", "content": "Quasarwombat", "metadata": {"project_id": ""}},
    )
    assert created.status_code == 201, created.text
    path = f"/entities/{created.json()['id']}"
    assert (await call(app, "GET", path)).status_code == 200
    renamed = await call(app, "PATCH", path, json={"name": "Still none"})
    assert renamed.status_code == 200, renamed.text
    assert (await call(app, "DELETE", path)).status_code == 204


async def test_no_request_gives_a_task_a_title_over_the_limit(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    await act_as_ada_over_mcp(app, monkeypatch)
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
