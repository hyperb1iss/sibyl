"""What a key that is held to some memory reads besides opening an entry, and saves over.

Ada has a key that is held to a project and its memory, and one without limits.
An entry of the project that was made from her private capture opens for her and
for the second key only. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from sibyl.api.routes import (
    ingestion as ingestion_routes,
    logs as logs_routes,
    memory as memory_routes,
)
from sibyl.mcp_tools import context as mcp_context
from sibyl.mcp_tools.boundary import SibylMCPServer
from sibyl.mcp_tools.registration import register_tools
from sibyl_core.models.entities import EntityType
from sibyl_core.services.graph import EntityManager
from sibyl_core.services.surreal_content import remember_raw_memory
from tests.test_every_named_entry_store import told
from tests.test_every_read_agrees_store import (
    add,
    capture,
    read as read,  # noqa: PLC0414
    source,
)
from tests.test_routes_net import (
    api_key,
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    token_for,
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414

# An answer has the goal in small letters, so this word is only from an entry.
WORD = "Zebrafinch"
GOAL = {"goal": WORD.lower(), "max_sections": 1}


@pytest.fixture
async def ada(read: SimpleNamespace) -> dict[str, str]:
    """The tokens that Ada signs in with."""
    scopes = ("api:read", "api:write", "mcp")
    held = [("project", read.shared)]
    _, limited = await api_key(read, read.ada, projects=[read.shared], scopes=scopes, spaces=held)
    _, unlimited = await api_key(read, read.ada, projects=None, scopes=scopes)
    return {
        "her key for the project": limited,
        "her key without limits": unlimited,
        "herself": token_for(read, read.ada),
    }


async def from_a_private_capture(app: SimpleNamespace) -> str:
    memory = await source(app, "Ada's private capture")
    return await add(
        app,
        EntityType.RULE,
        WORD,
        description=WORD,
        # A handbook has no goal of the caller's, and searches for these words.
        content=f"{WORD} is durable working knowledge of this project.",
        metadata={"project_id": app.shared, "raw_memory_id": memory},
    )


async def ask(app: SimpleNamespace, token: str, method: str, path: str, **request: Any) -> str:
    async with client_for(app, app.ada, token=token) as client:
        answer = await client.request(method, f"/api{path}", **request)
    return f"{answer.status_code} {answer.text}"


async def use(
    monkeypatch: pytest.MonkeyPatch, token: str, tool: str, arguments: dict[str, Any]
) -> str:
    monkeypatch.setattr(mcp_context, "get_access_token", lambda: SimpleNamespace(token=token))
    tools = SibylMCPServer("test")
    register_tools(tools)
    return str(await tools.call_tool(tool, arguments))


async def syntheses(
    app: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, token: str
) -> dict[str, str]:
    """What each request for a synthesis answers."""
    of_the_project = {"params": {"project": app.shared}}
    return {
        "handbook": await ask(app, token, "GET", "/synthesis/handbook", **of_the_project),
        **{
            path: await ask(app, token, "POST", path, json=GOAL)
            for path in ("/synthesis/plan", "/synthesis/draft")
        },
        **{
            tool: await use(monkeypatch, token, tool, GOAL)
            for tool in ("synthesis_plan", "synthesis_draft", "synthesis_verify")
        },
    }


async def test_a_synthesis_cites_what_its_key_can_open(
    read: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, ada: dict[str, str]
) -> None:
    without = await syntheses(read, monkeypatch, ada["her key for the project"])
    row = await from_a_private_capture(read)

    for name, token in ada.items():
        opened = await ask(read, token, "GET", f"/entities/{row}")
        answers = await syntheses(read, monkeypatch, token)
        if name == "her key for the project":
            assert opened.startswith("404")
            # Neither a count nor a gap says that there is one more entry.
            differs = {
                asked
                for asked, answer in answers.items()
                if told(answer, row) != told(without[asked], row)
            }
            named = {asked for asked, answer in answers.items() if WORD in answer or row in answer}
            assert (differs, named) == (set(), set())
        else:
            assert opened.startswith("200"), name
            assert {asked for asked, answer in answers.items() if WORD in answer} == set(answers)


async def test_a_duplicate_is_named_to_a_key_that_can_open_it(
    read: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, ada: dict[str, str]
) -> None:
    search = EntityManager.search

    async def close_matches(self: EntityManager, *args: Any, **asked: Any) -> list[Any]:
        # The ranks of a search never add up to the score of a duplicate.
        return [(entity, 0.95) for entity, _score in await search(self, *args, **asked)]

    monkeypatch.setattr(EntityManager, "search", close_matches)
    row = await from_a_private_capture(read)
    named = {}
    for name, token in ada.items():
        new = {"title": f"{WORD} of {name}", "content": WORD}
        answer = await use(
            monkeypatch, token, "add", {**new, "entity_type": "rule", "project": read.shared}
        )
        assert '"success":true' in answer.replace(" ", ""), answer
        named[name] = row in answer
    assert named == {
        "her key for the project": False,
        "her key without limits": True,
        "herself": True,
    }


async def test_an_inspected_memory_shows_its_text_to_a_key_that_can_read_it(
    read: SimpleNamespace, ada: dict[str, str]
) -> None:
    read.app.include_router(memory_routes.router, prefix="/api")
    # An organization's admins may inspect a memory that they can't read.
    await read.auth.execute_query(
        "UPDATE organization_members SET role = 'admin' WHERE user_id = $user;", user=read.ada
    )
    text = "The gate code changed."
    private = await capture(read, read.ada, "private")
    shared = await capture(read, read.ada, "project", read.shared)
    shown = {}
    for name, token in ada.items():
        for scope, memory in (("private", private), ("project", shared)):
            inspected = await ask(read, token, "GET", f"/memory/inspect/{memory}")
            history = await ask(read, token, "GET", f"/memory/blame/{memory}")
            assert inspected.startswith("200"), inspected
            shown[(name, scope)] = (text in inspected, history.startswith("200"))
    limited = "her key for the project"
    assert shown == {
        (name, scope): (((name, scope) != (limited, "private")),) * 2
        for name in ada
        for scope in ("private", "project")
    }


async def test_a_collection_is_listed_to_a_key_for_its_project(
    read: SimpleNamespace, ada: dict[str, str]
) -> None:
    read.app.include_router(ingestion_routes.router, prefix="/api")
    for project, collection in ((read.shared, "shared pages"), (read.other, "other pages")):
        await remember_raw_memory(
            organization_id=read.id,
            principal_id=read.ada,
            source_id=f"import:{collection}",
            raw_content="A page.",
            memory_scope="project",
            scope_key=project,
            capture_surface="source_import",
            metadata={
                "source_type": "document",
                "source_record_metadata": {"collection": collection},
            },
            accessible_projects=[project],
            embedding_provider=None,
        )
    held = [("private", read.ada)]
    _, private = await api_key(read, read.ada, projects=None, spaces=held)
    listed = {
        name: {
            collection
            for collection in ("shared pages", "other pages")
            if collection in await ask(read, token, "GET", "/ingestion/collections")
        }
        for name, token in (ada | {"her key for her own memory": private}).items()
    }
    everything = {"shared pages", "other pages"}
    assert listed == {
        "her key for the project": {"shared pages"},
        "her key without limits": everything,
        "herself": everything,
        "her key for her own memory": set(),
    }


async def test_the_log_is_read_with_a_key_that_has_no_limits(
    read: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, ada: dict[str, str]
) -> None:
    """Over MCP as over REST: the log is the whole server's."""
    read.app.include_router(logs_routes.router, prefix="/api")
    await read.auth.execute_query(
        "UPDATE users SET is_admin = true WHERE uuid = $user;", user=read.ada
    )
    held = [("private", read.ada)]
    _, private = await api_key(
        read, read.ada, projects=None, scopes=("api:read", "mcp"), spaces=held
    )
    _, project = await api_key(read, read.ada, projects=[read.shared], scopes=("api:read", "mcp"))
    keys = ada | {"her key for her own memory": private, "her key for a project": project}
    reads = {}
    for name, token in keys.items():
        over_rest = await ask(read, token, "GET", "/logs")
        try:
            over_mcp = await use(monkeypatch, token, "logs", {})
        except ToolError as refused:
            over_mcp = str(refused)
        reads[name] = (
            over_rest.startswith("200"),
            "needs a session or an unrestricted API key" not in over_mcp,
        )
    assert reads == {name: ((name in {"her key without limits", "herself"}),) * 2 for name in keys}


@pytest.mark.parametrize("scope", [None, "project"])
@pytest.mark.parametrize("way", ["REST", "add", "remember"])
async def test_a_save_leaves_a_private_entry_that_the_key_cannot_open(
    read: SimpleNamespace,
    ada: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    way: str,
    scope: str | None,
) -> None:
    """Under the same title. Ada herself would edit it, and share it by naming the project."""
    secret, title = f"secret{uuid4().hex[:8]}", f"Quasarwombat {uuid4().hex}"
    entry = {"name": title, "entity_type": "decision", "skip_conflicts": True}
    private = {
        **entry,
        "content": f"The code is {secret}.",
        "description": f"All about {secret}.",
        "tags": [secret],
        "metadata": {"project_id": read.shared, "memory_scope": "private", "note": secret},
    }

    async def save(token: str, body: dict[str, Any]) -> tuple[str, str]:
        async with client_for(read, read.ada, token=token) as client:
            answer = await client.post("/api/entities?sync=true", json=body)
        assert answer.status_code == 201, answer.text
        return answer.json()["id"], answer.text

    async def stored(row: str) -> tuple[Any, ...]:
        entity = await read.graph.entity_manager.get(row)
        return entity.revision, entity.content, entity.description, entity.metadata

    hers, _ = await save(ada["herself"], private)
    before = await stored(hers)
    limited = ada["her key for the project"]
    named = {"memory_scope": scope} if scope else {}
    if way == "REST":
        placed = {"project_id": read.shared, **named}
        saved, answer = await save(limited, {**entry, "content": "Ask Ada.", "metadata": placed})
    else:
        kind = {"entity_type" if way == "add" else "kind": "decision"}
        asked = {"title": title, "content": "Ask Ada.", "project": read.shared, **kind, **named}
        answer = await use(monkeypatch, limited, way, asked)
        found = re.search(r"decision_\w+", answer)
        assert found is not None, answer
        saved = found.group(0)

    assert saved != hers
    assert await stored(hers) == before
    assert secret not in answer
    assert not re.search(r'"left_out": ?\{"', answer), answer
