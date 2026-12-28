"""The server finishes a correction that was interrupted.

A correction saves the memory first and then changes every row that was made
from it. Whatever stops it in between, the minute job leaves the rows as an
undisturbed correction does. Runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from structlog.testing import capture_logs

from sibyl.coordination._local.broker import LocalQueueBroker
from sibyl.coordination.broker import JobStatus
from sibyl.core_runtime_ports import ApiQueuePort
from sibyl.jobs import lifecycle_repair
from sibyl.jobs.entities import backfill_entity_embeddings, project_memory_batch
from sibyl.persistence import content_archive
from sibyl.persistence.content_runtime import purge_due_deleted_raw_captures
from sibyl_core.backends.surreal.schema_correction_due import mark_corrected_captures
from sibyl_core.memory_pipeline.source_lifecycle import correction_blocked
from sibyl_core.migrate import graph_companion_restore
from sibyl_core.projection import project_memory_entity
from sibyl_core.services import (
    content_client,
    memory_correction,
    memory_embedding,
    memory_lifecycle,
    memory_lineage,
    revised_entries,
    unfinished_corrections,
)
from sibyl_core.services.bookkeeping import CORRECTION_DUE_AT, FACTS_DUE
from sibyl_core.services.content_raw_persistence import get_raw_memory, remember_raw_memory
from sibyl_core.services.graph import EntityManager, RelationshipManager
from sibyl_core.services.graph_client import SurrealGraphClient
from sibyl_core.services.memory_source_validation import reconcile_raw_source_lifecycle
from sibyl_core.tools.admin import create_backup, restore_backup
from tests.test_corrected_memory_store import found, private_text, rows_with
from tests.test_every_named_entry_store import Jobs
from tests.test_routes_net import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)
from tests.test_routes_stored_values import app as app, call  # noqa: PLC0414
from tests.test_routes_task_notes_store import world as world  # noqa: PLC0414
from tests.test_who_may_replace_store import (
    correct,
    read as read,  # noqa: PLC0414
    ways as ways,  # noqa: PLC0414
)

ACTIONS = ["delete", "redact", "mark_wrong", "hide", "mark_stale", "revise", "restore"]
PARTS = [f"part {n}: " + "the kiln cools overnight, " * 34 for n in range(4)]
# The new text is cut into fewer passages than the old one.
OLD, NEW = "\n\n".join(PARTS), "\n\n".join(PARTS[:3])


class Died(BaseException):
    """The process is gone, so nothing after this runs."""


@pytest.fixture
def minute(ways: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The world with its minute job, vectors, and a queue that keeps what it is given."""
    monkeypatch.setenv("SIBYL_MOCK_LLM", "1")
    monkeypatch.setattr(lifecycle_repair, "list_org_ids", AsyncMock(return_value=[ways.id]))
    ways.jobs = Jobs()
    for module in (revised_entries, memory_embedding):
        monkeypatch.setattr(module, "get_queue_port", lambda: ways.jobs)

    async def tick() -> dict[str, int]:
        return await lifecycle_repair.repair_lifecycle_all_orgs({})

    ways.tick = tick
    return ways


@contextmanager
def failing(how: str) -> Iterator[None]:
    refuses = AsyncMock(side_effect=RuntimeError("no"))
    dies = AsyncMock(side_effect=Died)
    queue = SimpleNamespace(enqueue_memory_projection=refuses)
    owner, stand_ins = {
        "the process dies": (memory_correction, {"_project_correction_to_graph": dies}),
        "the graph is down": (memory_lifecycle, {"get_surreal_graph_runtime": refuses}),
        "the graph takes no change": (EntityManager, {"update": refuses}),
        "the queue refuses": (revised_entries, {"get_queue_port": lambda: queue}),
        "old passages stay": (EntityManager, {"delete": refuses, "delete_many": refuses}),
        "passages get no links": (RelationshipManager, {"create_direct_bulk": refuses}),
    }[how]
    with pytest.MonkeyPatch.context() as patch:
        for name, stand_in in stand_ins.items():
            patch.setattr(owner, name, stand_in)
        yield


@contextmanager
def one_read_fails(step: tuple[Any, str], read: tuple[Any, str], about: str = "") -> Iterator[None]:
    """From this step on, the first read about something fails, and the next one doesn't."""
    begin, ask = getattr(*step), getattr(*read)
    failed = []

    async def fails(*arguments: Any, **named: Any) -> Any:
        if about not in str(arguments):
            return await ask(*arguments, **named)
        patch.setattr(*read, ask)
        failed.append(about)
        raise ConnectionError("the socket closed")

    async def begins(*arguments: Any, **named: Any) -> Any:
        patch.setattr(*read, fails)
        return await begin(*arguments, **named)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(*step, begins)
        yield
    assert failed == [about]


async def corrected(
    app: SimpleNamespace, capture: str, action: str, who: str = "Ada Lovelace"
) -> bool | None:
    """Correct a memory as Ada, and return whether the answer says that it is finished."""
    revised = {"revised_content": f"{NEW}\n\n{who} moved to Lisbon."}
    fields = revised if action == "revise" else {}
    try:
        answer = await correct(app.member("ada"), capture, action, **fields)
    except BaseExceptionGroup as gone:
        if gone.subgroup(Died) is None:
            raise
        return None
    assert answer["applied"] is True
    return answer["recall_impact"]["propagation_complete"]


async def remembered(
    app: SimpleNamespace, project: str, action: str = "", who: str = "Ada Lovelace"
) -> str:
    """A memory with passages, facts and names, ready for a correction."""
    asked = {
        "title": f"Trip of {who}",
        "content": f"{OLD}\n\n{who} moved to Berlin.",
        "kind": "episode",
        "project": project,
        "memory_scope": "project",
    }
    status, answer = await app.member("ada").use("remember", asked)
    assert status == 200, answer
    entry = re.search(r"episode_\w+", answer)
    assert entry is not None, answer
    row = await app.graph.entity_manager.get(entry.group(0))
    capture = row.metadata["raw_memory_id"]
    await project_memory_entity(
        source=row,
        entity_manager=app.graph.entity_manager,
        relationship_manager=app.graph.relationship_manager,
        group_id=app.id,
        generate_embeddings=False,
    )
    if action == "restore":
        assert await corrected(app, capture, "hide") is True
        app.jobs.given.clear()
    return capture


async def everything(app: SimpleNamespace) -> list[list[dict[str, Any]]]:
    return [
        await app.graph.client.execute_query("SELECT * FROM entity ORDER BY uuid;"),
        await app.graph.client.execute_query("SELECT * FROM relates_to ORDER BY uuid;"),
        await app.content.execute_query("SELECT * FROM raw_captures ORDER BY uuid;"),
    ]


async def made_from(app: SimpleNamespace, capture: str) -> list[str]:
    """The rows of a memory, without what tells it from another one with the same text."""
    entities, links, captures = await everything(app)
    rows = [row for row in entities if capture in json.dumps(row, default=str)]
    ids = {row["uuid"] for row in rows}
    for link in links:
        if ids & {link["source_id"], link["target_id"]}:
            # A link without a sentence of its own gets its vector from the IDs at its ends.
            said = link["attributes"].get("fact")
            rows.append(
                link if said else link | {"fact_embedding": bool(link.get("fact_embedding"))}
            )
    rows += [row for row in captures if capture in json.dumps(row, default=str)]
    own = {"id", "in", "out", "revision"}
    kept = [{key: value for key, value in row.items() if key not in own} for row in rows]
    text = "\n".join(sorted(json.dumps(row, default=str, sort_keys=True) for row in kept))
    # The memory's history has the entries that the graph named when it was saved.
    text = re.sub(r'"derived_ids": \[[^]]*\]', "", text)
    # A row that is written twice has counters at zero, and another one has none.
    text = re.sub(r'"\w+_count": 0, ', "", text)
    text = re.sub(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?(\+00:00|Z)?", "<time>", text)
    return sorted(re.sub(r"[0-9a-f]{8}[0-9a-f-]*", "<id>", text).split("\n"))


async def marked(app: SimpleNamespace) -> set[str]:
    rows = await app.content.execute_query(
        "SELECT uuid FROM raw_captures WHERE correction_due_at != NONE;"
    )
    return {row["uuid"] for row in rows}


async def pair(app: SimpleNamespace, action: str) -> list[str]:
    """The same memory in two projects of Ada's, one to correct undisturbed."""
    return [await remembered(app, project, action) for project in (app.shared, app.other)]


def failures(logs: list[Any]) -> list[Any]:
    """What was logged as gone wrong, without the usual words on new passages and slow queries."""
    usual = {"passage_projection_lifecycle_reconciled", "surreal_query_slow"}
    warned = [line for line in logs if line["log_level"] in {"warning", "error"}]
    return [line for line in warned if line["event"] not in usual]


def drawn(app: SimpleNamespace) -> list[str]:
    """The texts whose facts are asked for."""
    asked = [job for job in app.jobs.given if job.startswith("enqueue_memory_projection")]
    return [city for job in asked for city in ("Berlin", "Lisbon") if city in job]


@pytest.mark.parametrize(
    "failure", ["the process dies", "the graph is down", "the graph takes no change"]
)
@pytest.mark.parametrize("action", ACTIONS)
async def test_the_next_minute_finishes_what_was_interrupted(
    minute: SimpleNamespace, action: str, failure: str
) -> None:
    healthy, broken = await pair(minute, action)
    assert await corrected(minute, healthy, action) is True
    assert await marked(minute) == set()
    asked = drawn(minute)

    with failing(failure):
        assert not await corrected(minute, broken, action)

    assert await made_from(minute, broken) != await made_from(minute, healthy)
    assert await marked(minute) == {broken}

    with capture_logs() as logs:
        assert (await minute.tick())["failed_organizations"] == 0

    assert await made_from(minute, broken) == await made_from(minute, healthy)
    assert await marked(minute) == set()
    assert drawn(minute) == asked * 2
    assert failures(logs) == []


@pytest.mark.parametrize(
    "failure", ["the queue refuses", "old passages stay", "passages get no links"]
)
async def test_a_revise_is_finished_when_everything_is_made_from_the_new_text(
    minute: SimpleNamespace, failure: str
) -> None:
    healthy, broken = await pair(minute, "revise")
    assert await corrected(minute, healthy, "revise") is True

    with failing(failure):
        assert await corrected(minute, broken, "revise") is False
        assert await marked(minute) == {broken}
        await minute.tick()
        assert await marked(minute) == {broken}, "it fails again"
    await due_again(minute)
    await minute.tick()

    assert await marked(minute) == set()
    assert await made_from(minute, broken) == await made_from(minute, healthy)
    assert "Berlin" not in drawn(minute)
    assert len(drawn(minute)) >= 2, "one job for each memory"


GETS = (EntityManager, "get")
WALKS = (memory_correction, "_project_correction_to_graph")
LOOKUPS = {
    "the entry": (WALKS, GETS),
    "its passages": (WALKS, (SurrealGraphClient, "execute_query"), "array::distinct"),
    "what the answer names": ((memory_lifecycle, "_unlink_graph_supersession"), GETS),
}


@pytest.mark.parametrize("what", LOOKUPS)
@pytest.mark.parametrize("action", ["hide", "revise", "restore"])
async def test_a_lookup_that_failed_is_made_up_for(
    minute: SimpleNamespace, action: str, what: str
) -> None:
    """What could not be read may still be there, so the answer doesn't call it finished."""
    healthy, broken = await pair(minute, action)
    assert await corrected(minute, healthy, action) is True

    with one_read_fails(*LOOKUPS[what]):
        fields = {"revised_content": f"{NEW}\n\nAda Lovelace moved to Lisbon."}
        answer = await correct(
            minute.member("ada"), broken, action, **(fields if action == "revise" else {})
        )

    assert answer["recall_impact"]["propagation_complete"] is False
    assert "note" not in answer["recall_impact"], "the entry can have the new text"
    assert await marked(minute) == {broken}
    await minute.tick()
    assert await marked(minute) == set()
    assert await made_from(minute, broken) == await made_from(minute, healthy)


async def test_a_preview_says_when_it_could_not_read_everything(minute: SimpleNamespace) -> None:
    capture = await remembered(minute, minute.shared)
    asked = {"action": "revise", "reason": "She moved.", "revised_content": "Lisbon."}
    told = []
    for step in ((memory_lifecycle, "_correction_graph_entity_ids"), None):
        with one_read_fails(step, GETS) if step else nullcontext():
            path = f"/memory/inspect/{capture}/corrections/preview"
            answer = await minute.member("ada").ask("POST", path, json=asked)
        told.append(answer.json())

    assert [each["metadata"]["derived_lookup_complete"] for each in told] == [False, True]
    assert all("note" not in each["recall_impact"] for each in told)


async def due_again(app: SimpleNamespace) -> None:
    """Let the time pass after which a correction that failed is tried again."""
    await app.content.execute_query(
        "UPDATE raw_captures SET correction_due_at = $now WHERE correction_due_at != NONE;",
        now=datetime.now(UTC),
    )


async def test_a_new_text_gets_its_facts_from_the_queue_of_a_server_that_was_starting(
    minute: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server's own queue refuses every job until it has started."""
    jobs = (project_memory_batch, backfill_entity_embeddings)
    queue = LocalQueueBroker(functions={job.__name__: job for job in jobs})
    monkeypatch.setattr("sibyl.jobs.queue.get_queue", lambda: queue)
    for module in (revised_entries, memory_embedding):
        monkeypatch.setattr(module, "get_queue_port", ApiQueuePort)
    capture = await remembered(minute, minute.shared)
    assert "MENTIONS" in await rows_with(minute, "Berlin")

    assert await corrected(minute, capture, "revise") is False
    assert await marked(minute) == {capture}
    assert "MENTIONS" not in await rows_with(minute, "Berlin")

    await queue.startup()
    try:
        await minute.tick()
        assert await marked(minute) == set()
        [job] = await queue.list_jobs(function="project_memory_batch")
        for _ in range(1200):
            if (await queue.get_job_status(job.job_id)).status == JobStatus.COMPLETE:
                break
            await asyncio.sleep(0.05)
    finally:
        await queue.shutdown()
    assert "MENTIONS" in await rows_with(minute, "Lisbon")
    assert "MENTIONS" not in await rows_with(minute, "Berlin")


@pytest.mark.parametrize("failure", ["the queue refuses", "the other memory can't be read"])
async def test_a_name_goes_to_the_other_memory_that_has_it_once_nothing_fails(
    minute: SimpleNamespace, failure: str
) -> None:
    capture = await remembered(minute, minute.shared)
    await remembered(minute, minute.shared, who="Ada Lovelace in May")
    others = (content_client, "select_many"), "uuid IN $source_ids"

    with (
        failing(failure)
        if failure == "the queue refuses"
        else one_read_fails((memory_lifecycle, "propagate_source_correction"), *others)
    ):
        assert await corrected(minute, capture, "hide") is False
    assert drawn(minute) == []
    assert await marked(minute) == {capture}
    await minute.tick()

    assert drawn(minute) == ["Berlin"]
    assert await marked(minute) == set()


async def test_a_finished_correction_stays_as_it_is(
    minute: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An upgrade and a restore mark every corrected memory, whatever became of it."""
    provider = AsyncMock(side_effect=AssertionError("nothing to embed"))
    for number, action in enumerate(ACTIONS):
        who = f"Person{chr(65 + number)} Lovelace"
        capture = await remembered(minute, minute.shared, action, who=who)
        assert await corrected(minute, capture, action, who=who) is True
    await minute.tick()
    before, jobs = await everything(minute), list(minute.jobs.given)
    monkeypatch.setattr(revised_entries, "configured_embedding_provider", provider)

    await mark_corrected_captures(minute.content.execute_query)
    assert len(await marked(minute)) == len(ACTIONS)
    with capture_logs() as logs:
        await minute.tick()

    assert await everything(minute) == before
    assert minute.jobs.given == jobs
    assert failures(logs) == []
    provider.assert_not_called()


async def test_a_later_correction_keeps_its_own_mark(
    minute: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is interrupted as well, while the server finishes the first one."""
    healthy, broken = await pair(minute, "restore")
    assert await corrected(minute, healthy, "restore") is True
    settle = unfinished_corrections.settle_mark
    with failing("the process dies"):
        assert await corrected(minute, broken, "mark_stale") is None

    async def after_another(*arguments: Any, **named: Any) -> None:
        monkeypatch.setattr(unfinished_corrections, "settle_mark", settle)
        with failing("the process dies"):
            assert await corrected(minute, broken, "restore") is None
        await settle(*arguments, **named)

    monkeypatch.setattr(unfinished_corrections, "settle_mark", after_another)
    await minute.tick()

    assert await marked(minute) == {broken}
    await minute.tick()
    assert await marked(minute) == set()
    links = [row for row in await shown(minute, broken) if row]
    assert links == [row for row in await shown(minute, healthy) if row]


async def reviewed(app: SimpleNamespace, capture: str, state: str) -> None:
    path, body = f"/entities/captures/{capture}", {"review_state": state}
    answer = await call(app, "PATCH", path, json=body)
    assert answer.status_code == 200, answer.text


@pytest.mark.parametrize("interrupted", [True, False])
@pytest.mark.parametrize("action", ["revise", "restore"])
async def test_a_corrected_memory_that_is_archived_for_a_while_comes_back(
    minute: SimpleNamespace, action: str, interrupted: bool
) -> None:
    healthy, archived = await pair(minute, action)
    assert await corrected(minute, healthy, action) is True
    with failing("the process dies") if interrupted else nullcontext():
        await corrected(minute, archived, action)

    await reviewed(minute, archived, "archived")
    assert await marked(minute) == {archived}
    await minute.tick()
    assert await marked(minute) == set()
    assert not [row for row in await shown(minute, archived) if row.endswith("False")]

    await reviewed(minute, archived, "pending")
    assert await marked(minute) == {archived}
    await minute.tick()
    assert await marked(minute) == set()
    assert await shown(minute, archived) == await shown(minute, healthy)


async def shown(app: SimpleNamespace, capture: str) -> list[str]:
    """What the members find of a memory, without its IDs."""
    entities, _, _ = await everything(app)
    rows = [row for row in entities if capture in json.dumps(row, default=str)]
    return sorted(
        f"{row['entity_type']} {row['name'][:20]} {correction_blocked(row['attributes'])}"
        for row in rows
        if row["entity_type"] != "passage"
    )


REVISED = "Ada Lovelace moved to Lisbon."
LATE = {
    "its text can't follow": ("follow_revised_text", OSError),
    "the process dies": ("rebuild_revised_entry", Died),
}


@pytest.mark.parametrize(
    "failure", ["nothing", *LATE, "the queue refuses", "the graph takes no change"]
)
async def test_an_entry_that_is_stored_after_a_revise_gets_the_new_text(
    minute: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    ada, old = minute.member("ada"), "Ada Lovelace moved to Berlin."
    capture = await private_text(ada, old)
    await correct(ada, capture, "revise", revised_content=REVISED)
    assert await marked(minute) == set()
    place = {"memory_scope": "private", "raw_memory_id": capture, "capture_mode": "remember"}
    entry = {"name": "Trip", "content": old, "entity_type": "episode", "metadata": place}

    with monkeypatch.context() as patch, ExitStack() as stack:
        if failure in LATE:
            step, error = LATE[failure]
            patch.setattr(revised_entries, step, AsyncMock(side_effect=error))
        elif failure != "nothing":
            stack.enter_context(failing(failure))
        if failure == "the process dies":
            stack.enter_context(pytest.raises(BaseExceptionGroup))
        await ada.ask("POST", "/entities?sync=true", json=entry)
    await minute.tick()

    [row] = await minute.graph.client.execute_query(
        "SELECT uuid FROM entity WHERE attributes.raw_memory_id = $capture;", capture=capture
    )
    stored = await minute.graph.entity_manager.get(row["uuid"])
    assert stored.content == REVISED
    assert not correction_blocked(stored.metadata)
    assert FACTS_DUE not in stored.metadata
    assert "Lisbon" in drawn(minute)
    assert await marked(minute) == set()


@pytest.mark.parametrize("reviser", ["ada", "grace"])
async def test_a_text_reaches_a_private_entry_only_from_the_one_who_can_open_it(
    minute: SimpleNamespace, reviser: str
) -> None:
    """The memory is for the whole project, and its entry only for its author."""
    capture = await remembered(minute, minute.shared)
    await minute.graph.client.execute_query(
        "UPDATE entity SET memory_scope = 'private', attributes.memory_scope = 'private', "
        "attributes.scope_key = NONE, attributes.principal_id = $ada "
        "WHERE attributes.raw_memory_id = $capture;",
        capture=capture,
        ada=minute.ada,
    )
    with failing("the process dies"), pytest.raises(BaseExceptionGroup):
        await correct(minute.member(reviser), capture, "revise", revised_content=REVISED)
    assert await marked(minute) == {capture}
    await minute.tick()

    [row] = await minute.graph.client.execute_query(
        "SELECT content FROM entity WHERE attributes.raw_memory_id = $capture;", capture=capture
    )
    assert ("Lisbon" in row["content"]) is (reviser == "ada")
    assert await marked(minute) == set()


@pytest.mark.parametrize("action", ["hide", "revise", "restore"])
@pytest.mark.parametrize(
    "moment", ["before the walk", "in the walk", "at the end of the walk", "before the passages"]
)
async def test_a_correction_and_the_minute_job_at_once(
    minute: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, action: str, moment: str
) -> None:
    """Both take the same change to the same rows, and neither is in the way."""
    healthy, broken = await pair(minute, action)
    assert await corrected(minute, healthy, action) is True
    owner, name = {
        "before the walk": (memory_correction, "_project_correction_to_graph"),
        "in the walk": (EntityManager, "update"),
        "at the end of the walk": (memory_lineage, "redraw_shared_names"),
        "before the passages": (revised_entries, "reproject_entity_passages"),
    }[moment]
    original, ticks = getattr(owner, name), []

    async def meanwhile(*arguments: Any, **named: Any) -> Any:
        monkeypatch.setattr(owner, name, original)
        ticks.append(await minute.tick())
        return await original(*arguments, **named)

    monkeypatch.setattr(owner, name, meanwhile)
    with capture_logs() as logs:
        assert await corrected(minute, broken, action) is True

    assert [tick["failed_organizations"] for tick in ticks] == (
        [] if moment == "before the passages" and action != "revise" else [0]
    )
    assert failures(logs) == []
    assert await marked(minute) == set()
    await minute.tick()
    assert await made_from(minute, broken) == await made_from(minute, healthy)


async def test_one_that_cannot_be_finished_holds_nothing_up(
    minute: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    captures = [
        await remembered(minute, minute.shared, who=f"Person{letter} Lovelace") for letter in "ABC"
    ]
    with failing("the process dies"):
        for capture in captures:
            assert await corrected(minute, capture, "hide") is None
    stuck, *others = captures
    walk = unfinished_corrections.propagate_source_correction

    async def stumbles(runtime: Any, *, memory: Any, **named: Any) -> Any:
        if memory.id == stuck:
            raise ValueError(memory.raw_content)
        return await walk(runtime, memory=memory, **named)

    sweeps = AsyncMock(wraps=lifecycle_repair.repair_raw_capture_embeddings)
    monkeypatch.setattr(lifecycle_repair, "repair_raw_capture_embeddings", sweeps)
    with monkeypatch.context() as patch:
        # There is room for one, so the one that is stuck has to leave it to the others.
        patch.setattr(unfinished_corrections, "CORRECTIONS_PER_PASS", 1)
        patch.setattr(unfinished_corrections, "propagate_source_correction", stumbles)
        with capture_logs() as logs:
            left = []
            for _ in range(3):
                assert (await minute.tick())["failed_organizations"] == 0
                left.append(await marked(minute))

    assert left == [{stuck, others[1]}, {stuck}, {stuck}]
    assert sweeps.await_count == 2, "the third minute has nothing to do"
    (warning,) = [line for line in logs if line["event"] == "correction_not_finished"]
    assert (warning["source_id"], warning["error_type"]) == (stuck, "ValueError")
    assert "kiln" not in str(logs)

    await due_again(minute)
    await minute.tick()
    assert await marked(minute) == set()


async def test_a_draft_does_not_wait_for_the_graph(
    minute: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture = await remembered(minute, minute.shared)
    draft = await remember_raw_memory(
        organization_id=minute.id,
        principal_id=minute.ada,
        source_id="draft",
        raw_content="Berlin is where Ada Lovelace went.",
        metadata={"raw_source_ids": [capture]},
        embedding_provider=None,
    )
    await reconcile_raw_source_lifecycle(
        draft,
        principal_id=minute.ada,
        accessible_projects={minute.shared},
        embedding_provider=None,
    )
    with failing("the process dies"):
        assert await corrected(minute, capture, "hide") is None

    async def blocked() -> bool:
        row = await get_raw_memory(organization_id=minute.id, memory_id=draft.id)
        return correction_blocked(row.metadata)

    assert not await blocked()
    with monkeypatch.context() as patch:
        patch.setattr(
            lifecycle_repair,
            "background_graph_runtime",
            Mock(side_effect=ConnectionError("the graph is down")),
        )
        await minute.tick()

    assert await blocked()
    assert await marked(minute) == {capture}
    await minute.tick()
    assert await marked(minute) == set()


async def test_a_deleted_memory_is_purged_after_its_correction_is_finished(
    minute: SimpleNamespace,
) -> None:
    capture = await remembered(minute, minute.shared)
    with failing("the process dies"):
        assert await corrected(minute, capture, "delete") is None
    much_later = datetime.now(UTC) + timedelta(days=3650)
    await minute.content.execute_query(
        "UPDATE raw_captures SET deleted_at = time::now(), purge_after = time::now() "
        "WHERE uuid = $uuid;",
        uuid=capture,
    )

    with capture_logs() as logs:
        assert await purge_due_deleted_raw_captures(now=much_later) == 0
        await minute.tick()
        assert await purge_due_deleted_raw_captures(now=much_later) == 1

    (waits,) = [line for line in logs if line["event"] == "purge_waits_for_corrections"]
    assert (waits["log_level"], waits["count"], waits["source_ids"]) == ("warning", 1, [capture])
    assert await get_raw_memory(organization_id=minute.id, memory_id=capture) is None


def to_the_project(minute: SimpleNamespace, way: str, capture: str) -> dict[str, Any]:
    if way == "/memory/share":
        return {
            "source_ids": [capture],
            "target_scope": "project",
            "target_scope_key": minute.shared,
            "project_id": minute.shared,
        }
    return {
        "candidate_id": capture,
        "promote_to_scope": "project",
        "promote_to_scope_key": minute.shared,
        "project": minute.shared,
    }


@pytest.mark.parametrize("way", ["/memory/share", "/memory/promote"])
@pytest.mark.parametrize("action", ["hide", "revise"])
async def test_an_entry_that_is_stored_after_a_correction_is_closed_later(
    minute: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, way: str, action: str
) -> None:
    """The correction didn't see the entry, and the request can't close it itself."""
    ada = minute.member("ada")
    capture = await private_text(ada, "Ada Lovelace moved to Berlin.")
    create, stored = EntityManager.create_direct_if_absent, []
    fields = {"revised_content": REVISED} if action == "revise" else {}
    refuses = AsyncMock(side_effect=RuntimeError("no"))

    with monkeypatch.context() as patch:

        async def after_the_correction(self: EntityManager, entity: Any, **named: Any) -> Any:
            if not stored:
                stored.append(entity.id)
                await correct(ada, capture, action, **fields)
            made = await create(self, entity, **named)
            patch.setattr(EntityManager, "update", refuses)
            return made

        patch.setattr(EntityManager, "create_direct_if_absent", after_the_correction)
        await ada.ask("POST", way, json=to_the_project(minute, way, capture))
    (entry,) = stored
    row = await minute.graph.entity_manager.get(entry)
    assert not correction_blocked(row.metadata), "nothing has closed it yet"

    for _ in range(2):
        await minute.tick()
        row = await minute.graph.entity_manager.get(entry)
        assert correction_blocked(row.metadata)
        assert await marked(minute) == set()


@pytest.mark.parametrize("way", ["/memory/share", "/memory/promote"])
async def test_a_memory_that_was_revised_while_it_was_shared_is_purged(
    minute: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, way: str
) -> None:
    """The entry was made from the old text, so it stays closed, and holds nothing up."""
    ada = minute.member("ada")
    capture = await private_text(ada, "Ada Lovelace moved to Berlin.")
    create, stored = EntityManager.create_direct_if_absent, []

    async def then_revised(self: EntityManager, entity: Any, **named: Any) -> Any:
        made = await create(self, entity, **named)
        if not stored:
            stored.append(entity.id)
            await correct(ada, capture, "revise", revised_content=REVISED)
        return made

    with monkeypatch.context() as patch:
        patch.setattr(EntityManager, "create_direct_if_absent", then_revised)
        await ada.ask("POST", way, json=to_the_project(minute, way, capture))
    (entry,) = stored

    for _ in range(3):
        await minute.tick()
        assert await marked(minute) == set()
        row = await minute.graph.entity_manager.get(entry)
        assert correction_blocked(row.metadata)
        for name in ("ada", "grace"):
            assert entry not in str(await found(minute, name, "Berlin"))

    await correct(ada, capture, "delete")
    await minute.content.execute_query(
        "UPDATE raw_captures SET deleted_at = time::now(), purge_after = time::now() "
        "WHERE uuid = $uuid;",
        uuid=capture,
    )
    await minute.tick()
    assert await purge_due_deleted_raw_captures(now=datetime.now(UTC) + timedelta(days=3650)) == 1
    assert await get_raw_memory(organization_id=minute.id, memory_id=capture) is None


async def test_a_restored_archive_finishes_what_was_interrupted_when_it_was_made(
    minute: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    healthy, broken = await pair(minute, "hide")
    assert await corrected(minute, healthy, "hide") is True
    with failing("the process dies"):
        assert await corrected(minute, broken, "hide") is None
    monkeypatch.setattr(content_archive, "build_surreal_content_client", lambda: minute.content)
    monkeypatch.setattr(minute.content, "close", AsyncMock())
    archive = await content_archive.export_content_archive_payload(minute.id)
    written = json.dumps(archive, default=str)
    assert healthy in written
    assert broken in written
    assert CORRECTION_DUE_AT not in written

    restored = await content_archive.restore_content_archive_payload(archive, clean=True)

    assert not restored.errors
    again = await content_archive.export_content_archive_payload(minute.id)
    assert again["tables"] == archive["tables"]
    assert await marked(minute) == {healthy, broken}
    await minute.tick()
    assert await marked(minute) == set()
    assert await made_from(minute, broken) == await made_from(minute, healthy)


@pytest.mark.parametrize("action", ["revise", "restore"])
async def test_an_older_graph_gets_the_corrections_that_came_after_it(
    minute: SimpleNamespace, action: str
) -> None:
    capture = await remembered(minute, minute.shared, action)
    backup = await create_backup(organization_id=minute.id)
    text = {"revised_content": f"{OLD}\n\n{REVISED}"} if action == "revise" else {}
    await correct(minute.member("ada"), capture, action, **text)
    assert await marked(minute) == set()

    async def stored() -> tuple[list[str], set[str]]:
        return await shown(minute, capture), await rows_with(minute, "Lisbon")

    before = await stored()
    restored = await restore_backup(
        backup.backup_data, organization_id=minute.id, skip_existing=False, clean=True
    )
    assert restored.success, restored.errors
    assert await stored() != before
    assert await marked(minute) == {capture}
    minute.jobs.given.clear()
    await minute.tick()

    assert await marked(minute) == set()
    assert await stored() == before
    assert ("Lisbon" in drawn(minute)) is (action == "revise")


async def test_a_graph_restore_that_stops_partway_leaves_no_old_text(
    minute: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rows that it wrote before it stopped are kept."""
    capture = await remembered(minute, minute.shared)
    backup = await create_backup(organization_id=minute.id)
    await correct(minute.member("ada"), capture, "revise", revised_content=f"{OLD}\n\n{REVISED}")
    (entry,) = await minute.graph.client.execute_query(
        "SELECT uuid FROM entity WHERE attributes.raw_memory_id = $capture "
        "AND entity_type = 'episode';",
        capture=capture,
    )
    with monkeypatch.context() as patch:
        patch.setattr(
            graph_companion_restore, "apply_companions", AsyncMock(side_effect=RuntimeError("no"))
        )
        result = await restore_backup(
            backup.backup_data, organization_id=minute.id, skip_existing=False, clean=True
        )
    assert not result.success
    assert len(result.errors) == 1
    assert "Berlin" in (await minute.graph.entity_manager.get(entry["uuid"])).content

    await minute.tick()

    row = await minute.graph.entity_manager.get(entry["uuid"])
    assert "Lisbon" in row.content
    assert "Berlin" not in row.content
    assert await marked(minute) == set()


async def test_nobody_is_shown_what_a_correction_still_owes(minute: SimpleNamespace) -> None:
    capture = await remembered(minute, minute.shared)
    with failing("the queue refuses"):
        assert await corrected(minute, capture, "revise") is False
    entities, _, captures = await everything(minute)
    (entry,) = [row["uuid"] for row in entities if row["attributes"].get(FACTS_DUE)]
    assert any(row.get(CORRECTION_DUE_AT) for row in captures)

    ada = minute.member("ada")
    told = [str(await found(minute, "ada", "Lisbon"))]
    assert entry in told[0]
    for method, path, body in (
        ("GET", f"/entities/{entry}", {}),
        ("GET", "/entities", {}),
        ("GET", f"/memory/inspect/{capture}", {"user": minute.owen}),
        ("POST", "/search/explore", {"json": {"mode": "list", "types": ["episode"]}}),
        ("POST", "/memory/raw/recall", {"json": {"query": "Lisbon"}}),
        ("PATCH", f"/entities/{entry}", {"json": {"metadata": {"seen": "yes", FACTS_DUE: 99}}}),
    ):
        answer = await call(minute, method, path, **body)
        assert answer.status_code == 200, (path, answer.text)
        told.append(answer.text)
    for tool, arguments in (
        ("search", {"query": "Lisbon", "project": minute.shared}),
        ("context", {"goal": "Lisbon", "project": minute.shared}),
        ("explore", {"mode": "list", "types": ["episode"], "project": minute.shared}),
    ):
        status, answer = await ada.use(tool, arguments)
        assert status == 200, answer
        told.append(answer)
    for answer in told:
        assert FACTS_DUE not in answer
        assert CORRECTION_DUE_AT not in answer

    stored = await minute.graph.entity_manager.get(entry)
    assert stored.metadata["seen"] == "yes"
    assert stored.metadata[FACTS_DUE] == 2, "a request can't write it"


async def test_a_text_that_is_too_long_for_an_entry_leaves_nothing_to_finish(
    minute: SimpleNamespace,
) -> None:
    """Waiting doesn't make it shorter, so the answer says what stays hidden, as the preview."""
    ada = minute.member("ada")
    capture = await remembered(minute, minute.shared)
    asked = {
        "action": "revise",
        "reason": "Everything.",
        "revised_content": "Lisbon. " + "the kiln cools overnight, " * 2000,
    }

    preview = await ada.ask("POST", f"/memory/inspect/{capture}/corrections/preview", json=asked)
    answer = await ada.ask("POST", f"/memory/inspect/{capture}/corrections", json=asked)

    told = answer.json()["recall_impact"]
    assert told["propagation_complete"] is True
    assert "longer than the 50,000 characters" in told["note"]
    for key in ("outdated_entity_ids", "note", "command_note"):
        assert preview.json()["recall_impact"][key] == told[key]
    assert await marked(minute) == set()
    assert "Lisbon" not in str((await everything(minute))[0])
