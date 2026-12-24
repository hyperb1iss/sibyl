"""What an MCP client reads when a call fails."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from mcp import Client

import sibyl.mcp_tools.context as mcp_context
from sibyl.config import settings
from sibyl.locks import LockAcquisitionError
from sibyl.mcp_tools import management
from sibyl.server import create_mcp_server
from sibyl_core.errors import RevisionConflictError
from sibyl_core.services.surreal_content import MemoryScope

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


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["complete_task", "estimate"])
async def test_a_hidden_entry_reads_exactly_like_a_missing_one(
    caller: mcp_context.McpContext, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    rows = {
        "task_elsewhere": {"project_id": "project-hidden"},
        "task_private": {
            "project_id": "project-open",
            "memory_scope": "private",
            "principal_id": "someone-else",
        },
    }

    async def get(entity_id: str) -> SimpleNamespace:
        return SimpleNamespace(
            id=entity_id,
            entity_type=SimpleNamespace(value="task"),
            project_id=rows[entity_id]["project_id"],
            metadata=rows[entity_id],
        )

    runtime = SimpleNamespace(entity_manager=SimpleNamespace(get=get))
    monkeypatch.setattr(
        "sibyl_core.services.graph.get_surreal_graph_runtime", AsyncMock(return_value=runtime)
    )

    for entity_id in ("task_missing", *rows):
        assert await call("manage", action=action, entity_id=entity_id) == (
            True,
            f"{MASKED} manage: Entity not found: {entity_id}",
        )


@pytest.mark.asyncio
async def test_a_hidden_memory_reads_exactly_like_a_missing_one(
    caller: mcp_context.McpContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = {
        "raw_private": SimpleNamespace(
            memory_scope=MemoryScope.PRIVATE, principal_id="someone-else", scope_key=None
        ),
        "raw_elsewhere": SimpleNamespace(
            memory_scope=MemoryScope.PROJECT, principal_id="someone-else", scope_key="project-x"
        ),
    }

    async def get_raw_memory(*, organization_id: str, memory_id: str) -> SimpleNamespace | None:
        return rows.get(memory_id)

    monkeypatch.setattr(management, "get_raw_memory", get_raw_memory)
    monkeypatch.setattr(management, "get_raw_memory_by_source_id", AsyncMock(return_value=None))

    for memory_id in ("raw_missing", *rows):
        assert await call(
            "manage",
            action="correct_memory",
            entity_id=memory_id,
            data={"action": "wrong", "reason": "It never happened."},
        ) == (True, f"{MASKED} manage: Entity not found: {memory_id}")
