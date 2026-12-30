"""The MCP tools that change tasks and memories, with real stores."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest

from sibyl.api.idempotency import idempotency_request_hash, reserve_idempotency_record
from sibyl.mcp_tools import changes
from sibyl.persistence.graph_runtime import get_entity_graph_runtime
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.surreal_content import get_raw_memory
from tests.test_citation_scope import HIDDEN, MISSING, READABLE, _citations, _ids, world as world  # noqa: PLC0414
from tests.test_mcp_messages_store import Use, refused, use as use  # noqa: PLC0414
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)


@pytest.fixture
async def epic(world: SimpleNamespace) -> str:
    runtime = await get_entity_graph_runtime(world.id)
    place = {"project_id": world.shared, "status": "planning"}
    await runtime.entity_manager.create_direct(
        Entity(id="epic_1", entity_type=EntityType.EPIC, name="Queues", metadata=place),
        generate_embedding=False,
    )
    return "epic_1"


async def test_a_rating_counts_for_what_the_caller_may_open(
    world: SimpleNamespace, use: Use
) -> None:
    named = _ids(world, (*READABLE, *HIDDEN, *MISSING))
    # `remember` returns a memory's ID without what stands in front of it elsewhere.
    named[1] = named[1].removeprefix("raw_memory:")

    answer = await use("ada", "cite", memory_ids=named)

    assert answer["success"] is True
    assert answer["message"] == f"2 of {len(named)} marked as helpful."
    # One that is there and closed looks like one that isn't there.
    assert [*answer["not_marked"]] == named[2:]
    assert len({*answer["not_marked"].values()}) == 1
    assert [await _citations(world, name) for name in READABLE] == [1, 1]
    assert [await _citations(world, name) for name in HIDDEN] == [0, 0, 0, 0]

    # A retry of the same rating isn't a second one.
    assert await use("ada", "cite", memory_ids=named) == answer
    assert [await _citations(world, name) for name in READABLE] == [1, 1]

    nothing = await use("ada", "cite", memory_ids=named[2:])
    assert (nothing["success"], nothing["message"]) == (False, "0 of 6 marked as helpful.")


async def test_what_misled_somebody_is_not_marked_as_helpful(
    world: SimpleNamespace, use: Use
) -> None:
    mine = world.raw["mine"]
    answer = await use("ada", "cite", memory_ids=[mine], misled=True)

    assert (answer["success"], answer["message"]) == (True, "1 of 1 marked as misleading.")
    memory = await get_raw_memory(organization_id=world.id, memory_id=mine)
    assert memory is not None
    assert memory.metadata["misled_count"] == 1
    assert not memory.metadata.get("citation_count")


async def test_a_rating_needs_somebody_who_may_write(world: SimpleNamespace, use: Use) -> None:
    told = await refused(use("vic", "cite", memory_ids=["decision_open"]))
    assert "organization_write_forbidden" in told
    assert await _citations(world, "decision_open") == 0


@pytest.mark.parametrize("tool", ["cite", "change_task"])
async def test_a_bare_id_names_a_memory_or_a_task(
    world: SimpleNamespace, use: Use, tool: str
) -> None:
    """`remember` returns a memory's ID bare, and a task made over REST has such an ID too."""
    graph = (await get_entity_graph_runtime(world.id)).entity_manager
    over_rest, hidden = str(uuid4()), str(uuid4())
    for task_id, project in ((over_rest, world.shared), (hidden, world.secret)):
        await graph.create_direct(
            Entity(
                id=task_id,
                entity_type=EntityType.TASK,
                name="Drain the queue",
                metadata={"project_id": project, "status": "done"},
            ),
            generate_embedding=False,
        )
    named = [over_rest, world.raw["mine"], hidden, world.raw["theirs"], world.raw["missing"]]

    if tool == "cite":
        answer = await use("ada", "cite", memory_ids=named)
        assert [*answer["not_marked"]] == named[2:]
        assert len({*answer["not_marked"].values()}) == 1
    else:
        answer = await use("ada", tool, action="complete", task_id="task_1", cited_ids=named)
        usage = answer["data"]["citation_usage"]
        assert [left["cited_id"] for left in usage["exclusions"]] == named[2:]
        assert {left["reason"] for left in usage["exclusions"]} == {"stamp_target_missing"}

    assert [await _citations(world, name) for name in (over_rest, "raw_memory:mine")] == [1, 1]
    assert [await _citations(world, name) for name in (hidden, "raw_memory:theirs")] == [0, 0]


async def test_a_rating_names_at_least_one_memory_and_not_too_many(
    world: SimpleNamespace, use: Use
) -> None:
    for memory_ids in ([], ["decision_open"] * 101):
        assert "memory_ids" in await refused(use("ada", "cite", memory_ids=memory_ids))
    assert await _citations(world, "decision_open") == 0


@pytest.mark.parametrize(
    ("asked", "said"),
    [
        (
            {"action": "start", "learnings": "Drain it."},
            "`start` takes `assignee`, `expected_revision`, not `learnings`.",
        ),
        ({"action": "assign", "to": "@ada", "reason": "Late."}, "not `reason`."),
        ({"action": "add_note"}, "`add_note` needs `note`."),
        ({"action": "add_note", "note": " "}, "`add_note` needs `note`."),
        ({"action": "update"}, "`fields` takes actual_hours, "),
        ({"action": "update", "fields": {"priorty": "high"}}, ", not priorty."),
        ({"action": "update", "fields": {"project_id": "x", "title": "Y"}}, ", not project_id."),
        ({"action": "assign", "to": "@ada", "expected_revision": 1}, "not `expected_revision`."),
        # A call for `manage`, which this tool replaces, and a slip.
        ({"action": "complete", "data": {"learnings": "Drain it."}}, "no parameter `data`. What"),
        ({"action": "complete", "learning": "Drain it."}, "`learning`. Did you mean `learnings`?"),
        # A client may send every argument that it knows, and null for what it has nothing for.
        ({"action": "complete", "learning": "Drain it.", "learnings": None}, "`learning`. Did"),
    ],
)
async def test_a_change_that_would_lose_something_is_not_made(
    world: SimpleNamespace, use: Use, asked: dict[str, object], said: str
) -> None:
    graph = (await get_entity_graph_runtime(world.id)).entity_manager
    before = await graph.get("task_1")
    reason = await refused(use("ada", "change_task", task_id="task_1", **asked))
    assert "Nothing was done" in reason
    assert said in reason
    assert (await graph.get("task_1")).revision == before.revision


async def test_an_epic_has_changes_of_its_own(world: SimpleNamespace, use: Use, epic: str) -> None:
    for asked, said in (
        ({"action": "block", "reason": "Late."}, "An epic has no `block`. It has: start, "),
        ({"action": "start", "assignee": "@ada"}, "`start` takes nothing else, not `assignee`."),
        ({"action": "update", "fields": {"due_date": "2027-01-01"}}, "target_date, title"),
    ):
        assert said in await refused(use("ada", "change_task", task_id=epic, **asked))

    changes = {
        "start": {},
        "update": {"fields": {"title": "Queues that drain"}},
        "add_note": {"note": "Two are left."},
        "complete": {"learnings": "Drain them first."},
    }
    for action, more in changes.items():
        answer = await use("ada", "change_task", task_id=epic, action=action, **more)
        assert answer["success"] is True, answer
    graph = (await get_entity_graph_runtime(world.id)).entity_manager
    row = await graph.get(epic)
    assert (row.name, row.metadata["status"]) == ("Queues that drain", "completed")

    dropped = {"action": "archive", "reason": "The new queue drains itself."}
    assert (await use("ada", "change_task", task_id=epic, **dropped))["success"] is True
    row = await graph.get(epic)
    assert row.metadata["status"] == "archived"
    assert row.metadata["archive_reason"] == dropped["reason"]


async def test_a_note_says_whose_agent_wrote_it(world: SimpleNamespace, use: Use) -> None:
    """The name comes from the account. No tool takes one."""
    for author in ("agent", "user"):
        asked = {"action": "add_note", "task_id": "task_1", "note": "Two are left."}
        answer = await use("ada", "change_task", **asked, author_type=author)
        said = answer["data"]
        assert (said["author_name"], said["author_type"]) == ("Ada", author)
    answer = await use("ada", "change_task", **asked, author_name="Grace")
    assert answer["data"]["author_name"] == "Ada"
    assert answer["ignored_arguments"] == ["author_name"]


async def test_a_note_does_not_show_an_address(world: SimpleNamespace, use: Use) -> None:
    """Some accounts have no other name than their address."""
    await world.auth.execute_query(
        "UPDATE users SET name = 'ada@example.com' WHERE uuid = $user;", user=world.ada
    )
    answer = await use(
        "ada", "change_task", action="add_note", task_id="task_1", note="Two are left."
    )
    assert answer["data"]["author_name"] == ""


async def test_a_retry_from_before_the_update_finds_its_answer(
    world: SimpleNamespace, use: Use
) -> None:
    """`manage` kept the hash of what was sent, so nothing else may count now either."""
    answer = await use(
        "ada", "change_task", action="start", task_id="task_1", idempotency_key="key-1"
    )
    assert answer["success"] is True
    record, claimed = await reserve_idempotency_record(
        organization_id=UUID(world.id),
        principal_id=str(world.ada),
        idempotency_key="key-1",
        method="MCP",
        path="mcp/manage/start_task",
        payload={},
        content_session=None,
    )
    assert not claimed
    sent = {"entity_id": "task_1", "data": {"idempotency_key": "key-1"}}
    assert record.request_hash == idempotency_request_hash(sent)


async def test_what_a_correction_needs_is_asked_for(world: SimpleNamespace, use: Use) -> None:
    named = {"memory_id": world.raw["mine"], "reason": "It moved."}
    for asked, said in (
        ({"action": "revise"}, "`revise` needs `revised_content`."),
        ({"action": "superseded"}, "`superseded` needs `other_memory_id`."),
        ({"action": "duplicate", "other_memory_id": ""}, "`duplicate` needs `other_memory_id`."),
        ({"action": "stale", "reason": " "}, "`stale` needs `reason`."),
        ({"action": "stale", "memory_id": ""}, "`stale` needs `memory_id`."),
        ({"action": "stale", "revised_content": "New."}, "takes nothing else, not `revised_cont"),
    ):
        reason = await refused(use("ada", "correct_memory", **{**named, **asked}))
        assert "Nothing was done: " in reason
        assert said in reason
    memory = await get_raw_memory(organization_id=world.id, memory_id=world.raw["mine"])
    assert memory is not None
    assert memory.revision == 1


async def test_what_a_crawl_needs_is_asked_for(world: SimpleNamespace, use: Use) -> None:
    for asked, said in (
        ({"action": "crawl"}, "`crawl` needs `url`."),
        ({"action": "sync"}, "`sync` needs `source_id`."),
        ({"action": "refresh", "url": "https://example.com"}, "`refresh` takes nothing else, "),
    ):
        assert said in await refused(use("ada", "crawl_docs", **asked))


CRAWL = {
    "url": "https://example.com/docs",
    "depth": 2,
    "max_pages": 9,
    "patterns": ["/api/*"],
    "exclude": ["/old/*"],
    "name": "Docs",
    "description": "How it works.",
    "generate_embeddings": False,
}


@pytest.mark.parametrize(
    ("tool", "asked", "stored_name", "entity_id", "data"),
    [
        (
            "change_task",
            {
                "action": "submit_review",
                "task_id": "task_1",
                "pr_url": "https://example.com/1",
                "commit_shas": ["1f7b35d"],
                "expected_revision": 3,
                "idempotency_key": "once",
            },
            "submit_review",
            "task_1",
            {
                "pr_url": "https://example.com/1",
                "commit_shas": ["1f7b35d"],
                "expected_revision": 3,
                "idempotency_key": "once",
            },
        ),
        (
            "change_task",
            {
                "action": "complete",
                "task_id": "task_1",
                "learnings": "Drain it.",
                "cited_ids": ["decision_open"],
                "actual_hours": 2,
            },
            "complete_task",
            "task_1",
            {"learnings": "Drain it.", "cited_ids": ["decision_open"], "actual_hours": 2},
        ),
        (
            "change_task",
            {
                "action": "update",
                "task_id": "task_1",
                "fields": {"title": "Drain it"},
                "expected_revision": 3,
            },
            "update_task",
            "task_1",
            {"title": "Drain it", "expected_revision": 3},
        ),
        (
            "change_task",
            {"action": "add_note", "task_id": "task_1", "note": "Two are left."},
            "add_note",
            "task_1",
            {"content": "Two are left.", "author_type": "agent"},
        ),
        (
            "correct_memory",
            {
                "action": "duplicate",
                "memory_id": "raw_memory:one",
                "reason": "Said twice.",
                "other_memory_id": "two",
                "expected_revision": 3,
                "idempotency_key": "once",
            },
            "correct_memory",
            "one",
            {
                "action": "duplicate",
                "reason": "Said twice.",
                "duplicate_of_source_id": "two",
                "expected_revision": 3,
                "idempotency_key": "once",
            },
        ),
        (
            "crawl_docs",
            {"action": "crawl", **CRAWL, "idempotency_key": "once"},
            "crawl",
            None,
            {**CRAWL, "idempotency_key": "once"},
        ),
        ("crawl_docs", {"action": "sync", "source_id": "docs"}, "sync", "docs", {}),
        (
            "crawl_docs",
            {
                "action": "link_graph",
                "source_id": "docs",
                "max_chunks": 9,
                "create_new_entities": False,
            },
            "link_graph",
            "docs",
            {"max_chunks": 9, "create_new_entities": False},
        ),
    ],
)
async def test_everything_that_was_asked_for_is_passed_on(
    world: SimpleNamespace,
    use: Use,
    monkeypatch: pytest.MonkeyPatch,
    tool: str,
    asked: dict[str, object],
    stored_name: str,
    entity_id: str | None,
    data: dict[str, object],
) -> None:
    done = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(changes, "_manage_mcp_action", done)

    await use("ada", tool, **asked)

    done.assert_awaited_once_with(action=stored_name, entity_id=entity_id, data=data)
    # `2` and `2.0` are equal here, and two requests to whoever compares them as text.
    assert json.dumps(done.await_args.kwargs["data"]) == json.dumps(data)
