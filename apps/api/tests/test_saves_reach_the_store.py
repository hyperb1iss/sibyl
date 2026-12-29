"""What a save that was answered with success leaves in the store.

Every test goes through the routes, with real workers behind them, on both
queues (the one in the process, and Redis when SIBYL_LIVE_REDIS_HOST and
SIBYL_LIVE_REDIS_PORT name one) and on both engines (the embedded one, and a
live server with SIBYL_LIVE_SURREAL_TESTS=1).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from structlog.testing import capture_logs

import sibyl.mcp_tools.context as mcp_context
from sibyl.config import settings
from sibyl.coordination import broker as broker_module
from sibyl.coordination.broker import JobStatus
from sibyl.core_runtime_ports import install_core_runtime_ports
from sibyl.jobs import earlier_version, memory_extraction
from sibyl.jobs.entities import create_entity
from sibyl.jobs.worker import WorkerSettings
from sibyl.mcp_tools.memory import _remember_mcp_memory
from sibyl_core.errors import EntityExistsError
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.memory_extraction import MemoryBatchEntityExtractionResult
from sibyl_core.models.tasks import Task
from sibyl_core.projection import passages as passage_cuts
from sibyl_core.runtime_ports import reset_runtime_ports
from sibyl_core.services import graph_write_authority
from sibyl_core.services.graph import MAX_ENTITY_CONTENT_CHARS, EntityManager
from sibyl_core.services.graph_write_authority import row_author
from sibyl_core.tools import add as add_module
from tests.queue_workers import QUEUES, Workers, staffed_queue
from tests.test_routes_net import client_for, token_for
from tests.test_routes_task_notes_store import (
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    world as world,  # noqa: PLC0414
)

TITLE = "How the queue drains"


def long_text(word: str, sections: int = 12) -> str:
    """A text that is cut into passages, each naming ``word``."""
    return "\n\n".join(
        f"## Part {number}\n\n" + " ".join([f"{word} drains lane {number} first."] * 20)
        for number in range(sections)
    )


@pytest.fixture(params=QUEUES)
async def workers(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Workers]:
    monkeypatch.setenv("SIBYL_MOCK_LLM", "true")
    monkeypatch.setitem(settings.__dict__, "auto_extract_entities", False)
    functions = (getattr(function, "coroutine", function) for function in WorkerSettings.functions)
    jobs = {function.__name__: function for function in functions}
    install_core_runtime_ports()
    try:
        async with staffed_queue(request.param, jobs, monkeypatch) as (_, workers):
            yield workers
    finally:  # Also when there is no Redis, which skips the test from in here.
        reset_runtime_ports()


async def save(
    world: SimpleNamespace, user: str, text: str, *, sync: bool = False, **body: Any
) -> dict[str, Any]:
    async with client_for(world, user) as client:
        answer = await client.post(
            f"/api/entities?sync={str(sync).lower()}",
            json={
                "name": TITLE,
                "content": text,
                "entity_type": "decision",
                "metadata": {"project_id": world.shared},
                **body,
            },
        )
    assert answer.status_code == 201, answer.text
    return answer.json()


def call_mcp_as(world: SimpleNamespace, user: str, monkeypatch: pytest.MonkeyPatch) -> None:
    token = SimpleNamespace(token=token_for(world, user))
    monkeypatch.setattr(mcp_context, "get_access_token", lambda: token)


async def read(world: SimpleNamespace, user: str, entity_id: str) -> dict[str, Any]:
    async with client_for(world, user) as client:
        answer = await client.get(f"/api/entities/{entity_id}")
    assert answer.status_code == 200, answer.text
    return answer.json()


async def decisions(world: SimpleNamespace) -> dict[str, str]:
    rows = await world.graph.client.execute_query(
        "SELECT uuid, content FROM entity WHERE entity_type = 'decision';"
    )
    return {str(row["uuid"]): str(row["content"]) for row in rows}


async def passages(world: SimpleNamespace, entity_id: str) -> list[str]:
    rows = await world.graph.client.execute_query(
        "SELECT content FROM entity WHERE entity_type = 'passage' "
        "AND attributes.parent_entity_id = $parent;",
        parent=entity_id,
    )
    return [str(row["content"]) for row in rows]


@pytest.mark.parametrize("sync", [False, True], ids=["queued", "sync"])
async def test_a_save_is_stored_when_it_is_answered(
    world: SimpleNamespace, workers: Workers, sync: bool
) -> None:
    """Whether or not a worker ever gets to the rest."""
    workers.hold("create_entity")
    saved = await save(world, world.ada, "Lanes drain first.", sync=sync)

    stored = await read(world, world.ada, saved["id"])
    assert stored["content"] == "Lanes drain first."
    assert (saved["revision"], saved["created_at"] is not None) == (stored["revision"], True)
    async with client_for(world, world.ada) as client:
        found = await client.post("/api/search", json={"query": "lanes drain"})
    assert saved["id"] in {result["id"] for result in found.json()["results"]}


@pytest.mark.parametrize("worked_off", [True, False], ids=["worked off", "still queued"])
async def test_the_last_save_is_what_is_read(
    world: SimpleNamespace, workers: Workers, worked_off: bool
) -> None:
    if not worked_off:
        workers.hold("create_entity")
    for text in ("Lanes drain first.", "Lanes drain last.", "Lanes drain first."):
        saved = await save(world, world.ada, text)
        await workers.rest()
        assert (await read(world, world.ada, saved["id"]))["content"] == text

    await workers.let_go()
    assert await decisions(world) == {saved["id"]: "Lanes drain first."}


async def test_an_answer_and_its_job_speak_for_their_own_text(
    world: SimpleNamespace, workers: Workers
) -> None:
    """The second save isn't told that the first one's job is done."""
    named: list[str] = []
    for text in ("Lanes drain first.", "Lanes drain last."):
        workers.hold("create_entity")
        saved = await save(world, world.ada, text)
        receipt = saved["background_jobs"]["entity_create"]
        stored = await read(world, world.ada, saved["id"])
        assert (stored["content"], stored["revision"]) == (text, saved["revision"])
        assert (receipt["status"], receipt["entity_ids"]) == ("complete", [saved["id"]])

        [job_id] = receipt["job_ids"]
        queue = broker_module.get_broker()
        assert (await queue.get_job_status(job_id)).status != JobStatus.COMPLETE
        await workers.let_go()
        assert (await queue.get_job_status(job_id)).status == JobStatus.COMPLETE
        named.append(job_id)

    assert len(set(named)) == 2


async def test_a_memory_remembered_again_over_mcp_says_the_new_text(
    world: SimpleNamespace, workers: Workers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its receipt speaks for the entry that search reads, not only for the raw memory."""
    call_mcp_as(world, world.ada, monkeypatch)

    async def remember(text: str, **named: Any) -> dict[str, Any]:
        return await _remember_mcp_memory(
            title=TITLE,
            content=text,
            kind="decision",
            domain=None,
            project=world.shared,
            tags=named.pop("tags", None),
            related_to=None,
            active_task=False,
            **named,
        )

    for text in ("Lanes drain first.", "Lanes drain last."):
        saved = await remember(text)
        assert saved["success"], saved
        assert saved["mutation_receipt"]["applied"] is True
        stored = await read(world, world.ada, saved["id"])
        assert (stored["content"], stored["revision"]) == (text, saved["revision"])

    # What it was given to be found by stays until another call names that.
    for named, held in (
        ({"tags": ["lanes"], "retrieval_keys": ["LANE_7"], "atomic": True}, (["lanes"], True)),
        ({}, (["lanes"], True)),
        ({"tags": [], "retrieval_keys": [], "atomic": False}, ([], False)),
    ):
        saved = await remember("Lanes drain last.", **named)
        row = (await world.graph.entity_manager.get(saved["id"])).metadata
        assert (row.get("tags") or [], bool(row.get("agent_atomic"))) == held
        assert bool(row.get("retrieval_keys")) == bool(held[0])

    # Somebody's save after this one isn't what this one is told about.
    check = add_module.reconcile_with_capture

    async def saving_first(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(add_module, "reconcile_with_capture", check)
        await save(world, world.ada, "Lanes drain in between.")
        return await check(*args, **kwargs)

    monkeypatch.setattr(add_module, "reconcile_with_capture", saving_first)
    overtaken = await remember("Lanes drain now.")
    stored = await read(world, world.ada, overtaken["id"])
    assert stored["content"] == "Lanes drain in between."
    assert overtaken["revision"] == saved["revision"] + 1 < stored["revision"]

    monkeypatch.setattr(
        EntityManager,
        "create_direct_bulk_authorized",
        AsyncMock(side_effect=ConnectionError("the store is gone")),
    )
    lost = await remember("Lanes never drain.")
    assert (lost["success"], lost["mutation_receipt"]["applied"]) == (False, False)


@pytest.mark.parametrize("newest_first", [False, True], ids=["in order", "newest first"])
async def test_the_last_save_wins_whichever_job_runs_first(
    world: SimpleNamespace, workers: Workers, newest_first: bool
) -> None:
    workers.hold("create_entity")
    await save(world, world.ada, long_text("Quasarwombat"))
    saved = await save(world, world.ada, long_text("Nebulaferret", sections=6))
    await workers.let_go(newest_first=newest_first)

    assert await decisions(world) == {saved["id"]: long_text("Nebulaferret", sections=6)}
    cut = await passages(world, saved["id"])
    assert len(cut) > 1
    assert all("Nebulaferret" in text and "Quasarwombat" not in text for text in cut)


async def test_a_save_that_waits_overtakes_one_that_is_queued(
    world: SimpleNamespace, workers: Workers
) -> None:
    """The first vector of an organization comes to a row that was stored without one.

    The embedded engine takes the whole process down when an upsert brings it.
    """
    workers.hold("create_entity")
    first = await save(world, world.ada, long_text("Quasarwombat"))
    last = await save(world, world.ada, long_text("Nebulaferret", sections=6), sync=True)
    await workers.let_go()

    assert await decisions(world) == {first["id"]: long_text("Nebulaferret", sections=6)}
    assert last["id"] == first["id"]
    cut = await passages(world, first["id"])
    assert len(cut) > 1
    assert all("Nebulaferret" in text for text in cut)


async def delete(world: SimpleNamespace, entity_id: str, **query: Any) -> httpx.Response:
    async with client_for(world, world.grace) as client:
        return await client.delete(f"/api/entities/{entity_id}", params=query)


@pytest.mark.parametrize("deleted", [False, True], ids=["replaced", "deleted and saved again"])
@pytest.mark.parametrize("sync", [False, True], ids=["queued", "sync"])
async def test_a_text_that_was_replaced_while_it_was_cut_leaves_no_passages(
    world: SimpleNamespace,
    workers: Workers,
    monkeypatch: pytest.MonkeyPatch,
    sync: bool,
    deleted: bool,
) -> None:
    """The first save's passages are written after the second save's are.

    An entry that was deleted counts its revisions from one again.
    """
    write = EntityManager.create_direct_bulk
    replaced: list[dict[str, Any]] = []

    async def replacing_first(self: EntityManager, entities: Any, **more: Any) -> list[str]:
        if not replaced and any(entity.entity_type == "passage" for entity in entities):
            replaced.append({})
            if deleted:
                [first] = await decisions(world)
                assert (await delete(world, first)).status_code == 204
            replaced[0] = await save(world, world.ada, long_text("Nebulaferret", sections=6))
            for _ in range(500):
                if await passages(world, replaced[0]["id"]):
                    break
                await asyncio.sleep(0.01)
        return await write(self, entities, **more)

    monkeypatch.setattr(EntityManager, "create_direct_bulk", replacing_first)
    async with client_for(world, world.ada) as client:
        answer = await client.post(
            f"/api/entities?sync={str(sync).lower()}",
            json={
                "name": TITLE,
                "content": long_text("Quasarwombat"),
                "entity_type": "decision",
                "metadata": {"project_id": world.shared},
            },
        )
        assert answer.status_code == 201, answer.text
    await workers.rest()

    assert replaced[0]["id"] == answer.json()["id"]
    assert replaced[0]["revision"] == (1 if deleted else 2)
    assert "Nebulaferret" in (await read(world, world.ada, replaced[0]["id"]))["content"]
    cut = await passages(world, replaced[0]["id"])
    assert len(cut) > 1
    assert all("Nebulaferret" in text and "Quasarwombat" not in text for text in cut)


def _meet_before_the_commit(monkeypatch: pytest.MonkeyPatch, *, everyone: int) -> None:
    """Everybody has found the ID free and decided to use it before anybody commits."""
    commit = graph_write_authority._replace_seen
    decided: list[Any] = []
    met = asyncio.Event()

    async def meeting(client: Any, records: Any, seen: Any) -> Any:
        if len(decided) < everyone:
            decided.append(seen)
            assert set(seen.values()) == {None}
        if len(decided) == everyone:
            met.set()
        await asyncio.wait_for(met.wait(), timeout=10)
        return await commit(client, records, seen)

    monkeypatch.setattr(graph_write_authority, "_replace_seen", meeting)


@pytest.mark.parametrize("sync", ["false", "true"])
async def test_two_people_who_save_one_title_at_once_each_keep_their_own(
    world: SimpleNamespace, workers: Workers, monkeypatch: pytest.MonkeyPatch, sync: str
) -> None:
    _meet_before_the_commit(monkeypatch, everyone=2)
    texts = {world.ada: "Ada drains the lanes.", world.grace: "Grace closes the lanes."}

    async def post(user: str) -> str:
        async with client_for(world, user) as client:
            answer = await client.post(
                f"/api/entities?sync={sync}",
                json={
                    "name": TITLE,
                    "content": texts[user],
                    "entity_type": "decision",
                    "metadata": {"project_id": world.shared},
                },
            )
        assert answer.status_code == 201, answer.text
        return answer.json()["id"]

    ids = dict(zip(texts, await asyncio.gather(*(post(user) for user in texts)), strict=True))
    for user, entity_id in ids.items():
        assert (await read(world, user, entity_id))["content"] == texts[user]
        assert row_author(await world.graph.entity_manager.get(entity_id)) == user
    await workers.rest()
    assert await decisions(world) == {ids[user]: text for user, text in texts.items()}

    # Each of them finds their own again.
    for user, entity_id in ids.items():
        assert await post(user) == entity_id


async def test_two_people_who_import_one_title_at_once_each_keep_their_own(
    world: SimpleNamespace, workers: Workers, monkeypatch: pytest.MonkeyPatch
) -> None:
    _meet_before_the_commit(monkeypatch, everyone=2)
    texts = {world.ada: "Ada drains the lanes.", world.grace: "Grace closes the lanes."}

    async def post(user: str) -> str:
        async with client_for(world, user) as client:
            answer = await client.post(
                "/api/entities/bulk",
                json={
                    "entities": [
                        {
                            "name": TITLE,
                            "content": texts[user],
                            "entity_type": "decision",
                            "skip_conflicts": True,
                            "metadata": {"project_id": world.shared},
                        }
                    ]
                },
            )
        assert answer.status_code == 201, answer.text
        return answer.json()["entities"][0]["id"]

    ids = dict(zip(texts, await asyncio.gather(*(post(user) for user in texts)), strict=True))
    await workers.rest()
    assert await decisions(world) == {ids[user]: text for user, text in texts.items()}


async def test_a_batch_that_holds_one_entry_twice_is_refused(
    world: SimpleNamespace, workers: Workers
) -> None:
    """One row can't hold both texts. Which entry it is depends on more than the title."""

    def entry(text: str, name: str = TITLE, **body: Any) -> dict[str, Any]:
        return {
            "name": name,
            "content": text,
            "entity_type": "decision",
            "skip_conflicts": True,
            "metadata": {"project_id": world.shared},
            **body,
        }

    start = "Why lanes drain in the order they were opened in, " * 3
    apart = [
        entry("Lanes drain first."),
        entry("Lanes drain here.", metadata={}),
        entry("Lanes drain by kind.", category="operations"),
        entry("Lanes drain daily.", name=f"{start}, part one"),
        entry("Lanes drain weekly.", name=f"{start}, part two"),
    ]
    async with client_for(world, world.ada) as client:
        for again, first in (
            (entry("Lanes drain last."), 0),
            (entry("Lanes drain monthly.", name=f"{start}, part two"), 4),
        ):
            refused = await client.post(
                "/api/entities/bulk", json={"entities": [*apart, entry("Other", name="Z"), again]}
            )
            assert refused.status_code == 422, refused.text
            answer = refused.json()["detail"]
            assert answer["error"] == "same_entry_twice"
            assert f"entities[{first}] and entities[6]" in answer["message"]
            assert await decisions(world) == {}

        stored = await client.post("/api/entities/bulk", json={"entities": apart})
        assert stored.status_code == 201, stored.text
    ids = [entity["id"] for entity in stored.json()["entities"]]
    assert await decisions(world) == dict(
        zip(ids, [entity["content"] for entity in apart], strict=True)
    )


async def test_an_edit_during_an_older_cut_has_all_its_passages(
    world: SimpleNamespace, workers: Workers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The older cut retires what it doesn't use, between the edit's passages and their links."""
    retire, reconcile = passage_cuts._retire_passages_except, passage_cuts.reconcile_with_parent
    older_cut, written, retired, linked = (asyncio.Event() for _ in range(4))

    async def retiring(*args: Any, **kwargs: Any) -> Any:
        if older_cut.is_set():
            linked.set()
            return await retire(*args, **kwargs)
        older_cut.set()
        await written.wait()
        result = await retire(*args, **kwargs)
        retired.set()
        await linked.wait()
        return result

    async def reconciling(*args: Any, **kwargs: Any) -> Any:
        if older_cut.is_set() and not written.is_set():
            written.set()
            await retired.wait()
        return await reconcile(*args, **kwargs)

    monkeypatch.setattr(passage_cuts, "_retire_passages_except", retiring)
    monkeypatch.setattr(passage_cuts, "reconcile_with_parent", reconciling)

    saved = await save(world, world.ada, long_text("Quasarwombat", sections=6))
    async with asyncio.timeout(20), client_for(world, world.ada) as client:
        await older_cut.wait()
        edited = await client.patch(
            f"/api/entities/{saved['id']}", json={"content": long_text("Nebulaferret")}
        )
    assert edited.status_code == 200, edited.text
    await workers.rest()

    cut = await passages(world, saved["id"])
    assert all("Nebulaferret" in text and "Quasarwombat" not in text for text in cut)
    links = await world.graph.client.execute_query(
        "SELECT uuid FROM relates_to WHERE target_id = $id AND source_id IN "
        "(SELECT VALUE uuid FROM entity WHERE entity_type = 'passage');",
        id=saved["id"],
    )
    assert len(links) == len(cut) > len(long_text("Quasarwombat", sections=6)) // 1000


async def test_a_batch_is_stored_in_as_many_statements_as_one_entry(
    world: SimpleNamespace, workers: Workers, monkeypatch: pytest.MonkeyPatch
) -> None:
    statements: list[str] = []
    execute = graph_write_authority.execute_graph_transaction

    async def counting(client: Any, statement: str, **params: Any) -> Any:
        statements.append(statement)
        return await execute(client, statement, **params)

    monkeypatch.setattr(graph_write_authority, "execute_graph_transaction", counting)

    async def post(user: str, *names: str) -> int:
        statements.clear()
        metadata = {"project_id": world.shared}
        entry = {"content": TITLE, "entity_type": "decision", "skip_conflicts": True}
        entries = [{**entry, "name": name, "metadata": metadata} for name in names]
        async with client_for(world, user) as client:
            answer = await client.post("/api/entities/bulk", json={"entities": entries})
        assert answer.status_code == 201, answer.text
        return len(statements)

    names = [f"Lane {number}" for number in range(40)]
    alone = await post(world.ada, "Alone")
    assert await post(world.ada, *names) == alone
    assert await post(world.ada, *names) == alone
    # Only an ID that is taken by somebody else asks for the next one.
    assert await post(world.grace, "Lane 0", "Lane 40", "Lane 41") == alone + 1


async def test_one_person_saving_twice_at_once_has_one_entry(
    world: SimpleNamespace, workers: Workers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The later one is an edit, so it keeps what only the earlier one named."""
    _meet_before_the_commit(monkeypatch, everyone=2)
    named = {"lane": "north", "shift": "night"}
    saved = await asyncio.gather(
        *(
            save(world, world.ada, text, metadata={"project_id": world.shared, key: named[key]})
            for key, text in (("lane", "Lanes drain first."), ("shift", "Lanes drain last."))
        )
    )
    await workers.rest()

    last = max(saved, key=lambda answer: answer["revision"])
    assert {answer["revision"] for answer in saved} == {1, 2}
    assert await decisions(world) == {last["id"]: last["content"]}
    stored = await read(world, world.ada, last["id"])
    assert {key: stored["metadata"].get(key) for key in named} == named


async def test_one_title_saved_into_two_places_at_once_has_two_entries(
    world: SimpleNamespace, workers: Workers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same person, once for a project and once for no project at all."""
    _meet_before_the_commit(monkeypatch, everyone=2)
    shared, own = await asyncio.gather(
        save(world, world.ada, "The team drains the lanes."),
        save(world, world.ada, "I drain the lanes.", metadata={}),
    )
    await workers.rest()

    assert shared["id"] != own["id"]
    assert await decisions(world) == {
        shared["id"]: "The team drains the lanes.",
        own["id"]: "I drain the lanes.",
    }


async def test_a_request_that_is_sent_again_makes_no_second_entry(
    world: SimpleNamespace, workers: Workers
) -> None:
    """The client heard nothing: once while the job waits, once after it ran."""
    workers.hold("create_entity")
    first = await save(world, world.ada, "Lanes drain first.")
    again = await save(world, world.ada, "Lanes drain first.")
    await workers.let_go()
    later = await save(world, world.ada, "Lanes drain first.")
    await workers.rest()

    assert first["id"] == again["id"] == later["id"]
    assert await decisions(world) == {first["id"]: "Lanes drain first."}


async def test_a_save_lands_when_the_queue_is_down(
    world: SimpleNamespace, workers: Workers, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(*_args: Any, **_kwargs: Any) -> None:
        raise ConnectionError("the queue is gone")

    monkeypatch.setattr(broker_module._broker, "_enqueue_unique", refuse)
    saved = await save(world, world.ada, long_text("Quasarwombat"))

    assert (await read(world, world.ada, saved["id"]))["content"] == long_text("Quasarwombat")
    assert len(await passages(world, saved["id"])) > 1


async def test_a_deleted_entry_stays_deleted(world: SimpleNamespace, workers: Workers) -> None:
    """Also when its job had not run yet."""
    workers.hold("create_entity")
    saved = await save(world, world.ada, long_text("Quasarwombat"))
    assert (await delete(world, saved["id"])).status_code == 204
    await workers.let_go()

    assert await decisions(world) == {}
    assert await passages(world, saved["id"]) == []


async def test_a_delete_spares_what_was_saved_since_the_revision_it_names(
    world: SimpleNamespace, workers: Workers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The save lands when the delete has already looked at the entry."""
    looked_at = await save(world, world.ada, long_text("Quasarwombat"))
    await workers.rest()
    delete_many = EntityManager.delete_many

    async def saving_first(self: EntityManager, ids: Any, **more: Any) -> set[str]:
        if looked_at["id"] in ids:
            monkeypatch.setattr(EntityManager, "delete_many", delete_many)
            await save(world, world.ada, long_text("Nebulaferret", sections=6))
            await workers.rest()
        return await delete_many(self, ids, **more)

    monkeypatch.setattr(EntityManager, "delete_many", saving_first)
    refused = await delete(world, looked_at["id"], expected_revision=looked_at["revision"])

    assert refused.status_code == 409, refused.text
    answer = refused.json()["detail"]
    assert (answer["error"], answer["details"]) == (
        "revision_conflict",
        {"expected": str(looked_at["revision"]), "actual": str(looked_at["revision"] + 1)},
    )
    kept = await read(world, world.ada, looked_at["id"])
    assert "Nebulaferret" in kept["content"]
    cut = await passages(world, looked_at["id"])
    assert len(cut) > 1
    assert all("Nebulaferret" in text for text in cut)

    gone = await delete(world, looked_at["id"], expected_revision=kept["revision"])
    assert gone.status_code == 204, gone.text
    assert await decisions(world) == {}
    assert await passages(world, looked_at["id"]) == []


async def test_a_save_outlives_a_delete_that_was_asked_for_at_the_same_time(
    world: SimpleNamespace, workers: Workers
) -> None:
    """On a live server the two overlap. Whichever is first, the save is what is left."""
    for number in range(8):
        old = await save(world, world.ada, f"Lane {number} drains first.")
        deleted, new = await asyncio.gather(
            delete(world, old["id"], expected_revision=old["revision"]),
            save(world, world.ada, f"Lane {number} drains last."),
        )
        assert deleted.status_code in (204, 409), deleted.text
        assert await decisions(world) == {new["id"]: f"Lane {number} drains last."}


@pytest.mark.parametrize("newest_first", [False, True], ids=["in order", "newest first"])
async def test_the_model_is_asked_about_what_is_stored(
    world: SimpleNamespace,
    workers: Workers,
    monkeypatch: pytest.MonkeyPatch,
    newest_first: bool,
) -> None:
    """Not about a text that was replaced, or an entry that was deleted, since the job was queued."""
    asked: list[str] = []

    async def extract_many(prompts: list[str], **_: Any) -> list[Any]:
        asked.extend(prompts)
        return [MemoryBatchEntityExtractionResult(sources=[]) for _ in prompts]

    monkeypatch.setitem(settings.__dict__, "auto_extract_entities", True)
    monkeypatch.setattr(
        memory_extraction,
        "memory_batch_entity_extractor",
        lambda **_: SimpleNamespace(extract_many=extract_many),
    )
    workers.hold("create_entity")
    for word in ("Quasarwombat", "Nebulaferret"):
        await save(world, world.ada, long_text(word), entity_type="session")
    gone = await save(world, world.ada, long_text("Gonegopher"), name="Gone", entity_type="session")
    assert (await delete(world, gone["id"])).status_code == 204
    await workers.let_go(newest_first=newest_first)

    assert asked
    assert all("Nebulaferret" in text for text in asked)
    assert not [text for text in asked if "Quasarwombat" in text or "Gonegopher" in text]


@pytest.mark.parametrize(
    ("found", "minutes_later", "kept", "ends"),
    [
        (None, 0, "queued", "stored"),
        ("older", -5, "queued", "stored"),
        ("newer", 5, "newer", "left out"),
        # The job ran before, and was asked for again.
        ("queued", 5, "queued", "stored"),
        ("another's", -5, "another's", "refused"),
        ("another's", 5, "another's", "refused"),
    ],
)
async def test_a_save_that_an_older_server_left_in_the_queue(
    world: SimpleNamespace,
    workers: Workers,
    found: str | None,
    minutes_later: int,
    kept: str,
    ends: str,
) -> None:
    """Up to 1.8.0 the text was only in the job, so the job stores it, or says that it didn't."""
    queued_at = datetime.now(UTC)

    def row(text: str, author: str, at: datetime) -> Entity:
        return Entity(
            id="decision_left_behind",
            entity_type=EntityType.DECISION,
            name=TITLE,
            content=text,
            organization_id=world.id,
            created_by=author,
            metadata={"project_id": world.shared, "principal_id": author},
            created_at=at,
            updated_at=at,
        )

    if found:
        author = world.grace if found == "another's" else world.ada
        await world.graph.entity_manager.create_direct(
            row(found, author, queued_at + timedelta(minutes=minutes_later)),
            generate_embedding=False,
        )
    job = create_entity(
        {},
        entity_data=row("queued", world.ada, queued_at).model_dump(mode="json"),
        entity_type="decision",
        group_id=world.id,
        generate_embeddings=False,
    )
    with (
        capture_logs() as logs,
        pytest.raises(EntityExistsError) if ends == "refused" else nullcontext(),
    ):
        await job
    assert await decisions(world) == {"decision_left_behind": kept}
    said = {entry["event"]: entry for entry in logs}
    assert ("create_entity_completed" in said) is (ends != "refused")
    assert ("create_entity_failed" in said) is (ends == "refused")
    left_out = said.get("earlier_save_not_taken_over")
    assert (left_out is not None) is (ends == "left out")
    if left_out:
        assert left_out["log_level"] == "warning"
        assert left_out["entity_id"] == "decision_left_behind"
        assert "queued" not in str(left_out)


class NotesOf180:
    """What a 1.8.0 server keeps in Redis about a task whose job is not done yet."""

    def __init__(self, task_id: str, author: str) -> None:
        self.keys = (f"sibyl:pending:{task_id}", f"sibyl:pending_ops:{task_id}")
        self.author = author
        self.marked = True
        self.parked: list[bytes] = []
        self.on_their_way: list[bytes] = []

    def note(self, number: int, text: str) -> bytes:
        payload = {
            "note_id": f"note_{number}",
            "content": text,
            "author_type": "user",
            "author_name": "Ada",
            "created_at": f"2026-01-0{number}T00:00:00+00:00",
            "user_id": self.author,
        }
        operation = {"op_id": f"pending_op_{number}", "operation": "add_note", "payload": payload}
        return json.dumps(operation).encode()

    async def delete(self, key: str) -> int:
        assert key == self.keys[0]
        self.marked = False
        return 1

    async def lindex(self, key: str, index: int) -> bytes | None:
        assert (key, index) == (self.keys[1], 0)
        if self.parked:
            return self.parked[0]
        self.parked, self.on_their_way = self.on_their_way, []
        return None

    async def lpop(self, key: str) -> bytes:
        assert key == self.keys[1]
        return self.parked.pop(0)


async def test_notes_that_an_older_server_put_aside_are_written(
    world: SimpleNamespace, workers: Workers, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It takes them while the job of their task isn't done, and leaves them to the worker."""
    task = Task(
        id="task_left_behind",
        title=TITLE,
        content="Take the old lanes down.",
        project_id=world.shared,
        organization_id=world.id,
        created_by=world.ada,
    )
    redis = NotesOf180(task.id, world.ada)
    redis.parked = [
        redis.note(1, "Lane 1 is empty."),
        redis.note(2, "x" * (MAX_ENTITY_CONTENT_CHARS + 1)),
        redis.note(3, "Lane 3 is empty."),
    ]
    redis.on_their_way = [redis.note(4, "Lane 4 is empty.")]
    really, broken = earlier_version.write_task_note, 1

    async def away_at_first(*args: Any, **kwargs: Any) -> Entity:
        nonlocal broken
        broken -= 1
        if broken == 0:
            raise ConnectionError("the store is away")
        return await really(*args, **kwargs)

    monkeypatch.setattr(earlier_version, "write_task_note", away_at_first)
    monkeypatch.setattr(earlier_version, "_TRY_AGAIN_SECONDS", 0)
    await create_entity(
        {"redis": redis},
        entity_data=task.model_dump(mode="json"),
        entity_type="task",
        group_id=world.id,
    )

    assert not redis.marked
    async with client_for(world, world.grace) as client:
        answer = await client.get(f"/api/tasks/{task.id}/notes")
    notes = {note["id"]: note for note in answer.json()["notes"]}
    # A text that is too long for a note can't be written later either.
    assert {name: note["content"] for name, note in notes.items()} == {
        f"note_{number}": f"Lane {number} is empty." for number in (1, 3, 4)
    }
    assert notes["note_1"]["author_name"] == "Ada"
    assert datetime.fromisoformat(notes["note_1"]["created_at"]) == datetime(2026, 1, 1, tzinfo=UTC)


async def test_a_link_that_was_taken_back_is_not_made_again(
    world: SimpleNamespace, workers: Workers
) -> None:
    workers.hold("create_entity")
    first = await save(world, world.ada, "Lanes drain first.", name="First lane")
    second = await save(
        world, world.ada, "Lanes drain last.", name="Second lane", related_to=[first["id"]]
    )
    edges = world.graph.relationship_manager
    made = await edges.get_for_entity(second["id"], direction="outgoing")
    assert first["id"] in {edge.target_id for edge in made}
    await edges.delete_between(
        second["id"],
        first["id"],
        next(e for e in made if e.target_id == first["id"]).relationship_type,
    )
    await workers.let_go()

    explicit = {
        edge.target_id
        for edge in await edges.get_for_entity(second["id"], direction="outgoing")
        if not edge.metadata.get("auto_linked")
    }
    assert explicit == {world.shared}


async def new_task(world: SimpleNamespace, user: str, title: str = "Drain the lanes") -> str:
    task = await save(world, user, "Take the old lanes down.", name=title, entity_type="task")
    return task["id"]


async def finish(world: SimpleNamespace, task_id: str, lesson: str) -> None:
    async with client_for(world, world.ada) as client:
        started = await client.post(f"/api/tasks/{task_id}/start")
        assert started.status_code == 200, started.text
        done = await client.post(f"/api/tasks/{task_id}/complete", json={"learnings": lesson})
    assert done.status_code == 200, done.text


@pytest.mark.parametrize("order", ["worked off", "in order", "newest first"])
async def test_the_last_lesson_of_a_task_that_was_finished_twice_is_kept(
    world: SimpleNamespace, workers: Workers, order: str
) -> None:
    task_id = await new_task(world, world.ada)
    await workers.rest()
    if order != "worked off":
        workers.hold("create_learning_episode", "create_learning_procedure")
    for lesson in (
        "1. Pause the quasarwombat lane.\n2. Drain what the quasarwombat left.",
        "1. Close the nebulaferret lane.\n2. Drain what the nebulaferret left.",
    ):
        await finish(world, task_id, lesson)
        await workers.rest()
    await workers.let_go(newest_first=order == "newest first")

    for derived in (f"episode_{task_id}", f"procedure_{task_id}"):
        kept = (await read(world, world.ada, derived))["content"]
        assert "nebulaferret" in kept
        assert "quasarwombat" not in kept


@pytest.mark.parametrize("meanwhile", ["finished again", "deleted and finished anew", "deleted"])
@pytest.mark.parametrize("kind", ["episode", "procedure"])
async def test_a_task_that_changed_while_its_lesson_was_written(
    world: SimpleNamespace,
    workers: Workers,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    meanwhile: str,
) -> None:
    """The first job writes its lesson after the second job has written its own.

    A lesson goes with its task, and a new task under the same title has none yet.
    """
    task_id = await new_task(world, world.ada)
    write = EntityManager.create_direct
    lesson_id = f"{kind}_{task_id}"
    revisions: list[int] = []

    async def changing_first(self: EntityManager, entity: Entity, **more: Any) -> str:
        if entity.id == lesson_id:
            monkeypatch.setattr(EntityManager, "create_direct", write)
            revisions.append((await read(world, world.ada, task_id))["revision"])
            if meanwhile != "finished again":
                assert (await delete(world, task_id)).status_code == 204
                assert await new_task(world, world.ada) == task_id
            if meanwhile != "deleted":
                await finish(world, task_id, "1. Close the nebulaferret lane.\n2. Drain the rest.")
                await _until_stored(world, lesson_id, "nebulaferret")
            revisions.append((await read(world, world.ada, task_id))["revision"])
        return await write(self, entity, **more)

    monkeypatch.setattr(EntityManager, "create_direct", changing_first)
    await finish(world, task_id, "1. Pause the quasarwombat lane.\n2. Drain what it left.")
    await workers.rest()

    before, after = revisions
    assert (before == after) is (meanwhile == "deleted and finished anew")
    if meanwhile == "deleted":
        rows = await world.graph.client.execute_query(
            "SELECT uuid FROM entity WHERE uuid = $lesson;", lesson=lesson_id
        )
        assert rows == []
        return
    kept = (await read(world, world.ada, lesson_id))["content"]
    assert "nebulaferret" in kept
    assert "quasarwombat" not in kept


async def test_a_new_task_has_no_lesson_until_it_is_finished(
    world: SimpleNamespace, workers: Workers
) -> None:
    """The one it replaced was finished, and deleted before its lesson was written."""
    task_id = await new_task(world, world.ada)
    workers.hold("create_learning_episode", "create_learning_procedure")
    await finish(world, task_id, "1. Pause the quasarwombat lane.\n2. Drain what it left.")
    assert (await delete(world, task_id)).status_code == 204
    assert await new_task(world, world.ada) == task_id
    await workers.let_go()

    rows = await world.graph.client.execute_query(
        "SELECT uuid FROM entity WHERE uuid IN $lessons;",
        lessons=[f"episode_{task_id}", f"procedure_{task_id}"],
    )
    assert rows == []


@pytest.mark.parametrize(
    ("order", "edit"),
    [
        ("worked off", {}),
        ("worked off", {"tags": ["lanes"]}),
        ("worked off", {"content": "Ask the quasarwombat first."}),
        ("worked off", {"description": "Ask the quasarwombat first."}),
        ("in order", {}),
        ("newest first", {}),
    ],
)
async def test_a_procedure_goes_when_the_last_learnings_have_no_steps(
    world: SimpleNamespace, workers: Workers, order: str, edit: dict[str, Any]
) -> None:
    """Unless a person edited its text."""
    task_id = await new_task(world, world.ada)
    procedure = f"procedure_{task_id}"
    await workers.rest()
    if order != "worked off":
        workers.hold("create_learning_episode", "create_learning_procedure")
    await finish(world, task_id, "1. Pause the quasarwombat lane.\n2. Drain it.")
    await workers.rest()
    if order == "worked off":
        assert "quasarwombat" in (await read(world, world.ada, procedure))["content"]
    if edit:
        async with client_for(world, world.ada) as client:
            changed = await client.patch(f"/api/entities/{procedure}", json=edit)
        assert changed.status_code == 200, changed.text
        await workers.rest()
    await finish(world, task_id, "Use lane 3.")
    await workers.let_go(newest_first=order == "newest first")

    lesson = (await read(world, world.ada, f"episode_{task_id}"))["content"]
    assert "Use lane 3." in lesson
    assert "quasarwombat" not in lesson
    async with client_for(world, world.ada) as client:
        left = await client.get(f"/api/entities/{procedure}")
    stays = bool(edit.keys() & {"content", "description"})
    assert left.status_code == (200 if stays else 404), left.text
    assert not stays or left.json() | edit == left.json()


@pytest.mark.parametrize("edited", [False, True])
async def test_a_procedure_of_1_8_0_goes_unless_a_person_edited_it(
    world: SimpleNamespace, workers: Workers, edited: bool
) -> None:
    """It doesn't tell what they edited, so it's theirs whatever that was."""
    task_id = await new_task(world, world.ada)
    procedure = f"procedure_{task_id}"
    await finish(world, task_id, "1. Pause the quasarwombat lane.\n2. Drain it.")
    await workers.rest()
    await world.graph.client.execute_query(
        "UPDATE entity SET attributes.distilled_text_sha256 = NONE, modified_by = $editor "
        "WHERE uuid = $procedure;",
        procedure=procedure,
        editor=world.ada if edited else None,
    )
    await finish(world, task_id, "Use lane 3.")
    await workers.rest()

    async with client_for(world, world.ada) as client:
        left = await client.get(f"/api/entities/{procedure}")
    assert left.status_code == (200 if edited else 404), left.text


async def _until_stored(world: SimpleNamespace, entity_id: str, word: str) -> None:
    for _ in range(500):
        rows = await world.graph.client.execute_query(
            "SELECT content FROM entity WHERE uuid = $uuid;", uuid=entity_id
        )
        if any(word in str(row["content"]) for row in rows):
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"{entity_id} never said {word}")


async def test_a_note_on_a_new_task_is_written_at_once(
    world: SimpleNamespace, workers: Workers
) -> None:
    workers.hold("create_entity")
    task_id = await new_task(world, world.ada)
    async with client_for(world, world.ada) as client:
        noted = await client.post(f"/api/tasks/{task_id}/notes", json={"content": "Lane 3 first."})
        assert noted.status_code == 200, noted.text
        listed = await client.get(f"/api/tasks/{task_id}/notes")

    assert noted.json()["mutation_receipt"]["applied"] is True
    assert [note["content"] for note in listed.json()["notes"]] == ["Lane 3 first."]


async def test_task_updates_apply_in_the_order_they_were_answered(
    world: SimpleNamespace, workers: Workers
) -> None:
    """Many within a millisecond of each other, none of them dropped or overtaken."""
    task_id = await new_task(world, world.ada)
    workers.hold("update_task")
    async with client_for(world, world.ada) as client:
        for number in range(6):
            answer = await client.patch(
                f"/api/tasks/{task_id}", json={"description": f"Draft {number}"}
            )
            assert answer.status_code == 200, answer.text
            assert answer.json()["mutation_receipt"]["applied"] is True
    await workers.let_go(newest_first=True)

    assert (await read(world, world.ada, task_id))["description"] == "Draft 5"
