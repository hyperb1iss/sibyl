"""This version and 1.8.0 on one Redis, as during an upgrade or after a rollback.

A 1.8.0 worker is arq's own on arq's default queue. Runs against a live Redis
when SIBYL_LIVE_REDIS_HOST and SIBYL_LIVE_REDIS_PORT name one.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any

import pytest
from arq import ArqRedis, Worker, create_pool, cron, func
from arq.constants import (
    default_queue_name,
    health_check_key_suffix,
    in_progress_key_prefix,
    retry_key_prefix,
)
from arq.worker import get_kwargs
from redis.asyncio.client import Pipeline

from sibyl.coordination._redis.broker import RedisQueueBroker
from sibyl.coordination.broker import JobStatus
from sibyl.jobs import earlier_version
from sibyl.jobs.earlier_version import do_jobs_of_earlier_versions
from sibyl.jobs.worker import WorkerSettings
from tests.queue_workers import queue_on_redis
from tests.test_job_names import ASKS, ONE_AT_A_TIME, ONE_WAITS

CRAWL = "crawl:source-1"
SCHEDULED = "cron:nightly"

type Job = Callable[..., Awaitable[Any]]


@pytest.fixture
async def server(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[RedisQueueBroker]:
    async with queue_on_redis(monkeypatch) as broker:
        yield broker


@pytest.fixture
async def old_server(server: RedisQueueBroker) -> AsyncIterator[ArqRedis]:
    pool = await create_pool(server.get_redis_settings())
    yield pool
    await pool.aclose()


def settings_for(server: RedisQueueBroker, job: Job, **more: Any) -> dict[str, Any]:
    """This version's worker settings, with one stand-in for every job."""
    return {
        **get_kwargs(WorkerSettings),
        "redis_settings": server.get_redis_settings(),
        "functions": [func(job, name=name) for name in ASKS],
        "cron_jobs": [cron(job, name=SCHEDULED, run_at_startup=True)],
        "after_job_end": None,
        "poll_delay": 0.01,
        **more,
    }


@asynccontextmanager
async def new_worker(settings: Mapping[str, Any]) -> AsyncIterator[None]:
    """The part of this version's worker that reads the old queue, until it is stopped."""
    running = asyncio.create_task(do_jobs_of_earlier_versions(dict(settings)))
    try:
        yield
    finally:
        running.cancel()
        await asyncio.wait([running])
    assert running.cancelled()


async def done_by_a_worker(server: RedisQueueBroker, queue: str) -> list[str]:
    """What a worker on this queue finds to do."""
    done: list[str] = []

    async def job(ctx: dict[str, Any], *_args: Any, **_kwargs: Any) -> None:
        done.append(ctx["job_id"])

    worker = Worker(
        functions=[func(job, name=name) for name in ASKS],
        queue_name=queue,
        redis_settings=server.get_redis_settings(),
        handle_signals=False,
        burst=True,
        poll_delay=0.01,
    )
    try:
        async with asyncio.timeout(10):
            await worker.async_run()
    finally:
        await worker.close()
    return sorted(done)


async def waiting(pool: ArqRedis, queue: str = default_queue_name) -> list[str]:
    return sorted(job_id.decode() for job_id in await pool.zrange(queue, 0, -1))


async def _until(reached: Callable[[], Awaitable[Any]]) -> None:
    async with asyncio.timeout(10):
        while not await reached():  # noqa: ASYNC110
            await asyncio.sleep(0.005)


async def test_a_worker_of_1_8_0_gets_no_job_of_this_version(server: RedisQueueBroker) -> None:
    asked = sorted([await ask(server) for ask in ASKS.values()])

    assert await done_by_a_worker(server, default_queue_name) == []
    assert await done_by_a_worker(server, WorkerSettings.queue_name) == asked


async def test_a_burst_does_all_that_waits_since_1_8_0(
    server: RedisQueueBroker, old_server: ArqRedis
) -> None:
    """Also what a 1.8.0 worker had scheduled. This one schedules nothing there itself."""
    done: list[str] = []

    async def job(ctx: dict[str, Any], *_args: Any) -> None:
        done.append(ctx["job_id"])

    for name in (*ASKS, SCHEDULED):
        await old_server.enqueue_job(name, _job_id=f"{name}:early")

    await do_jobs_of_earlier_versions(settings_for(server, job), burst=True)

    assert sorted(done) == sorted(f"{name}:early" for name in (*ASKS, SCHEDULED))
    assert await waiting(old_server) == []


async def test_a_1_8_0_server_sees_a_worker_and_gets_its_jobs_done(
    server: RedisQueueBroker, old_server: ArqRedis
) -> None:
    done: list[str] = []

    async def job(ctx: dict[str, Any], *_args: Any) -> None:
        done.append(ctx["job_id"])

    async def finished() -> bool:
        return done == ["job-1"]

    heartbeat = f"{default_queue_name}{health_check_key_suffix}"
    async with new_worker(settings_for(server, job)):
        await _until(lambda: old_server.exists(heartbeat))
        await old_server.enqueue_job("create_entity", _job_id="job-1")
        await _until(finished)
    assert not await old_server.exists(heartbeat)


async def test_the_old_queue_is_read_again_after_redis_was_away(
    server: RedisQueueBroker, old_server: ArqRedis, monkeypatch: pytest.MonkeyPatch
) -> None:
    really, starts = Worker.main, 0

    async def away_at_first(self: Worker) -> None:
        nonlocal starts
        starts += 1
        if starts == 1:
            raise ConnectionError("Redis is away")
        await really(self)

    async def job(_ctx: dict[str, Any]) -> None:
        """Nothing to do."""

    async def emptied() -> bool:
        return not await waiting(old_server)

    monkeypatch.setattr(Worker, "main", away_at_first)
    monkeypatch.setattr(earlier_version, "_TRY_AGAIN_SECONDS", 0.01)
    await old_server.enqueue_job("create_entity", _job_id="job-1")

    async with new_worker(settings_for(server, job)):
        await _until(emptied)


async def test_jobs_that_a_stopped_worker_leaves_are_done_by_1_8_0_and_none_twice(
    server: RedisQueueBroker, old_server: ArqRedis
) -> None:
    done: Counter[str] = Counter()

    async def job(ctx: dict[str, Any], *_args: Any) -> None:
        await asyncio.sleep(0.01)
        done[ctx["job_id"]] += 1

    async def under_way() -> bool:
        return len(done) >= 10

    asked = sorted(f"job-{number}" for number in range(40))
    for job_id in asked:
        await old_server.enqueue_job("create_entity", _job_id=job_id)
    async with new_worker(settings_for(server, job, max_jobs=4)):
        await _until(under_way)

    left = await waiting(old_server)
    assert 0 < len(left) <= 30
    done.update(await done_by_a_worker(server, default_queue_name))
    assert done == Counter(asked)


@pytest.mark.parametrize("stopped", ["claiming it", "before it begins", "while it runs"])
async def test_a_worker_that_stops_gives_its_job_back_at_once(
    server: RedisQueueBroker,
    old_server: ArqRedis,
    monkeypatch: pytest.MonkeyPatch,
    stopped: str,
) -> None:
    """Every other worker leaves a job alone that somebody has claimed, for an hour.

    A 1.8.0 worker also gives up a job that was begun five times, and the entry with it.
    """
    there = asyncio.Event()

    async def stay(*_: Any) -> None:
        there.set()
        await asyncio.sleep(60)

    async def nothing(*_: Any) -> None:
        """What this test doesn't wait for."""

    really = Pipeline.execute

    async def claim_and_take_a_moment(self: Pipeline, *args: Any, **kwargs: Any) -> Any:
        claims = in_progress_key_prefix in str(self.command_stack)
        answer = await really(self, *args, **kwargs)
        if claims:
            there.set()
            await asyncio.sleep(0.05)
        return answer

    if stopped == "claiming it":
        monkeypatch.setattr(Pipeline, "execute", claim_and_take_a_moment)
    settings = settings_for(
        server,
        stay if stopped == "while it runs" else nothing,
        on_job_start=stay if stopped == "before it begins" else None,
    )
    await old_server.enqueue_job("create_entity", _job_id="job-1")

    for _ in range(5):
        there.clear()
        async with new_worker(settings), asyncio.timeout(10):
            await there.wait()
        assert await old_server.keys(f"{in_progress_key_prefix}*") == []

    assert await done_by_a_worker(server, default_queue_name) == ["job-1"]


@pytest.mark.parametrize("stopped", ["as the job ends", "while that is written down"])
async def test_a_job_that_is_done_when_the_worker_stops_is_not_given_back(
    server: RedisQueueBroker,
    old_server: ArqRedis,
    monkeypatch: pytest.MonkeyPatch,
    stopped: str,
) -> None:
    done: list[str] = []
    really = Pipeline.execute

    async def job(ctx: dict[str, Any], *_args: Any) -> None:
        # By then the worker waits for the next look at the queue.
        await asyncio.sleep(0.1)
        done.append(ctx["job_id"])
        if stopped == "as the job ends":
            running.cancel()

    async def take_a_moment_to_finish(self: Pipeline, *args: Any, **kwargs: Any) -> Any:
        off_the_queue = f"'ZREM', '{default_queue_name}'" in str(self.command_stack)
        if off_the_queue and stopped == "while that is written down":
            running.cancel()
            await asyncio.sleep(0.05)
        return await really(self, *args, **kwargs)

    await old_server.enqueue_job("create_entity", _job_id="job-1")
    monkeypatch.setattr(Pipeline, "execute", take_a_moment_to_finish)
    settings = settings_for(server, job, poll_delay=5)
    running = asyncio.create_task(do_jobs_of_earlier_versions(settings))
    await asyncio.wait([running], timeout=10)

    assert running.cancelled()
    assert done == ["job-1"]
    assert await waiting(old_server) == []
    assert await old_server.keys(f"{in_progress_key_prefix}*") == []


async def test_a_job_is_done_however_often_a_worker_was_killed_over_it(
    server: RedisQueueBroker, old_server: ArqRedis
) -> None:
    """A killed worker takes nothing back, so arq has counted each of these runs."""
    done: list[str] = []

    async def job(ctx: dict[str, Any], *_args: Any) -> None:
        done.append(ctx["job_id"])

    await old_server.enqueue_job("create_entity", _job_id="job-1")
    await old_server.set(f"{retry_key_prefix}job-1", 50)

    await do_jobs_of_earlier_versions(settings_for(server, job), burst=True)

    assert done == ["job-1"]


@pytest.mark.parametrize("name", ONE_WAITS)
async def test_a_job_that_waits_since_1_8_0_does_not_stand_in_for_new_work(
    server: RedisQueueBroker, old_server: ArqRedis, name: str
) -> None:
    """It works with the texts that it carries, and a 1.8.0 worker may be the one to do it."""
    job_id = await ASKS[name](server)
    await old_server.flushdb()
    await old_server.enqueue_job(name, _job_id=job_id)

    asked = await ASKS[name](server)

    assert asked != job_id
    assert await waiting(old_server) == [job_id]
    assert await waiting(old_server, WorkerSettings.queue_name) == [asked]


@pytest.mark.parametrize("name", ONE_AT_A_TIME)
async def test_work_that_is_done_once_at_a_time_is_left_to_the_job_that_waits_since_1_8_0(
    server: RedisQueueBroker, old_server: ArqRedis, name: str
) -> None:
    job_id = await ASKS[name](server)
    await old_server.flushdb()
    await old_server.enqueue_job(name, _job_id=job_id)

    assert await ASKS[name](server) == job_id
    assert await waiting(old_server) == [job_id]
    assert await waiting(old_server, WorkerSettings.queue_name) == []


async def test_a_job_that_waits_since_1_8_0_is_reported_as_queued(
    server: RedisQueueBroker, old_server: ArqRedis
) -> None:
    await old_server.enqueue_job("crawl_source", "source-1", _job_id=CRAWL)

    assert (await server.get_job_status(CRAWL)).status == JobStatus.QUEUED
    assert (await server.get_job_status("crawl:source-2")).status == JobStatus.NOT_FOUND
