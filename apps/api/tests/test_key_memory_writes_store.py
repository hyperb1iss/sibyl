"""Where a key that is held to some memory may store, whatever stores it.

Ada contributes to two projects. Her keys reach both, and each is held to one
memory space: her own, or that of the shared project. Vic is a viewer of the
organization and stores nothing. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from sibyl.api.routes import (
    experience as experience_routes,
    ingestion as ingestion_routes,
    memory as memory_routes,
)
from sibyl.config import settings
from sibyl.jobs import queue as job_queue
from sibyl.jobs.entities import create_learning_episode, create_learning_procedure
from sibyl.jobs.lifecycle_repair import resolve_source_authority
from sibyl.jobs.source_imports import drain_source_import
from sibyl_core.models.entities import EntityType
from sibyl_core.services import content_client
from tests.test_every_read_agrees_store import add, capture, read as read  # noqa: PLC0414
from tests.test_key_memory_limits_store import WORD, ask, use
from tests.test_routes_net import (
    api_key,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    token_for,
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414

type Scope = tuple[str, str]
type Ask = tuple[str, str, dict[str, Any]]

DRAFT = {"goal": WORD.lower(), "max_sections": 1, "remember": True}
LEARNED = f"{WORD} pages by cursor"


class Queue:
    """Runs the jobs that store a memory at once, and takes every other one."""

    async def enqueue_create_learning_episode(self, *args: Any, **kwargs: Any) -> str:
        await create_learning_episode({}, *args, **kwargs)
        return "job"

    async def enqueue_create_learning_procedure(self, *args: Any, **kwargs: Any) -> str:
        await create_learning_procedure({}, *args, **kwargs)
        return "job"

    async def enqueue_source_import_drain(self, *args: Any, **kwargs: Any) -> str:
        await drain_source_import({}, *args, **kwargs)
        return "job"

    def __getattr__(self, name: str) -> Any:
        async def take(*_: Any, **__: Any) -> str:
            return "job"

        return take


@pytest.fixture
async def writer(
    read: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> SimpleNamespace:
    for routes in (memory_routes, experience_routes, ingestion_routes):
        read.app.include_router(routes.router, prefix="/api")
    monkeypatch.setattr(job_queue, "get_queue", Queue)
    monkeypatch.setattr(
        "sibyl_core.runtime_ports._source_authority_resolver", resolve_source_authority
    )
    monkeypatch.setattr(settings, "source_import_dir", tmp_path)
    read.imported = tmp_path / "notes.md"
    read.imported.write_text(f"# Notes\n\n{WORD} notes.\n")
    # A draft is stored only when it cites something, so each key can open one.
    for scope in ({"project_id": read.shared}, {"memory_scope": "private"}):
        words = f"{WORD} is durable working knowledge."
        await add(read, EntityType.RULE, WORD, description=WORD, content=words, metadata=scope)
    return read


async def held_to(app: SimpleNamespace, space: Scope) -> str:
    scopes = ("api:read", "api:write", "mcp")
    _, token = await api_key(app, app.ada, projects=None, scopes=scopes, spaces=[space])
    return token


async def memories(app: SimpleNamespace) -> dict[str, tuple[Scope, str]]:
    """What is stored, by its ID, with its scope and its text.

    An entry that names no scope is work of its project and not in any memory
    space, so it is left out.
    """
    raw = content_client.normalize_records(
        await app.content.execute_query(
            "SELECT * FROM raw_captures WHERE organization_id = $org;", org=app.id
        )
    )
    stored = {
        str(row["uuid"]): (
            (
                str(row["memory_scope"]),
                str(row["principal_id" if row["memory_scope"] == "private" else "scope_key"]),
            ),
            str(row["raw_content"]),
        )
        for row in raw
    }
    for row in await app.graph.client.execute_query("SELECT * FROM entity;"):
        fields = {**row, **(row.get("attributes") or {})}
        scope = fields.get("memory_scope")
        if scope is not None:
            owner = "principal_id" if scope == "private" else "scope_key"
            stored[str(row["uuid"])] = (
                (str(scope), str(fields.get(owner))),
                str(row.get("content")),
            )
    return stored


async def stores(app: SimpleNamespace, token: str, request: Ask) -> tuple[str, set[Scope]]:
    """How a request is answered, and the scopes of what is stored for it."""
    method, path, body = request
    before = await memories(app)
    answer = await ask(app, token, method, path, json=body)
    after = await memories(app)
    written = {scope for row, (scope, text) in after.items() if before.get(row) != (scope, text)}
    return "stored" if answer.startswith("2") else answer, written


def named(scope: Scope) -> dict[str, Any]:
    memory_scope, key = scope
    return {
        "memory_scope": memory_scope,
        **({"scope_key": key} if memory_scope != "private" else {}),
    }


def remember(**fields: Any) -> Ask:
    return ("POST", "/memory/raw", {"title": uuid4().hex, "raw_content": f"{WORD} raw", **fields})


async def test_what_stores_a_memory_answers_as_remembering_it_does(
    writer: SimpleNamespace,
) -> None:
    app = writer
    private, shared, other = ("private", app.ada), ("project", app.shared), ("project", app.other)

    async def learnings(scope: Scope) -> Ask:
        hers = {**named(private), "principal_id": app.ada}
        home = {"project_id": scope[1]} if scope != private else hers
        task = await add(app, EntityType.TASK, "Page the feed", metadata=home)
        return ("POST", f"/tasks/{task}/complete", {"learnings": LEARNED})

    def reflect(**fields: Any) -> Ask:
        text = f"Decision: {WORD} must always page by cursor. {uuid4().hex}"
        return ("POST", "/context/reflect", {"content": text, "persist": True, **fields})

    seen, remembered = {}, {}
    for held in (private, shared):
        token = await held_to(app, held)
        for scope in (private, shared, other):
            asked = (held[0], *scope)
            same = await stores(app, token, remember(**named(scope)))
            assert same[1] == ({scope} if scope == held else set())
            remembered[("draft", *asked)] = remembered[("learnings", *asked)] = same
            draft = ("POST", "/synthesis/draft", {**DRAFT, **named(scope)})
            seen[("draft", *asked)] = await stores(app, token, draft)
            if (held, scope) != (shared, private):  # That key can't open her own task.
                seen[("learnings", *asked)] = await stores(app, token, await learnings(scope))
        for project in (None, app.shared, app.other):
            asked = (held[0], project)
            remembered[("reflect", *asked)] = remembered[("review", *asked)] = await stores(
                app, token, remember(project_id=project)
            )
            seen[("reflect", *asked)] = await stores(app, token, reflect(project=project))
            seen[("review", *asked)] = await stores(
                app, token, reflect(project=project, persist_review=True)
            )
    assert seen == {asked: remembered[asked] for asked in seen}


async def test_a_task_is_finished_without_learnings_by_a_key_for_other_memory(
    writer: SimpleNamespace,
) -> None:
    app = writer
    token = await held_to(app, ("private", app.ada))
    task = await add(app, EntityType.TASK, "Page the feed", metadata={"project_id": app.shared})

    async def status() -> str:
        return str((await app.graph.entity_manager.get(task)).metadata.get("status"))

    before = await status()
    taught = await ask(app, token, "POST", f"/tasks/{task}/complete", json={"learnings": LEARNED})
    assert (taught[:4], await status()) == ("403 ", before)

    finished = await ask(app, token, "POST", f"/tasks/{task}/complete", json={})
    assert (finished[:4], await status()) == ("200 ", "done"), finished


async def test_a_draft_is_stored_where_its_writer_may_write(
    writer: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a draft reads says nothing about where it goes."""
    app = writer
    herself = token_for(app, app.ada)
    of_the_project = {**DRAFT, "project": app.shared}
    for scope, allowed in (
        (("project", app.other), True),
        (("team", app.everybodys_team), True),
        (("team", app.team), False),
        (("project", app.secret), False),
    ):
        remembered = await stores(app, herself, remember(**named(scope)))
        draft = {**of_the_project, **named(scope)}
        assert await stores(app, herself, ("POST", "/synthesis/draft", draft)) == remembered
        assert (remembered[0] == "stored", remembered[1]) == (
            allowed,
            {scope} if allowed else set(),
        )

    before = await memories(app)
    other = {**of_the_project, **named(("project", app.other)), "max_sections": 2}
    answer = await use(monkeypatch, herself, "synthesis_draft", other)
    stored = [scope for row, (scope, _) in (await memories(app)).items() if row not in before]
    assert ("is_error=False" in answer, stored) == (True, [("project", app.other)])


async def test_a_reflection_that_stores_nothing_asks_for_no_memory_space(
    writer: SimpleNamespace,
) -> None:
    token = await held_to(writer, ("project", writer.shared))
    asked = ("POST", "/context/reflect", {"content": f"Decision: {WORD} pages by cursor."})
    assert await stores(writer, token, asked) == ("stored", set())


async def test_an_import_is_followed_with_a_key_that_reaches_its_memory(
    writer: SimpleNamespace,
) -> None:
    app = writer
    private, shared, other = ("private", app.ada), ("project", app.shared), ("project", app.other)
    imports = {}
    for scope in (private, shared, other):
        target = {
            "target_memory_scope": scope[0],
            "target_scope_key": None if scope == private else scope[1],
        }
        notes = {"source_uri": str(app.imported), "adapter_name": "document_file"}
        started = await ask(
            app, token_for(app, app.ada), "POST", "/ingestion/imports", json={**notes, **target}
        )
        assert started.startswith("2"), started
        imports[scope] = json.loads(started[4:])["import_id"]
    everything = {private, shared, other}
    of_the_project = (await api_key(app, app.ada, projects=[app.shared]))[1]
    followed = {}
    for name, token, reaches in (
        ("herself", token_for(app, app.ada), everything),
        ("her key for her own memory", await held_to(app, private), {private}),
        ("her key for the project's memory", await held_to(app, shared), {shared}),
        ("her key for the project", of_the_project, {private, shared}),
    ):
        for scope, started in imports.items():
            for method, path in (
                ("GET", f"/ingestion/imports/{started}"),
                ("GET", f"/memory/source-imports/{started}"),
                ("POST", f"/ingestion/imports/{started}/resume"),
                ("POST", f"/ingestion/imports/{started}/cancel"),
            ):
                answer = await ask(
                    app, token, method, path, **({"json": {}} if method == "POST" else {})
                )
                followed[(name, scope, path)] = answer[:3], scope in reaches
    assert {
        asked: seen for asked, seen in followed.items() if seen[0] != ("200" if seen[1] else "403")
    } == {}


async def test_a_viewer_stores_no_memory_of_their_own(writer: SimpleNamespace) -> None:
    app = writer
    token = token_for(app, app.vic)
    thought = {"content": f"Decision: {WORD} must always page by cursor."}
    cited = f"raw_memory:{await capture(app, app.vic, 'private')}"
    for request in (
        remember(),
        ("POST", "/synthesis/draft", DRAFT),
        ("POST", "/context/reflect", {**thought, "persist": True}),
        ("POST", "/context/reflect", {**thought, "persist": True, "persist_review": True}),
        ("POST", "/context/reflect", {**thought, "cited_ids": [cited]}),
        ("POST", "/memory/cite", {"cited_ids": [cited]}),
    ):
        answer, written = await stores(app, token, request)
        assert (answer[:4], written) == ("403 ", set()), (request, answer)
    # What stores nothing is theirs to ask.
    assert await stores(app, token, ("POST", "/context/reflect", thought)) == ("stored", set())


async def ways_to_store(app: SimpleNamespace, scope: Scope, held: Scope) -> dict[str, Ask]:
    """The other requests that store a memory in a scope, or change one there."""
    private = scope[0] == "private"
    of_the_key = (app, app.ada, held[0], None if held[0] == "private" else held[1])
    promoted, shared = [await capture(*of_the_key) for _ in range(2)]
    there = await capture(app, app.ada, scope[0], None if private else scope[1])
    rule = {"content": WORD, "entity_type": "rule"}
    title = uuid4().hex
    decision = {"channel": "reviews", "kind": "decision", "body": f"{WORD} {title}"}
    target = {"promote_to_scope": scope[0], "promote_to_scope_key": None if private else scope[1]}
    share = {"target_scope": scope[0], "target_scope_key": None if private else scope[1]}
    ways: dict[str, Ask] = {
        "an entry": ("POST", "/entities", {**rule, "name": uuid4().hex, "metadata": named(scope)}),
        "entries at once": (
            "POST",
            "/entities/bulk",
            {
                "entities": [
                    {
                        **rule,
                        "name": uuid4().hex,
                        "metadata": named(scope),
                        "skip_conflicts": True,
                    }
                ]
            },
        ),
        "a memory promoted": ("POST", "/memory/promote", {"candidate_id": promoted, **target}),
        "a memory shared": ("POST", "/memory/share", {"source_ids": [shared], **share}),
        "a correction": (
            "POST",
            f"/memory/inspect/{there}/corrections",
            {"action": "revise", "revised_content": f"{WORD} {title}", "reason": "It moved."},
        ),
        "an import": (
            "POST",
            "/ingestion/imports",
            {
                "source_uri": str(app.imported),
                "adapter_name": "document_file",
                "target_memory_scope": scope[0],
                "target_scope_key": None if private else scope[1],
                "promotion_preview_approved": True,
            },
        ),
    }
    if private:
        return ways | {"a decision": ("POST", "/net/messages", decision)}
    for name in ("an entry", "entries at once"):
        body = ways[name][2]
        for entry in body.get("entities", [body]):
            entry["metadata"]["project_id"] = scope[1]
    observed = {"id": "o1", "ordinal": 0, "evidence": [{"id": "e1", "content": WORD}]}
    session = {"source_id": title, "goal": WORD, "project_id": scope[1], "observations": [observed]}
    text = {"kind": "text", "text": f"{WORD} {title}", "title": title}
    return ways | {
        "a session": ("POST", "/memory/experience", {"experience": session}),
        "a document": (
            "POST",
            "/ingestion/documents",
            {**text, "target_scope_key": scope[1], "promotion_preview_approved": True},
        ),
    }


async def test_no_other_way_to_store_a_memory_leaves_the_spaces_of_a_key(
    writer: SimpleNamespace,
) -> None:
    app = writer
    private, shared, other = ("private", app.ada), ("project", app.shared), ("project", app.other)
    keys = {held: await held_to(app, held) for held in (private, shared)}
    left, never = {}, {}
    for held, scope in ((shared, private), (shared, other), (private, shared)):
        token = keys[held]
        for name, request in (await ways_to_store(app, scope, held)).items():
            answer, written = await stores(app, token, request)
            if written or not answer.startswith("40"):
                left[(name, held[0], scope)] = answer, written
            # The same request stores a memory there for Ada herself.
            answer, written = await stores(app, token_for(app, app.ada), request)
            if scope not in written:
                never[(name, held[0], scope)] = answer, written
    assert (left, never) == ({}, {})


async def test_no_tool_stores_a_memory_outside_the_spaces_of_a_key(
    writer: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = writer
    private, shared, other = ("private", app.ada), ("project", app.shared), ("project", app.other)
    keys = {held: await held_to(app, held) for held in (private, shared)}
    left, never = {}, {}
    for held, scope in ((shared, private), (shared, other), (private, shared)):
        token = keys[held]
        there = await capture(app, app.ada, scope[0], None if scope == private else scope[1])
        tools: dict[str, tuple[str, dict[str, Any]]] = {
            "synthesis_draft": ("synthesis_draft", {**DRAFT, **named(scope)}),
            "correct_memory": (
                "manage",
                {
                    "action": "correct_memory",
                    "entity_id": there,
                    "data": {"action": "revise", "revised_content": WORD, "reason": "It moved."},
                },
            ),
        }
        if scope != private:
            task = await add(app, EntityType.TASK, "Page it", metadata={"project_id": scope[1]})
            learned = {"entity_id": task, "data": {"learnings": LEARNED}}
            tools["complete_task"] = ("manage", {"action": "complete_task", **learned})
        if scope != other:
            # These name no scope. What they store in the other project is private.
            project = app.other if scope == private else app.shared
            new = {"content": f"Decision: {WORD} must always page by cursor.", "project": project}
            tools |= {
                "add": ("add", {**new, "title": WORD, "entity_type": "rule"}),
                "remember": ("remember", {**new, "title": WORD, "kind": "rule"}),
                "reflect": ("reflect", {**new, "persist": True}),
            }
        for name, (tool, arguments) in tools.items():
            for who, credential in (("held", token), ("herself", token_for(app, app.ada))):
                before = await memories(app)
                if "title" in arguments:  # A second save of a title would edit the first.
                    arguments["title"] = uuid4().hex
                try:
                    answer = await use(monkeypatch, credential, tool, arguments)
                except Exception as exc:
                    answer = str(exc)
                after = await memories(app)
                written = {kept[0] for row, kept in after.items() if before.get(row) != kept}
                if who == "held" and written - {held}:
                    left[(name, held[0], scope)] = answer, written
                if who == "herself" and scope not in written:
                    never[(name, held[0], scope)] = answer, written
    assert (left, never) == ({}, {})
