"""A shared copy that somebody edits stays open, and stays bound to its original.

What a private memory is shared as is an entry of its own, so an edit of it works
and changes only that. It is still shown on the authority of the original: once
its author corrects that, the copy is gone for everybody, edited or not. Runs on
the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl.api.routes import session as session_routes
from sibyl.jobs import entities as entity_jobs, queue as job_queue
from sibyl.jobs.entities import project_memory_batch, update_task
from sibyl.persistence import content_archive
from sibyl_core.migrate.collapse_epics import collapse_epics_in_org
from sibyl_core.models.entities import EntityType
from sibyl_core.projection import reproject_entity_passages
from sibyl_core.services import (
    graph_derivations,
    graph_entities,
    memory_embedding,
    revised_entries,
)
from sibyl_core.services.edited_copies import reopen_edited_copies
from sibyl_core.services.graph import EntityManager
from sibyl_core.services.graph_derivations import graph_target_digest
from sibyl_core.services.graph_write_authority import stored_description
from sibyl_core.services.memory_identity import IDENTITY_KEY
from sibyl_core.tools.admin import (
    backfill_denormalized_fields,
    backfill_project_id_from_relationships,
    create_backup,
    restore_backup,
)
from tests.harness.mcp_changes import as_tool
from tests.test_clean_keeps_what_stays_store import (
    backup as backup,  # noqa: PLC0414
    command as command,  # noqa: PLC0414
)
from tests.test_edited_entity_embeddings import offline_provider
from tests.test_every_named_entry_store import Jobs
from tests.test_every_read_agrees_store import add, read as read  # noqa: PLC0414
from tests.test_replaced_texts_store import (
    NEW,
    OLD,
    correct,
    neighbours,
    ways_to_find,
)
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_scope_backfill_store import backfill as scope_backfill
from tests.test_who_may_replace_store import ways as ways  # noqa: PLC0414

BOUGHT = "I bought a {} lamp from Zephyr Hardware yesterday."
ASKED = "lamp from Zephyr Hardware"
ASIDE = "\n\n".join(f"Paragraph {n}." + " We deploy on Fridays." * 40 for n in range(5))
OLD_TEXT = f"{BOUGHT.format(OLD)}\n\n{ASIDE}"
NEW_TEXT = f"{BOUGHT.format(NEW)}\n\n{ASIDE}"
READERS = ("ada", "grace", "owen")
EDITS = {
    "content": {"content": NEW_TEXT},
    "name": {"name": f"The {NEW} lamp"},
    "description": {"description": f"About the {NEW} lamp."},
    "all of them": {
        "name": f"The {NEW} lamp",
        "description": f"About the {NEW} lamp.",
        "content": NEW_TEXT,
    },
}
EVERYWHERE = {"search", "pack", "mcp search", "mcp context"}
ACTIONS = {
    "revise": {"revised_content": "The lamp went back to the shop."},
    "hide": {},
    "mark_wrong": {},
    "mark_stale": {},
    "delete": {},
}


class Queue(Jobs):
    """A queue whose facts are drawn once somebody runs it, and that keeps owed vectors."""

    def __init__(self, organization_id: str) -> None:
        super().__init__()
        self.organization_id = organization_id
        self.due: list[list[dict[str, Any]]] = []
        self.vectors: list[list[dict[str, Any]]] = []

    async def enqueue_entity_embedding_backfill(
        self, entities_data: list[dict[str, Any]], group_id: str, **_: Any
    ) -> str:
        assert group_id == self.organization_id
        self.vectors.append(entities_data)
        return "a job"

    async def enqueue_memory_projection(
        self, sources_data: list[dict[str, Any]], group_id: str
    ) -> str:
        assert group_id == self.organization_id
        self.due.append(sources_data)
        return "a job"

    async def run(self) -> None:
        while self.due:
            drawn = await project_memory_batch({}, self.due.pop(0), self.organization_id)
            assert not drawn["errors"]


@pytest.fixture
def desk(ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The project that Ada and Grace share, and a queue that draws facts."""
    ways.between_the_requests = AsyncMock()
    ways.app.include_router(session_routes.router, prefix="/api")
    ways.jobs, ways.callers = Queue(ways.id), {}
    for module in (memory_embedding, revised_entries):
        monkeypatch.setattr(module, "get_queue_port", lambda: ways.jobs)
    return ways


async def ask(desk: SimpleNamespace, name: str, method: str, path: str, **request: Any) -> Any:
    if name not in desk.callers:
        desk.callers[name] = desk.member(name)
    return await desk.callers[name].ask(method, path, **request)


async def capture(
    desk: SimpleNamespace, text: str = OLD_TEXT, title: str = "Lamp", kind: str = "episode"
) -> str:
    said = {"title": title, "raw_content": text, "memory_scope": "private"}
    answer = await ask(desk, "ada", "POST", "/memory/raw", json=said)
    assert answer.status_code in (200, 201), answer.text
    memory = answer.json()["id"]
    if kind != "episode":
        # As a reflection and a quick capture store what isn't an episode.
        await desk.content.execute_query(
            "UPDATE raw_captures SET entity_type = $kind WHERE uuid = $memory;",
            kind=kind,
            memory=memory,
        )
    return memory


async def share(desk: SimpleNamespace, memory: str) -> str:
    place = {"target_scope_key": desk.shared, "project_id": desk.shared}
    body = {"source_ids": [memory], "target_scope": "project", **place}
    answer = await ask(desk, "ada", "POST", "/memory/share", json=body)
    assert answer.status_code == 200, answer.text
    [promoted] = answer.json()["promotions"]
    assert promoted["success"], promoted
    return promoted["promoted_id"]


async def edit(desk: SimpleNamespace, copy: str, by: str = "ada", /, **fields: Any) -> Any:
    return await ask(desk, by, "PATCH", f"/entities/{copy}", json=fields)


async def edited(desk: SimpleNamespace, copy: str, by: str = "ada", /, **fields: Any) -> None:
    answer = await edit(desk, copy, by, **fields)
    assert answer.status_code == 200, answer.text


async def draw(desk: SimpleNamespace, copy: str) -> None:
    """Cut a copy into passages and draw its names and facts, as an upgrade does."""
    row = await desk.graph.entity_manager.get(copy)
    cut = await reproject_entity_passages(
        entity_manager=desk.graph.entity_manager,
        relationship_manager=desk.graph.relationship_manager,
        source=row,
        group_id=desk.id,
    )
    assert cut.passages > 1
    assert not cut.errors
    desk.jobs.due.append([row.model_dump(mode="json")])
    await desk.jobs.run()


async def drawn(desk: SimpleNamespace, copy: str) -> set[str]:
    rows = await desk.graph.client.execute_query(
        "SELECT uuid FROM entity WHERE attributes.source_entity_id = $copy;", copy=copy
    )
    return {str(row["uuid"]) for row in rows}


async def opens(desk: SimpleNamespace, name: str, entry: str) -> str | None:
    answer = await ask(desk, name, "GET", f"/entities/{entry}")
    assert answer.status_code in (200, 403, 404), answer.text
    return answer.text if answer.status_code == 200 else None


async def shown_of(desk: SimpleNamespace, name: str, ids: set[str]) -> list[str]:
    """What somebody gets who opens each of these."""
    pages = [await opens(desk, name, each) for each in sorted(ids)]
    return [page for page in pages if page is not None]


async def readers(desk: SimpleNamespace, copy: str) -> tuple[str, ...]:
    return tuple([name for name in (*READERS, "vic") if await opens(desk, name, copy) is not None])


async def found(desk: SimpleNamespace, name: str, question: str) -> set[str]:
    """The entries that a search gives somebody and that have this word in them.

    What a copy was published as stays in its metadata, and isn't searched.
    """
    asked = {"query": question, "limit": 50}
    answer = await ask(desk, name, "POST", "/search", json=asked)
    assert answer.status_code == 200, answer.text
    results = answer.json()["results"]
    for each in results:
        each["metadata"].pop(IDENTITY_KEY, None)
    return {each["id"] for each in results if question in json.dumps(each)}


async def proof(desk: SimpleNamespace, copy: str) -> dict[str, Any]:
    [association] = await desk.graph.client.execute_query(
        "SELECT * OMIT id FROM memory_derivations WHERE target_id = $copy;", copy=copy
    )
    return association


@pytest.fixture
async def copy(desk: SimpleNamespace) -> str:
    """A memory of Ada's that she shared, with everything that is drawn from it."""
    desk.memory = await capture(desk, title="The marigold lamp")
    copy = await share(desk, desk.memory)
    await draw(desk, copy)
    assert await readers(desk, copy) == READERS
    return copy


@pytest.mark.parametrize("editor", ["ada", "grace"])
@pytest.mark.parametrize("words", EDITS)
async def test_an_edited_copy_stays_open_to_the_same_people(
    desk: SimpleNamespace, copy: str, words: str, editor: str
) -> None:
    published = await proof(desk, copy)
    drawn_before = await drawn(desk, copy)

    await edited(desk, copy, editor, **EDITS[words])

    # The old words are gone at once, and not only when the new facts are drawn.
    if "content" in EDITS[words]:
        for name in ("grace", "owen"):
            assert OLD not in str(await shown_of(desk, name, drawn_before))
            assert not await found(desk, name, OLD) & {copy, *drawn_before}
    await desk.jobs.run()
    assert await readers(desk, copy) == READERS
    page = await opens(desk, "grace", copy) or ""
    for field, value in EDITS[words].items():
        assert json.loads(page)[field] == value
    everything = {copy, *await drawn(desk, copy)}
    for name in ("grace", "owen"):
        assert copy in await found(desk, name, NEW)
        if "content" in EDITS[words]:
            assert not await found(desk, name, OLD) & everything
        if "name" in EDITS[words]:
            assert not await found(desk, name, "marigold") & everything
    shown = await shown_of(desk, "grace", await drawn(desk, copy))
    if "name" in EDITS[words]:
        assert sum(f"The {NEW} lamp · passage" in each for each in shown) > 1
    if "content" in EDITS[words]:
        assert OLD not in str(shown)
        assert OLD not in await neighbours(desk, "grace", copy)
        assert await ways_to_find(desk, "grace", ASKED, OLD) == set()
        assert await ways_to_find(desk, "grace", ASKED, NEW) >= EVERYWHERE
        assert any('"entity_type":"event"' in each and NEW in each for each in shown)
    assert len(shown) >= len(drawn_before) - 1
    # What it was made from, and by whose authority, is as it was.
    now = await proof(desk, copy)
    assert now.pop("body_sha256") != published.pop("body_sha256")
    assert now == published
    assert await opens(desk, "ada", desk.memory) is None


async def test_an_edited_copy_gets_the_vector_of_its_new_words(
    desk: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = offline_provider()
    manager = EntityManager(desk.graph.client, group_id=desk.id, embedding_provider=provider)
    graph = SimpleNamespace(client=desk.graph.client, entity_manager=manager)
    monkeypatch.setattr(entity_jobs, "configured_embedding_provider", lambda: provider)
    monkeypatch.setattr(entity_jobs, "get_surreal_graph_runtime", AsyncMock(return_value=graph))
    copy = await share(desk, await capture(desk, BOUGHT.format(OLD)))
    assert await manager.backfill_embeddings_if_current([await manager.get(copy)]) == [copy]
    before = (await manager.get(copy)).embedding

    await edited(desk, copy, "grace", **EDITS["name"])

    [queued] = desk.jobs.vectors
    result = await entity_jobs.backfill_entity_embeddings({}, queued, desk.id)
    assert result["entity_ids"] == [copy]
    after = (await manager.get(copy)).embedding
    assert after
    assert after != before
    assert await readers(desk, copy) == READERS


@pytest.mark.parametrize("fields", [{"tags": ["lamps"]}, {"category": "shopping"}])
async def test_an_edit_of_other_fields_leaves_the_proof_alone(
    desk: SimpleNamespace, copy: str, fields: dict[str, Any]
) -> None:
    published = await proof(desk, copy)

    await edited(desk, copy, **fields)

    assert await proof(desk, copy) == published
    assert await readers(desk, copy) == READERS
    assert desk.jobs.due == []


@pytest.mark.parametrize("first", ["the edit", "the correction"])
@pytest.mark.parametrize("action", ACTIONS)
async def test_a_correction_of_the_original_closes_an_edited_copy(
    desk: SimpleNamespace, copy: str, action: str, first: str
) -> None:
    if first == "the edit":
        await edited(desk, copy, "grace", **EDITS["all of them"])
        await desk.jobs.run()
        assert await readers(desk, copy) == READERS
    pieces = await drawn(desk, copy)

    await correct(desk, desk.memory, action, **ACTIONS[action])

    assert await readers(desk, copy) == ()
    for name in READERS:
        assert await shown_of(desk, name, pieces) == []
    refused = await edit(desk, copy, "grace", **EDITS["all of them"])
    assert refused.status_code == 404, refused.text
    # Whatever writes the row all the same doesn't open it either.
    await desk.graph.entity_manager.update(copy, EDITS["all of them"])
    assert await readers(desk, copy) == ()
    assert not await found(desk, "grace", NEW) & {copy, *pieces}
    assert await ways_to_find(desk, "grace", ASKED, NEW) == set()


@pytest.mark.parametrize("action", ACTIONS)
async def test_a_correction_in_the_middle_of_an_edit_closes_the_copy(
    desk: SimpleNamespace, copy: str, action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The original changes after the edit looked at the proof, and before it writes."""
    decide = graph_entities.proof_move

    async def decides(*arguments: Any, **named: Any) -> Any:
        monkeypatch.setattr(graph_entities, "proof_move", decide)
        move = await decide(*arguments, **named)
        assert move is not None
        await correct(desk, desk.memory, action, **ACTIONS[action])
        return move

    monkeypatch.setattr(graph_entities, "proof_move", decides)
    await edit(desk, copy, "grace", **EDITS["all of them"])

    assert graph_entities.proof_move is decide
    assert await readers(desk, copy) == ()
    assert await ways_to_find(desk, "grace", ASKED, NEW) == set()


@pytest.mark.parametrize("change", [{"active": False}, {"body_sha256": "of something else"}])
async def test_an_edit_does_not_renew_a_proof_that_was_withdrawn_in_the_middle(
    desk: SimpleNamespace, copy: str, change: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    decide = graph_entities.proof_move

    async def decides(*arguments: Any, **named: Any) -> Any:
        move = await decide(*arguments, **named)
        assert move is not None
        await desk.graph.client.execute_query(
            "UPDATE memory_derivations MERGE $change WHERE target_id = $copy;",
            change=change,
            copy=copy,
        )
        return move

    published = await proof(desk, copy)
    monkeypatch.setattr(graph_entities, "proof_move", decides)
    await desk.graph.entity_manager.update(copy, EDITS["all of them"])

    assert await proof(desk, copy) == {**published, **change}
    assert await readers(desk, copy) == ()


async def test_an_edit_and_a_correction_at_the_same_time_leave_the_copy_closed(
    desk: SimpleNamespace,
) -> None:
    for _round in range(3):
        memory = await capture(desk, BOUGHT.format(OLD))
        copy = await share(desk, memory)
        await asyncio.gather(
            edit(desk, copy, "grace", content=BOUGHT.format(NEW)),
            correct(desk, memory, "hide"),
        )
        assert await readers(desk, copy) == ()


async def test_two_edits_at_the_same_time_are_both_kept(
    desk: SimpleNamespace, copy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second one looked at the proof before the first one wrote."""
    decide = graph_entities.proof_move

    async def decides(*arguments: Any, **named: Any) -> Any:
        monkeypatch.setattr(graph_entities, "proof_move", decide)
        move = await decide(*arguments, **named)
        await desk.graph.entity_manager.update(copy, {"name": f"The {NEW} lamp"})
        return move

    monkeypatch.setattr(graph_entities, "proof_move", decides)
    await desk.graph.entity_manager.update(copy, {"content": NEW_TEXT})

    row = await desk.graph.entity_manager.get(copy)
    assert (row.name, row.content) == (f"The {NEW} lamp", NEW_TEXT)
    assert await readers(desk, copy) == READERS


async def test_an_edit_that_changes_nothing_leaves_a_copy_open(
    desk: SimpleNamespace, copy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody saves the name that a copy has, also while another gives it a new one."""
    pieces = await drawn(desk, copy)
    before = await shown_of(desk, "grace", pieces)
    name = (await desk.graph.entity_manager.get(copy)).name
    decide = graph_entities.proof_move

    async def decides(*arguments: Any, **named: Any) -> Any:
        monkeypatch.setattr(graph_entities, "proof_move", decide)
        move = await decide(*arguments, **named)
        await desk.graph.entity_manager.update(copy, {"name": f"The {NEW} lamp"})
        return move

    await edited(desk, copy, name=name)
    assert await shown_of(desk, "grace", pieces) == before
    monkeypatch.setattr(graph_entities, "proof_move", decides)
    await desk.graph.entity_manager.update(copy, {"name": name})

    assert (await desk.graph.entity_manager.get(copy)).name == name
    assert await readers(desk, copy) == READERS


TASK_EDIT = {"title": f"The {NEW} lamp", "description": BOUGHT.format(NEW)}


async def _over_rest(desk: SimpleNamespace, copy: str) -> None:
    answer = await ask(desk, "grace", "PATCH", f"/tasks/{copy}", json=TASK_EDIT)
    assert answer.status_code == 200, answer.text


async def _over_mcp(desk: SimpleNamespace, copy: str) -> None:
    status, text = await desk.member("grace").use(*as_tool("update_task", copy, TASK_EDIT))
    assert status == 200, text
    assert "Updated" in text or "updated" in text, text


async def _from_the_queue(desk: SimpleNamespace, copy: str) -> None:
    assert (await update_task({}, copy, dict(TASK_EDIT), desk.id))["success"]


async def _as_an_entry(desk: SimpleNamespace, copy: str) -> None:
    fields = {"name": TASK_EDIT["title"], "description": TASK_EDIT["description"]}
    await edited(desk, copy, "grace", **fields)


@pytest.mark.parametrize("way", [_over_rest, _over_mcp, _from_the_queue, _as_an_entry])
async def test_a_shared_task_stays_open_whichever_way_it_is_edited(
    desk: SimpleNamespace, way: Callable[[SimpleNamespace, str], Awaitable[None]]
) -> None:
    memory = await capture(desk, BOUGHT.format(OLD), kind="task")
    copy = await share(desk, memory)

    await way(desk, copy)

    row = await desk.graph.entity_manager.get(copy)
    assert (row.entity_type, row.name) == (EntityType.TASK, f"The {NEW} lamp")
    assert await readers(desk, copy) == READERS
    for name in ("grace", "owen"):
        assert copy in await found(desk, name, NEW)
        assert copy not in await found(desk, name, OLD)
    await correct(desk, memory, "hide")
    assert await readers(desk, copy) == ()


async def test_work_on_a_shared_task_leaves_it_open(
    desk: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """None of this ever changed what a proof covers."""
    for job in ("enqueue_create_learning_episode", "enqueue_create_learning_procedure"):
        monkeypatch.setattr(job_queue, job, AsyncMock())
    copy = await share(desk, await capture(desk, BOUGHT.format(OLD), kind="task"))
    published = await proof(desk, copy)
    grace = desk.member("grace")
    for method, path, body in (
        ("PATCH", f"/tasks/{copy}", {"status": "doing", "priority": "high", "tags": ["lamps"]}),
        ("POST", f"/tasks/{copy}/notes", {"content": "The bulb is in."}),
        ("POST", f"/tasks/{copy}/complete", {"learnings": "Lamps need bulbs."}),
    ):
        answer = await grace.ask(method, path, json=body)
        assert answer.status_code in (200, 201), answer.text
        assert await readers(desk, copy) == READERS

    assert await proof(desk, copy) == published


async def test_maintenance_leaves_an_edited_copy_open(desk: SimpleNamespace, copy: str) -> None:
    await edited(desk, copy, **EDITS["all of them"])
    before = await proof(desk, copy)

    await scope_backfill(desk, dry_run=False)
    for backfill in (backfill_project_id_from_relationships, backfill_denormalized_fields):
        assert not (await backfill(organization_id=desk.id)).errors

    assert await proof(desk, copy) == before
    assert await readers(desk, copy) == READERS


async def test_a_shared_epic_stays_open_when_epics_become_tasks(desk: SimpleNamespace) -> None:
    memory = await capture(desk, BOUGHT.format(OLD), kind="epic")
    copy = await share(desk, memory)
    published = await proof(desk, copy)

    for reverse, kind in ((False, EntityType.TASK), (True, EntityType.EPIC)):
        collapsed = await collapse_epics_in_org(
            desk.graph.client, group_id=desk.id, reverse=reverse, dry_run=False
        )
        assert (collapsed.errors, collapsed.epics_converted) == ([], 1)
        assert (await desk.graph.entity_manager.get(copy)).entity_type is kind
        assert await readers(desk, copy) == READERS
        assert await share(desk, memory) == copy
    assert await proof(desk, copy) == published
    await correct(desk, memory, "hide")
    await collapse_epics_in_org(desk.graph.client, group_id=desk.id, dry_run=False)
    assert await readers(desk, copy) == ()


async def test_a_copy_without_a_description_stays_open_when_it_gets_another_name(
    desk: SimpleNamespace, copy: str
) -> None:
    await edited(desk, copy, description="")
    assert await readers(desk, copy) == READERS

    await edited(desk, copy, **EDITS["name"])

    assert await readers(desk, copy) == READERS


async def by_another_hand(desk: SimpleNamespace, copy: str, /, **fields: Any) -> None:
    """Write to a copy without its proof, as version 1.10.0 does with an edit."""
    if "content" in fields:
        fields = {"description": stored_description("episode", fields["content"]), **fields}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(graph_entities, "proof_move", AsyncMock(return_value=None))
        await desk.graph.entity_manager.update(copy, fields)
    assert await readers(desk, copy) == ()


# Why a copy can be closed.
async def _hidden_and_restored(desk: SimpleNamespace, copy: str) -> None:
    await correct(desk, desk.memory, "hide")
    await correct(desk, desk.memory, "restore")


async def _retired(desk: SimpleNamespace, copy: str) -> None:
    await desk.graph.client.execute_query(
        "UPDATE memory_derivations SET active = false WHERE target_id = $copy;", copy=copy
    )


async def _an_older_version(desk: SimpleNamespace, copy: str) -> None:
    await by_another_hand(desk, copy, content=BOUGHT.format("saffron"))


async def test_an_edit_does_not_open_a_copy_that_was_closed(
    desk: SimpleNamespace, copy: str
) -> None:
    await by_another_hand(desk, copy, content=BOUGHT.format("saffron"))

    await desk.graph.entity_manager.update(copy, {"content": NEW_TEXT})

    assert await readers(desk, copy) == ()
    assert await ways_to_find(desk, "grace", ASKED, NEW) == set()


async def test_a_moved_copy_is_open_only_where_it_went(desk: SimpleNamespace, copy: str) -> None:
    """The server takes the copy to a project that Ada isn't in."""
    pieces = await drawn(desk, copy)
    assert await shown_of(desk, "ada", pieces)
    place = {"project_id": desk.secret, "scope_key": desk.secret}

    await desk.graph.entity_manager.update(copy, {"metadata": place})

    async def assert_away() -> None:
        assert "ada" not in await readers(desk, copy)
        assert await shown_of(desk, "ada", pieces | await drawn(desk, copy)) == []
        assert not await found(desk, "ada", "Zephyr") & {copy, *pieces}

    await assert_away()
    await reopen_edited_copies(desk.graph)
    await desk.jobs.run()
    await assert_away()
    assert await readers(desk, copy) == ("grace", "owen")
    for name in ("grace", "owen"):
        assert copy in await found(desk, name, "Zephyr")
    await correct(desk, desk.memory, "hide")
    assert await readers(desk, copy) == ()


async def promote(desk: SimpleNamespace, memory: str) -> str:
    """Promote a memory of Ada's to the project, and return the copy."""
    place = {"promote_to_scope": "project", "promote_to_scope_key": desk.shared}
    body = {"candidate_id": memory, "project": desk.shared, **place}
    answer = await ask(desk, "ada", "POST", "/memory/promote", json=body)
    assert answer.json()["success"], answer.text
    return answer.json()["promoted_id"]


async def test_a_promoted_copy_stays_open_when_it_is_edited(desk: SimpleNamespace) -> None:
    memory = await capture(desk, BOUGHT.format(OLD))
    copy = await promote(desk, memory)
    await edited(desk, copy, "grace", **EDITS["all of them"])

    assert await readers(desk, copy) == READERS
    assert await promote(desk, memory) == copy
    assert NEW in (await opens(desk, "owen", copy) or "")
    await correct(desk, memory, "hide")
    assert await readers(desk, copy) == ()


async def test_sharing_again_answers_with_the_edited_copy(desk: SimpleNamespace, copy: str) -> None:
    await edited(desk, copy, "grace", **EDITS["all of them"], category="shopping")

    assert await share(desk, desk.memory) == copy

    row = await desk.graph.entity_manager.get(copy)
    assert (row.name, row.content) == (f"The {NEW} lamp", NEW_TEXT)
    assert await readers(desk, copy) == READERS


async def joins(desk: SimpleNamespace, name: str, project: str) -> None:
    [record] = await desk.auth.execute_query(
        "SELECT VALUE uuid FROM projects WHERE graph_project_id = $project;", project=project
    )
    member = {
        "uuid": str(uuid4()),
        "organization_id": desk.id,
        "project_id": str(record),
        "user_id": getattr(desk, name),
        "role": "project_contributor",
    }
    await desk.auth.execute_query("CREATE project_members CONTENT $member;", member=member)


@pytest.mark.parametrize("words", [None, "all of them"])
async def test_sharing_again_works_after_the_author_joined_another_project(
    desk: SimpleNamespace, copy: str, words: str | None
) -> None:
    if words is not None:
        await edited(desk, copy, "grace", **EDITS[words])
    published = await proof(desk, copy)
    await joins(desk, "ada", desk.secret)

    assert await share(desk, desk.memory) == copy

    assert await proof(desk, copy) == published
    assert await readers(desk, copy) == READERS


@pytest.mark.parametrize("closed_by", [_hidden_and_restored, _retired, _an_older_version])
async def test_sharing_again_does_not_bring_back_a_copy_that_is_closed(
    desk: SimpleNamespace,
    copy: str,
    closed_by: Callable[[SimpleNamespace, str], Awaitable[None]],
) -> None:
    await edited(desk, copy, **EDITS["content"])
    await closed_by(desk, copy)

    newer = await share(desk, desk.memory)

    assert newer != copy
    assert await readers(desk, copy) == ()
    assert OLD in (await opens(desk, "grace", newer) or "")
    assert await readers(desk, newer) == READERS


async def test_a_move_closes_what_was_drawn_at_once(desk: SimpleNamespace, copy: str) -> None:
    """Whoever moves a copy, and even if nobody gets to draw it again. Grace isn't where it goes."""
    pieces = await drawn(desk, copy)
    assert await shown_of(desk, "grace", pieces)
    place = {"project_id": desk.readonly, "scope_key": desk.readonly}

    await desk.graph.entity_manager.update(copy, {"metadata": place})

    assert await readers(desk, copy) == ("ada", "owen")
    assert await drawn(desk, copy) == pieces
    assert await shown_of(desk, "grace", pieces) == []


async def test_sharing_again_after_a_move_makes_a_copy_where_it_is_wanted(
    desk: SimpleNamespace, copy: str
) -> None:
    await joins(desk, "ada", desk.secret)
    copies = [copy]
    for _round in range(2):
        await edited(desk, copies[-1], "ada", metadata={"project_id": desk.secret})
        copies.append(await share(desk, desk.memory))

    assert len(set(copies)) == 3
    rows = [await desk.graph.entity_manager.get(each) for each in copies]
    places = [row.metadata["project_id"] for row in rows]
    assert places == [desk.secret, desk.secret, desk.shared]
    assert [await readers(desk, each) for each in copies] == [READERS] * 3


# Metadata that names something else than what the copy was made from. A copy that was
# edited on an older version can have it, and a request can't write the identity.
OTHER_SOURCES = {
    "another kind": {"reflection_identity": {"purpose": "candidate", "kind": "bogus"}},
    "no title": {"reflection_identity": {"title": None}},
    "other sources": {"source_ids": ["another"]},
}


@pytest.mark.parametrize("other", OTHER_SOURCES)
async def test_sharing_again_beside_a_copy_that_says_something_else_makes_a_new_one(
    desk: SimpleNamespace, copy: str, other: str
) -> None:
    await desk.graph.entity_manager.update(copy, {"metadata": OTHER_SOURCES[other]})

    newer = await share(desk, desk.memory)

    assert newer != copy
    assert OLD in (await opens(desk, "grace", newer) or "")
    assert await readers(desk, newer) == READERS


@pytest.mark.parametrize("other", ["another kind", "no title"])
async def test_an_edit_leaves_what_a_copy_was_made_from(
    desk: SimpleNamespace, copy: str, other: str
) -> None:
    before = (await desk.graph.entity_manager.get(copy)).metadata["reflection_identity"]

    await edited(desk, copy, "grace", metadata=OTHER_SOURCES[other])

    after = (await desk.graph.entity_manager.get(copy)).metadata["reflection_identity"]
    assert after == before
    assert await share(desk, desk.memory) == copy


async def _open(desk: SimpleNamespace, copy: str, by: str = "grace") -> tuple[int, str]:
    answer = await ask(desk, by, "GET", f"/entities/{copy}")
    return answer.status_code, answer.text


async def _edit(desk: SimpleNamespace, copy: str, by: str = "grace") -> tuple[int, str]:
    answer = await edit(desk, copy, by, category="shopping")
    return answer.status_code, answer.text


async def _edit_as_a_task(desk: SimpleNamespace, copy: str, by: str = "grace") -> tuple[int, str]:
    answer = await ask(desk, by, "PATCH", f"/tasks/{copy}", json={"priority": "high"})
    return answer.status_code, NEW + answer.text


async def _edit_over_mcp(desk: SimpleNamespace, copy: str, by: str = "grace") -> tuple[int, str]:
    asked = as_tool("update_task", copy, {"priority": "high"})
    status, text = await desk.member(by).use(*asked)
    return (status if "Task updated" in text else 404), NEW + text


@pytest.mark.parametrize("ask_for_it", [_open, _edit, _edit_as_a_task, _edit_over_mcp])
async def test_a_copy_is_there_for_whoever_asks_while_somebody_edits_it(
    desk: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    ask_for_it: Callable[[SimpleNamespace, str], Awaitable[tuple[int, str]]],
) -> None:
    """The edit is stored after a request read the copy, and before it checks who may open it."""
    copy = await share(desk, await capture(desk, BOUGHT.format(OLD), kind="task"))
    get, edits = EntityManager.get, []

    async def then_somebody_edits(manager: EntityManager, entity_id: str) -> Any:
        row = await get(manager, entity_id)
        if entity_id == copy and not edits:
            edits.append(copy)
            await desk.graph.entity_manager.update(copy, {"name": f"The {NEW} lamp"})
        return row

    monkeypatch.setattr(EntityManager, "get", then_somebody_edits)

    status, text = await ask_for_it(desk, copy)

    assert edits == [copy]
    assert status == 200, text
    assert NEW in text


@pytest.mark.parametrize("ask_for_it", [_open, _edit, _edit_as_a_task, _edit_over_mcp])
async def test_a_copy_answers_like_any_entry_to_those_who_cannot_open_it(
    desk: SimpleNamespace, ask_for_it: Callable[..., Awaitable[tuple[int, str]]]
) -> None:
    """Ada isn't in the project that the server takes the copy to."""
    copy = await share(desk, await capture(desk, BOUGHT.format(OLD), kind="task"))
    there = {**desk.in_project, "project_id": desk.secret, "scope_key": desk.secret}
    await desk.graph.entity_manager.update(copy, {"metadata": there})
    entry = await add(desk, EntityType.TASK, "An ordinary task", metadata=there)
    assert await readers(desk, copy) == ("grace", "owen")

    said = []
    for each in (copy, entry, "missing"):
        status, text = await ask_for_it(desk, each, "ada")
        said.append((status, re.sub(r"req_\w+", "", text.replace(each, "that one"))))

    assert said[0] == said[1]
    assert said[0][0] == (404 if ask_for_it is _edit_over_mcp else 403)
    if ask_for_it is _edit_over_mcp:
        assert said[0] == said[2]


async def test_a_copy_that_moves_during_a_search_is_not_shown_to_those_it_left(
    desk: SimpleNamespace, copy: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A search reads a copy, and asks whether it is current when it is somewhere else."""
    decide = graph_derivations.unavailable_graph_derivation_ids
    place = {"project_id": desk.secret, "scope_key": desk.secret}
    moves = []

    async def after_a_move(organization_id: str, ids: Any, **named: Any) -> set[str]:
        if copy in list(ids) and not moves:
            moves.append(copy)
            await desk.graph.entity_manager.update(copy, {"metadata": place, "content": NEW_TEXT})
        return await decide(organization_id, ids, **named)

    monkeypatch.setattr(graph_derivations, "unavailable_graph_derivation_ids", after_a_move)
    answer = await ask(desk, "ada", "POST", "/search", json={"query": ASKED, "limit": 50})

    assert moves == [copy]
    assert copy not in {each["id"] for each in answer.json()["results"]}
    assert await readers(desk, copy) == ("grace", "owen")


async def through_a_backup(desk: SimpleNamespace, *, server: str, clean: bool) -> set[str]:
    """Back up the graph and the texts, and restore them here or where they aren't yet.

    Returns the entries that come back closed.
    """
    made = await create_backup(organization_id=desk.id)
    assert made.backup_data is not None, made
    texts = await content_archive.export_content_archive_payload(organization_id=desk.id)
    assert desk.memory in str(texts["tables"])
    if server == "another":
        for table in ("raw_captures", "source_states"):
            await desk.content.execute_query(
                f"DELETE {table} WHERE organization_id = $org;", org=desk.id
            )
        await desk.graph.client.execute_query("DELETE relates_to; DELETE entity;")
        await desk.graph.client.execute_query("DELETE memory_derivations; DELETE source_states;")
        await add(desk, EntityType.DECISION, "What the other server has", metadata=desk.in_project)

    restored = await restore_backup(
        made.backup_data, organization_id=desk.id, skip_existing=not clean, clean=clean
    )
    came_back = await content_archive.restore_content_archive_payload(texts, clean=clean)

    assert not restored.errors
    assert not came_back.errors
    assert not came_back.quarantined
    return {str(each["source_id"]) for each in restored.quarantined}


@pytest.mark.parametrize("clean", [True, False])
@pytest.mark.parametrize("server", ["the same", "another"])
async def test_an_edited_copy_survives_a_backup(
    desk: SimpleNamespace, copy: str, server: str, clean: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(content_archive, "build_surreal_content_client", lambda: desk.content)
    monkeypatch.setattr(desk.content, "close", AsyncMock())
    await edited(desk, copy, "grace", **EDITS["all of them"])
    await desk.jobs.run()
    pieces = await drawn(desk, copy)
    before = await shown_of(desk, "grace", pieces)

    assert await through_a_backup(desk, server=server, clean=clean) == set()

    assert await readers(desk, copy) == READERS
    assert NEW in (await opens(desk, "owen", copy) or "")
    assert len(await shown_of(desk, "grace", pieces)) == len(before)
    assert await share(desk, desk.memory) == copy
    await correct(desk, desk.memory, "hide")
    assert await readers(desk, copy) == ()


async def test_an_older_backup_does_not_take_an_edited_copy_apart(
    desk: SimpleNamespace, copy: str
) -> None:
    """It holds the copy as it was shared. Without --clean, what is stored stays."""
    made = await create_backup(organization_id=desk.id)
    assert made.backup_data is not None, made
    await edited(desk, copy, **EDITS["all of them"])

    restored = await restore_backup(made.backup_data, organization_id=desk.id)

    assert restored.success, restored.errors
    row = await desk.graph.entity_manager.get(copy)
    assert (row.content, (await proof(desk, copy))["body_sha256"]) == (
        NEW_TEXT,
        graph_target_digest(row),
    )
    assert await readers(desk, copy) == READERS


@pytest.mark.parametrize(
    "updates",
    [
        {"name": "  The lamp  "},
        {"content": "  The lamp.\n"},
        {"content": ""},
        {"description": ""},
        {"description": None},
        {"name": "Lamp", "title": "Another", "description": "About it.", "content": "It."},
        {"metadata": {"description": "About it.", "title": "Lamp", "project_id": None}},
        {"metadata": {"memory_scope": "private", "scope_key": None, "principal_id": "somebody"}},
        {"metadata": {"memory_scope": None, "scope_key": None}},
    ],
)
@pytest.mark.parametrize("kind", [None, EntityType.TASK])
async def test_the_proof_names_what_an_update_really_leaves(
    desk: SimpleNamespace, updates: dict[str, Any], kind: EntityType | None
) -> None:
    """Whatever an update makes of its values, the proof says the same."""
    copy = await share(desk, await capture(desk, BOUGHT.format(OLD)))
    if kind is not None:
        await desk.graph.client.execute_query(
            "UPDATE entity SET entity_type = $kind, attributes.entity_type = $kind "
            "WHERE uuid = $copy;",
            kind=kind.value,
            copy=copy,
        )
        digest = graph_target_digest(await desk.graph.entity_manager.get(copy))
        await desk.graph.client.execute_query(
            "UPDATE memory_derivations SET body_sha256 = $digest WHERE target_id = $copy;",
            digest=digest,
            copy=copy,
        )
    before = graph_target_digest(await desk.graph.entity_manager.get(copy))

    await desk.graph.entity_manager.update(copy, updates)

    now = graph_target_digest(await desk.graph.entity_manager.get(copy))
    assert (await proof(desk, copy))["body_sha256"] == now
    assert updates in ({"content": ""}, {"description": None}) or now != before


@pytest.mark.parametrize("way", ["clean", "overwrite"])
@pytest.mark.parametrize("words", ["content", "name"])
async def test_an_edited_copy_that_goes_back_to_a_backup_stays_open(
    desk: SimpleNamespace, copy: str, backup: SimpleNamespace, words: str, way: str
) -> None:
    """It is left as an edit back to the text of the backup leaves it."""
    before = await proof(desk, copy)
    ways = await ways_to_find(desk, "grace", ASKED, OLD)
    facts = await drawn(desk, copy)
    pages = await shown_of(desk, "grace", facts)
    assert ways
    assert len(pages) > 1
    await backup.take()
    await edited(desk, copy, **EDITS[words])
    await reopen_edited_copies(desk.graph)
    await desk.jobs.run()

    for _run in range(2):
        await (backup.restore if way == "clean" else backup.overwrite)()

        assert await readers(desk, copy) == READERS
        assert await proof(desk, copy) == before
        assert await found(desk, "grace", NEW) == set()
        await reopen_edited_copies(desk.graph)
        await desk.jobs.run()
        assert await ways_to_find(desk, "grace", ASKED, OLD) == ways
        assert await drawn(desk, copy) == facts
        assert len(await shown_of(desk, "grace", facts)) == len(pages)

    await correct(desk, desk.memory, "hide", by="ada")
    assert await readers(desk, copy) == ()


async def write_vector(desk: SimpleNamespace, copy: str) -> None:
    """Embed a copy as the job does, which marks its association."""
    provider = offline_provider()
    manager = EntityManager(desk.graph.client, group_id=desk.id, embedding_provider=provider)
    before = (await proof(desk, copy)).get("validation_write_witness")
    assert await manager.backfill_embeddings_if_current([await manager.get(copy)]) == [copy]
    assert (await proof(desk, copy))["validation_write_witness"] not in (None, before)


@pytest.mark.parametrize("way", ["clean", "overwrite"])
@pytest.mark.parametrize("embedded", ["since the backup", "before it too"])
async def test_a_copy_that_was_embedded_since_the_backup_stays_open_when_it_goes_back(
    desk: SimpleNamespace, copy: str, backup: SimpleNamespace, embedded: str, way: str
) -> None:
    """What a job marks on the association doesn't say who may read the copy."""
    if embedded == "before it too":
        await write_vector(desk, copy)
    before = await proof(desk, copy)
    before.pop("validation_write_witness", None)
    await backup.take()
    await edited(desk, copy, **EDITS["content"])
    await reopen_edited_copies(desk.graph)
    await desk.jobs.run()
    await write_vector(desk, copy)

    await (backup.restore if way == "clean" else backup.overwrite)()

    assert await readers(desk, copy) == READERS
    assert OLD in (await opens(desk, "grace", copy) or "")
    after = await proof(desk, copy)
    after.pop("validation_write_witness", None)
    assert after == before
    await reopen_edited_copies(desk.graph)
    await desk.jobs.run()
    assert copy in await found(desk, "grace", OLD)
    assert await found(desk, "grace", NEW) == set()

    await correct(desk, desk.memory, "hide", by="ada")
    assert await readers(desk, copy) == ()


@pytest.mark.parametrize("way", ["clean", "overwrite"])
@pytest.mark.parametrize(
    "since",
    [
        "active = false",
        "principal_id = 'somebody else'",
        "authority_ceiling.projects = []",
        "observations[0].generation += 1",
        "body_sha256 = 'another text'",
    ],
)
async def test_a_copy_that_was_shared_otherwise_since_the_backup_closes_when_it_goes_back(
    desk: SimpleNamespace, copy: str, backup: SimpleNamespace, since: str, way: str
) -> None:
    await backup.take()
    await edited(desk, copy, **EDITS["content"])
    await write_vector(desk, copy)
    await desk.graph.client.execute_query(
        f"UPDATE memory_derivations SET {since} WHERE target_id = $copy;",  # noqa: S608
        copy=copy,
    )

    await (backup.restore if way == "clean" else backup.overwrite)()

    assert (await proof(desk, copy))["active"] is False
    assert await readers(desk, copy) == ()
