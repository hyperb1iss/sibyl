"""What others read once somebody shares an entry that was private until now.

An entry is shared by saving its title again with another scope. Goes through
the routes with real workers, on both queues and both engines, as
test_saves_reach_the_store does.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from sibyl.api.app import create_api_app
from sibyl_core.errors import WriteRefusedError
from sibyl_core.models.entities import EntityType
from sibyl_core.services.graph_entity_store import _entity_record
from tests.queue_workers import Workers
from tests.test_routes_net import client_for
from tests.test_routes_private_rows_store import join_team
from tests.test_routes_task_notes_store import (
    create_work_item,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    world as world,  # noqa: PLC0414
)
from tests.test_saves_reach_the_store import long_text, workers as workers  # noqa: PLC0414

SECRET = "Zebrafinch"
OPEN = "Lanes drain first."
SAVES = ("?sync=true", "", "/bulk")

# Everything a person can have put on an entry, each with the word in it.
HELD: dict[str, Any] = {
    "description": f"{SECRET} is only for me.",
    "tags": [SECRET.lower()],
    "languages": [SECRET],
    "retrieval_keys": [f"{SECRET.upper()}_1"],
    "probes": [f"Who is {SECRET}?"],
}
HELD_IN_METADATA: dict[str, Any] = {
    "summary": f"{SECRET}, in short.",
    "learnings": [f"{SECRET} was wrong."],
    "feature": SECRET,
    "status": SECRET,
    "assignees": [SECRET],
    "because": {"of": SECRET},
}


def first_save(path: str) -> str:
    """A bulk save edits what a bulk save stored, and has no probes."""
    return path if path == "/bulk" else "?sync=true"


async def send(world: SimpleNamespace, path: str, **body: Any) -> httpx.Response:
    entry = {"name": "Plan", "entity_type": "decision", "skip_conflicts": True, **body}
    async with client_for(world, world.ada) as client:
        return await client.post(
            f"/api/entities{path}", json={"entities": [entry]} if path == "/bulk" else entry
        )


async def save(
    world: SimpleNamespace, path: str, scope: dict[str, str], **body: Any
) -> dict[str, Any]:
    metadata = {"project_id": world.shared, **scope, **body.pop("metadata", {})}
    answer = await send(world, path, metadata=metadata, **body)
    assert answer.status_code == 201, answer.text
    return answer.json()["entities"][0] if path == "/bulk" else answer.json()


async def edit(world: SimpleNamespace, entity_id: str, **changes: Any) -> dict[str, Any]:
    async with client_for(world, world.ada) as client:
        answer = await client.patch(f"/api/entities/{entity_id}", json=changes)
    assert answer.status_code == 200, answer.text
    return answer.json()


async def everything_read_by(world: SimpleNamespace, person: str, entity_id: str) -> str:
    async with client_for(world, person) as client:
        answers = [
            await client.get(f"/api/entities/{entity_id}"),
            await client.get("/api/entities", params={"page_size": 100}),
            await client.post("/api/search", json={"query": SECRET, "limit": 50}),
            await client.post("/api/search", json={"query": OPEN, "limit": 50}),
        ]
    assert [answer.status_code for answer in answers] == [200] * len(answers)
    # A search repeats the words that it was asked for.
    return "\n".join(json.dumps({**answer.json(), "query": ""}) for answer in answers).lower()


async def rows_that_say(world: SimpleNamespace, word: str) -> list[dict[str, Any]]:
    # The rows come with random ids, and a short word can turn up in one by chance.
    assert len(word) >= 8, word
    return [
        row
        for table in ("entity", "relates_to", "mentions")
        for row in await world.graph.client.execute_query(f"SELECT * FROM {table};")  # noqa: S608
        if word.lower() in json.dumps(row, default=str).lower()
    ]


@pytest.mark.parametrize("path", SAVES, ids=["sync", "queued", "bulk"])
@pytest.mark.parametrize("scope", ["project", "team"])
async def test_who_shares_an_entry_shows_nothing_that_they_do_not_send(
    world: SimpleNamespace, workers: Workers, path: str, scope: str
) -> None:
    held = {key: value for key, value in HELD.items() if path != "/bulk" or key != "probes"}
    private = await save(
        world,
        first_save(path),
        {"memory_scope": "private"},
        content=long_text(SECRET),
        metadata=HELD_IN_METADATA,
        **held,
    )
    assert private["left_out"] is None
    named = {"memory_scope": scope}
    if scope == "team":
        named["scope_key"] = await join_team(world, world.ada, world.grace)

    shared = await save(world, path, named, content=OPEN)
    await workers.finish()

    assert shared["id"] == private["id"]
    assert (shared["content"], shared["description"]) == (OPEN, OPEN)
    read = await everything_read_by(world, world.grace, shared["id"])
    assert OPEN.lower() in read
    assert SECRET.lower() not in read
    assert await rows_that_say(world, SECRET) == []
    # Ada hears what is gone, with the words.
    assert shared["left_out"] == held | HELD_IN_METADATA


async def test_an_entry_with_an_outdated_description_is_shared_without_it(
    world: SimpleNamespace, workers: Workers
) -> None:
    """A server of 1.8.0 left the description behind when the content was edited."""
    held = await save(world, "?sync=true", {"memory_scope": "private"}, content=OPEN)
    outdated = {"description": HELD["description"]}
    await world.graph.entity_manager.update(held["id"], outdated)

    shared = await save(world, "", {"memory_scope": "project"}, content="Lanes drain last.")
    await workers.finish()

    assert shared["left_out"] == outdated
    assert SECRET.lower() not in await everything_read_by(world, world.grace, shared["id"])


async def test_a_text_that_was_replaced_stays_private_when_its_entry_is_shared(
    world: SimpleNamespace, workers: Workers
) -> None:
    held = await save(world, "?sync=true", {"memory_scope": "private"}, content=HELD["description"])
    edited = await edit(world, held["id"], content=OPEN)
    assert edited["description"] == OPEN
    assert await rows_that_say(world, SECRET) == []

    shared = await save(world, "", {"memory_scope": "project"}, content="Lanes drain last.")
    await workers.finish()

    assert shared["left_out"] is None
    assert SECRET.lower() not in await everything_read_by(world, world.grace, shared["id"])


async def test_what_the_save_names_is_shared(world: SimpleNamespace, workers: Workers) -> None:
    await save(world, "?sync=true", {"memory_scope": "private"}, content=OPEN, **HELD)

    shared = await save(
        world,
        "",
        {"memory_scope": "project"},
        content=OPEN,
        tags=[],
        **{key: HELD[key] for key in ("description", "languages")},
    )
    await workers.finish()

    # Naming an empty list takes the tags off, and that isn't news.
    assert shared["left_out"] == {key: HELD[key] for key in ("retrieval_keys", "probes")}
    assert (shared["description"], shared["languages"]) == (HELD["description"], [SECRET])


async def test_an_entry_that_keeps_its_readers_keeps_what_the_save_leaves_out(
    world: SimpleNamespace, workers: Workers
) -> None:
    for scope in ("private", "project"):
        await save(world, "?sync=true", {"memory_scope": scope}, name=scope, content="Old.", **HELD)
        again = await save(world, "", {"memory_scope": scope}, name=scope, content=OPEN)
        await workers.finish()

        assert again["left_out"] is None
        stored = await world.graph.entity_manager.get(again["id"])
        assert (stored.description, stored.metadata["tags"]) == (HELD["description"], HELD["tags"])


@pytest.mark.parametrize("path", SAVES, ids=["sync", "queued", "bulk"])
@pytest.mark.parametrize("body", [{}, {"description": "Now for all."}], ids=["nothing", "partly"])
async def test_an_entry_is_not_shared_by_a_save_without_its_content(
    world: SimpleNamespace, workers: Workers, path: str, body: dict[str, str]
) -> None:
    world.app.exception_handlers[WriteRefusedError] = create_api_app().exception_handlers[
        WriteRefusedError
    ]
    held = await save(world, first_save(path), {"memory_scope": "private"}, content=SECRET)
    before = await world.graph.entity_manager.get(held["id"])

    metadata = {"project_id": world.shared, "memory_scope": "project"}
    answer = await send(world, path, metadata=metadata, **body)
    await workers.finish()

    assert (answer.status_code, "Send the content" in answer.text) == (400, True), answer.text
    assert SECRET not in answer.text
    assert await world.graph.entity_manager.get(held["id"]) == before


@pytest.mark.parametrize(
    ("scope", "body", "refusal"),
    [
        ("private", {}, (400, "entities[1]: Others can read this entry")),
        ("project", {"content": OPEN * 2_000}, (422, "entities[1]: atomic memories must be")),
    ],
    ids=["shared without its content", "too long for one passage"],
)
async def test_a_bulk_save_says_which_entry_was_refused(
    world: SimpleNamespace,
    workers: Workers,
    scope: str,
    body: dict[str, str],
    refusal: tuple[int, str],
) -> None:
    world.app.exception_handlers[WriteRefusedError] = create_api_app().exception_handlers[
        WriteRefusedError
    ]
    held = await save(world, "/bulk", {"memory_scope": scope}, content=SECRET)
    await edit(world, held["id"], atomic=True)
    entry = {"entity_type": "decision", "skip_conflicts": True}
    metadata = {"project_id": world.shared, "memory_scope": "project"}
    entries = [
        {**entry, "name": "Another plan", "content": OPEN, "metadata": metadata},
        {**entry, "name": "Plan", "metadata": metadata, **body},
    ]

    async with client_for(world, world.ada) as client:
        answer = await client.post("/api/entities/bulk", json={"entities": entries})
    await workers.finish()

    assert (answer.status_code, refusal[1] in answer.text) == (refusal[0], True), answer.text
    assert await rows_that_say(world, "Another plan") == []


# What a task holds beside its texts.
PROGRESS: dict[str, Any] = {
    "priority": "high",
    "complexity": "complex",
    "assignees": ["@ada", "@grace"],
    "due_date": "2027-03-01T00:00:00Z",
    "estimated_hours": 3.5,
}


async def share_a_finished_task(
    world: SimpleNamespace, epic: str, *, epic_is: str = "open", **named: Any
) -> SimpleNamespace:
    """What a private task held, what the save that shared it left out, and what others read."""
    held = await save(
        world,
        "?sync=true",
        {"memory_scope": "private"},
        entity_type="task",
        content=SECRET,
        metadata={**PROGRESS, "epic_id": epic},
    )
    async with client_for(world, world.ada) as client:
        await client.post(f"/api/tasks/{held['id']}/start")
        done = await client.post(f"/api/tasks/{held['id']}/complete", json={"learnings": SECRET})
        assert done.status_code == 200, done.text
        before = (await client.get(f"/api/entities/{held['id']}")).json()["metadata"]
        if epic_is == "private":
            private = {"memory_scope": "private", "principal_id": world.ada}
            await world.graph.entity_manager.update(epic, private)
        if epic_is == "gone":
            await world.graph.entity_manager.delete(epic)
        shared = await save(
            world, "", {"memory_scope": "project"}, entity_type="task", content=OPEN, metadata=named
        )
    assert shared["id"] == held["id"]
    async with client_for(world, world.grace) as client:
        after = (await client.get(f"/api/entities/{held['id']}")).json()["metadata"]
    return SimpleNamespace(id=held["id"], before=before, left_out=shared["left_out"], after=after)


@pytest.mark.parametrize("epic_is", ["open", "private", "gone"])
async def test_a_task_that_is_shared_stays_as_far_as_it_was(
    world: SimpleNamespace, workers: Workers, epic_is: str
) -> None:
    epic = await create_work_item(world, EntityType.EPIC)

    task = await share_a_finished_task(world, epic, epic_is=epic_is)
    await workers.finish()

    parent = {"epic_id": epic, "parent_task_id": epic}
    same = {**PROGRESS, "status": "done", **(parent if epic_is == "open" else {})}
    dates = ("started_at", "completed_at")
    assert {key: task.after.get(key) for key in same} == same
    assert all(task.after[key] == task.before[key] for key in dates)
    assert task.left_out == {
        "learnings": SECRET,
        "branch_name": task.before["branch_name"],
        **(parent if epic_is != "open" else {}),
    }
    listed = await world.graph.client.execute_query(
        "SELECT status, priority, epic_id FROM entity WHERE uuid = $id;", id=task.id
    )
    assert listed == [
        {"status": "done", "priority": "high", "epic_id": epic if epic_is == "open" else None}
    ]


async def test_what_the_save_names_about_a_task_wins(
    world: SimpleNamespace, workers: Workers
) -> None:
    old, new = [await create_work_item(world, EntityType.EPIC) for _ in range(2)]

    task = await share_a_finished_task(world, old, epic_id=new, priority="low")
    await workers.finish()

    named = {"epic_id": new, "parent_task_id": new, "priority": "low", "status": "done"}
    assert {key: task.after.get(key) for key in named} == named
    assert task.left_out.keys() == {"learnings", "branch_name"}


async def test_a_text_where_a_task_has_its_progress_is_not_shared(
    world: SimpleNamespace, workers: Workers
) -> None:
    """Metadata is free-form, so a row can hold any text under these names."""
    held = await save(
        world, "?sync=true", {"memory_scope": "private"}, entity_type="task", content=SECRET
    )
    texts = {"status": f"{SECRET} first", "due_date": f"after {SECRET}", "actual_hours": SECRET}
    await world.graph.entity_manager.update(held["id"], texts)

    shared = await save(world, "", {"memory_scope": "project"}, entity_type="task", content=OPEN)
    await workers.finish()

    assert shared["left_out"] == texts
    assert await rows_that_say(world, SECRET) == []


@pytest.mark.parametrize("in_one_piece", [False, True])
async def test_what_sibyl_knows_about_an_entry_survives_its_sharing(
    world: SimpleNamespace, workers: Workers, in_one_piece: bool
) -> None:
    """On a row from before 1.0 too, which holds a copy of its metadata in one piece."""
    held = await save(world, "?sync=true", {"memory_scope": "private"}, content="Old.")
    entity = await world.graph.entity_manager.get(held["id"])
    known = {"raw_source_ids": ["raw-1"], "lifecycle_flags": ["stale"], "modified_by": world.ada}
    words = {"because": SECRET, "correction_history": [{"action": "restore", "reason": SECRET}]}
    attributes = {**_entity_record(entity, group_id=world.id)["attributes"], **known, **words}
    copied = {
        "memory_scope": "private",
        "principal_id": world.ada,
        "metadata": json.dumps(attributes, default=str),
    }
    await world.graph.client.execute_query(
        "UPDATE entity SET retrieval_count = 7, attributes = $attributes WHERE uuid = $id;",
        id=held["id"],
        attributes=copied if in_one_piece else attributes,
    )
    before = await world.graph.entity_manager.get(held["id"])
    assert before.metadata | words == before.metadata

    shared = await save(world, "", {"memory_scope": "project"}, content=OPEN)
    await workers.finish()

    after = await world.graph.entity_manager.get(held["id"])
    assert shared["left_out"] == words
    assert {key: after.metadata.get(key) for key in known} == known
    assert (after.created_at, after.created_by) == (before.created_at, before.created_by)
    assert after.metadata["retrieval_count"] == 7
    assert after.revision > before.revision
    assert await rows_that_say(world, SECRET) == []


@pytest.mark.parametrize("cut", [False, True], ids=["whole", "excerpt"])
async def test_a_description_taken_from_the_content_follows_an_edit_of_it(
    world: SimpleNamespace, workers: Workers, cut: bool
) -> None:
    held = await save(
        world, "?sync=true", {}, content=long_text("Outdated") if cut else "Outdated."
    )

    edited = await edit(world, held["id"], content=f" {OPEN} ")

    assert (edited["content"], edited["description"]) == (OPEN, OPEN)
    assert await rows_that_say(world, "Outdated") == []


async def test_a_task_is_read_through_the_content_it_was_given_last(
    world: SimpleNamespace,
) -> None:
    task = await create_work_item(world, EntityType.TASK)
    text = long_text("Lanes")

    assert (await edit(world, task, content=text))["description"] == text


async def test_an_edit_of_the_content_leaves_a_description_that_somebody_wrote(
    world: SimpleNamespace,
) -> None:
    held = await save(world, "?sync=true", {}, content="Old.")

    both = await edit(world, held["id"], content=OPEN, description="By hand.")
    assert both["description"] == "By hand."
    assert (await edit(world, held["id"], content="Old."))["description"] == "By hand."
