"""Routes for one kind of entry, asked with the ID of another.

An ID says nothing about who may read the entry behind it, so such a route has
to come to the same answer as the entry's page, and must not change what its
own kind of entry doesn't include. Ada contributes to the shared project, Vic is
in no project, and Grace wrote the entries. Runs on the embedded engine and,
with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from sibyl.api.routes import epics as epic_routes
from sibyl.mcp_tools import management
from sibyl.mcp_tools.contracts import ToolRefusedError
from sibyl_core.models.entities import Entity, EntityType
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_plain_metadata_store import add, openers, stored
from tests.test_routes_stored_values import (
    act_over_mcp,
    app as app,  # noqa: PLC0414
    call,
)
from tests.test_routes_task_notes_store import (
    store,
    stored_ids,
    world as world,  # noqa: PLC0414
)

NAME = "Quasarwombat"
TASK_ACTIONS: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
    ("PATCH", "?sync=true", {"title": "Taken over", "priority": "high"}),
    ("POST", "/start", {}),
    ("POST", "/block", {"reason": "Waiting"}),
    ("POST", "/unblock", {}),
    ("POST", "/review", {}),
    ("POST", "/complete", {}),
    ("POST", "/archive", {}),
    ("POST", "/assign", {"to": "@ada"}),
    ("POST", "/unassign", {"assignee": "@ada"}),
)
MCP_TASK_ACTIONS = {
    "update_task": {"title": "Taken over"},
    "start_task": {},
    "block_task": {"reason": "Waiting"},
    "unblock_task": {},
    "submit_review": {},
    "complete_task": {},
    "archive_task": {},
    "estimate": {},
    "suggest": {},
}


@pytest.fixture
def every_route(app: SimpleNamespace) -> SimpleNamespace:
    app.app.include_router(epic_routes.router, prefix="/api")
    return app


async def mine(app: SimpleNamespace, kind: EntityType) -> str:
    return await add(app, kind, app.grace, memory_scope="private", principal_id=app.grace)


async def only_in_its_copy(app: SimpleNamespace, row: str) -> str:
    """Store an entry's metadata the way the oldest rows hold it."""
    metadata = (await stored(app, row))["attributes"]
    await app.graph.client.execute_query(
        """
        UPDATE entity SET project_id = NONE, memory_scope = NONE, attributes = {metadata: $copy}
        WHERE uuid = $uuid;
        """,
        uuid=row,
        copy=json.dumps(metadata, default=str),
    )
    return row


async def test_project_metrics_name_a_project_and_nothing_else(app: SimpleNamespace) -> None:
    entries = {kind.value: await mine(app, kind) for kind in (EntityType.DECISION, EntityType.TASK)}
    entries["decision in the project"] = await add(app, EntityType.DECISION, app.grace)
    entries["with an old copy"] = await only_in_its_copy(app, await mine(app, EntityType.NOTE))
    for what, row in entries.items():
        for user in (app.ada, app.owen, app.vic, app.grace):
            answer = await call(app, "GET", f"/metrics/projects/{row}", user=user)
            # Viewers of the organization get no metrics at all.
            refused = 403 if user == app.vic else 404
            assert (answer.status_code, NAME in answer.text) == (refused, False), (
                what,
                answer.text,
            )


async def test_project_metrics_are_for_those_who_can_open_the_project(app: SimpleNamespace) -> None:
    await store(app, Entity(id=app.secret, entity_type=EntityType.PROJECT, name=NAME))
    for project, readers in ((app.shared, {"ada", "grace"}), (app.secret, {"grace"})):
        for name in ("ada", "vic", "grace"):
            user = getattr(app, name)
            page = await call(app, "GET", f"/entities/{project}", user=user)
            answer = await call(app, "GET", f"/metrics/projects/{project}", user=user)
            assert answer.status_code == page.status_code == (200 if name in readers else 403)
            assert (project in answer.json().get("metrics", {}).get("project_id", "")) == (
                name in readers
            )


async def test_task_routes_change_no_other_kind_of_entry(every_route: SimpleNamespace) -> None:
    app = every_route
    for kind in (EntityType.DECISION, EntityType.NOTE, EntityType.EPIC):
        row = await add(app, kind, app.grace, principal_id=app.grace)
        before = await stored(app, row)
        assert "ada" in await openers(app, row)
        for method, path, body in TASK_ACTIONS:
            answer = await call(app, method, f"/tasks/{row}{path}", json=body)
            assert answer.status_code == 404, (kind, path, answer.text)
            assert await stored(app, row) == before, (kind, path)


async def test_a_task_is_still_changed_by_whoever_contributes(every_route: SimpleNamespace) -> None:
    app = every_route
    task = await add(app, EntityType.TASK, app.grace, status="todo")
    for method, path, body in TASK_ACTIONS:
        answer = await call(app, method, f"/tasks/{task}{path}", json=body)
        assert answer.status_code == 200, (path, answer.text)


async def test_a_task_waits_only_for_tasks(every_route: SimpleNamespace) -> None:
    app = every_route
    [task, first, second] = [await add(app, EntityType.TASK, app.grace) for _ in range(3)]
    decision, epic = [
        await add(app, kind, app.grace) for kind in (EntityType.DECISION, EntityType.EPIC)
    ]
    before = await stored_ids(app)
    new = {"title": "Later", "project_id": app.shared}
    for row, statuses in ((decision, [404, 404]), (epic, [404, 404]), (first, [200, 200])):
        answers = [
            await call(app, "PATCH", f"/tasks/{task}?sync=true", json={"add_depends_on": [row]}),
            await call(app, "POST", "/tasks", json={**new, "depends_on": [second, row]}),
        ]
        assert [answer.status_code for answer in answers] == statuses, (
            row,
            [answer.text for answer in answers],
        )
        added = await stored_ids(app) - before
        assert len(added) == (row == first)
    edges = await app.graph.client.execute_query(
        "SELECT VALUE out.uuid FROM relates_to WHERE name = 'DEPENDS_ON';"
    )
    assert sorted(edges) == sorted([first, first, second])


async def test_task_actions_over_mcp_change_no_other_kind_of_entry(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    await act_over_mcp(app, monkeypatch, app.ada)
    decision = await add(app, EntityType.DECISION, app.grace, principal_id=app.grace)
    epic = await add(app, EntityType.EPIC, app.grace)
    before = [await stored(app, row) for row in (decision, epic)]
    for action, data in MCP_TASK_ACTIONS.items():
        for row in (decision, epic):
            with pytest.raises(ToolRefusedError, match="not a task"):
                await management._manage_mcp_action(action=action, entity_id=row, data=dict(data))
    with pytest.raises(ToolRefusedError, match="not a task"):
        await management._manage_mcp_action(
            action="add_note", entity_id=decision, data={"content": NAME}
        )
    assert [await stored(app, row) for row in (decision, epic)] == before

    noted = await management._manage_mcp_action(
        action="add_note", entity_id=epic, data={"content": NAME}
    )
    assert noted["success"], noted


async def test_an_epic_of_her_own_is_missing_to_everybody_else(
    every_route: SimpleNamespace,
) -> None:
    app = every_route
    epic, decision = await mine(app, EntityType.EPIC), await mine(app, EntityType.DECISION)
    before = [await stored(app, row) for row in (epic, decision)]
    for user in (app.ada, app.vic, app.owen):
        for method, path, body in (
            ("PATCH", "", {"title": "Taken over"}),
            ("POST", "/start", {}),
            ("POST", "/complete", {}),
            ("POST", "/archive", {}),
        ):
            missing, *others = [
                (await call(app, method, f"/epics/{row}{path}", user=user, json=body), row)
                for row in ("epic_that_never_was", epic, decision)
            ]
            # Vic is only a viewer, who may change nothing at all.
            assert missing[0].status_code == (403 if user == app.vic else 404)
            for answer, row in others:
                assert (answer.status_code, answer.text) == (
                    missing[0].status_code,
                    missing[0].text.replace(missing[1], row),
                )
    assert [await stored(app, row) for row in (epic, decision)] == before

    hers = await call(app, "PATCH", f"/epics/{epic}", user=app.grace, json={"priority": "high"})
    assert hers.status_code == 200, hers.text
    other = await call(app, "POST", f"/epics/{decision}/start", user=app.grace, json={})
    assert other.status_code == 400, other.text
