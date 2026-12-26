"""Who is shown an entry whose readers stand only in an old copy of its metadata.

Rows from before Sibyl 1.3 can hold their metadata as text inside it and nowhere
else. The page of such an entry reads that text, so every other read has to come
to the same answer. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from mcp.server.mcpserver import MCPServer

from sibyl.api.routes import context as context_routes, synthesis as synthesis_routes
from sibyl.mcp_tools import retrieval
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import (
    act_over_mcp,
    app as app,  # noqa: PLC0414
    call,
)
from tests.test_routes_task_notes_store import (
    store,
    world as world,  # noqa: PLC0414
)

# Ada contributes to the shared project, and Vic is in no project. Neither may
# see an entry for Grace, who is in both projects.
READERS = {"ada": {"everyone"}, "vic": set(), "grace": {"everyone", "grace"}}


def audiences(app: SimpleNamespace) -> dict[str, tuple[str, dict[str, Any]]]:
    """Who an entry is for, and the metadata that says so."""
    private = {"memory_scope": "private", "principal_id": app.grace}
    return {
        "in the project": ("everyone", {"project_id": app.shared}),
        "private": ("grace", private),
        "private in the project": ("grace", {**private, "project_id": app.shared}),
        "in another project": ("grace", {"project_id": app.secret}),
        "memory of another project": (
            "grace",
            {"memory_scope": "project", "scope_key": app.secret, "project_id": app.secret},
        ),
    }


@pytest.fixture(params=["text", "object", "text beside a project column"])
async def old_entries(request: pytest.FixtureRequest, app: SimpleNamespace) -> dict[str, str]:
    """One entry for each audience, stored like the oldest rows, by who may see it."""
    for routes in (context_routes, synthesis_routes):
        app.app.include_router(routes.router, prefix="/api")
    app.hub = await store(
        app,
        Entity(
            id=f"topic_{uuid4().hex[:12]}",
            entity_type=EntityType.TOPIC,
            name="Marsupials",
            created_by=app.ada,
            metadata={"project_id": app.shared},
        ),
    )
    rows = {}
    for what, (reader, metadata) in audiences(app).items():
        row = await store(
            app,
            Entity(
                id=f"decision_{uuid4().hex[:12]}",
                entity_type=EntityType.DECISION,
                name=f"Quasarwombat {what}",
                content=f"Quasarwombat {what}.",
                created_by=app.grace,
                metadata=metadata,
            ),
        )
        await app.graph.relationship_manager.create(
            Relationship(
                id=uuid4().hex,
                source_id=app.hub,
                target_id=row,
                relationship_type=RelationshipType.RELATED_TO,
                metadata={"fact": f"Quasarwombat {what}"},
            )
        )
        await app.graph.client.execute_query(
            """
            UPDATE entity SET memory_scope = NONE, project_id = $project,
                attributes = {metadata: $copy}
            WHERE uuid = $uuid;
            """,
            uuid=row,
            copy=metadata if request.param == "object" else json.dumps(metadata),
            project=metadata.get("project_id") if "column" in request.param else None,
        )
        rows[row] = reader
    return rows


def named_wrongly(rows: dict[str, str], reader: str, answers: dict[str, str]) -> dict[str, Any]:
    """The answers that name another entry than those for this reader, or miss one."""
    wanted = {row for row, who in rows.items() if who in READERS[reader]}
    wrong = {}
    for read, answer in answers.items():
        named = {row for row in rows if row in answer}
        # A plan takes only the best few of its sources.
        if named - wanted or (wanted - named and "plan" not in read):
            wrong[read] = sorted(named ^ wanted)
    return wrong


@pytest.mark.parametrize("reader", READERS)
async def test_an_old_entry_is_named_to_those_who_can_open_it(
    app: SimpleNamespace, old_entries: dict[str, str], reader: str
) -> None:
    user = getattr(app, reader)
    answers = {"page": ""}
    for row in old_entries:
        page = await call(app, "GET", f"/entities/{row}", user=user)
        answers["page"] += page.text if page.status_code == 200 else ""
    for method, path, request in (
        ("GET", "/resolve/decision", {}),
        ("GET", "/resolve/d", {"params": {"entity_type": "decision"}}),
        ("POST", "/search/temporal", {"json": {"mode": "history", "entity_id": app.hub}}),
        ("POST", "/search/temporal", {"json": {"mode": "timeline", "entity_id": app.hub}}),
        ("POST", "/context/pack", {"json": {"goal": "Quasarwombat"}}),
        ("POST", "/search", {"json": {"query": "Quasarwombat"}}),
        ("POST", "/search/expand", {"json": {"entity_ids": [app.hub]}}),
        ("POST", "/synthesis/plan", {"json": {"goal": "Quasarwombat"}}),
    ):
        answer = await call(app, method, path, user=user, **request)
        answers[f"{path} {request}"] = answer.text
        assert answer.status_code == 200, (path, answer.text)
    assert named_wrongly(old_entries, reader, answers) == {}


@pytest.mark.parametrize("reader", READERS)
async def test_an_old_entry_is_named_over_mcp_to_those_who_can_open_it(
    app: SimpleNamespace,
    old_entries: dict[str, str],
    reader: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await act_over_mcp(app, monkeypatch, getattr(app, reader))
    tools = MCPServer("test")
    retrieval.register_retrieval_tools(tools)
    answers = {}
    for tool, arguments in (
        ("context", {"goal": "Quasarwombat", "all_projects": True}),
        ("search", {"query": "Quasarwombat", "all_projects": True}),
        ("explore", {"mode": "list", "types": ["decision"]}),
        ("explore", {"mode": "related", "entity_id": app.hub}),
    ):
        answers[f"{tool} {arguments}"] = str(await tools.call_tool(tool, arguments))
    assert named_wrongly(old_entries, reader, answers) == {}


async def test_a_project_is_named_only_to_those_who_can_open_it(app: SimpleNamespace) -> None:
    """A project's own ID says who may read it, on either end of an edge."""
    await store(app, Entity(id=app.secret, entity_type=EntityType.PROJECT, name="Quasarwombat"))
    # Its kind is a column, and older rows don't repeat it among their metadata.
    await app.graph.client.execute_query(
        "UPDATE entity SET attributes = {} WHERE uuid = $uuid;", uuid=app.secret
    )
    await app.graph.relationship_manager.create(
        Relationship(
            id=uuid4().hex,
            source_id=app.shared,
            target_id=app.secret,
            relationship_type=RelationshipType.RELATED_TO,
            metadata={"fact": "Quasarwombat"},
        )
    )
    for reader in READERS:
        user = getattr(app, reader)
        page = await call(app, "GET", f"/entities/{app.secret}", user=user)
        assert (page.status_code == 200) == (reader == "grace"), page.text
        for method, path, request in (
            ("GET", "/resolve/project", {}),
            ("POST", "/search/temporal", {"json": {"mode": "history", "entity_id": app.shared}}),
            ("POST", "/search/temporal", {"json": {"mode": "history", "entity_id": app.secret}}),
        ):
            answer = await call(app, method, path, user=user, **request)
            assert (answer.status_code, "Quasarwombat" in answer.text) == (
                200,
                reader == "grace",
            ), (reader, path, answer.text)


@pytest.mark.parametrize("form", ["text", "object"])
async def test_an_old_link_is_found_by_those_who_may_read_it(
    app: SimpleNamespace, form: str
) -> None:
    """Between entries that everybody in the project can open, the link itself is private."""
    app.app.include_router(context_routes.router, prefix="/api")
    for number, (reader, metadata) in enumerate(audiences(app).values()):
        ends = [
            await store(
                app,
                Entity(
                    id=f"decision_{uuid4().hex[:12]}",
                    entity_type=EntityType.DECISION,
                    name="Marsupials",
                    created_by=app.ada,
                    metadata={"project_id": app.shared},
                ),
            )
            for _ in range(2)
        ]
        link = uuid4().hex
        await app.graph.relationship_manager.create(
            Relationship(
                id=link,
                source_id=ends[0],
                target_id=ends[1],
                relationship_type=RelationshipType.RELATED_TO,
                metadata={"fact": f"Quasarwombat{number}"},
            )
        )
        await app.graph.client.execute_query(
            "UPDATE relates_to SET attributes = {metadata: $copy} WHERE uuid = $uuid;",
            uuid=link,
            copy=metadata if form == "object" else json.dumps(metadata),
        )
        for name, theirs in READERS.items():
            answer = await call(
                app,
                "POST",
                "/context/pack",
                user=getattr(app, name),
                json={"goal": f"Quasarwombat{number}"},
            )
            assert answer.status_code == 200, answer.text
            assert (link in answer.text) == (reader in theirs), (metadata, name, answer.text)


@pytest.mark.parametrize("column", [False, True])
async def test_a_note_on_an_old_task_is_for_the_readers_of_its_project(
    app: SimpleNamespace, column: bool
) -> None:
    task = await store(
        app,
        Entity(
            id=f"task_{uuid4().hex[:12]}",
            entity_type=EntityType.TASK,
            name="Fix the packet loss",
            created_by=app.grace,
        ),
    )
    await app.graph.client.execute_query(
        """
        UPDATE entity SET project_id = $project, attributes = {metadata: $copy}
        WHERE uuid = $uuid;
        """,
        uuid=task,
        project=app.shared if column else None,
        copy=json.dumps({"project_id": app.shared, "status": "todo"}),
    )

    async def readers(row: str) -> set[str]:
        return {
            reader
            for reader in READERS
            if (await call(app, "GET", f"/entities/{row}", user=getattr(app, reader))).status_code
            == 200
        }

    noted = await call(app, "POST", f"/tasks/{task}/notes", json={"content": "Quasarwombat"})
    assert noted.status_code == 200, noted.text
    note = noted.json()["id"]
    assert await readers(note) == await readers(task) == {"ada", "grace"}

    # Grace is in both projects, and takes the task along to the one without Ada.
    moved = await call(
        app,
        "PATCH",
        f"/entities/{task}",
        user=app.grace,
        json={"metadata": {"project_id": app.secret}},
    )
    assert moved.status_code == 200, moved.text
    assert await readers(note) == await readers(task) == {"grace"}
