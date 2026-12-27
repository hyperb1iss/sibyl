"""What a second save under a title leaves alone.

Saving an entry again edits it. The new text replaces the old one, and every
other thing the row holds stays, unless the request names it. The tests
compare the whole row, and one lists all that a bare second save writes, so a
default that a later version fills in is covered too. Queues and engines are
the ones of test_saves_reach_the_store.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from sibyl.mcp_tools.memory import _add_mcp_entity
from sibyl_core.embeddings.providers import configured_embedding_provider, entity_embedding_text
from sibyl_core.services import graph_write_authority as authority
from sibyl_core.services.graph import EntityManager
from sibyl_core.services.usage import USAGE_STAMP_FIELDS
from tests.harness.cases import each_case, every
from tests.queue_workers import Workers
from tests.test_routes_net import client_for
from tests.test_saves_reach_the_store import (
    _until_stored,
    call_mcp_as,
    decisions,
    live_namespace as live_namespace,  # noqa: PLC0414
    long_text,
    org as org,  # noqa: PLC0414
    passages,
    workers as workers,  # noqa: PLC0414
    world as world,  # noqa: PLC0414
)

type Adder = Callable[..., Awaitable[str]]

MCP_ARGUMENTS = (
    "category",
    "languages",
    "tags",
    "related_to",
    "priority",
    "assignees",
    "due_date",
    "technologies",
    "depends_on",
    "repository_url",
)
REST_FIELDS = (
    "category",
    "languages",
    "tags",
    "related_to",
    "description",
    "retrieval_keys",
    "atomic",
    "spans",
)
# The text, whose entry it is and who reads it, and the marks of a write.
WRITTEN_BY_EVERY_SAVE = {
    "title",
    "description",
    "entity_type",
    "organization_id",
    "project_id",
    "created_by",
    "principal_id",
    "memory_scope",
    "scope_key",
    "updated_at",
    "embedding_metadata",
    "_direct_insert",
}


@pytest.fixture(params=["mcp", "rest", "rest sync"])
def add(request: pytest.FixtureRequest, world: Any, monkeypatch: pytest.MonkeyPatch) -> Adder:
    """Saves an entry of Ada's the way an agent, or a client of the API, does."""
    return adder(request.param, world, monkeypatch)


def adder(surface: str, world: Any, monkeypatch: pytest.MonkeyPatch) -> Adder:
    call_mcp_as(world, world.ada, monkeypatch)

    async def over_mcp(entity_type: str, title: str, text: str, **named: Any) -> str:
        arguments = {key: named.pop(key, None) for key in MCP_ARGUMENTS}
        saved = await _add_mcp_entity(
            title=title,
            content=text,
            entity_type=entity_type,
            metadata=named or None,
            project=None if entity_type == "project" else world.shared,
            **arguments,
        )
        assert saved["success"], saved
        return saved["id"]

    async def over_rest(entity_type: str, title: str, text: str, **named: Any) -> str:
        fields = {key: named.pop(key) for key in REST_FIELDS if key in named}
        if entity_type != "project":
            named["project_id"] = world.shared
        body = {"name": title, "content": text, "entity_type": entity_type, "metadata": named}
        path, sent = f"/api/entities?sync={str(surface == 'rest sync').lower()}", body | fields
        if surface == "bulk":
            path, sent = "/api/entities/bulk", {"entities": [{**sent, "skip_conflicts": True}]}
        async with client_for(world, world.ada) as client:
            answer = await client.post(path, json=sent)
        assert answer.status_code == 201, answer.text
        [saved] = answer.json()["entities"] if surface == "bulk" else [answer.json()]
        return saved["id"]

    return over_mcp if surface == "mcp" else over_rest


async def answered(world: Any, bulk: bool = False, **body: Any) -> dict[str, Any]:
    """What the API answers a save of Ada's with."""
    body = {"name": "How lanes drain", "entity_type": "decision"} | body
    path = "/api/entities/bulk" if bulk else "/api/entities"
    sent = {"entities": [{**body, "skip_conflicts": True}]} if bulk else body
    async with client_for(world, world.ada) as client:
        answer = await client.post(path, json=sent)
    assert answer.status_code == 201, answer.text
    return answer.json()["entities"][0] if bulk else answer.json()


async def text(world: Any, entity_id: str) -> str:
    return (await world.graph.entity_manager.get(entity_id)).content


async def rest(world: Any, entity_id: str) -> dict[str, Any]:
    """Everything a stored row holds that isn't its text or a mark of the edit."""
    [row] = await world.graph.client.execute_query(
        "SELECT * OMIT content, description, summary, name_embedding, updated_at, revision "
        "FROM entity WHERE uuid = $uuid;",
        uuid=entity_id,
    )
    # A write copies the usage counts from their columns, which are compared.
    left_out = {"description", "embedding_metadata", "updated_at"} | USAGE_STAMP_FIELDS
    return row | {
        f"attributes.{key}": value
        for key, value in row.pop("attributes").items()
        if key not in left_out
    }


def moved(before: dict[str, Any], after: dict[str, Any]) -> dict[str, tuple[Any, Any]]:
    """What one row holds otherwise than the other. A field that is empty isn't there."""
    return {
        key: (before.get(key), after.get(key))
        for key in before | after
        if before.get(key) != after.get(key)
    }


async def change_row(world: Any, entity_id: str, **attributes: Any) -> None:
    await world.graph.entity_manager.update(entity_id, attributes)


async def act(world: Any, task_id: str, action: str, **body: Any) -> None:
    async with client_for(world, world.ada) as client:
        answer = await client.post(f"/api/tasks/{task_id}/{action}", json=body)
    assert answer.status_code == 200, answer.text


async def test_a_task_that_is_added_again_keeps_its_work(
    world: Any, workers: Workers, add: Adder
) -> None:
    epic = await add("epic", "Old lanes", "Everything about the old lanes.")
    task = await add(
        "task",
        "Drain the lanes",
        "Take the old lanes down.",
        epic_id=epic,
        priority="high",
        tags=["network"],
        technologies=["nats"],
        due_date="2026-03-15",
    )
    await act(world, task, "start", assignee="ada")
    await change_row(world, task, assignees=["ada", "grace"])
    await workers.rest()
    started = await rest(world, task)
    assert (started["status"], started["priority"], started["epic_id"]) == ("doing", "high", epic)
    assert started["attributes.assignees"] == ["ada", "grace"]

    assert await add("task", "Drain the lanes", "Take them down one by one.") == task
    await workers.rest()
    assert await text(world, task) == "Take them down one by one."
    assert moved(started, await rest(world, task)) == {}

    await act(world, task, "review", pr_url="https://git.test/pull/7", commit_shas=["abc123"])
    await act(world, task, "complete", actual_hours=3.5, learnings="Lane 3 holds the others up.")
    await change_row(
        world,
        task,
        estimated_hours=2.0,
        blockers_encountered=["no access to lane 4"],
        complexity="complex",
        feature="lanes",
    )
    await workers.rest()
    done = await rest(world, task)
    assert done["status"] == "done"
    for field in ("started_at", "completed_at", "branch_name", "learnings", "pr_url"):
        assert done[f"attributes.{field}"], field

    assert await add("task", "Drain the lanes", "Take them down, last one first.") == task
    await workers.rest()
    assert await text(world, task) == "Take them down, last one first."
    assert moved(done, await rest(world, task)) == {}


async def test_a_task_that_is_finished_while_it_is_added_again_stays_finished(
    world: Any, workers: Workers, add: Adder, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is finished after the second save read it, and before that one commits."""
    task = await add("task", "Drain the lanes", "Take the old lanes down.")
    await act(world, task, "start", assignee="ada")
    await workers.rest()
    commit = authority._replace_seen
    finished: list[dict[str, Any]] = []

    async def finishing_first(client: Any, records: Any, seen: Any) -> Any:
        if not finished and task in seen:
            finished.append({})
            await act(world, task, "complete", learnings="Lane 3 holds the others up.")
            finished[0] = await rest(world, task)
        return await commit(client, records, seen)

    monkeypatch.setattr(authority, "_replace_seen", finishing_first)
    assert await add("task", "Drain the lanes", "Take them down one by one.") == task
    await workers.rest()

    assert finished[0]["status"] == "done"
    assert await text(world, task) == "Take them down one by one."
    assert moved(finished[0], await rest(world, task)) == {}


async def test_what_a_second_save_names_applies(world: Any, workers: Workers, add: Adder) -> None:
    task = await add(
        "task", "Drain the lanes", "Take the old lanes down.", priority="high", tags=["network"]
    )
    await act(world, task, "start", assignee="ada")
    await workers.rest()

    again = await add(
        "task",
        "Drain the lanes",
        "Take them down one by one.",
        status="blocked",
        priority="low",
        complexity="simple",
        assignees=["grace"],
        technologies=["nats"],
        tags=["lanes"],
        due_date="2026-03-15",
    )
    await workers.rest()
    assert again == task
    stored = await world.graph.entity_manager.get(task)
    assert (stored.status, stored.priority, stored.complexity) == ("blocked", "low", "simple")
    assert (stored.assignees, stored.technologies) == (["grace"], ["nats"])
    assert "lanes" in stored.tags
    assert "network" not in stored.tags
    assert stored.due_date is not None
    assert stored.started_at is not None
    row = await rest(world, task)
    assert (row["status"], row["priority"], row["complexity"]) == ("blocked", "low", "simple")


async def test_a_key_of_the_client_applies_even_when_it_is_empty(
    world: Any, workers: Workers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bag holds the client's own data, where empty is a value like any other."""
    save = adder("rest", world, monkeypatch)
    epic = await save("epic", "Lane removal", "All old lanes go.")
    given = {"assignees": ["ada"], "runbook": "lanes.md", "epic_id": epic}
    task = await save("task", "Drain the lanes", "Take the old lanes down.", **given)
    await save("task", "Drain the lanes", "One by one.", assignees=[], runbook=None)
    await workers.rest()
    held = await rest(world, task)
    assert not held.get("attributes.assignees")
    assert not held.get("attributes.runbook")
    assert held["epic_id"] == epic


@pytest.mark.parametrize("kind", ["project", "epic", "milestone"])
async def test_a_container_that_is_added_again_keeps_its_state_and_counts(
    world: Any, workers: Workers, add: Adder, kind: str
) -> None:
    container = await add(kind, "Lane removal", "All lanes go.", tags=["network"])
    status = "on_hold" if kind == "project" else "blocked"
    await change_row(
        world, container, status=status, learnings="Lanes are slow.", target_date="2026-03-15"
    )
    await world.graph.entity_manager.write_bookkeeping(
        container, {"total_tasks": 7, "completed_tasks": 4}
    )
    await workers.rest()
    before = await rest(world, container)
    assert (before["status"], before["attributes.total_tasks"]) == (status, 7)

    assert await add(kind, "Lane removal", "All lanes go, and stay gone.") == container
    await workers.rest()
    assert await text(world, container) == "All lanes go, and stay gone."
    assert moved(before, await rest(world, container)) == {}


async def test_an_old_project_that_is_added_again_keeps_its_state_and_counts(
    world: Any, workers: Workers, add: Adder
) -> None:
    """Rows from before the flattened bag hold all of it as one JSON text."""
    project = await add("project", "Lane removal", "All lanes go.")
    await workers.rest()
    await world.graph.client.execute_query(
        "UPDATE entity SET status = NONE, attributes = { metadata: $metadata } WHERE uuid = $uuid;",
        uuid=project,
        metadata=json.dumps(
            {
                "created_by": world.ada,
                "status": "on_hold",
                "total_tasks": 7,
                "completed_tasks": 4,
                "tags": ["network"],
            }
        ),
    )
    assert await add("project", "Lane removal", "All lanes go, and stay gone.") == project
    await workers.rest()

    row = await rest(world, project)
    held = (await world.graph.entity_manager.get(project)).metadata
    assert await text(world, project) == "All lanes go, and stay gone."
    assert (held["status"], held["total_tasks"], held["completed_tasks"]) == ("on_hold", 7, 4)
    assert (row["status"], row["tags"]) == ("on_hold", ["network"])


@pytest.mark.parametrize("surface", ["mcp", "rest", "rest sync", "bulk"])
@pytest.mark.parametrize("kind", ["decision", "pattern", "procedure"])
async def test_a_memory_that_is_saved_again_keeps_its_age_labels_and_lifecycle(
    world: Any, workers: Workers, monkeypatch: pytest.MonkeyPatch, surface: str, kind: str
) -> None:
    save = adder(surface, world, monkeypatch)
    labels = {"category": "network", "languages": ["python"], "tags": ["lanes"]}
    memory = await save(kind, "How lanes drain", "The first one first.", **labels)
    await change_row(
        world, memory, review_state="reviewed", confidence=0.4, valid_from="2026-03-15T00:00:00Z"
    )
    await workers.rest()
    before = await rest(world, memory)
    assert before["tags"] == ["lanes"]
    assert before["attributes.review_state"] == "reviewed"

    # The category is a part of what the ID is made of, so it is named again.
    again = await save(kind, "How lanes drain", "The last one first.", category="network")
    await workers.rest()
    assert again == memory
    assert await text(world, memory) == "The last one first."
    assert moved(before, await rest(world, memory)) == {}

    await save(kind, "How lanes drain", "All at once.", category="network", tags=["queues"])
    assert (await rest(world, memory))["tags"] == ["queues"]


@pytest.mark.parametrize(
    ("surface", "kinds"),
    [
        ("mcp", ("task", "project", "epic", "milestone", "decision", "pattern", "procedure")),
        ("rest", ("task", "project", "epic", "milestone", "decision", "pattern", "procedure")),
        ("bulk", ("milestone", "decision", "pattern", "procedure")),
    ],
)
async def test_a_bare_second_save_writes_its_text_and_no_default(
    world: Any,
    workers: Workers,
    monkeypatch: pytest.MonkeyPatch,
    surface: str,
    kinds: tuple[str, ...],
) -> None:
    """A default that a surface starts to fill in has to be listed as unnamed there."""
    save = adder(surface, world, monkeypatch)
    commit = authority._replace_seen
    written: list[dict[str, Any]] = []

    async def noting(client: Any, records: Any, seen: Any) -> Any:
        written.extend(records)
        return await commit(client, records, seen)

    monkeypatch.setattr(authority, "_replace_seen", noting)
    for kind in kinds:
        await save(kind, "Lane removal", "All lanes go.")
        await save(kind, "Lane removal", "All lanes go, and stay gone.")
        new, edit = (record["attributes"] for record in written[-2:])
        assert set(edit) - WRITTEN_BY_EVERY_SAVE == set(), kind
        assert set(new) - WRITTEN_BY_EVERY_SAVE, kind


@pytest.mark.parametrize("surface", ["rest", "bulk"])
async def test_a_save_without_a_text_keeps_the_text(
    world: Any, workers: Workers, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    """The API lets a client send a name alone. It is the text of a new entry only."""
    save = adder(surface, world, monkeypatch)
    named = await save("milestone", "Lane removal", "")
    assert await text(world, named) == "Lane removal"
    await save("milestone", "Lane removal", "All lanes go.")
    assert await save("milestone", "Lane removal", "") == named
    await workers.rest()
    assert await text(world, named) == "All lanes go."


@pytest.mark.parametrize("nothing", [None, ""], ids=["null", "blank"])
@pytest.mark.parametrize("surface", ["rest", "bulk"])
async def test_nothing_names_no_field_and_an_empty_list_clears_one(
    world: Any, workers: Workers, monkeypatch: pytest.MonkeyPatch, surface: str, nothing: str | None
) -> None:
    save = adder(surface, world, monkeypatch)
    lists = {"tags": ["lanes"], "languages": ["go"], "technologies": ["nats"]}
    values = {"status": "blocked", "priority": "high", "complexity": "simple"}
    memory = await save("pattern", "How lanes drain", "First.", **values, metadata_only=1, **lists)
    await workers.rest()
    before = await rest(world, memory)

    named_as_nothing = dict.fromkeys(values | {"technologies": 0}, nothing)
    await save("pattern", "How lanes drain", "Last.", **named_as_nothing)
    await workers.rest()
    assert await text(world, memory) == "Last."
    assert moved(before, await rest(world, memory)) == {}

    await save("pattern", "How lanes drain", "Last.", tags=[], languages=[], technologies=[])
    await workers.rest()
    after = await rest(world, memory)
    assert not any(after.get(key) or after.get(f"attributes.{key}") for key in lists)
    assert {key: after[f"attributes.{key}"] for key in values} == values


@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
async def test_null_in_the_metadata_names_no_label(
    world: Any, workers: Workers, bulk: bool
) -> None:
    labels = {"tags": ["lanes"], "languages": ["go"]}
    memory = (await answered(world, bulk, content="First.", metadata=labels))["id"]
    before = await rest(world, memory)
    for nothing in (None, ""):
        await answered(world, bulk, content="Last.", metadata=dict.fromkeys(labels, nothing))
        await workers.rest()
        assert moved(before, await rest(world, memory)) == {}


@pytest.mark.parametrize("kind", ["milestone", "decision"])
@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
async def test_a_save_replaces_the_text_that_it_names(
    world: Any, workers: Workers, bulk: bool, kind: str
) -> None:
    """The content and the description are two texts, and a client may send one."""

    async def save(**texts: str) -> tuple[str, str]:
        saved = await answered(world, bulk, entity_type=kind, **texts)
        await workers.rest()
        row = await world.graph.entity_manager.get(saved["id"])
        assert (saved["content"], saved["description"]) == (row.content, row.description)
        return row.content, row.description

    assert await save(content="Lane one goes first.") == ("Lane one goes first.",) * 2
    # Nobody wrote that description, so it goes with the text it was taken from.
    assert await save(content="Lane two goes first.") == ("Lane two goes first.",) * 2
    assert await save(description="The order.") == ("Lane two goes first.", "The order.")
    assert await save(content="Lane three.") == ("Lane three.", "The order.")
    assert await save() == ("Lane three.", "The order.")
    assert await save(content="Lane four.", description="Order.") == ("Lane four.", "Order.")
    # This one was written, although the content begins with it.
    assert await save(description="Lane") == ("Lane four.", "Lane")
    assert await save(content="The fifth.") == ("The fifth.", "Lane")


@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
@pytest.mark.parametrize("body", [{"content": "  "}, {"description": " ", "content": ""}])
async def test_a_blank_text_is_refused(world: Any, bulk: bool, body: dict[str, str]) -> None:
    entry = {"name": "How lanes drain", "entity_type": "decision", "skip_conflicts": True} | body
    async with client_for(world, world.ada) as client:
        answer = await client.post(
            "/api/entities/bulk" if bulk else "/api/entities",
            json={"entities": [{**entry, "content": "Fine."}, entry]} if bulk else entry,
        )
    assert answer.status_code == 400, answer.text
    assert "empty" in answer.text
    assert await decisions(world) == {}


async def test_retrieval_keys_stay_until_a_save_names_others_or_none(
    world: Any, workers: Workers
) -> None:
    async def keys(bulk: bool, **named: Any) -> list[str]:
        saved = await answered(world, bulk, content="How they drain.", **named)
        await workers.rest()
        [row] = await world.graph.client.execute_query(
            "SELECT retrieval_keys FROM entity WHERE uuid = $uuid;", uuid=saved["id"]
        )
        return row["retrieval_keys"] or []

    for bulk in (False, True):
        assert await keys(bulk, retrieval_keys=["LANE_7"]) == ["LANE_7"]
        assert await keys(bulk) == ["LANE_7"]
        assert await keys(bulk, retrieval_keys=[]) == []


async def test_a_text_that_was_atomic_is_cut_when_a_save_takes_that_back(
    world: Any, workers: Workers, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = long_text("Quasarwombat", sections=3)
    memory = (await answered(world, content=whole, atomic=True))["id"]
    await workers.rest()
    assert await passages(world, memory) == []
    await answered(world, content=whole)
    await workers.rest()
    assert await passages(world, memory) == []

    # It holds for the next text as well, which can be too long for it.
    longer = {
        "name": "How lanes drain",
        "entity_type": "decision",
        "content": long_text("Lanes", sections=60),
    }
    async with client_for(world, world.ada) as client:
        refused = [
            await client.post("/api/entities", json=longer),
            await client.post(
                "/api/entities/bulk", json={"entities": [longer | {"skip_conflicts": True}]}
            ),
        ]
    assert [(each.status_code, "atomic" in each.text) for each in refused] == [(422, True)] * 2
    assert await text(world, memory) == whole

    await answered(world, content=whole, atomic=False)
    await workers.rest()
    assert len(await passages(world, memory)) > 1
    await answered(world, content=whole, atomic=True)
    assert (await answered(world, bulk=True, **longer | {"atomic": False}))["id"] == memory
    assert await text(world, memory) == longer["content"]


@pytest.mark.parametrize("bulk", [False, True], ids=["single", "bulk"])
async def test_a_plan_and_a_receipt_go_with_the_text_they_are_about(
    world: Any, workers: Workers, bulk: bool
) -> None:
    body = long_text("Quasarwombat", sections=3)
    middle = len(body) // 2
    spans = [
        {"start": 0, "end": middle, "label": "One"},
        {"start": middle, "end": len(body), "label": "Two"},
    ]
    saved = await answered(
        world, content=body, spans=spans, probes=["Which lane does Quasarwombat drain?"]
    )
    memory = saved["id"]
    await workers.rest()

    async def held() -> set[str]:
        row = await rest(world, memory)
        structure = ("agent_spans", "probe_rehearsal", "memory_probes")
        return {key for key in structure if row.get(f"attributes.{key}")}

    assert await held() == {"agent_spans", "probe_rehearsal", "memory_probes"}
    await answered(world, bulk, content=body, tags=["lanes"])
    await workers.rest()
    assert await held() == {"agent_spans", "probe_rehearsal", "memory_probes"}
    assert len(await passages(world, memory)) == 2

    await answered(world, bulk, content=long_text("Nebulaferret", sections=3))
    await workers.rest()
    assert await held() == {"memory_probes"}


@pytest.mark.parametrize("patched", [False, True], ids=["saved", "patched"])
@pytest.mark.parametrize("deferred", [False, True], ids=["at once", "deferred"])
async def test_a_batch_cuts_the_passages_of_an_entry_that_has_some_again(
    world: Any, workers: Workers, patched: bool, deferred: bool
) -> None:
    """A single save cuts them, and so does an edit of an entry that came in a batch."""

    async def import_batch(**texts: str) -> list[str]:
        entries = [
            {
                "name": name.replace("_", " "),
                "content": content,
                "entity_type": "decision",
                "skip_conflicts": True,
                "metadata": {"project_id": world.shared} if patched else {},
            }
            for name, content in texts.items()
        ]
        body = {"entities": entries, "defer_embeddings": deferred}
        async with client_for(world, world.ada) as client:
            answer = await client.post("/api/entities/bulk", json=body)
        assert answer.status_code == 201, answer.text
        await workers.rest()
        return [entity["id"] for entity in answer.json()["entities"]]

    if patched:
        [memory] = await import_batch(How_lanes_drain="One by one.")
        async with client_for(world, world.ada) as client:
            edited = await client.patch(
                f"/api/entities/{memory}", json={"content": long_text("Quasarwombat")}
            )
        assert edited.status_code == 200, edited.text
    else:
        memory = (await answered(world, content=long_text("Quasarwombat")))["id"]
    await workers.rest()
    assert len(await passages(world, memory)) > 1

    again, new = await import_batch(
        How_lanes_drain=long_text("Nebulaferret", sections=6),
        How_lanes_fill=long_text("Nebulaferret", sections=6),
    )
    assert again == memory
    cut = await passages(world, memory)
    assert len(cut) > 1
    assert all("Nebulaferret" in passage for passage in cut)
    assert await passages(world, new) == []
    rows = await world.graph.client.execute_query(
        "SELECT VALUE name_embedding != NONE FROM entity "
        "WHERE uuid = $uuid OR attributes.parent_entity_id = $uuid;",
        uuid=memory,
    )
    assert rows == [True] * (len(cut) + 1)


async def test_technologies_that_came_from_the_languages_follow_them(
    world: Any, workers: Workers, add: Adder
) -> None:
    async def technologies(kind: str, **named: Any) -> list[str]:
        entry = await add(kind, "Lane removal", "All lanes go.", **named)
        await workers.rest()
        held = (await world.graph.entity_manager.get(entry)).metadata
        return held.get("tech_stack" if kind == "project" else "technologies") or []

    for kind in ("task", "project"):
        assert await technologies(kind, languages=["go"]) == ["go"]
        assert await technologies(kind, languages=["rust"]) == ["rust"]
        assert await technologies(kind) == ["rust"]
        assert await technologies(kind, technologies=["nats"]) == ["nats"]
        assert await technologies(kind, languages=["go"]) == ["nats"]


async def vector(world: Any, entity_id: str) -> list[float] | None:
    [row] = await world.graph.client.execute_query(
        "SELECT name_embedding FROM entity WHERE uuid = $uuid;", uuid=entity_id
    )
    return row["name_embedding"]


@pytest.mark.parametrize("surface", ["queued", "sync", "bulk", "deferred bulk"])
async def test_a_vector_is_that_of_the_text_that_is_stored(
    world: Any, workers: Workers, surface: str
) -> None:
    """The text it is made of has parts that only the stored row knows."""

    async def save(content: str, **metadata: Any) -> str:
        entry = {"name": "How lanes drain", "entity_type": "decision", "metadata": metadata}
        body = entry | {"content": content, "skip_conflicts": True}
        async with client_for(world, world.ada) as client:
            if "bulk" in surface:
                batch = {"entities": [body], "defer_embeddings": "deferred" in surface}
                answer = await client.post("/api/entities/bulk", json=batch)
            else:
                sync = str(surface == "sync").lower()
                answer = await client.post(f"/api/entities?sync={sync}", json=body)
        assert answer.status_code == 201, answer.text
        await workers.rest()
        saved = answer.json()["entities"][0] if "bulk" in surface else answer.json()
        return saved["id"]

    async def fits(entity_id: str) -> bool:
        stored = entity_embedding_text(await world.graph.entity_manager.get(entity_id))
        [fresh] = await configured_embedding_provider().embed_texts([stored])
        return await vector(world, entity_id) == pytest.approx(fresh)

    memory = await save("The first one first.", summary="Lanes drain in order.")
    assert await fits(memory)
    assert await save("The last one first.") == memory
    assert (await world.graph.entity_manager.get(memory)).metadata["summary"]
    assert await fits(memory)
    before = await vector(world, memory)
    await save("The last one first.", summary="Lanes drain backwards.")
    assert await fits(memory)
    assert await vector(world, memory) != before


async def test_an_answer_says_since_when_an_entry_exists(world: Any, workers: Workers) -> None:
    async with client_for(world, world.ada) as client:
        body = {"name": "How lanes drain", "content": "First.", "entity_type": "note"}
        first = (await client.post("/api/entities", json=body)).json()
        again = (await client.post("/api/entities", json=body | {"content": "Last."})).json()
        kept = (await client.get(f"/api/entities/{first['id']}")).json()
    assert first["id"] == again["id"]
    assert first["created_at"] == again["created_at"] == kept["created_at"]
    assert again["updated_at"] > first["updated_at"]


@each_case(
    every(
        surface=["mcp", "rest", "rest sync"],
        kind=["decision", "task", "project"],
        moment=["afterwards", "before it commits", "before it answers"],
    ),
    every(surface=["bulk"], kind=["decision"], moment=["before it commits", "before it answers"]),
)
async def test_an_entry_that_is_saved_again_outlives_the_delete_of_the_old_one(
    world: Any,
    workers: Workers,
    monkeypatch: pytest.MonkeyPatch,
    surface: str,
    kind: str,
    moment: str,
) -> None:
    """Also when the delete is still running, and has read the old one or taken it out."""
    add = adder(surface, world, monkeypatch)
    old = await add(kind, world.title, long_text("quasarwombat"))
    await workers.rest()
    delete_many = EntityManager.delete_many
    again: list[asyncio.Task[str]] = []

    async def save_again() -> None:
        # A project is answered once a delete that is running is through.
        again.append(asyncio.create_task(add(kind, world.title, long_text("nebulaferret"))))
        await _until_stored(world, old, "nebulaferret")
        await asyncio.wait(again, timeout=1)
        if kind == "task":
            await act(world, old, "notes", content="Said on the new task.")

    async def meanwhile(self: EntityManager, ids: Any, **more: Any) -> set[str]:
        if old not in ids:
            return await delete_many(self, ids, **more)
        patched.undo()
        if moment == "before it commits":
            await save_again()
        deleted = await delete_many(self, ids, **more)
        if moment == "before it answers":
            await save_again()
        return deleted

    with monkeypatch.context() as patched:
        patched.setattr(EntityManager, "delete_many", meanwhile)
        async with client_for(world, world.ada if kind == "project" else world.grace) as client:
            answer = await client.delete(f"/api/entities/{old}")
    if moment == "afterwards":
        await save_again()
    new = await again[0]
    await workers.rest()

    refused = moment == "before it commits"
    assert (answer.status_code, "It changed since" in answer.text) == (
        409 if refused else 204,
        refused,
    )
    assert new == old
    stored = await answered_with(world, f"/api/entities/{new}")
    assert "nebulaferret" in stored["content"]
    assert not [text for text in await passages(world, new) if "quasarwombat" in text]
    if kind == "task":
        notes = (await answered_with(world, f"/api/tasks/{new}/notes"))["notes"]
        assert [note["content"] for note in notes] == ["Said on the new task."]
    if kind == "project":
        inside = {"project_id": new}
        assert (await answered(world, name=f"In {world.title}", content="One.", metadata=inside))[
            "id"
        ]


async def answered_with(world: Any, path: str) -> dict[str, Any]:
    async with client_for(world, world.ada) as client:
        answer = await client.get(path)
    assert answer.status_code == 200, answer.text
    return answer.json()
