"""An embedded query runs to its end, and no cancellation gets lost meanwhile."""

from __future__ import annotations

import asyncio
import contextlib
import traceback
from collections.abc import Callable
from typing import Any, cast

import anyio
import pytest
from structlog.testing import capture_logs
from surrealdb.data.cbor import encode

from sibyl_core.backends.surreal import dedicated_client

_ANSWER = encode({"id": "1", "result": [{"status": "OK", "result": None}]})


class _Engine:
    """Keeps its first query running until `answer`, and answers later ones at once."""

    def __init__(self) -> None:
        self.asked = asyncio.Event()
        self.running: asyncio.Future[bytes] | None = None
        self.connect = self.close = lambda: asyncio.sleep(0)

    def execute(self, _request: bytes) -> asyncio.Future[bytes]:
        future = asyncio.get_running_loop().create_future()
        if self.running is None:
            self.running = future
            self.asked.set()
        else:
            future.set_result(_ANSWER)
        return future

    def answer(self) -> None:
        assert self.running is not None
        self.running.set_result(_ANSWER)

    async def query(self) -> bytes:
        return await dedicated_client._FinishingEngine(cast(Any, self)).execute(b"")


async def _while_it_runs(engine: _Engine, *steps: Callable[[], object]) -> None:
    """Take one step after the other while the query runs, then let it end."""
    await engine.asked.wait()
    for step in steps:
        step()
        for _ in range(5):
            await asyncio.sleep(0)
    engine.answer()


async def test_a_timeout_around_a_cancelled_scope_still_fires() -> None:
    engine, scope = _Engine(), anyio.CancelScope()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(None) as limit:
            steps = _while_it_runs(engine, scope.cancel, lambda: limit.reschedule(0))
            running = asyncio.create_task(steps)
            with scope:
                await engine.query()
            await asyncio.sleep(1)
    await running


async def test_of_two_timeouts_that_run_out_the_outer_one_counts() -> None:
    engine = _Engine()
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(None) as outer:
            # A caller that goes on after a limit of its own.
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(None) as inner:
                    steps = _while_it_runs(
                        engine, lambda: inner.reschedule(0), lambda: outer.reschedule(0)
                    )
                    running = asyncio.create_task(steps)
                    await engine.query()
            await asyncio.sleep(1)
    assert inner.expired()
    await running


@pytest.mark.parametrize("closes", [False, True])
@pytest.mark.parametrize("first", ["scope", "caller"])
async def test_a_caller_is_cancelled_whatever_its_scope_does(first: str, closes: bool) -> None:
    engine, scope = _Engine(), anyio.CancelScope()

    async def call() -> None:
        with scope:
            try:
                await engine.query()
            finally:
                if closes:
                    # As a client does it.
                    await dedicated_client._finish_despite_cancellation(engine.close())
        await asyncio.sleep(0.1)

    caller = asyncio.create_task(call())
    steps = [scope.cancel, caller.cancel]
    await _while_it_runs(engine, *(steps if first == "scope" else reversed(steps)))
    await asyncio.wait({caller})
    assert caller.cancelled()


async def test_a_cancelled_scope_is_quiet_while_the_query_runs() -> None:
    engine, scope = _Engine(), anyio.CancelScope()

    async def call() -> None:
        with scope:
            await engine.query()

    caller = asyncio.create_task(call())
    await engine.asked.wait()
    scope.cancel()
    for _ in range(50):
        await asyncio.sleep(0)
    # It would cancel again on each of these turns, and keep the loop busy.
    cancellations = caller.cancelling()
    engine.answer()
    await caller
    assert scope.cancelled_caught
    assert (cancellations, caller.cancelling()) == (1, 0)


def test_a_loop_around_a_scope_ends_with_the_process() -> None:
    polling: list[asyncio.Task[None]] = []

    async def poll(engine: _Engine, scope: anyio.CancelScope) -> None:
        # Without an end of its own in the product; here the test has to end.
        for _ in range(10):
            with scope:
                await engine.query()
            scope = anyio.CancelScope()

    async def main() -> None:
        engine, scope = _Engine(), anyio.CancelScope()
        polling.append(asyncio.create_task(poll(engine, scope)))
        await engine.asked.wait()
        scope.cancel()
        await asyncio.sleep(0)
        asyncio.get_running_loop().call_later(0.01, engine.answer)

    asyncio.run(main())
    assert polling[0].cancelled()


@pytest.mark.parametrize("ask", ["execute_query", "execute_query_raw"])
async def test_a_query_that_fails_after_its_caller_left_is_only_logged(ask: str) -> None:
    client = dedicated_client.DedicatedSurrealClient(
        url="memory://", username="", password="", namespace="n", database="d", client_kind="graph"
    )
    await client.execute_query("RETURN 1;")
    # Not in the call itself, because a traceback shows that line.
    failing = "RETURN sleep(100ms); THROW 'refused';"
    with capture_logs() as logs, pytest.raises(TimeoutError) as timeout:
        async with asyncio.timeout(0):
            await getattr(client, ask)(failing)
    await client.close()

    [failed] = [line for line in logs if line["event"] == "surreal_query_failed"]
    assert (failed["namespace"], failed["error_category"]) == ("n", "query_error")
    # The database may quote its own path, which no error may bring to a caller.
    assert "refused" not in "".join(traceback.format_exception(timeout.value))
