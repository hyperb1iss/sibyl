"""Both queues with workers that a test can hold: the one in the process, and Redis.

Redis runs when SIBYL_LIVE_REDIS_HOST and SIBYL_LIVE_REDIS_PORT name one.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from typing import Any

import pytest
from arq import Worker, func

from sibyl.config import settings
from sibyl.coordination import broker as broker_module
from sibyl.coordination._redis.broker import RedisQueueBroker
from sibyl.coordination.broker import QueueBroker
from sibyl.jobs.worker import WorkerSettings

QUEUES = ("in-process", "redis")
REDIS_JOBS_DB = 13

type Job = Callable[..., Awaitable[Any]]


class Workers:
    """The workers behind the queue. A test can hold their jobs and let them go in any order."""

    def __init__(self, live_jobs: Callable[[], Awaitable[int]]) -> None:
        self._live_jobs = live_jobs
        self._holding: set[str] = set()
        self._held: list[asyncio.Event] = []

    def staffed(self, name: str, job: Job) -> Job:
        async def run(ctx: Any, *args: Any, **kwargs: Any) -> Any:
            if name in self._holding:
                gate = asyncio.Event()
                self._held.append(gate)
                await gate.wait()
            return await job(ctx, *args, **kwargs)

        run.__name__ = run.__qualname__ = name
        return run

    def hold(self, *names: str) -> None:
        self._holding = set(names)

    async def busy(self) -> None:
        """Wait until a worker has started a job that the test holds."""
        await self._until(self._holds_one)

    async def rest(self) -> None:
        """Wait until every job has finished, or waits for the test to let it go."""
        await self._until(self._at_rest)

    async def let_go(self, *, newest_first: bool = False) -> None:
        """Run the held jobs, each to its end before the next one starts."""
        await self.rest()
        self._holding = set()
        for gate in reversed(self._held) if newest_first else tuple(self._held):
            gate.set()
            await self.rest()

    async def finish(self) -> None:
        """Hold nothing any more, and wait until every job has finished."""
        self._holding = set()
        for gate in self._held:
            gate.set()
        await self.rest()

    async def _holds_one(self) -> bool:
        return any(not gate.is_set() for gate in self._held)

    async def _at_rest(self) -> bool:
        return await self._live_jobs() == sum(not gate.is_set() for gate in self._held)

    async def _until(self, reached: Callable[[], Awaitable[bool]]) -> None:
        for _ in range(2_000):
            if await reached():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("the workers never got there")


@asynccontextmanager
async def queue_on_redis(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[RedisQueueBroker]:
    """The queue on an empty Redis, without a worker."""
    host = os.environ.get("SIBYL_LIVE_REDIS_HOST", "")
    port = os.environ.get("SIBYL_LIVE_REDIS_PORT", "")
    if not host or not port:
        pytest.skip("the queue on Redis needs SIBYL_LIVE_REDIS_HOST/PORT")
    monkeypatch.setitem(settings.__dict__, "redis_host", host)
    monkeypatch.setitem(settings.__dict__, "redis_port", int(port))
    monkeypatch.setitem(settings.__dict__, "redis_jobs_db", REDIS_JOBS_DB)
    redis = RedisQueueBroker()
    pool = await redis.get_pool()
    await pool.flushdb()
    try:
        yield redis
    finally:
        await pool.flushdb()
        await redis.close_pool()


@asynccontextmanager
async def staffed_queue(
    kind: str,
    jobs: Mapping[str, Job],
    monkeypatch: pytest.MonkeyPatch,
    *,
    workers: int = 4,
) -> AsyncIterator[tuple[QueueBroker, Workers]]:
    """The queue that the server uses for as long as this is open, and its workers.

    Only the queue is on Redis; locks and events stay in the process.
    """
    monkeypatch.setattr(broker_module, "_broker_backend", broker_module.get_queue_backend())
    if kind == "in-process":
        from sibyl.coordination._local.broker import LocalQueueBroker

        async def live_local_jobs() -> int:
            health = await local.health()
            return int(health["queue_depth"]) + int(health["running_jobs"])

        staff = Workers(live_local_jobs)
        local = LocalQueueBroker(
            functions={name: staff.staffed(name, job) for name, job in jobs.items()},
            max_concurrency=workers,
        )
        monkeypatch.setattr(broker_module, "_broker", local)
        await local.startup()
        try:
            yield local, staff
        finally:
            await staff.finish()
            await local.shutdown()
        return

    async with queue_on_redis(monkeypatch) as redis:
        pool = await redis.get_pool()

        async def live_redis_jobs() -> int:
            return int(await pool.zcard(WorkerSettings.queue_name))

        staff = Workers(live_redis_jobs)
        monkeypatch.setattr(broker_module, "_broker", redis)
        worker = Worker(
            functions=[func(staff.staffed(name, job), name=name) for name, job in jobs.items()],
            queue_name=WorkerSettings.queue_name,
            redis_settings=redis.get_redis_settings(),
            handle_signals=False,
            poll_delay=0.02,
            max_jobs=workers,
            keep_result=WorkerSettings.keep_result,
        )
        running = asyncio.create_task(worker.async_run())
        try:
            yield redis, staff
        finally:
            await staff.finish()
            # Closing cancels a worker that still writes down how its last job went.
            await asyncio.gather(*worker.tasks.values(), return_exceptions=True)
            await worker.close()
            running.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await running
