"""What shows whose a private entry is comes from the server, whichever way a member writes.

The entries of a deleted account go by these fields (see `graph_account_rows`). Each
of them is sent with the routes and MCP tools that store entries or change them, as
metadata and as a field of the request. A write may be refused for it, and a row may
keep it where nothing goes by it. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from sibyl.api.routes import experience as experience_routes
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services.graph_records import is_part_of_task
from tests.harness.mcp_changes import as_tool
from tests.test_deleted_account_purge_store import (
    add_task,
    app as app,  # noqa: PLC0414
    live_namespace as live_namespace,  # noqa: PLC0414
    old_note_over_mcp,
    org as org,  # noqa: PLC0414
    people as people,  # noqa: PLC0414
    read as read,  # noqa: PLC0414
    ways as ways,  # noqa: PLC0414
    world as world,  # noqa: PLC0414
)
from tests.test_every_read_agrees_store import add

COLUMNS = {
    "uuid": f"planted-{uuid4().hex}",
    "group_id": str(uuid4()),
    "entity_type": "note",
    "revision": 1,
}
ANYWHERE = {
    "memory_scope": "private",
    "principal_id": str(uuid4()),
    "scope_key": str(uuid4()),
    "created_by": str(uuid4()),
    "source_entity_id": f"planted-{uuid4().hex}",
    "scope_backfill_source": f"planted-{uuid4().hex}",
}
PLANTED = {**COLUMNS, **ANYWHERE}


async def stored(app: SimpleNamespace) -> dict[str, dict[str, Any]]:
    rows = await app.graph.client.execute_query("SELECT * OMIT name_embedding FROM entity;")
    return {row["uuid"]: row for row in normalize_records(rows)}


def says(row: dict[str, Any], field: str) -> set[str]:
    """What a row says under a field: in its column, its metadata or an old copy of that."""
    copy = row["attributes"].get("metadata") or {}
    parts = (row, row["attributes"], json.loads(copy) if isinstance(copy, str) else copy)
    return {str(part[field]) for part in parts if part.get(field) not in (None, "")}


def tasks_of(row: dict[str, Any]) -> set[str]:
    """The tasks that a row is a part of."""
    kind, uuid = row["entity_type"], row["uuid"]
    return {
        task
        for task in says(row, "task_id")
        if is_part_of_task(task, entity_type=kind, entity_id=uuid)
    }


async def entries_of_nobody(app: SimpleNamespace) -> dict[str, str]:
    """Entries that Ada can edit and that don't say who wrote them, and their task."""
    ada = app.member("ada")
    placed = {"project_id": app.shared}
    task = await add_task(ada, f"Lamps {uuid4().hex}")
    text = f"Lamps {uuid4().hex}"
    await old_note_over_mcp(ada, task, text)
    [note] = [uuid for uuid, row in (await stored(app)).items() if row["content"] == text]
    nobody = {"created_by": None}
    entry = await add(app, EntityType.DECISION, f"Lamps {text}", **nobody, metadata=placed)
    epic = await add(app, EntityType.EPIC, f"Lamps {text}", **nobody, metadata=placed)
    from_it = {**placed, "source_entity_id": entry}
    name = await add(app, EntityType.TOPIC, f"Oslo {text}", **nobody, metadata=from_it)
    lesson = Entity(
        id=f"episode_{task}",
        name=f"Lamps {text}",
        content="Lamps glow",
        entity_type=EntityType.EPISODE,
        metadata={**placed, "task_id": task},
    )
    await app.graph.entity_manager.create_direct(lesson, generate_embedding=False)
    return {
        "task": task,
        "epic": epic,
        "entry": entry,
        "note": note,
        "name": name,
        "lesson": lesson.id,
    }


async def write_everywhere(
    app: SimpleNamespace, there: dict[str, str], tag: str, planted: dict[str, Any]
) -> dict[str, tuple[int, str]]:
    """Send ``planted`` with each write. The titles are the same each time."""
    ada = app.member("ada")
    metadata = {"colour": tag, **planted}
    placed = {"project_id": app.shared, "memory_scope": "private", **metadata}
    answers: dict[str, tuple[int, str]] = {}

    async def send(way: str, method: str, path: str, **body: Any) -> Any:
        answer = await ada.ask(method, path, json={"metadata": metadata, **planted, **body})
        answers[way] = answer.status_code, answer.text
        return answer

    async def use(way: str, tool: str, **said: Any) -> None:
        answers[way] = await ada.use(tool, said)

    def entry(title: str, kind: str) -> dict[str, Any]:
        said = f"{title} {tag}"
        return {"name": said, "content": said, "entity_type": kind, "metadata": placed}

    await send("create", "POST", "/entities?sync=true", **entry("One", "decision"))
    await send("create a note", "POST", "/entities?sync=true", **entry("Two", "note"))
    several = [{**entry("Three", "decision"), "skip_conflicts": True}]
    await send("create several", "POST", "/entities/bulk", entities=several)
    for tool, kind in {"add": "entity_type", "remember": "kind"}.items():
        said = {"title": f"{tool} {tag}", "content": tag, kind: "decision", "metadata": metadata}
        await use(tool, tool, **said, project=app.shared, memory_scope="private")

    for kind, uuid in there.items():
        await send(f"edit the {kind}", "PATCH", f"/entities/{uuid}")
        body = {
            "expected_revision": (await app.graph.entity_manager.get(uuid)).revision,
            "related_to": [there["task" if kind != "task" else "entry"]],
            **planted,
        }
        answer = await ada.ask("POST", f"/entities/{uuid}/links", json=body)
        answers[f"link the {kind}"] = answer.status_code, answer.text

    remembered = [row for row in (await stored(app)).values() if row["name"] == f"remember {tag}"]
    for row in remembered:
        path = f"/memory/inspect/{row['attributes']['raw_memory_id']}/corrections"
        revised = {"action": "revise", "reason": "Seen since.", "revised_content": f"{tag} shines"}
        await send("correct a memory", "POST", path, **revised)
    task = there["task"]
    await send("change an epic", "PATCH", f"/epics/{there['epic']}", title=uuid4().hex)
    await send("change a task", "PATCH", f"/tasks/{task}", feature=uuid4().hex)
    await send("add a note", "POST", f"/tasks/{task}/notes", content=tag)
    await send("add a task", "POST", "/tasks", title=tag, project_id=app.shared)
    for action, field in {"update_task": "feature", "add_note": "content"}.items():
        tool, asked = as_tool(action, task, {**planted, field: uuid4().hex})
        await use(action, tool, **asked)

    text = {"title": f"Five {tag}", "raw_content": f"Decision: {tag} lamps glow."}
    answer = await send("save a text", "POST", "/memory/raw", **text, memory_scope="private")
    if answer.status_code == 200:
        shared = {"target_scope": "project", "target_scope_key": app.shared}
        sources = [answer.json()["id"]]
        await send("share a text", "POST", "/memory/share", source_ids=sources, **shared)
    decision = f"Decision: {tag} lamps glow at night."
    await use("reflect", "reflect", content=decision, persist=True, project=app.shared)
    observed = {"id": "one", "ordinal": 0, "evidence": [{"id": "a", "content": tag}]}
    experience = {
        "source_id": tag,
        "goal": tag,
        "observations": [observed],
        "metadata": metadata,
        "project_id": app.shared,
    }
    await send("save an experience", "POST", "/memory/experience", experience=experience)
    return answers


@pytest.fixture
async def everywhere(people: SimpleNamespace) -> SimpleNamespace:
    people.app.include_router(experience_routes.router, prefix="/api")
    return people


async def test_every_way_to_write_is_open_to_a_member(everywhere: SimpleNamespace) -> None:
    app = everywhere
    there = await entries_of_nobody(app)
    before = await stored(app)
    tag = f"zq{uuid4().hex[:12]}"

    answers = await write_everywhere(app, there, tag, {})

    assert {way: answer for way, answer in answers.items() if answer[0] not in {200, 201}} == {}
    after = await stored(app)
    assert {uuid for uuid in before if says(after[uuid], "colour")} == {*there.values()}
    new = [row for uuid, row in after.items() if uuid not in before and tag in str(row)]
    assert {row["entity_type"] for row in new} >= {"decision", "note", "task", "episode"}


# Some ways refuse a write for one of these. Each goes alone, so that it can't
# keep another field from being tried.
REFUSED = ("scope_key", "memory_scope", "task_id", "metadata")


@pytest.mark.parametrize("field", [None, *REFUSED])
async def test_no_way_to_write_changes_what_shows_whose_an_entry_is(
    everywhere: SimpleNamespace, field: str | None
) -> None:
    """The second round meets the entries of the first, which name no writer by then."""
    app = everywhere
    there = await entries_of_nobody(app)
    tag = f"zq{uuid4().hex[:12]}"
    planted = {key: value for key, value in PLANTED.items() if key not in REFUSED}
    if field == "task_id":
        planted = {field: await add_task(app.member("ada"), "Another", memory_scope="private")}
    elif field is not None:
        planted = {field: {**PLANTED, "metadata": PLANTED}[field]}

    answers = await write_everywhere(app, there, tag, planted)
    if field is None:
        refused = {way for way, answer in answers.items() if answer[0] not in {200, 201}}
        assert refused == {f"link the {kind}" for kind in there} | {"add_note", "update_task"}
        assert "`fields` takes" in answers["update_task"][1]
        assert "`change_task` has no parameter" in answers["add_note"][1]
    await app.graph.client.execute_query(
        "UPDATE entity SET created_by = NONE, attributes.created_by = NONE;"
    )
    before = await stored(app)
    await write_everywhere(app, there, tag, planted)
    after = await stored(app)

    for uuid, was in before.items():
        now = after[uuid]
        assert now["revision"] >= was["revision"]
        assert (now["group_id"], now["entity_type"]) == (was["group_id"], was["entity_type"])
        assert {key: says(now, key) for key in ANYWHERE} == {
            key: says(was, key) for key in ANYWHERE
        }
        assert tasks_of(now) <= tasks_of(was)
    assert tasks_of(after[there["note"]]) == {there["task"]}
    for uuid, row in after.items():
        assert uuid != PLANTED["uuid"]
        assert says(row, "principal_id") | says(row, "created_by") <= {app.ada}
        for key in ANYWHERE.keys() - {"memory_scope"}:
            assert PLANTED[key] not in says(row, key)
        # Only an entry of its own, like "Two", can name a task. A note goes to the one asked for.
        if row["entity_type"] == "note" and not row["name"].startswith("Two "):
            assert tasks_of(row) <= {there["task"]}
        assert row["entity_type"] == "note" or uuid == there["lesson"] or not tasks_of(row)
