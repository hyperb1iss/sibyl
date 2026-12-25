"""No work is dropped because older work had its name, on either queue."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any

import pytest

from sibyl.coordination.broker import QueueBroker
from tests.queue_workers import QUEUES, staffed_queue

type Ask = Callable[[QueueBroker], Awaitable[str]]

ORG = "org-1"
SOURCES = [{"id": "decision-1", "entity_type": "decision", "content": "Lanes drain first."}]
IMPORT = {"organization_id": ORG, "principal_id": "ada", "policy_context": {}}
TASK = {"id": "task-1"}
DISTILL = {"content_hash": "hash-1", "created_by": "ada"}

# Every ask is work of its own.
EACH: dict[str, Ask] = {
    "create_entity": lambda q: q.enqueue_create_entity("decision-1", {}, "decision", ORG),
    "create_learning_episode": lambda q: q.enqueue_create_learning_episode(TASK, ORG),
    "create_learning_procedure": lambda q: q.enqueue_create_learning_procedure(TASK, ORG),
    "run_backup": lambda q: q.enqueue_backup(ORG),
}
# One job can wait for everybody who asks. One that runs may have read already.
ONE_WAITS: dict[str, Ask] = {
    "project_memory_batch": lambda q: q.enqueue_memory_projection(SOURCES, ORG),
    "distill_operational_experience_notes": lambda q: q.enqueue_operational_note_distillation(
        {"source_id": "capture-1"}, ORG, **DISTILL
    ),
    "backfill_entity_embeddings": lambda q: q.enqueue_entity_embedding_backfill(SOURCES, ORG),
    "promote_raw_captures": lambda q: q.enqueue_raw_promotion(ORG, raw_memory_ids=["raw-1"]),
    "sync_source": lambda q: q.enqueue_sync("source-1"),
}
# One job waits or runs, and what it does covers whoever asks meanwhile.
ONE_AT_A_TIME: dict[str, Ask] = {
    "crawl_source": lambda q: q.enqueue_crawl("source-1"),
    "drain_source_import": lambda q: q.enqueue_source_import_drain("import-1", **IMPORT),
    "extract_memory_entities": lambda q: q.enqueue_memory_extraction(SOURCES, ORG),
    "poll_raw_capture_changefeed": lambda q: q.enqueue_raw_capture_changefeed_poll(ORG),
    "cleanup_old_backups": lambda q: q.enqueue_backup_cleanup(),
    "priority_decay": lambda q: q.enqueue_priority_decay(ORG),
    "run_reflection_dream_cycle": lambda q: q.enqueue_reflection_dream_cycle(ORG),
    "sync_all_sources": lambda q: q.enqueue_scheduled_job("sync_all_sources"),
}
ASKS = EACH | ONE_WAITS | ONE_AT_A_TIME


@pytest.fixture(params=QUEUES)
async def queue(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SimpleNamespace]:
    """A queue with one worker. ``ran`` lists the jobs that it finished, and ``failing`` breaks them."""
    ran: list[str] = []
    state = SimpleNamespace(ran=ran, failing=False)

    def job(name: str) -> Callable[..., Awaitable[Any]]:
        async def run(_ctx: Any, *_args: Any, **_kwargs: Any) -> None:
            ran.append(name)
            if state.failing:
                raise RuntimeError("the store is gone")

        return run

    jobs = {name: job(name) for name in (*ASKS, "somebody_elses")}
    async with staffed_queue(request.param, jobs, monkeypatch, workers=1) as (broker, workers):
        state.broker, state.workers = broker, workers
        yield state


def test_every_job_has_its_verdict_here() -> None:
    asks = {name for name in vars(QueueBroker) if name.startswith("enqueue_")}
    assert len(ASKS) == len(asks)


@pytest.mark.parametrize("failing", [False, True], ids=["done", "failed"])
@pytest.mark.parametrize("name", ASKS)
async def test_a_finished_job_never_stands_in_for_new_work(
    queue: SimpleNamespace, name: str, failing: bool
) -> None:
    queue.failing = failing
    for _ in range(2):
        await ASKS[name](queue.broker)
        await queue.workers.rest()

    assert queue.ran == [name, name]


@pytest.mark.parametrize("name", ASKS)
async def test_a_waiting_job_does_what_is_asked_again(queue: SimpleNamespace, name: str) -> None:
    queue.workers.hold("somebody_elses")
    await queue.broker.enqueue_scheduled_job("somebody_elses")
    await queue.workers.busy()
    named = {await ASKS[name](queue.broker) for _ in range(2)}
    await queue.workers.finish()

    jobs = 2 if name in EACH else 1
    assert queue.ran == ["somebody_elses", *[name] * jobs]
    assert len(named) == jobs


@pytest.mark.parametrize("name", ASKS)
async def test_what_is_asked_while_a_job_runs_is_done_after_it(
    queue: SimpleNamespace, name: str
) -> None:
    queue.workers.hold(name)
    first = await ASKS[name](queue.broker)
    await queue.workers.busy()
    later = [await ASKS[name](queue.broker) for _ in range(2)]
    await queue.workers.finish()

    if name in ONE_AT_A_TIME:
        assert (len(queue.ran), {first, *later}) == (1, {first})
    elif name in ONE_WAITS:
        assert (len(queue.ran), set(later), later[0] == first) == (2, {later[0]}, False)
    else:
        assert (len(queue.ran), len({first, *later})) == (3, 3)


async def test_an_extraction_of_another_text_is_other_work(queue: SimpleNamespace) -> None:
    queue.workers.hold("extract_memory_entities")
    for text in ("Lanes drain first.", "Lanes drain last."):
        await queue.broker.enqueue_memory_extraction([{**SOURCES[0], "content": text}], ORG)
    await queue.workers.finish()

    assert queue.ran == ["extract_memory_entities"] * 2


async def test_a_rehearsed_dream_never_stands_in_for_a_real_one(queue: SimpleNamespace) -> None:
    queue.workers.hold("run_reflection_dream_cycle")
    for dry_run in (True, False):
        await queue.broker.enqueue_reflection_dream_cycle(ORG, dry_run=dry_run)
    await queue.workers.finish()

    assert queue.ran == ["run_reflection_dream_cycle"] * 2
