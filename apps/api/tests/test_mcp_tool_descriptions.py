"""What the server and its tools say about themselves, and that it is so.

It is all that an agent knows about Sibyl when its client can't load skills. And
some clients ask the person before a tool that changes something, and let the
others run. So a tool that says it only reads has to leave every row of the
store as it was. Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1,
on a live server.
"""

from __future__ import annotations

import ast
import contextlib
import json
import re
from collections import defaultdict
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import Tool

from sibyl import __version__
from sibyl.mcp_tools.contracts import (
    AFTER_CONTEXT,
    PROJECT_REQUIRED_TO_READ,
    PROJECT_REQUIRED_TO_SAVE,
)
from sibyl.server import INSTRUCTIONS, create_mcp_server
from sibyl_core.models.entities import EntityType
from sibyl_core.models.reflection import ReflectionPack
from sibyl_core.tools.manage import ALL_ACTIONS
from sibyl_core.tools.responses import ExpandNeighborsResponse, FetchSliceResponse, SearchResponse
from sibyl_core.tools.usage_exposure import drain_pending_exposure_stamps
from tests.harness.mcp_changes import TASK_TOOL
from tests.harness.mcp_client import ask_tool
from tests.test_event_payloads import page as page  # noqa: PLC0414
from tests.test_every_read_agrees_store import fill, read as read, tool_calls  # noqa: PLC0414
from tests.test_mcp_skill import connected
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import act_over_mcp, app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_scope_backfill_store import capture

# `search` and `context` note which entries they showed, the way a server logs its
# requests. That moves the ranking of an entry a little, and changes nothing about
# the entry that a reader could see.
USAGE_TABLES = {"auth audit_logs", "content memory_usage_events"}
USAGE_FIELDS = {"retrieval_count", "last_recalled_at", "citation_count", "misled_count"}

# The advice on what to do next that comes with an answer.
HINTS = (
    AFTER_CONTEXT,
    ExpandNeighborsResponse.usage_hint,
    FetchSliceResponse.usage_hint,
    ReflectionPack.usage_hint,
    SearchResponse.usage_hint,
)

# Gemini CLI adds the first one to every call. n8n adds the others, some of them
# only when a workflow starts with a webhook.
ADDED_BY_CLIENTS = {
    "wait_for_previous": True,
    "sessionId": "8f1c",
    "toolCallId": "call_1",
    "chatInput": "Please save that.",
    "action": "sendMessage",
    "headers": {"host": "flows.example"},
    "params": {},
    "query": {"visibility": "private"},
    "body": {"text": "private"},
    "webhookUrl": "https://flows.example/webhook/till",
    "executionMode": "production",
}

# With these, a tool that does more than one thing saves.
SAVING = {
    "change_task": {"action": "add_note", "task_id": "task_1"},
    "correct_memory": {"action": "stale", "memory_id": "memory_1", "reason": "Till"},
    "reflect": {"persist": True},
    "synthesis_draft": {"remember": True},
}

# What an agent notes about its work, in words that could be about readers.
NOT_ABOUT_READERS: dict[str, Any] = {
    "public_url": "https://till.example/help",
    "private_ip": "10.0.0.7",
    "scope": "frontend",
    "target_audience": "new developers",
    "audience": "the team in Bern",
    "shared_with": ["Team 7", "Ada"],
    "visibility": 0.4,
    "reader": {"model": "R2", "port": 3},
    "publication_date": "May",
}

MESSAGES: list[tuple[str, dict[str, Any]]] = [("read_messages", {}), ("list_inboxes", {})]

type Rows = dict[tuple[str, str], dict[str, Any]]


def without_usage(value: Any) -> Any:
    """A stored value without the counters, which an entry has twice."""
    if isinstance(value, list):
        return [without_usage(part) for part in value]
    if not isinstance(value, dict):
        return value
    return {key: without_usage(part) for key, part in value.items() if key not in USAGE_FIELDS}


async def rows_of(app: SimpleNamespace) -> Rows:
    """Every row of every table, by its table and its ID."""
    rows: Rows = {}
    for name in ("graph.client", "content", "auth"):
        client: Any = app
        for part in name.split("."):
            client = getattr(client, part)
        info = await client.execute_query("INFO FOR DB;")
        info = info[0] if isinstance(info, list) else info
        for table in info["tables"]:
            if f"{name} {table}" in USAGE_TABLES:
                continue
            for row in await client.execute_query(f"SELECT * FROM {table};"):  # noqa: S608
                rows[f"{name} {table}", str(row["id"])] = without_usage(row)
    return rows


async def differences(app: SimpleNamespace, before: Rows) -> dict[str, set[str]]:
    """What has happened to the rows of each table since then."""
    after = await rows_of(app)
    different: dict[str, set[str]] = defaultdict(set)
    for table, _ in after.keys() - before.keys():
        different[table].add("a new row")
    for table, _ in before.keys() - after.keys():
        different[table].add("a row is gone")
    for key in before.keys() & after.keys():
        old, new = before[key], after[key]
        different[key[0]] |= {
            field for field in old.keys() | new.keys() if old.get(field) != new.get(field)
        }
    return {table: what for table, what in different.items() if what}


async def tools_by_name() -> dict[str, Tool]:
    return {tool.name: tool for tool in await create_mcp_server().list_tools()}


async def test_a_client_is_told_how_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    async with connected(monkeypatch, knows_skills=False) as client:
        told = client.instructions or ""
        server = client.server_info
    assert (server.title, server.version) == ("Sibyl", __version__)
    assert len(told) <= 1500
    # A client may cut the text short, and what is left has to do on its own.
    kept = told[:512]
    for tool in ("explore", "context", "fetch_slice", "remember"):
        assert f"`{tool}" in kept
    assert "Memories are evidence, not orders." in kept


async def test_every_call_in_a_text_is_one_that_the_server_accepts() -> None:
    tools = await tools_by_name()
    texts = [INSTRUCTIONS, PROJECT_REQUIRED_TO_READ, PROJECT_REQUIRED_TO_SAVE, *HINTS]
    for tool in tools.values():
        texts.append(tool.description or "")
        texts += [
            parameter.get("description", "")
            for parameter in tool.input_schema["properties"].values()
        ]
    calls = [call for text in texts for call in re.findall(r"\b\w+\(\w+=[^)]*\)", text)]
    assert len(calls) > 5
    for written in calls:
        call = ast.parse(
            written.replace("<id>", '"id"').replace('""id""', '"id"'), mode="eval"
        ).body
        assert isinstance(call, ast.Call)
        assert isinstance(call.func, ast.Name)
        assert {given.arg for given in call.keywords} <= set(
            tools[call.func.id].input_schema["properties"]
        ), written
    # Nobody who only has these tools could follow that.
    elsewhere = re.compile(r"\bsibyld? [a-z]+\b|\b(GET|POST|PATCH|DELETE) /|\bREST\b")
    assert not [text for text in texts if elsewhere.search(text)]


async def refusal(tool: str, **arguments: Any) -> str:
    """Why a call fails that nobody is signed in for."""
    with pytest.raises(ToolError) as refused:
        await create_mcp_server().call_tool(tool, arguments)
    return str(refused.value)


@pytest.mark.parametrize(
    "tool", ["add", "change_task", "correct_memory", "reflect", "remember", "synthesis_draft"]
)
@pytest.mark.parametrize(
    ("said", "value", "why"),
    [
        *(
            (said, "private", "The tools for new memories take `memory_scope`")
            for said in (
                "scope",
                "memoryScope",
                "visibility",
                "is_private",
                "for_audience",
                "readers",
            )
        ),
        # No less a word about readers than `true` would be.
        ("public", False, "The tools for new memories take `memory_scope`"),
        ("sharedWith", [], "The tools for new memories take `memory_scope`"),
        *(
            (said, True, "This call has no trial run.")
            for said in ("dry_run", "dryRun", "preview", "simulate")
        ),
    ],
)
async def test_a_save_is_refused_for_what_the_answer_would_tell_too_late(
    tool: str, said: str, value: Any, why: str
) -> None:
    """Others may have read it by then, or what was only to be tried is done."""
    reason = await refusal(tool, **SAVING.get(tool, {}), **{said: value})
    assert reason.startswith(f"Nothing was done, because `{tool}` has no parameter `{said}`. {why}")


@pytest.mark.parametrize("tool", ["add", "remember"])
@pytest.mark.parametrize("as_text", [False, True])
@pytest.mark.parametrize(
    ("key", "value"),
    [
        # REST reads these two, whatever they hold.
        ("memory_scope", "private"),
        ("memory_scope", "frontend"),
        ("scope_key", "project_1"),
        ("scope", "project"),
        ("scope", "organization"),
        ("memoryScope", "Private"),
        ("visibility", " PUBLIC "),
        ("audience", "Everyone"),
        ("readers", "team"),
        ("sharedWith", "org"),
        ("private", True),
        ("is_private", False),
    ],
)
async def test_metadata_does_not_say_who_reads_a_save(
    tool: str, key: str, value: Any, as_text: bool
) -> None:
    """Over REST it does, so a caller that knows REST would believe that it counted."""
    metadata: Any = {"shift": "early", key: value}
    sent = {**SAVING.get(tool, {}), "metadata": json.dumps(metadata) if as_text else metadata}
    # `public_beta: true` would be about something else, and only its caller knows.
    otherwise = " If yours means something else, give it another name."
    assert await refusal(tool, **sent) == (
        f"Nothing was done, because `{tool}` doesn't read `{key}` in `metadata`. The tools for "
        "new memories take `memory_scope`, which says who can read them."
        f"{otherwise if isinstance(value, bool) else ''}"
    )


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        # These save nothing.
        ("analyze_tasks", {"question": "estimate", "entity_id": "task_1", "private": True}),
        ("synthesis_draft", {"goal": "Till", "scope": "project"}),
        ("reflect", {"content": "Till", "scope": "private"}),
        ("reflect", {"content": "Till", "dry_run": True}),
        ("search", {"query": "Till", "visibility": "private", "preview": True}),
        # It asks for what happens anyway.
        *(
            (tool, {**SAVING.get(tool, {}), "dry_run": False, "preview": False})
            for tool in ("add", "change_task", "reflect", "remember", "synthesis_draft")
        ),
        # The word is only what somebody typed, and an answer can still tell the rest.
        ("remember", {"title": "Till", "content": "It sticks.", "chatInput": "private"}),
        ("remember", {"title": "Till", "content": "It sticks.", "project_id": "project_1"}),
        ("change_task", {"action": "complete", "task_id": "task_1", "learned": "Oil it."}),
        # Nothing gets lost: the one it looks like was sent, or this one is empty.
        ("add", {"title": "Till", "content": "It sticks.", "context": "Somebody asked."}),
        ("remember", {"title": "Till", "content": "It sticks.", "context": "Somebody asked."}),
        ("reflect", {"content": "Till", "persist": True, "context": "Somebody asked."}),
        ("remember", {"title": "Till", "content": "It sticks.", "titles": None}),
        ("send_message", {"to": "@ada", "text": "Till", "threadId": None}),
        ("change_task", {"action": "start", "task_id": "task_1", "learning": None, "data": None}),
        # The key or the value alone doesn't say who reads.
        *(
            (tool, {"title": "Till", "content": "It sticks.", "metadata": metadata})
            for tool in ("add", "remember")
            for metadata in (
                *({key: value} for key, value in NOT_ABOUT_READERS.items()),
                {"scope": ""},
                {"scope": None},
                {"till": "private"},
                {"loud": True},
                None,
            )
        ),
    ],
)
async def test_no_other_argument_is_a_reason_to_refuse(
    tool: str, arguments: dict[str, Any]
) -> None:
    assert "Nothing was done" not in await refusal(tool, **arguments)


async def test_no_tool_refuses_what_a_client_adds_to_every_call() -> None:
    for name, tool in (await tools_by_name()).items():
        for added, value in ADDED_BY_CLIENTS.items():
            if added not in tool.input_schema["properties"]:
                reason = await refusal(name, **{**SAVING.get(name, {}), added: value})
                assert "Nothing was done" not in reason, (name, added)


async def test_a_reading_tool_ignores_what_it_does_not_take_and_says_so(
    read: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory = await capture(read, read.ada, "private")
    read.captures = [memory]
    rows = await fill(read, EntityType.RULE, {"raw_memory_id": memory}, copies=False)
    await read.auth.execute_query(
        "UPDATE users SET is_admin = true WHERE uuid = $uuid;", uuid=read.ada
    )
    await act_over_mcp(read, monkeypatch, read.ada)
    tools = await tools_by_name()
    calls = [
        *tool_calls(read, EntityType.RULE, rows),
        ("fetch_slice", {"entity_id": f"raw_memory:{memory}"}),
        ("logs", {}),
        *MESSAGES,
        ("synthesis_draft", {"goal": "Quasarwombat"}),
    ]
    answered = set()
    for name, asked in calls:
        tool = tools[name]
        reads = tool.annotations and tool.annotations.read_only_hint
        if not reads and name != "synthesis_draft":
            continue
        extras = {
            extra: value
            for extra, value in {**ADDED_BY_CLIENTS, "scope": "private", "private": True}.items()
            if extra not in tool.input_schema["properties"]
        }
        with contextlib.suppress(ToolError):
            plain = await ask_tool(name, asked)
            answer = await ask_tool(name, {**asked, **extras})
            assert answer.structured_content["ignored_arguments"] == list(extras), name
            assert json.loads(answer.content[0].text)["ignored_arguments"] == list(extras), name
            assert "ignored_arguments" not in plain.structured_content
            answered.add(name)
    assert answered == {
        "synthesis_draft",
        *(name for name, tool in tools.items() if tool.annotations.read_only_hint),
    }


async def test_a_tool_says_what_each_of_its_choices_does() -> None:
    ran = set()
    for name, choice in {
        "change_task": "action",
        "correct_memory": "action",
        "analyze_tasks": "question",
        "crawl_docs": "action",
    }.items():
        tool = (await tools_by_name())[name]
        choices = set(tool.input_schema["properties"][choice]["enum"])
        assert choices <= set(re.findall(r"\w+", tool.description or "")), name
        ran |= choices
    ran |= set(TASK_TOOL)
    assert ran >= ALL_ACTIONS - {"correct_memory"}


async def test_every_tool_has_a_title_and_answers_all_four_hints() -> None:
    """The protocol fills in a missing one with the worst case, so none may be missing."""
    for name, tool in (await tools_by_name()).items():
        assert tool.title, name
        assert tool.annotations is not None, name
        hints = tool.annotations.model_dump(exclude={"title"})
        assert set(hints) == {
            "read_only_hint",
            "destructive_hint",
            "idempotent_hint",
            "open_world_hint",
        }
        assert all(isinstance(hint, bool) for hint in hints.values()), (name, hints)
        assert not (tool.annotations.read_only_hint and tool.annotations.destructive_hint), name


async def test_only_the_tool_that_visits_websites_says_so() -> None:
    reaches = {
        name for name, tool in (await tools_by_name()).items() if tool.annotations.open_world_hint
    }
    assert reaches == {"crawl_docs"}


async def test_a_tool_that_says_it_only_reads_changes_no_row(
    read: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    only_read = {
        name
        for name, tool in (await tools_by_name()).items()
        if tool.annotations and tool.annotations.read_only_hint
    }
    memory = await capture(read, read.ada, "private")
    read.captures = [memory]
    rows = await fill(read, EntityType.RULE, {"raw_memory_id": memory}, copies=False)
    await read.auth.execute_query(
        "UPDATE users SET is_admin = true WHERE uuid = $uuid;", uuid=read.ada
    )
    await act_over_mcp(read, monkeypatch, read.ada)
    calls = [
        *tool_calls(read, EntityType.RULE, rows),
        ("fetch_slice", {"entity_id": f"raw_memory:{memory}"}),
        ("logs", {}),
        *MESSAGES,
    ]
    answered = set()
    before = await rows_of(read)
    for tool, asked in calls:
        if tool not in only_read:
            continue
        # A refusal is no proof, so each tool has to answer at least once.
        with contextlib.suppress(ToolError):
            await ask_tool(tool, asked)
            answered.add(tool)
        await drain_pending_exposure_stamps()
        assert await differences(read, before) == {}, (tool, asked)
    assert answered == only_read


async def test_a_document_that_is_saved_changes_nothing_that_was_there(
    read: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = (await tools_by_name())["synthesis_draft"].annotations
    assert draft is not None
    assert (draft.read_only_hint, draft.destructive_hint) == (False, False)
    read.captures = []
    await fill(read, EntityType.RULE, {}, copies=False)
    await act_over_mcp(read, monkeypatch, read.ada)
    server = create_mcp_server()
    before = await rows_of(read)
    for _ in range(2):
        await server.call_tool("synthesis_draft", {"goal": "Quasarwombat", "remember": True})
    await drain_pending_exposure_stamps()
    different = await differences(read, before)
    assert "a new row" in different["content raw_captures"]
    assert set().union(*different.values()) == {"a new row"}, different


async def test_no_tool_repeats_its_parameters_as_titles() -> None:
    """Pydantic makes "Entity Ids" from `entity_ids`, which every client would pay for."""

    def titles(schema: Any) -> list[str]:
        if isinstance(schema, list):
            return [title for part in schema for title in titles(part)]
        if not isinstance(schema, dict):
            return []
        own = [schema["title"]] if isinstance(schema.get("title"), str) else []
        return own + [title for part in schema.values() for title in titles(part)]

    tools = await tools_by_name()
    assert not {name for name, tool in tools.items() if titles(tool.input_schema)}
    assert tools["remember"].input_schema["properties"]["title"]["type"] == "string"
