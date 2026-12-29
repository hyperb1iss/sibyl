"""What an MCP client reads when a call fails, and what the server counts."""

from __future__ import annotations

import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx2
import pytest
from mcp import Client

import sibyl.mcp_tools.context as mcp_context
from sibyl.api import access_log
from sibyl.auth.api_key_common import api_key_memory_scope_key
from sibyl.config import settings
from sibyl.locks import LockAcquisitionError
from sibyl.main import create_combined_app
from sibyl.mcp_tools import management
from sibyl.mcp_tools.contracts import ToolRefusedError
from sibyl.server import create_mcp_server
from sibyl_core.config import settings as core_settings
from sibyl_core.errors import EntityNotFoundError, RevisionConflictError
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.observability import telemetry_registry
from sibyl_core.services.surreal_content import MemoryScope
from sibyl_core.tools.responses import ExploreResponse
from tests.harness.auth import stub_auth_context

MASKED = "Error executing tool"


@pytest.fixture
def caller(monkeypatch: pytest.MonkeyPatch) -> mcp_context.McpContext:
    """A member who reads `project-open` and nothing else."""
    monkeypatch.setattr(settings, "mcp_auth_mode", "off")
    ctx = mcp_context.McpContext(
        org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"], org_role="member"
    )
    monkeypatch.setattr(mcp_context, "require_context", AsyncMock(return_value=ctx))
    for name in ("get_accessible_projects", "get_writable_projects"):
        monkeypatch.setattr(mcp_context, name, AsyncMock(return_value={"project-open"}))
    return ctx


async def call(tool: str, **arguments: object) -> tuple[bool, str]:
    """Call a tool as a client does, and return what that client can read."""
    async with Client(create_mcp_server()) as client:
        result = await client.call_tool(tool, arguments)
    return result.is_error, " ".join(getattr(part, "text", "") for part in result.content)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "arguments", "reason"),
    [
        ("search", {"query": "auth"}, "Memory retrieval reads one project."),
        ("search", {"query": "auth", "project": "project-x"}, "Project access denied: project-x"),
        (
            "search",
            {"query": "auth", "project": "project-open", "since": "soon"},
            "since must be a date such as 2026-03-15",
        ),
        ("context", {"goal": " ", "project": "project-open"}, "goal is required"),
        ("synthesis_plan", {"goal": " ", "project": "project-open"}, "goal is required"),
        (
            "remember",
            {"title": "Note", "content": "Text", "kind": "decision"},
            "Project is required",
        ),
        (
            "remember",
            {
                "title": "Note",
                "content": "Text",
                "kind": "decision",
                "project": "project-open",
                "expires": "soon",
            },
            "expiry 'soon' is not a duration",
        ),
        ("logs", {}, "Server administrator required for log access"),
    ],
)
async def test_a_refused_call_says_why(
    caller: mcp_context.McpContext, tool: str, arguments: dict[str, object], reason: str
) -> None:
    is_error, text = await call(tool, **arguments)

    assert is_error
    assert reason in text


@pytest.mark.asyncio
async def test_a_call_without_a_credential_says_to_sign_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "mcp_auth_mode", "off")
    is_error, text = await call("explore", mode="list")

    assert is_error
    assert "Organization context required." in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("raised", "reason"),
    [
        (RevisionConflictError("task_1", 1, 2), "Revision conflict for task_1"),
        (LockAcquisitionError("api-idempotency:abc", "org"), "locked by another writer"),
    ],
)
async def test_a_refusal_from_below_the_tools_is_readable(
    caller: mcp_context.McpContext, monkeypatch: pytest.MonkeyPatch, raised: Exception, reason: str
) -> None:
    monkeypatch.setattr("sibyl_core.tools.core.explore", AsyncMock(side_effect=raised))
    is_error, text = await call("explore", mode="list", project="project-open")

    assert is_error
    assert reason in text
    assert "api-idempotency" not in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raised",
    [
        RuntimeError("SELECT * FROM entity failed at 10.0.0.4"),
        ValueError("invalid literal for int(): 'secret'"),
        KeyError("internal_field"),
    ],
)
async def test_an_unexpected_failure_stays_hidden(
    caller: mcp_context.McpContext, monkeypatch: pytest.MonkeyPatch, raised: Exception
) -> None:
    monkeypatch.setattr("sibyl_core.tools.core.explore", AsyncMock(side_effect=raised))
    is_error, text = await call("explore", mode="list", project="project-open")

    assert is_error
    assert text == f"{MASKED} explore"


OTHER = "someone-else"
# Every way a row can be out of the caller's reach. An entity and a raw memory
# carry the same scope fields, so one table serves both.
HIDDEN_ROWS: dict[str, dict[str, str]] = {
    "private": {"memory_scope": "private", "principal_id": OTHER},
    "private_in_open_project": {
        "memory_scope": "private",
        "principal_id": OTHER,
        "project_id": "project-open",
    },
    "team": {"memory_scope": "team", "scope_key": "team-x", "principal_id": OTHER},
    "team_in_open_project": {
        "memory_scope": "team",
        "scope_key": "team-x",
        "principal_id": OTHER,
        "project_id": "project-open",
    },
    "delegated": {"memory_scope": "delegated", "scope_key": "agent-x", "principal_id": OTHER},
    "hidden_project_scope": {
        "memory_scope": "project",
        "scope_key": "project-hidden",
        "principal_id": OTHER,
    },
    "shared_scope": {"memory_scope": "shared", "principal_id": OTHER},
}
ENTITY_ACTIONS = sorted(management.MCP_ENTITY_PROJECT_POLICY_ACTIONS)


def _install_entities(
    monkeypatch: pytest.MonkeyPatch, rows: dict[str, dict[str, str]]
) -> list[str]:
    """Store `rows` as tasks, and list every action that gets past authorization."""
    ran: list[str] = []

    async def get(entity_id: str) -> Entity:
        if entity_id not in rows:
            raise EntityNotFoundError("Entity", entity_id)
        return Entity(
            id=entity_id, entity_type=EntityType.TASK, name="A task", metadata=rows[entity_id]
        )

    async def run(*, action: str, **_: object) -> dict[str, object]:
        ran.append(action)
        return {"success": True, "action": action, "data": {}}

    runtime = SimpleNamespace(entity_manager=SimpleNamespace(get=get))
    monkeypatch.setattr(
        "sibyl_core.services.graph.get_surreal_graph_runtime", AsyncMock(return_value=runtime)
    )
    monkeypatch.setattr("sibyl_core.tools.manage.manage", run)
    monkeypatch.setattr(management, "_manage_workflow_transition", run)
    monkeypatch.setattr(
        "sibyl.mcp_tools.messages.hand_over", lambda _ctx, action, *_asked: run(action=action)
    )
    return ran


def _install_raw_memories(
    monkeypatch: pytest.MonkeyPatch, rows: dict[str, dict[str, str]]
) -> list[str]:
    """Store `rows` as raw memories, and list every correction that gets past authorization."""
    corrected: list[str] = []

    async def get_raw_memory(*, organization_id: str, memory_id: str) -> SimpleNamespace | None:
        row = rows.get(memory_id)
        return row and SimpleNamespace(
            memory_scope=MemoryScope(row["memory_scope"]),
            principal_id=row["principal_id"],
            scope_key=row.get("scope_key"),
        )

    async def correct(*, entity_id: str, **_: object) -> dict[str, object]:
        corrected.append(entity_id)
        return {"success": True, "action": "correct_memory", "data": {}}

    monkeypatch.setattr(management, "get_raw_memory", get_raw_memory)
    monkeypatch.setattr(management, "get_raw_memory_by_source_id", AsyncMock(return_value=None))
    monkeypatch.setattr(
        management, "resolve_accessible_team_scope_keys", AsyncMock(return_value={"team-mine"})
    )
    monkeypatch.setattr(management, "_manage_memory_correction", correct)
    return corrected


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ENTITY_ACTIONS)
async def test_a_hidden_entry_reads_exactly_like_a_missing_one(
    caller: mcp_context.McpContext, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    rows = {**HIDDEN_ROWS, "hidden_project": {"project_id": "project-hidden"}}
    ran = _install_entities(monkeypatch, rows)

    for entity_id in ("missing", *rows):
        assert await call("manage", action=action, entity_id=entity_id) == (
            True,
            f"{MASKED} manage: Entity not found: {entity_id}",
        )
    assert ran == []


@pytest.mark.asyncio
@pytest.mark.parametrize("action", sorted(management.MCP_PROJECT_ID_POLICY_ACTIONS))
async def test_a_hidden_project_reads_exactly_like_a_missing_one(
    caller: mcp_context.McpContext, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    ran = _install_entities(monkeypatch, HIDDEN_ROWS)

    missing = await call("manage", action=action, entity_id="project-missing")
    assert missing[0]
    for entity_id in ("project-hidden", *HIDDEN_ROWS):
        assert await call("manage", action=action, entity_id=entity_id) == missing
    assert ran == []


@pytest.mark.asyncio
async def test_a_hidden_memory_reads_exactly_like_a_missing_one(
    caller: mcp_context.McpContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    corrected = _install_raw_memories(monkeypatch, HIDDEN_ROWS)

    for memory_id in ("missing", *HIDDEN_ROWS):
        assert await call(
            "manage",
            action="correct_memory",
            entity_id=memory_id,
            data={"action": "wrong", "reason": "It never happened."},
        ) == (True, f"{MASKED} manage: Entity not found: {memory_id}")
    assert corrected == []


@pytest.mark.asyncio
@pytest.mark.parametrize("action", [*ENTITY_ACTIONS, "correct_memory"])
async def test_a_key_reads_a_row_outside_its_memory_grants_like_a_missing_one(
    caller: mcp_context.McpContext, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """The key's owner may read all of these; the key itself was granted one project."""
    key = replace(
        caller,
        is_api_key=True,
        accessible_teams=frozenset({"team-mine"}),
        accessible_delegations=frozenset({"agent-mine"}),
        api_key_memory_scope_keys=[api_key_memory_scope_key("project", "project-open")],
    )
    monkeypatch.setattr(mcp_context, "require_context", AsyncMock(return_value=key))
    rows = {
        "my_private": {"memory_scope": "private", "principal_id": str(caller.user_id)},
        "my_team": {"memory_scope": "team", "scope_key": "team-mine", "principal_id": OTHER},
        "my_agent": {
            "memory_scope": "delegated",
            "scope_key": "agent-mine",
            "principal_id": OTHER,
        },
    }
    ran = _install_entities(monkeypatch, rows)
    corrected = _install_raw_memories(monkeypatch, rows)

    for entity_id in ("missing", *rows):
        assert await call(
            "manage",
            action=action,
            entity_id=entity_id,
            data={"action": "wrong", "reason": "It never happened."},
        ) == (True, f"{MASKED} manage: Entity not found: {entity_id}")
    assert ran == corrected == []

    # Their role in the project is read from the account store, which is not here.
    monkeypatch.setattr(management, "_require_project_write", AsyncMock())
    rows["granted"] = {
        "memory_scope": "project",
        "scope_key": "project-open",
        "principal_id": OTHER,
    }
    refused, text = await call(
        "manage",
        action=action,
        entity_id="granted",
        data={"action": "wrong", "reason": "It never happened."},
    )
    assert not refused, text
    assert ran + corrected == ["granted" if action == "correct_memory" else action]


@pytest.mark.asyncio
async def test_a_readable_row_is_changed_by_whoever_may_write_its_scope(
    caller: mcp_context.McpContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = replace(caller, accessible_teams=frozenset({"team-mine"}))
    monkeypatch.setattr(mcp_context, "require_context", AsyncMock(return_value=member))
    monkeypatch.setattr(
        mcp_context,
        "get_accessible_projects",
        AsyncMock(return_value={"project-open", "project-view-only"}),
    )
    person = stub_auth_context(user_id=str(caller.user_id))
    monkeypatch.setattr(management, "resolve_auth_context", AsyncMock(return_value=person))
    team = {"memory_scope": "team", "scope_key": "team-mine", "principal_id": OTHER}
    rows = {
        "mine": {"memory_scope": "private", "principal_id": str(caller.user_id)},
        "team": team,
        "team_in_open_project": {**team, "project_id": "project-open"},
        "project_scope": {
            "memory_scope": "project",
            "scope_key": "project-open",
            "principal_id": OTHER,
        },
        "work_item": {"project_id": "project-open"},
        "view_only": {"project_id": "project-view-only"},
        "team_in_view_only_project": {**team, "project_id": "project-view-only"},
    }
    _install_entities(monkeypatch, rows)

    refused = {
        entity_id: text
        for entity_id in rows
        if (answer := await call("manage", action="archive_task", entity_id=entity_id))[0]
        and (text := answer[1])
    }

    assert set(refused) == {"view_only", "team_in_view_only_project"}
    for text in refused.values():
        assert "project writes require contributor access" in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("add", {"title": "Note", "content": "a\x00"}),
        ("manage", {"action": "add_note", "entity_id": "task_1", "data": {"content": "a\x00"}}),
        (
            "manage",
            {
                "action": "add_note",
                "entity_id": "task_1",
                "data": json.dumps({"content": "a\x00"}),
            },
        ),
        ("add", {"title": "Note", "content": "a", "metadata": json.dumps({"why": "a\x00"})}),
        ("reflect", {"content": "a\x00"}),
        ("remember", {"title": "Note", "content": "a\x00"}),
        ("synthesis_draft", {"goal": "a\x00"}),
        ("send_message", {"to": "@ada", "body": "a\x00"}),
    ],
)
async def test_text_the_embedded_engine_cannot_return_is_refused(
    caller: mcp_context.McpContext,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    arguments: dict[str, object],
) -> None:
    monkeypatch.setattr(core_settings, "surreal_url", "memory://")
    refused, embedded = await call(tool, **arguments)
    _, searched = await call("search", query="a\x00")
    monkeypatch.setattr(core_settings, "surreal_url", "ws://db.example.test/rpc")
    monkeypatch.setattr(
        mcp_context, "require_context", AsyncMock(side_effect=ToolRefusedError("reached the tool"))
    )
    _, server = await call(tool, **arguments)

    assert refused
    assert "cannot return a NUL character" in embedded
    # A search saves nothing, and a server returns the character.
    assert "Memory retrieval reads one project." in searched
    assert "reached the tool" in server


@pytest.mark.asyncio
async def test_tool_calls_are_counted_by_name_and_outcome(
    caller: mcp_context.McpContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = telemetry_registry()
    registry.reset()
    explore = AsyncMock(return_value=ExploreResponse("list", entities=[], total=0, filters={}))
    monkeypatch.setattr("sibyl_core.tools.core.explore", explore)

    await call("explore", mode="list", project="project-open")
    await call("search", query="auth")
    await call("manage", action="complete_task")
    explore.side_effect = RuntimeError("connection lost")
    await call("explore", mode="list", project="project-open")
    await call("no_such_tool")

    snapshot = registry.snapshot()
    counts = {
        (metric["labels"]["tool"], metric["labels"]["status"]): metric["value"]
        for metric in snapshot["metrics"]
        if metric["name"] == "sibyl_mcp_tool_calls_total"
    }
    assert counts == {
        ("explore", "ok"): 1,
        ("search", "refused"): 1,
        ("manage", "refused"): 1,
        ("explore", "error"): 1,
        ("unknown", "refused"): 1,
    }
    assert snapshot["summaries"]["mcp"]["count"] == 5


@pytest.mark.asyncio
async def test_the_mcp_mount_is_in_the_access_log(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "mcp_auth_mode", "off")
    monkeypatch.setattr(settings, "server_url", "http://127.0.0.1:3334")
    persisted: list[bool] = []
    monkeypatch.setattr(
        access_log, "schedule_runtime_rollup_persist", lambda: persisted.append(True)
    )
    registry = telemetry_registry()
    registry.reset()
    mcp = create_mcp_server()
    monkeypatch.setattr("sibyl.server.create_mcp_server", lambda: mcp)
    app = create_combined_app(host="127.0.0.1", port=3334)

    async with (
        mcp.session_manager.run(),
        httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app), base_url=settings.server_url
        ) as client,
    ):
        served = await client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
            headers={
                "Accept": "application/json, text/event-stream",
                "mcp-protocol-version": "2025-06-18",
            },
        )
        await client.get("/mcp")
        await client.get("/wp-login.php")

    assert served.status_code == 200
    requests = {
        (metric["labels"]["method"], metric["labels"]["route"], metric["labels"]["status"])
        for metric in registry.snapshot()["metrics"]
        if metric["name"] == "sibyl_api_requests_total"
    }
    assert requests == {
        ("POST", "/mcp", "200"),
        ("GET", "/mcp", "405"),
        ("GET", "/unmatched", "404"),
    }
    assert len(persisted) == 3


@pytest.mark.asyncio
async def test_the_access_log_times_a_stream_to_its_end_and_passes_it_through() -> None:
    registry = telemetry_registry()
    registry.reset()
    sent: list[str] = []
    counted_before_the_end: list[int] = []

    async def stream(scope, receive, send) -> None:
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"a", "more_body": True})
        counted_before_the_end.append(registry.snapshot()["summaries"]["api"]["count"])
        await send({"type": "http.response.body", "body": b"b", "more_body": False})

    async def send(message) -> None:
        sent.append(message["type"])

    scope = {"type": "http", "method": "POST", "path": "/mcp", "headers": [], "query_string": b""}
    await access_log.McpAccessLog(stream)(scope, AsyncMock(), send)

    assert sent == ["http.response.start", "http.response.body", "http.response.body"]
    assert counted_before_the_end == [0]
    assert registry.snapshot()["summaries"]["api"]["count"] == 1
