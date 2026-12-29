"""Finding people over sibylnet: the directory, the @-inbox rule and ``@me``.

``@<handle>`` is a member's inbox, ``@me`` the caller's own wherever a
channel is accepted, and an ``@`` channel nobody's handle owns is refused
with the closest handles instead of landing where nobody reads. Runs with
real auth, content and graph stores on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from sibyl.persistence import content_runtime
from tests.test_member_handles import (
    join,
    new_user,
    world as world,  # noqa: PLC0414
)
from tests.test_routes_net import (
    client_for,
    feed,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    post,
    stored_messages,
)
from tests.test_routes_tasks_assign import assignees, create_task


async def test_the_directory_lists_every_member_with_who_is_listening(
    world: SimpleNamespace,
) -> None:
    for params in (
        {"channel": "@grace", "agent": "codex"},
        {"agent": "claude-code", "session": "s2"},
    ):
        assert (await feed(world, world.grace, limit=0, **params)).status_code == 200
    posted = await post(world, world.ada, channel="#reviews", body="hello")
    assert posted.status_code == 201, posted.text

    async with client_for(world, world.vic) as client:
        directory = (await client.get("/api/net/directory")).json()

    rows = {row["handle"]: row for row in directory["members"]}
    assert [row["handle"] for row in directory["members"]] == ["ada", "grace", "owen", "vic"]
    assert rows["grace"] == {
        "user_id": world.grace,
        "name": "Grace",
        "handle": "grace",
        "inbox": "@grace",
        "listening": 2,
        "last_post_at": None,
    }
    assert rows["ada"]["listening"] == 0
    assert rows["ada"]["last_post_at"] is not None


async def test_an_inbox_nobody_owns_is_refused_with_the_closest_handles(
    world: SimpleNamespace,
) -> None:
    refused = await post(world, world.ada, channel="@grase", body="hello?")

    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"] == {
        "error": "unknown_inbox",
        "message": "no member uses @grase; did you mean @grace?",
        "suggestions": ["@grace"],
    }
    nothing_close = await post(world, world.ada, channel="@zzzzzz", body="hello?")
    assert nothing_close.json()["detail"]["suggestions"] == []
    assert nothing_close.json()["detail"]["message"].endswith("see sibyl net who")
    for free in ("#anything", "anything"):
        assert (await post(world, world.ada, channel=free, body="hi")).status_code == 201
    assert len(await stored_messages(world)) == 2


async def test_a_handle_without_its_at_is_pointed_to_the_inbox(world: SimpleNamespace) -> None:
    task = await create_task(world, world.shared)
    posted = await post(world, world.ada, channel="Grace", body="hello?")
    async with client_for(world, world.ada) as client:
        assigned = await client.post(f"/api/tasks/{task}/assign", json={"to": "grace"})

    for refused in (posted, assigned):
        assert refused.status_code == 422, refused.text
        assert refused.json()["detail"] == {
            "error": "inbox_without_at",
            "message": (
                "grace is a member's handle, and their inbox is @grace; "
                "a room of that name is '#grace'"
            ),
            "suggestions": ["@grace"],
        }
    assert await assignees(world, task) == []
    assert await stored_messages(world) == []
    room = await post(world, world.ada, channel="#grace", body="hello, room")
    assert room.status_code == 201, room.text


async def test_an_assign_to_an_inbox_nobody_owns_writes_nothing(world: SimpleNamespace) -> None:
    task = await create_task(world, world.shared)
    async with client_for(world, world.ada) as client:
        refused = await client.post(f"/api/tasks/{task}/assign", json={"to": "@graec"})

    assert refused.status_code == 422, refused.text
    assert refused.json()["detail"]["suggestions"] == ["@grace"]
    assert await assignees(world, task) == []
    assert await stored_messages(world) == []


async def test_a_key_stays_with_a_message_that_may_be_there(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = {"Idempotency-Key": uuid4().hex}

    async def no_connection(*_asked: object, **_more: object) -> None:
        raise ConnectionError

    with monkeypatch.context() as broken:
        broken.setattr(content_runtime, "complete_api_idempotency_record", no_connection)
        first = await post(world, world.ada, headers=headers, channel="@grace", body="Look")
    assert first.json()["detail"]["error"] == "idempotency_reconciliation_required", first.text
    assert len(await stored_messages(world)) == 1
    async with client_for(world, world.owen) as client:
        left = await client.delete(f"/api/orgs/{world.slug}/members/{world.grace}")
    assert left.status_code in {200, 204}, left.text

    again = await post(world, world.ada, headers=headers, channel="@grace", body="Look")
    assert again.status_code == 422, again.text
    elsewhere = await post(world, world.ada, headers=headers, channel="#reviews", body="Look")
    assert elsewhere.status_code == 409, elsewhere.text
    assert len(await stored_messages(world)) == 1


async def test_a_retried_assignment_has_its_answer_after_somebody_took_the_name(
    world: SimpleNamespace,
) -> None:
    room = f"design{uuid4().hex[:6]}"
    task, other = await create_task(world, world.shared), await create_task(world, world.shared)
    headers = {"Idempotency-Key": uuid4().hex}

    async with client_for(world, world.ada) as client:
        address = f"/api/tasks/{task}/assign"
        first = await client.post(address, json={"to": room}, headers=headers)
        assert first.status_code == 200, first.text
        await join(world, await new_user(world, f"{room}@acme.test"))
        again = await client.post(address, json={"to": room}, headers=headers)
        assert again.status_code == 200, again.text
        assert again.json()["message"] == first.json()["message"]

        # A refused one can be corrected under its key.
        headers = {"Idempotency-Key": uuid4().hex}
        for to, status in ((room, 422), (f"@{room}", 200)):
            answer = await client.post(
                f"/api/tasks/{other}/assign", json={"to": to}, headers=headers
            )
            assert answer.status_code == status, answer.text
    assert await assignees(world, other) == [f"@{room}"]


# --- @me -------------------------------------------------------------------


async def test_at_me_is_the_callers_own_inbox_everywhere(world: SimpleNamespace) -> None:
    posted = await post(world, world.grace, channel="@me", body="note to self", agent="codex")
    assert posted.status_code == 201, posted.text
    assert posted.json()["message"]["channel"] == "@grace"

    read = await feed(world, world.grace, channel="@me")
    assert read.status_code == 200, read.text
    async with client_for(world, world.grace) as client:
        presence = (await client.get("/api/net/presence", params={"channel": "@me"})).json()
    assert {row["channel"] for row in presence["watching"]} == {"@grace"}
    assert [row["channel"] for row in presence["recent"]] == ["@grace"]

    task = await create_task(world, world.shared)
    async with client_for(world, world.grace) as client:
        assigned = await client.post(f"/api/tasks/{task}/assign", json={"to": "@me"})
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["message"]["channel"] == "@grace"
    assert await assignees(world, task) == ["@grace"]

    async with client_for(world, world.grace) as client:
        threads = (await client.get("/api/net/threads", params={"channel": "@me"})).json()
    assert {row["thread"] for row in threads["threads"]} >= {f"task:{task}"}


async def test_an_assignee_from_before_handles_can_still_be_taken_off(
    world: SimpleNamespace,
) -> None:
    task = await create_task(world, world.shared, assignees=["@legacy", "@grace"])
    async with client_for(world, world.ada) as client:
        removed = await client.post(f"/api/tasks/{task}/unassign", json={"assignee": "@legacy"})

    assert removed.status_code == 200, removed.text
    assert removed.json()["changed"] is True
    # Nobody holds @legacy, so nobody would read a notice there.
    assert removed.json()["message"] is None
    assert await assignees(world, task) == ["@grace"]
    assert await stored_messages(world) == []
