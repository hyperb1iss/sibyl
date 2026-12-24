"""Concurrency contracts for the graph refresh that an organization's readers share."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest

from sibyl_core.services import graph_community_snapshot as snapshots
from sibyl_core.services.graph_cache_invalidation import graph_generation
from sibyl_core.services.graph_proof import ProvenGraph

ORG = "org-shared-refresh"


def _held() -> snapshots.HeldProof:
    return snapshots.HeldProof(graph_generation(ORG), datetime.now(UTC), ProvenGraph(ORG))


@pytest.fixture(autouse=True)
def nothing_held() -> Iterator[None]:
    snapshots.GRAPH_PROOF_CACHE.clear()
    yield
    assert snapshots.GRAPH_PROOF_LOADS == {}
    assert snapshots._GRAPH_PROOF_WAITERS == {}


def _reader() -> asyncio.Task[ProvenGraph]:
    return asyncio.create_task(snapshots._get_proven_graph(object(), ORG))


async def _wait_for_waiters(expected: int) -> None:
    for _ in range(10):
        loader = snapshots.GRAPH_PROOF_LOADS.get(ORG)
        if loader is not None and snapshots._GRAPH_PROOF_WAITERS.get(loader) == expected:
            return
        await asyncio.sleep(0)
    pytest.fail(f"refresh waiter count never reached {expected}")


@pytest.mark.parametrize("leaver", [0, 1], ids=["first", "joiner"])
async def test_one_caller_can_leave_while_the_other_is_answered(
    monkeypatch: pytest.MonkeyPatch, leaver: int
) -> None:
    started, release, loader_cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
    held = _held()

    async def refresh(*args: Any) -> snapshots.HeldProof:
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            loader_cancelled.set()
            raise
        return held

    monkeypatch.setattr(snapshots, "_refresh_held_proof", refresh)
    readers = [_reader()]
    await started.wait()
    readers.append(_reader())
    await _wait_for_waiters(2)

    readers[leaver].cancel()
    with pytest.raises(asyncio.CancelledError):
        await readers[leaver]

    assert not loader_cancelled.is_set()
    await _wait_for_waiters(1)

    release.set()
    assert await readers[1 - leaver] is held.graph


async def test_the_last_caller_to_leave_stops_the_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, loader_cancelled = asyncio.Event(), asyncio.Event()

    async def refresh(*args: Any) -> snapshots.HeldProof:
        started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            loader_cancelled.set()
            raise
        raise AssertionError("an abandoned refresh ran to its end")

    monkeypatch.setattr(snapshots, "_refresh_held_proof", refresh)
    first = _reader()
    await started.wait()
    second = _reader()
    await _wait_for_waiters(2)

    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    assert not loader_cancelled.is_set()

    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second

    assert loader_cancelled.is_set()
    assert ORG not in snapshots.GRAPH_PROOF_CACHE


async def test_a_failed_refresh_reaches_every_caller_and_the_next_one_tries_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, release = asyncio.Event(), asyncio.Event()
    held = _held()
    refreshes = 0

    class RefreshFailure(RuntimeError):
        pass

    async def refresh(*args: Any) -> snapshots.HeldProof:
        nonlocal refreshes
        refreshes += 1
        if refreshes > 1:
            return held
        started.set()
        await release.wait()
        raise RefreshFailure("refresh failed")

    monkeypatch.setattr(snapshots, "_refresh_held_proof", refresh)
    first = _reader()
    await started.wait()
    second = _reader()
    await _wait_for_waiters(2)

    release.set()
    failures = await asyncio.gather(first, second, return_exceptions=True)

    assert refreshes == 1
    assert all(isinstance(failure, RefreshFailure) for failure in failures)
    assert snapshots.GRAPH_PROOF_LOADS == {}
    assert ORG not in snapshots.GRAPH_PROOF_CACHE

    assert await _reader() is held.graph
    assert refreshes == 2
