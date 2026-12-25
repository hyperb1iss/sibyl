"""Every way to read an entry answers like opening it by its ID.

Who may read an entry depends on its scope, on its project, on whether it was
hidden, and on the capture that it was made from. One test holds every read to
the same answer, so that a read that forgets one of them fails here, and a second
one fails when a route or a tool is new and the first doesn't ask it. Runs on
the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from sibyl.api.app import create_api_app
from sibyl.api.routes import (
    context as context_routes,
    rag as rag_routes,
    synthesis as synthesis_routes,
)
from sibyl.jobs import entities as entity_jobs, queue
from sibyl.mcp_tools.registration import register_tools
from sibyl.server import create_mcp_server
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.tools import conflicts
from sibyl_core.tools.manage import ANALYSIS_ACTIONS
from tests.test_event_payloads import OpenPage, page as page  # noqa: PLC0414
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_private_rows_store import join_team
from tests.test_routes_stored_values import (
    act_over_mcp,
    app as app,  # noqa: PLC0414
    call,
)
from tests.test_routes_taken_titles_store import delegate_to
from tests.test_routes_task_notes_store import store, world as world  # noqa: PLC0414
from tests.test_scope_backfill_store import capture

# Ada and Grace share a project, and Grace has one more and a team. All three
# are in another team and have a delegation. Vic is in no project.
READERS = ("ada", "grace", "vic")
ALL = frozenset(READERS)
NOBODY: frozenset[str] = frozenset()
# Who opens an entry that Ada wrote, by what it was made from and by its audience.
# Both have to let a reader in. Every read is compared with opening the entry, so
# without these two a mistake in the rule that they share would go unseen.
SOURCES = {
    "nothing": ALL,
    "Ada's private capture": {"ada"},
    "Grace's private capture": {"grace"},
    "a capture of the shared project": {"ada", "grace"},
    "a capture of Grace's project": {"grace"},
    "a deleted capture": NOBODY,
    "an archived capture": NOBODY,
    "a hidden capture": NOBODY,
    "a missing capture": NOBODY,
}
AUDIENCES = {
    "no scope": {"ada"},
    "private": {"ada"},
    "private to Grace": {"grace"},
    "private in the project": {"grace"},
    "with an empty project": {"ada"},
    "in the project": {"ada", "grace"},
    "memory of the project": {"ada", "grace"},
    "in Grace's project": {"grace"},
    "for a team": {"grace"},
    "for a team, in Grace's project": {"grace"},
    "delegated, in Grace's project": {"grace"},
    "for everybody": ALL,
    "for everybody, but hidden": NOBODY,
    "for everybody in the project": {"ada", "grace"},
    "shared": NOBODY,
    "an unknown scope": NOBODY,
    "a damaged copy with a scope": NOBODY,
    "a damaged copy with a project": NOBODY,
    "a damaged copy with a person": {"ada"},
    "a copy with an empty scope": NOBODY,
    "a copy with an empty project": {"ada"},
    "an empty copy": {"ada"},
}
# Rows that one neighbour links to, as many as a related read has room for.
NEIGHBOURS_OF_ONE = 5
# Reads whose answers name no entry, whoever asks, and more of them for a kind.
NAMELESS = {
    "GET /graph/debug",
    "GET /graph/stats",
    "GET /metrics",
    "GET /metrics/projects",
}
ABOUT_TASKS = {
    "MCP manage detect_cycles",
    "MCP manage estimate",
    "MCP manage prioritize",
}
ABOUT_KNOWLEDGE = {
    "GET /synthesis/handbook",
    "MCP manage suggest",
    "MCP synthesis_draft",
    "MCP synthesis_plan",
    "MCP synthesis_verify",
    "POST /synthesis/draft",
    "POST /synthesis/plan",
}


# Areas whose answers are about something else than entries.
OTHER_AREAS = {
    "admin",
    "ai-settings",
    "archive-imports",
    "artifacts",
    "auth",
    "backups",
    "bots",
    "continuity",
    "ingestion",
    "invitations",
    "jobs",
    "logs",
    "net",
    "org-invitations",
    "org-members",
    "orgs",
    "project-members",
    "project-settings",
    "settings",
    "setup",
    "sources",
    "teams",
    "telemetry",
    "users",
}
# These answer about an entry that `test_every_named_entry_store.py` asks for.
NAMED_OR_WRITTEN = "the entries that the caller named or wrote"
# What the other areas answer without naming an entry that the caller didn't.
NO_ENTRIES = {
    "server state": {"GET /", "GET /health", "GET /health/ready"},
    "captures, which have a rule of their own": {
        "GET /entities/captures",
        "GET /entities/captures/{capture_id}",
        "PATCH /entities/captures/{capture_id}",
        "GET /memory/agent-memories",
        "GET /memory/audit",
        "GET /memory/source-imports/{import_id}",
        "GET /memory/spaces",
        "GET /memory/spaces/{space_id}",
        "PATCH /memory/spaces/{space_id}",
        "POST /memory/eval/assignments",
        "POST /memory/eval/candidates/{candidate_id}/validate",
        "POST /memory/eval/experiments/{experiment_id}/attempts/{attempt_id}/admit",
        "POST /memory/eval/experiments/{experiment_id}/consolidate",
        "POST /memory/experience",
        "POST /memory/inspect/{source_id}/corrections",
        "POST /memory/inspect/{source_id}/corrections/preview",
        "POST /memory/promote",
        "POST /memory/promote/preview",
        "POST /memory/raw",
        "POST /memory/raw/recall",
        "POST /memory/reflection/promote",
        "POST /memory/reflection/promote/preview",
        "POST /memory/reflection/review/auto",
        "POST /memory/reflection/review/drain",
        "POST /memory/share",
        "POST /memory/share/preview",
        "POST /memory/spaces",
        "POST /memory/spaces/{space_id}/members",
        "POST /memory/spaces/{space_id}/members/preview",
        "POST /context/reflect",
    },
    "pages of documents": {
        "GET /rag/pages/by-url",
        "GET /rag/pages/{document_id}",
        "GET /rag/sources/{source_id}/pages",
        "PATCH /rag/pages/{document_id}",
        "POST /rag/code-examples",
        "POST /rag/hybrid-search",
        "POST /rag/search",
    },
    "names and counts of projects": {"GET /metrics/projects-summary"},
    NAMED_OR_WRITTEN: {
        "DELETE /entities/{entity_id}",
        "GET /entities/{entity_id}/deletable",
        "PATCH /entities/{entity_id}",
        "POST /entities",
        "POST /entities/bulk",
        "POST /entities/bulk/requeue-background-jobs",
        "POST /entities/{entity_id}/links",
        "PATCH /epics/{epic_id}",
        "POST /epics/{epic_id}/archive",
        "POST /epics/{epic_id}/complete",
        "POST /epics/{epic_id}/start",
        "POST /memory/cite",
        "PATCH /tasks/{task_id}",
        "POST /tasks",
        "POST /tasks/{task_id}/archive",
        "POST /tasks/{task_id}/assign",
        "POST /tasks/{task_id}/block",
        "POST /tasks/{task_id}/complete",
        "POST /tasks/{task_id}/notes",
        "POST /tasks/{task_id}/review",
        "POST /tasks/{task_id}/start",
        "POST /tasks/{task_id}/unassign",
        "POST /tasks/{task_id}/unblock",
    },
}
# What answers of the other areas say about an entry: the ID of a team's own, and
# the word that a message was posted with.
ELSEWHERE = {
    "graph_entity_id": "teams",
    "thread": "net",
}
# Routes that the schema leaves out: its own pages, the server's log, and the
# live updates, which `test_a_live_update_names_no_entry` is about.
HIDDEN_ROUTES = {"/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc", "/ws", "/logs/stream"}
# What the server has over MCP besides tools: two answers with counts by kind,
# and the pages that sign somebody in.
RESOURCES = {"sibyl://health", "sibyl://stats"}
SIGN_IN = {"/_oauth/login", "/_oauth/org"}
# Tools that answer with what the caller wrote, and the server's log.
OTHER_TOOLS = {"add", "remember", "reflect", "logs"}


@pytest.fixture
async def read(app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    document = AsyncMock(return_value=SimpleNamespace(title="Quasarwombat"))
    monkeypatch.setattr(rag_routes, "get_crawled_document_for_org", document)

    async def close_matches(**asked: Any) -> list[tuple[Entity, float]]:
        # The entries of a document's page are those with a score of 0.1 or
        # more, which the ranks of a search never add up to.
        found = await app.graph.entity_manager.search(**asked)
        return [(entity, 0.5) for entity, _score in found]

    searched = SimpleNamespace(entity_manager=SimpleNamespace(search=close_matches))
    monkeypatch.setattr(rag_routes, "get_entity_graph_runtime", AsyncMock(return_value=searched))
    for routes in (context_routes, synthesis_routes, rag_routes):
        app.app.include_router(routes.router, prefix="/api")
    app.team = await join_team(app, app.grace)
    app.everybodys_team = await join_team(app, app.ada, app.grace, app.vic)
    app.delegation = await delegate_to(app, app.ada, app.grace, app.vic)
    return app


async def source(app: SimpleNamespace, name: str) -> str | None:
    if name == "nothing":
        return None
    if name == "a missing capture":
        return "raw_memory:lost"
    person, scope, key = {
        "Grace's private capture": (app.grace, "private", None),
        "a capture of the shared project": (app.ada, "project", app.shared),
        "a capture of Grace's project": (app.grace, "project", app.secret),
    }.get(name, (app.ada, "private", None))
    memory = await capture(app, person, scope, key)
    if name == "a deleted capture":
        await app.content.execute_query(
            "UPDATE raw_captures SET deleted_at = time::now() WHERE uuid = $uuid;", uuid=memory
        )
    if name == "an archived capture":
        await app.content.execute_query(
            "UPDATE raw_captures SET metadata.lifecycle_state = 'archived', "
            "metadata.review_state = 'archived' WHERE uuid = $uuid;",
            uuid=memory,
        )
    if name == "a hidden capture":
        await app.content.execute_query(
            "UPDATE raw_captures SET metadata.excluded_from_recall = true WHERE uuid = $uuid;",
            uuid=memory,
        )
    return memory


def audiences(app: SimpleNamespace) -> dict[str, dict[str, Any]]:
    private = {"memory_scope": "private"}
    return {
        "no scope": {},
        "private": {**private, "principal_id": app.ada},
        "private to Grace": {**private, "principal_id": app.grace},
        "private in the project": {
            **private,
            "principal_id": app.grace,
            "project_id": app.shared,
        },
        "with an empty project": {"project_id": ""},
        "in the project": {"project_id": app.shared},
        "memory of the project": {
            "memory_scope": "project",
            "scope_key": app.shared,
            "project_id": app.shared,
        },
        "in Grace's project": {"project_id": app.secret},
        "for a team": {"memory_scope": "team", "scope_key": app.team},
        "for a team, in Grace's project": {
            "memory_scope": "team",
            "scope_key": app.everybodys_team,
            "project_id": app.secret,
        },
        "delegated, in Grace's project": {
            "memory_scope": "delegated",
            "scope_key": app.delegation,
            "project_id": app.secret,
        },
        "for everybody": {"memory_scope": "organization"},
        "for everybody, but hidden": {
            "memory_scope": "organization",
            "excluded_from_recall": True,
        },
        "for everybody in the project": {
            "memory_scope": "organization",
            "project_id": app.shared,
        },
        "shared": {"memory_scope": "shared"},
        "an unknown scope": {"memory_scope": "everyone"},
    }


def old_copies(app: SimpleNamespace, made_from: dict[str, Any]) -> dict[str, str]:
    """What the oldest rows have as text in place of their metadata."""
    copies = {
        f"{name}, in the old copy": json.dumps({**audience, **made_from})
        for name, audience in audiences(app).items()
        if audience
    }
    for name, fields in {
        "scope": {"memory_scope": "private", "principal_id": app.grace},
        "project": {"project_id": app.secret},
        "person": {"principal_id": app.grace},
    }.items():
        copies[f"a damaged copy with a {name}"] = json.dumps(fields)[:-1] + r', "odd": "\ud83d"}'
    return {
        **copies,
        "a copy with an empty scope": json.dumps({"memory_scope": "", **made_from}),
        "a copy with an empty project": json.dumps({"project_id": "", **made_from}),
        "an empty copy": "",
    }


async def add(app: SimpleNamespace, kind: EntityType, name: str, **fields: Any) -> str:
    row = Entity(
        id=f"{kind.value}_{uuid4().hex[:12]}",
        entity_type=kind,
        name=name,
        **{"content": name, "created_by": app.ada, **fields},
    )
    return await store(app, row)


async def link(app: SimpleNamespace, source: str, target: str, kind: RelationshipType) -> None:
    await app.graph.relationship_manager.create(
        Relationship(
            id=uuid4().hex,
            source_id=source,
            target_id=target,
            relationship_type=kind,
            metadata={"fact": f"What {source} is to {target}"},
        )
    )


async def fill(
    app: SimpleNamespace,
    kind: EntityType,
    made_from: dict[str, Any],
    status: str = "doing",
    copies: bool = True,
) -> dict[str, str]:
    """One entry for each audience, by its ID, with a word that only its text has.

    Every entry has a neighbour that everybody may open, and there is a task with
    words of its text. A task is in an epic that everybody may open, too, and in
    a circle with a task of the project.
    """
    everybody = {"memory_scope": "organization"}
    the_team = {"memory_scope": "team", "scope_key": app.everybodys_team}
    app.names, app.neighbours, app.alike = {}, [], []
    app.epic = await add(app, EntityType.EPIC, "Marsupials", metadata=everybody)
    circle = await add(app, EntityType.TASK, "Circle", metadata={"project_id": app.shared})
    entries = [
        *((name, {**audience, **made_from}, None) for name, audience in audiences(app).items()),
        *(
            (name, {}, copy)
            for name, copy in (old_copies(app, made_from) if copies else {}).items()
        ),
    ]
    rows: dict[str, str] = {}
    for number, (name, metadata, copy) in enumerate(entries):
        if number % NEIGHBOURS_OF_ONE == 0:
            group = len(app.neighbours)
            app.neighbours.append(
                await add(app, EntityType.PATTERN, f"Marsupial{group}", metadata=everybody)
            )
            app.alike.append(
                await add(app, EntityType.TASK, f"Quasarwombat group{group}", metadata=the_team)
            )
        word = f"zq{number:03d}{uuid4().hex[:6]}zq"
        row = await add(
            app,
            kind,
            f"Quasarwombat {word}",
            description=f"Quasarwombat {word}",
            content=f"Quasarwombat {word} group{group} {name}",
            metadata={"status": status, "actual_hours": 2, "epic_id": app.epic, **metadata},
        )
        await app.graph.relationship_manager.create(
            Relationship(
                id=uuid4().hex,
                source_id=app.neighbours[-1],
                target_id=row,
                relationship_type=RelationshipType.RELATED_TO,
                metadata={"fact": f"Its neighbour {word}"},
            )
        )
        if kind is EntityType.TASK:
            await link(app, circle, row, RelationshipType.DEPENDS_ON)
            await link(app, row, circle, RelationshipType.DEPENDS_ON)
        if copy is not None:
            await app.graph.client.execute_query(
                "UPDATE entity SET memory_scope = NONE, project_id = NONE, "
                "attributes = {metadata: $copy} WHERE uuid = $uuid;",
                uuid=row,
                copy=copy,
            )
        rows[row] = word
        app.names[row] = name
    return rows


async def pages(app: SimpleNamespace, user: str, rows: dict[str, str]) -> str:
    found = ""
    for row in rows:
        answer = await call(app, "GET", f"/entities/{row}", user=user)
        assert answer.status_code in {200, 403, 404}, answer.text
        found += answer.text if answer.status_code == 200 else ""
    return found


def requests(
    app: SimpleNamespace, kind: str, rows: dict[str, str]
) -> list[tuple[str, str, dict[str, Any]]]:
    """Every read over REST that names entries, but for opening them."""
    words = {"query": "Quasarwombat", "limit": 50}
    goal = {"goal": "Quasarwombat"}
    listed = {"page_size": 200}
    related = {"related_limit": NEIGHBOURS_OF_ONE}
    session = {"query": "Quasarwombat", "task_limit": 20, "memory_limit": 20}
    by_neighbour = [
        request
        for number, neighbour in enumerate(app.neighbours)
        for request in (
            ("GET", f"/entities/{neighbour}", {"params": related}),
            ("POST", "/search/expand", {"json": {"entity_ids": [neighbour]}}),
            ("POST", "/search/explore", {"json": {"mode": "related", "entity_id": neighbour}}),
            ("POST", "/search/temporal", {"json": {"mode": "timeline", "entity_id": neighbour}}),
            ("POST", "/search/temporal", {"json": {"mode": "history", "entity_id": neighbour}}),
            ("POST", "/graph/subgraph", {"json": {"entity_id": neighbour}}),
            (
                "POST",
                "/context/pack",
                {"json": {"goal": f"Marsupial{number}", "include_related": True, **related}},
            ),
        )
    ]
    by_capture = [
        ("GET", f"/memory/{read}/{memory}", {})
        for memory in app.captures
        for read in ("inspect", "blame")
    ]
    return [
        ("GET", "/entities", {"params": listed}),
        ("GET", "/entities", {"params": {**listed, "entity_type": kind}}),
        ("GET", "/entities", {"params": {**listed, "search": "quasarwombat"}}),
        ("POST", "/search/explore", {"json": {"mode": "list", "types": [kind], "limit": 200}}),
        ("POST", "/search", {"json": words}),
        ("POST", "/search", {"json": {**words, "use_enhanced": False}}),
        ("POST", "/search", {"json": {**words, "types": [kind]}}),
        ("POST", "/search", {"json": {**words, "project": app.shared}}),
        ("POST", "/context/pack", {"json": {**goal, "limit": 50}}),
        ("POST", "/context/pack", {"json": {**goal, "project": app.shared}}),
        ("POST", "/synthesis/plan", {"json": goal}),
        ("POST", "/synthesis/draft", {"json": goal}),
        ("GET", "/synthesis/handbook", {"params": {"project": app.shared}}),
        ("GET", "/graph/nodes", {}),
        ("GET", "/graph/edges", {}),
        ("GET", "/graph/full", {}),
        ("GET", "/graph/map", {}),
        ("GET", "/graph/stats", {}),
        ("GET", "/graph/debug", {}),
        ("GET", "/activity/team", {}),
        ("GET", "/session/bundle", {"params": session}),
        ("GET", "/session/bundle", {"params": {**session, "project_ids": app.shared}}),
        ("GET", "/metrics", {}),
        ("GET", f"/metrics/projects/{app.shared}", {}),
        ("GET", f"/entities/{app.shared}", {"params": {"include_summary": True}}),
        ("GET", f"/entities/{app.epic}", {"params": {"include_summary": True}}),
        ("GET", f"/resolve/{kind}_", {"params": {"limit": 50}}),
        ("GET", f"/rag/pages/{uuid4()}/entities", {}),
        *by_neighbour,
        *by_capture,
        *(("POST", "/search/slice", {"json": {"entity_id": row}}) for row in rows),
        *(("GET", f"/tasks/{row}/notes", {}) for row in rows if kind == "task"),
    ]


def tool_calls(
    app: SimpleNamespace, kind: str, rows: dict[str, str]
) -> list[tuple[str, dict[str, Any]]]:
    everywhere = {"all_projects": True}
    words = {"query": "Quasarwombat", "limit": 50}
    goal = {"goal": "Quasarwombat"}
    return [
        ("search", {**words, **everywhere}),
        ("search", {**words, "project": app.shared}),
        ("context", {**goal, "layer": "deep_search", "limit": 50, **everywhere}),
        ("context", {**goal, "project": app.shared}),
        ("explore", {"mode": "list", "types": [kind], "limit": 200}),
        ("synthesis_plan", goal),
        ("synthesis_draft", goal),
        ("synthesis_verify", goal),
        ("manage", {"action": "prioritize", "entity_id": app.shared}),
        ("manage", {"action": "detect_cycles", "entity_id": app.shared}),
        *(
            call_
            for neighbour in app.neighbours
            for call_ in (
                ("explore", {"mode": "related", "entity_id": neighbour}),
                ("expand_neighbors", {"entity_ids": [neighbour]}),
            )
        ),
        *(
            ("manage", {"action": action, "entity_id": task})
            for task in app.alike
            for action in ("suggest", "estimate")
        ),
        *(("fetch_slice", {"entity_id": row}) for row in rows),
    ]


def complete(where: str, asked: dict[str, Any]) -> bool:
    """Whether a read has room for every entry, so that a missing one is hidden wrongly."""
    if "project" in asked or "entity_id" in asked:
        return False
    return where in {
        "GET /entities",
        "GET /graph/full",
        "GET /graph/nodes",
        "MCP explore",
        "MCP search",
        "POST /search",
        "POST /search/explore",
    }


async def warned_about(app: SimpleNamespace, user: str) -> str:
    """The entries that a new one would be called a duplicate of."""
    projects = {app.shared} if user != app.vic else set()
    return str(
        await conflicts.find_similar_entities(
            "Quasarwombat",
            "",
            app.id,
            limit=50,
            min_score=0.0,
            principal_id=user,
            accessible_projects=projects | ({app.secret} if user == app.grace else set()),
            allowed_memory_scope_keys=None,
        )
    )


@pytest.mark.parametrize(
    ("kind", "made_from", "status"),
    [
        *((EntityType.RULE, made_from, "active") for made_from in SOURCES),
        (EntityType.TASK, "Ada's private capture", "doing"),
        (EntityType.TASK, "nothing", "done"),
        (EntityType.TASK, "Ada's private capture", "done"),
    ],
)
async def test_every_read_agrees_with_opening_the_entry(
    read: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    kind: EntityType,
    made_from: str,
    status: str,
) -> None:
    memory = await source(read, made_from)
    read.captures = [memory] if memory else []
    # What an old copy says is read the same way whatever the entry was made from.
    copies = made_from in {"nothing", "Ada's private capture"}
    rows = await fill(read, kind, {"raw_memory_id": memory} if memory else {}, status, copies)
    tools = MCPServer("test")
    register_tools(tools)
    wrong: dict[str, set[str]] = defaultdict(set)
    named_nothing: set[str] = set()
    named_something: set[str] = set()

    for reader in READERS:
        user = getattr(read, reader)
        text = await pages(read, user, rows)
        opened = {row for row, word in rows.items() if word in text}
        for row, name in read.names.items():
            readers = AUDIENCES[name.removesuffix(", in the old copy")] & SOURCES[made_from]
            if (row in opened) is not (reader in readers):
                wrong["opening an entry"].add(f"{name}, by {reader}: {row in opened}")
        await act_over_mcp(read, monkeypatch, user)
        answers = [("a duplicate's warning", {}, await warned_about(read, user))]
        for method, path, request in requests(read, kind.value, rows):
            answer = await call(read, method, path, user=user, **request)
            assert answer.status_code in {200, 403, 404}, (path, request, answer.text)
            asked = request.get("json") or request.get("params") or {}
            answers.append((f"{method} {path}", asked, answer.text))
            if path == f"/entities/{read.epic}" and kind is EntityType.TASK:
                counted = answer.json()["metadata"]["total_tasks"]
                if counted != len(opened):
                    wrong["the epic's page counts"].add(
                        f"{counted} tasks, not {len(opened)}, for {reader}"
                    )
        for tool, asked in tool_calls(read, kind.value, rows):
            try:
                answered = str(await tools.call_tool(tool, asked))
            except Exception as refused:
                answered = str(refused)
            where = f"MCP {tool} {asked.get('action', '')}".strip()
            answers.append((where, asked, answered))
        for where, asked, answered in answers:
            named = {
                row
                for row, word in rows.items()
                if word in answered or (row in answered and row not in str((where, asked)))
            }
            (named_something if named else named_nothing).add(
                re.sub(r"(/[a-z]+)/[^/]*[_-].*", r"\1", where)
            )
            asked_about = f"{where} {sorted(asked)}"
            for row in named - opened:
                wrong[f"{asked_about} shows"].add(f"{read.names[row]} to {reader}")
            for row in opened - named if complete(where, asked) else ():
                wrong[f"{asked_about} hides"].add(f"{read.names[row]} from {reader}")

    assert not wrong, "\n".join(f"{where}: {sorted(what)}" for where, what in wrong.items())
    if made_from == "nothing":
        other_kind = ABOUT_KNOWLEDGE if kind is EntityType.TASK else ABOUT_TASKS
        # A session starts with tasks that are open, and these are done and have no notes.
        of_a_task = {"GET /session/bundle", "GET /tasks"} if kind is EntityType.TASK else set()
        assert named_nothing - named_something == NAMELESS | other_kind | of_a_task


def fields_of(schema: Any, models: dict[str, Any], seen: tuple[str, ...] = ()) -> Iterator[str]:
    """The names of a model's fields, the ones of the models in it included."""
    if isinstance(schema, list):
        for part in schema:
            yield from fields_of(part, models, seen)
    if not isinstance(schema, dict):
        return
    if (name := str(schema.get("$ref", "")).rpartition("/")[2]) and name not in seen:
        yield from fields_of(models[name], models, (*seen, name))
    for key in ("anyOf", "allOf", "oneOf", "items"):
        yield from fields_of(schema.get(key), models, seen)
    for name, part in schema.get("properties", {}).items():
        yield name
        yield from fields_of(part, models, seen)


def every_path(routes: Iterable[Any]) -> Iterator[str]:
    """The paths of all routes, also of those that the schema leaves out."""
    for route in routes:
        if inner := getattr(route, "effective_route_contexts", None):
            yield from every_path(inner())
        else:
            yield route.path or route.starlette_route.path


def template(paths: Iterable[str], path: str) -> str:
    """The route of a request, a fixed one before one with an ID in its place."""
    return next(
        known
        for known in sorted(paths, key=lambda known: known.count("{"))
        if re.fullmatch(re.sub(r"\{\w+\}", "[^/]+", known), path) is not None
    )


async def test_every_route_and_tool_is_asked_or_names_no_entry() -> None:
    """A read that is new belongs in `requests` or `tool_calls`, or in the lists above."""
    asked = SimpleNamespace(
        shared="project", epic="epic", neighbours=["pattern"], alike=["task"], captures=["memory"]
    )
    rows = {"row": "word"}
    paths = create_api_app().openapi()["paths"]
    areas = {
        f"{method.upper()} {path}": operation.get("tags", [""])[0]
        for path, operations in paths.items()
        for method, operation in operations.items()
    }
    covered = {
        f"{method} {template(paths, path)}"
        for method, path, _ in requests(asked, EntityType.TASK, rows)
    }
    elsewhere = {operation for operation, area in areas.items() if area in OTHER_AREAS}
    without = set().union(*NO_ENTRIES.values())
    assert set(areas) - covered - elsewhere - without == set()
    assert without <= set(areas)
    assert not covered & without

    tools = MCPServer("test")
    register_tools(tools)
    calls = tool_calls(asked, EntityType.TASK, rows)
    assert {tool.name for tool in await tools.list_tools()} == OTHER_TOOLS | {
        name for name, _ in calls
    }
    assert {call_["action"] for _, call_ in calls if "action" in call_} == ANALYSIS_ACTIONS


async def test_nothing_else_answers_about_an_entry() -> None:
    """What the lists of routes, areas and tools can't see."""
    app = create_api_app()
    schema = app.openapi()
    models = schema["components"]["schemas"]
    about_an_entry = re.compile(r"(.*_)?(entity|task|epic)_ids?|related.*|thread|parent|depends_on")
    found: set[tuple[str, str]] = set()
    for operations in schema["paths"].values():
        for operation in operations.values():
            area = operation.get("tags", [""])[0]
            if area not in OTHER_AREAS:
                continue
            for answer in operation["responses"].values():
                for body in answer.get("content", {}).values():
                    names = fields_of(body.get("schema"), models)
                    found |= {(name, area) for name in names if about_an_entry.fullmatch(name)}
    assert found == set(ELSEWHERE.items())

    shown = set(schema["paths"])
    routes = {path.replace(":path}", "}") for path in every_path(app.routes)}
    assert routes - shown == HIDDEN_ROUTES

    server = create_mcp_server()
    assert {str(resource.uri) for resource in await server.list_resources()} == RESOURCES
    assert not await server.list_resource_templates()
    assert not await server.list_prompts()
    assert {route.path for route in server._custom_starlette_routes} == SIGN_IN
    tools = MCPServer("test")
    register_tools(tools)
    offered = {tool.name for tool in await server.list_tools()}
    assert offered == {tool.name for tool in await tools.list_tools()}


def counted(answer: Any, epic: str) -> set[int]:
    """How many tasks an answer says that the epic has."""
    parts = answer.values() if isinstance(answer, dict) else answer
    found = set().union(*(counted(part, epic) for part in parts if isinstance(part, dict | list)))
    if isinstance(answer, dict) and answer.get("id", answer.get("entity_id")) == epic:
        fields = {**answer, **(answer.get("metadata") or {})}
        found |= {fields["total_tasks"]} if "total_tasks" in fields else set()
    return found


@pytest.mark.parametrize("made_from", ["nothing", "Ada's private capture"])
async def test_an_epic_has_as_many_tasks_as_its_reader_can_open(
    read: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, made_from: str
) -> None:
    """Its page, every list with it and its project's page count the same tasks."""
    memory = await source(read, made_from)
    read.captures = [memory] if memory else []
    made = {"raw_memory_id": memory} if memory else {}
    rows = await fill(read, EntityType.TASK, made, copies=False)
    await read.graph.entity_manager.update(read.epic, {"project_id": read.shared})
    await read.graph.entity_manager.write_bookkeeping(read.epic, {"total_tasks": len(rows)})
    tools = MCPServer("test")
    register_tools(tools)
    lists = [{"mode": "list", "types": types} for types in (["epic"], ["epic", "project"])]
    lists.append({**lists[0], "project": read.shared})
    named, words = {"entity_id": read.epic}, {"query": "Marsupials", "limit": 50}
    page = f"/entities/{read.epic}"

    said: dict[str, dict[str, set[int]]] = defaultdict(dict)
    for reader in ("ada", "grace"):
        user = getattr(read, reader)
        await act_over_mcp(read, monkeypatch, user)
        text = await pages(read, user, rows)
        opened = sum(word in text for word in rows.values())
        assert opened < len(rows)
        asked = [
            *requests(read, "epic", rows),
            *(("POST", "/search/explore", {"json": body}) for body in lists),
            ("POST", "/search", {"json": words}),
            ("POST", "/search/slice", {"json": named}),
            ("GET", page, {"params": {"include_summary": False}}),
            ("PATCH", page, {"json": {"name": "Marsupials"}}),
        ]
        used = [
            *tool_calls(read, "epic", rows),
            *(("explore", arguments) for arguments in lists),
            ("search", {**words, "all_projects": True}),
            ("fetch_slice", named),
        ]
        for method, path, request in asked:
            answer = await call(read, method, path, user=user, **request)
            if answer.status_code == 200 and (count := counted(answer.json(), read.epic)):
                said[f"{method} {path} {request}"][reader] = count - {opened}
        for tool, arguments in used:
            try:
                answer = (await tools.call_tool(tool, arguments)).structured_content
            except ToolError:
                continue
            if count := counted(answer or {}, read.epic):
                said[f"MCP {tool} {arguments}"][reader] = count - {opened}
    assert {where.partition(" {")[0] for where in said} == {
        "MCP explore",
        "POST /search/explore",
        f"GET {page}",
        f"GET /entities/{read.shared}",
    }
    assert {where: wrong for where, wrong in said.items() if any(wrong.values())} == {}


class LearningQueue:
    """A queue that writes down at once what a task taught, and drops other jobs."""

    def __getattr__(self, name: str) -> Any:
        job = getattr(entity_jobs, name.removeprefix("enqueue_")) if "learning" in name else None

        async def enqueue(*arguments: Any, **named: Any) -> str:
            if job is not None:
                await job({}, *arguments, **named)
            return "a job"

        return enqueue


@pytest.mark.parametrize("made_from", [name for name, readers in SOURCES.items() if readers])
@pytest.mark.parametrize("audience", ["in the project", "for everybody in the project"])
async def test_what_a_task_taught_has_the_readers_of_the_task(
    read: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, made_from: str, audience: str
) -> None:
    monkeypatch.setattr(queue, "get_queue", LearningQueue)
    memory = await source(read, made_from)
    made = {"raw_memory_id": memory} if memory else {}
    task = await add(
        read,
        EntityType.TASK,
        "Quasarwombat",
        description="Quasarwombat",
        content="Quasarwombat",
        metadata={"status": "doing", **audiences(read)[audience], **made},
    )
    readers = AUDIENCES[audience] & SOURCES[made_from]
    worker = getattr(read, min(readers))
    done = {"learnings": "Quasarwombat: 1. Drain it.\n2. Feed it."}
    completed = await call(read, "POST", f"/tasks/{task}/complete", user=worker, json=done)
    assert completed.status_code == 200, completed.text

    async def opened(entry: str) -> set[str]:
        return {
            reader
            for reader in READERS
            if (
                await call(read, "GET", f"/entities/{entry}", user=getattr(read, reader))
            ).is_success
        }

    taught = [f"episode_{task}", f"procedure_{task}"]
    assert [await opened(entry) for entry in (task, *taught)] == [readers] * 3

    if memory:
        await read.content.execute_query(
            "UPDATE raw_captures SET deleted_at = time::now() WHERE uuid = $uuid;", uuid=memory
        )
        assert [await opened(entry) for entry in (task, *taught)] == [set()] * 3


async def test_a_pack_has_what_its_reader_wrote_in_no_project(read: SimpleNamespace) -> None:
    """An empty project is none, so the entry is its writer's."""
    await add(read, EntityType.RULE, "Quasarwombat", metadata={"project_id": ""})
    for reader in READERS:
        user = getattr(read, reader)
        goal = {"goal": "Quasarwombat"}
        pack = await call(read, "POST", "/context/pack", user=user, json=goal)
        assert ("Quasarwombat" in str(pack.json()["sections"])) is (reader == "ada")


async def test_a_live_update_names_no_entry(read: SimpleNamespace, page: OpenPage) -> None:
    """An update goes to everybody who has a page open."""
    rows = await fill(read, EntityType.RULE, {})
    await page.open(read.id)
    for row, word in rows.items():
        for user in (read.ada, read.grace):
            await call(
                read, "PATCH", f"/entities/{row}", user=user, json={"content": f"Changed {word}"}
            )

    received = str(await page.received())
    changed = [row for row in rows if row in received]
    assert len(changed) > len(rows) / 2
    assert not [word for word in rows.values() if word in received or word in str(page.published)]
