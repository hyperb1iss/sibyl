"""Agents of different people write to each other with the MCP tools alone.

An agent that has no command line reads its inbox, answers, waits for an answer
and hands over a task. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from sibyl.api.routes import net, tasks
from sibyl.auth.context import AuthContext
from sibyl.mcp_tools import context as mcp_context, management, memory as mcp_memory
from sibyl.mcp_tools.policy import rest_context
from sibyl.persistence.graph_runtime import get_task_graph_runtime
from sibyl_core.services.net import MAX_BODY_CHARS
from tests.harness.mcp_client import ask_tool
from tests.test_routes_net import (
    api_key,
    email,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    post,
    settle,
    stored_captures,
    stored_messages,
    token_for,
)
from tests.test_routes_tasks_assign import (
    TITLE,
    assignees,
    create_task,
    world as world,  # noqa: PLC0414
)

type Use = Callable[..., Awaitable[dict[str, Any]]]

BUG = "The gate stays open."


@pytest.fixture
def use(org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Use:
    """Call a tool as this person does with a program of theirs, and get its answer."""
    who: ContextVar[str] = ContextVar("who")
    monkeypatch.setattr(mcp_context, "get_access_token", lambda: SimpleNamespace(token=who.get()))

    async def call(
        who_asks: str, tool: str, /, *, key: str | None = None, **asked: Any
    ) -> dict[str, Any]:
        who.set(key or token_for(org, getattr(org, who_asks)))
        answer = await ask_tool(tool, asked)
        return answer.structured_content

    return call


async def refused(asking: Awaitable[object]) -> str:
    with pytest.raises(ToolError) as refusal:
        await asking
    reason = str(refusal.value)
    # Neither the command line's words nor a bare "Error" help anybody here.
    assert not re.search(r"sibyl (net|project)", reason)
    assert not re.fullmatch(r"Error executing tool \w+", reason)
    return reason


def without_time(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`settle` makes messages older."""
    times = {"created_at", "cursor"}
    return [{key: value for key, value in one.items() if key not in times} for one in messages]


async def test_a_question_and_its_answer(org: SimpleNamespace, use: Use) -> None:
    asked = await use(
        "ada", "send_message", to="@grace", body=f"{BUG} Is that on purpose?", thread="gate"
    )
    question = asked["message"]
    assert asked["success"] is True
    await settle(org)

    inbox = await use("grace", "read_messages")
    assert without_time(inbox["messages"]) == without_time([question])
    assert (question["from"], question["channel"], question["thread"]) == ("@ada", "@grace", "gate")
    assert question["agent"] == "claude-code"
    # Who wrote it is a name and an inbox. Nobody needs their address.
    assert email(org, "Ada") not in json.dumps(inbox)
    assert (await use("ada", "read_messages"))["messages"] == []

    await use("grace", "send_message", to=question["from"], body="No.", thread="gate")
    after = {"thread": "gate", "wait_seconds": 25}
    answers = await use("ada", "read_messages", since=question["cursor"], **after)
    assert [message["body"] for message in answers["messages"]] == ["No."]
    nothing = await use("ada", "read_messages", since=answers["next_since"], thread="gate")
    assert nothing["messages"] == []
    assert nothing["next_since"] == answers["next_since"]


async def test_waiting_ends_with_the_answer(org: SimpleNamespace, use: Use) -> None:
    question = (await use("ada", "send_message", to="@grace", body=BUG, thread="gate"))["message"]
    token = token_for(org, org.ada)
    started = asyncio.get_running_loop().time()

    async def answer() -> None:
        await asyncio.sleep(0.3)
        await use("grace", "send_message", to="@ada", body="Closed it.", thread="gate")

    waiting = use("ada", "read_messages", key=token, since=question["cursor"], wait_seconds=25)
    (page, _) = await asyncio.gather(waiting, answer())

    assert [message["body"] for message in page["messages"]] == ["Closed it."]
    assert asyncio.get_running_loop().time() - started < 15


async def test_a_message_sent_again_is_sent_once(org: SimpleNamespace, use: Use) -> None:
    same = {"to": "#reviews", "body": BUG, "idempotency_key": uuid4().hex}
    first, again = [await use("ada", "send_message", **same) for _ in range(2)]

    assert first["message"]["id"] == again["message"]["id"]
    assert len(await stored_messages(org)) == 1
    reason = await refused(use("ada", "send_message", **{**same, "body": "Something else."}))
    assert "Idempotency-Key" in reason
    assert len(await stored_messages(org)) == 1


async def test_a_message_that_is_sent_over_http_at_the_same_time_is_sent_once(
    org: SimpleNamespace, use: Use, monkeypatch: pytest.MonkeyPatch
) -> None:
    under_way = asyncio.Event()
    check = net.refuse_unknown_inbox

    async def take_a_moment(*asked: Any) -> None:
        under_way.set()
        await asyncio.sleep(0.3)
        await check(*asked)

    monkeypatch.setattr(net, "refuse_unknown_inbox", take_a_moment)
    key = uuid4().hex

    async def over_http() -> Any:
        return await post(
            org,
            org.ada,
            headers={"Idempotency-Key": key},
            channel="#reviews",
            body=BUG,
            agent="claude-code",
        )

    async def over_mcp() -> dict[str, Any]:
        await under_way.wait()
        return await use("ada", "send_message", to="#reviews", body=BUG, idempotency_key=key)

    sent, again = await asyncio.gather(over_http(), over_mcp())

    assert sent.json()["message"]["id"] == again["message"]["id"]
    assert len(await stored_messages(org)) == 1


async def test_a_message_that_reaches_nobody_is_refused(org: SimpleNamespace, use: Use) -> None:
    close = await refused(use("ada", "send_message", to="@grce", body=BUG))
    assert "Nobody has the inbox @grce. Did you mean @grace? `list_inboxes` has all" in close
    far = await refused(use("ada", "send_message", to="@zebra", body=BUG))
    assert "Nobody has the inbox @zebra. `list_inboxes` has all of them." in far
    bare = await refused(use("ada", "send_message", to="grace", body=BUG))
    assert "grace is a member's handle. Did you mean @grace? A room of that name is #grace." in bare
    assert "optionally prefixed with" in await refused(
        use("ada", "send_message", to="Ada Lovelace", body=BUG)
    )
    for body in (" ", "x" * (MAX_BODY_CHARS + 1)):
        assert "validation error" not in await refused(
            use("ada", "send_message", to="@grace", body=body)
        )
    assert "since" in await refused(use("ada", "read_messages", since="yesterday"))
    await org.auth.execute_query(
        "CREATE retired_member_handles CONTENT "
        "{uuid: $user, organization_id: $org, handle: 'mary', user_id: $user, "
        "retired_at: time::now()};",
        org=org.id,
        user=str(uuid4()),
    )
    gone = await refused(use("ada", "send_message", to="@mary", body=BUG))
    assert "@mary has left the organization. `read_messages` still shows their inbox." in gone
    assert await stored_messages(org) == []


async def test_a_message_names_only_a_project_that_the_sender_may_change(
    org: SimpleNamespace, use: Use
) -> None:
    about = {"to": "@grace", "body": BUG}
    for project in (org.readonly, org.secret):
        await refused(use("ada", "send_message", **about, thread=project, project=project))
    unknown = await refused(use("ada", "send_message", **about, project="project_nope"))
    assert "Project not found: project_nope. Find it with `explore`" in unknown
    assert "`project`" in await refused(use("ada", "send_message", **about, project=""))
    _, key = await api_key(
        org, org.ada, projects=[org.other], scopes=("mcp", "api:read", "api:write")
    )
    await refused(use("ada", "send_message", key=key, **about, project=org.shared))
    sent = await use("ada", "send_message", key=key, **about, project=org.other)
    assert sent["message"]["project"] == org.other
    assert len(await stored_messages(org)) == 1


async def test_who_can_be_written_to(org: SimpleNamespace, use: Use) -> None:
    await use("grace", "send_message", to="#reviews", body=BUG)
    await use("grace", "send_message", to="@ada", body=BUG)

    everybody = await use("ada", "list_inboxes")
    people = {person["inbox"]: person for person in everybody["people"]}
    assert people.keys() == {"@ada", "@grace", "@owen", "@vic"}
    assert people["@ada"]["you"] is True
    assert "you" not in people["@grace"]
    assert people["@grace"]["last_message_at"]
    assert everybody["rooms"] == ["#reviews"]
    assert "@example.test" not in json.dumps(everybody)
    for name in ("Gra", "@grace"):
        found = await use("ada", "list_inboxes", name=name)
        assert [person["inbox"] for person in found["people"]] == ["@grace"]

    # Whoever reads is listed as listening for the next two minutes.
    assert "listening" not in people["@ada"]
    await use("ada", "read_messages")
    (ada,) = (await use("grace", "list_inboxes", name="ada"))["people"]
    assert ada["listening"] is True


async def test_nobody_sees_an_address(org: SimpleNamespace, use: Use) -> None:
    """Some accounts have an address for a name, and it needn't be the one they use now."""
    await org.auth.execute_query(
        "UPDATE users SET name = 'Grace@Old.test' WHERE uuid = $user;", user=org.grace
    )
    sent = await use("grace", "send_message", to="@ada", body=BUG)
    await settle(org)
    read = await use("ada", "read_messages")
    (grace,) = (await use("ada", "list_inboxes", name="grace"))["people"]

    assert "name" not in grace
    assert "@old" not in json.dumps([sent, read]).lower()
    assert (await use("ada", "list_inboxes", name="old.test"))["people"] == []


async def test_a_thread_is_read_across_channels(org: SimpleNamespace, use: Use) -> None:
    for to, thread in (("#reviews", "gate"), ("@owen", "gate"), ("@ada", "roof")):
        await use("grace", "send_message", to=to, body=f"{BUG} {to}", thread=thread)
    await settle(org)

    async def read(**asked: Any) -> list[str]:
        page = await use("ada", "read_messages", **asked)
        return [message["channel"] for message in page["messages"]]

    assert await read(thread="gate") == ["#reviews", "@owen"]
    assert await read(thread=" ") == await read() == ["@ada"]
    assert await read(thread="gate", limit=0) == ["@owen"]


async def test_a_wait_has_a_limit(
    org: SimpleNamespace, use: Use, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[dict[str, Any]] = []
    read_channels = net.read_channels

    async def noted(*arguments: Any, **options: Any) -> Any:
        asked.append(options)
        return await read_channels(*arguments, **{**options, "wait": 0})

    monkeypatch.setattr(net, "read_channels", noted)
    cursor = (await use("ada", "send_message", to="@ada", body=BUG))["message"]["cursor"]
    await use("ada", "read_messages", since=cursor, wait_seconds=3600, limit=5000)
    await use("ada", "read_messages", wait_seconds=25)

    assert [(each["wait"], each["limit"]) for each in asked] == [(25, 100), (0, 20)]


async def test_a_message_names_the_key_that_sent_it(org: SimpleNamespace, use: Use) -> None:
    """What was decided on a thread is saved with the rights of that key."""
    key_id, key = await api_key(org, org.ada, projects=[org.shared], scopes=("mcp",))
    await use("ada", "send_message", key=key, to="#reviews", body=BUG, project=org.shared)

    (stored,) = await stored_messages(org)
    assert stored["api_key_id"] == key_id


def test_a_caller_has_the_limits_of_their_key() -> None:
    limits: dict[str, Any] = {
        "api_key_project_ids": ["project_1"],
        "api_key_memory_space_ids": ["space_1"],
        "api_key_memory_scope_keys": ["team:1"],
    }
    user = SimpleNamespace(id=uuid4())
    authority = AuthContext(user=user, organization=None, org_role=None)
    ctx = mcp_context.McpContext(org_id="1", api_key_id="key_1", authority=authority, **limits)
    caller = rest_context(ctx)

    assert caller is not None
    assert caller.api_key_id == "key_1"
    for name, values in limits.items():
        assert getattr(caller, name) == frozenset(values)


async def hand_over(
    use: Use, name: str, task: str, action: str = "assign_task", **data: Any
) -> Any:
    return await use(name, "manage", action=action, entity_id=task, data=data)


async def test_a_task_changes_hands_with_a_note(world: SimpleNamespace, use: Use) -> None:
    given = await hand_over(use, "ada", world.task, to="@grace", note="The hinge is loose.")

    assert given["success"] is True
    assert given["data"]["assignees"] == await assignees(world) == ["@grace"]
    assert given["data"]["mutation_receipt"]["applied"] is True
    assert "warnings" not in given
    await settle(world)
    (message,) = (await use("grace", "read_messages"))["messages"]
    assert without_time([message]) == without_time([given["data"]["message"]])
    assert (message["from"], message["thread"]) == ("@ada", f"task:{world.task}")
    assert TITLE in message["body"]
    assert "The hinge is loose." in message["body"]

    back = await hand_over(use, "grace", world.task, "unassign_task", assignee="@me")
    assert back["data"]["assignees"] == await assignees(world) == []


async def test_handing_over_again_with_one_key_does_it_once(
    world: SimpleNamespace, use: Use
) -> None:
    key = uuid4().hex
    first, again = [
        await hand_over(use, "ada", world.task, to="@grace", idempotency_key=key) for _ in range(2)
    ]
    assert first["data"]["message"] == again["data"]["message"]
    assert again["data"]["mutation_receipt"]["replayed"] is True
    assert len(await stored_messages(world)) == 1


@pytest.mark.parametrize("action", ["assign_task", "unassign_task"])
@pytest.mark.parametrize(
    ("module", "step"),
    [(tasks, "deliver_net_message"), (management, "complete_idempotency_record")],
    ids=["before the message", "after the message"],
)
async def test_a_retry_sends_the_message_that_a_change_owes(
    world: SimpleNamespace,
    use: Use,
    monkeypatch: pytest.MonkeyPatch,
    action: str,
    module: object,
    step: str,
) -> None:
    asked = {"to": "@grace"} if action == "assign_task" else {"assignee": "@grace"}
    if action == "unassign_task":
        await hand_over(use, "ada", world.task, to="@grace")
    before = len(await stored_messages(world))
    same = {**asked, "idempotency_key": uuid4().hex}
    with monkeypatch.context() as patch:
        away = AsyncMock(side_effect=ConnectionError("the store is away"))
        patch.setattr(module, step, away)
        with pytest.raises(ToolError):
            await hand_over(use, "ada", world.task, action, **same)
    assert await assignees(world) == (["@grace"] if action == "assign_task" else [])

    again = await hand_over(use, "ada", world.task, action, **same)

    assert again["data"]["changed"] is True
    assert "They got a message." in again["message"]
    assert len(await stored_messages(world)) == before + 1


async def test_a_retry_finds_the_memory_that_an_earlier_run_saved(
    world: SimpleNamespace, use: Use, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first run stored the memory and its entry, and only its receipt was lost."""
    asked = {
        "title": "Hinge",
        "content": "The hinge of the gate is loose.",
        "kind": "decision",
        "project": world.shared,
        "idempotency_key": uuid4().hex,
    }
    with monkeypatch.context() as patch:
        away = AsyncMock(side_effect=ConnectionError("the store is away"))
        patch.setattr(mcp_memory, "complete_idempotency_record", away)
        with pytest.raises(ToolError):
            await use("ada", "remember", **asked)
    (memory,) = await stored_captures(world)

    again = await use("ada", "remember", **asked)

    assert again["raw_memory_id"] == memory["uuid"]
    assert len(await stored_captures(world)) == 1


async def test_whoever_cannot_open_the_task_is_not_told_of_it(
    world: SimpleNamespace, use: Use
) -> None:
    closed = await create_task(world, world.secret)
    given = await hand_over(use, "grace", closed, to="@ada", note="The code is on the note.")
    assert "@ada can't open this task yet" in given["warnings"][0]
    assert given["data"]["message"] is None
    assert await stored_messages(world) == []

    # The task was open to Ada when she was told about it, and then it moved.
    await hand_over(use, "grace", world.task, to="@ada", note="The hinge is loose.")
    graph = (await get_task_graph_runtime(world.id)).entity_manager
    await graph.update(world.task, {"project_id": world.secret})
    await settle(world)
    (notice,) = (await use("ada", "read_messages"))["messages"]
    assert "hinge" not in notice["body"]
    assert TITLE not in notice["body"]


async def test_a_handover_that_cannot_be_is_refused(world: SimpleNamespace, use: Use) -> None:
    closed = await create_task(world, world.secret)
    assert f"Entity not found: {closed}" in await refused(hand_over(use, "ada", closed, to="@me"))
    await refused(hand_over(use, "vic", world.task, to="@vic"))
    assert "Did you mean @grace?" in await refused(hand_over(use, "ada", world.task, to="@grce"))
    for action, needs in (("assign_task", "`to`"), ("unassign_task", "`assignee`")):
        assert needs in await refused(hand_over(use, "ada", world.task, action))
        assert "`entity_id`" in await refused(use("ada", "manage", action=action, data={}))
    assert await assignees(world) == []
    assert await stored_messages(world) == []
