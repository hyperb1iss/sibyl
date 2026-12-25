from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from sibyl.config import settings
from sibyl.jobs import worker as worker_module
from sibyl.jobs.worker import WorkerSettings


def test_worker_settings_uses_resolved_max_jobs() -> None:
    assert WorkerSettings.max_jobs == settings.resolved_worker_max_jobs


@pytest.mark.asyncio
@pytest.mark.parametrize("burst", [False, True])
async def test_worker_startup_installs_core_runtime_ports(
    monkeypatch: pytest.MonkeyPatch, burst: bool
) -> None:
    startup_events: list[str] = []

    monkeypatch.setattr("sibyl.banner.log_banner", MagicMock())
    monkeypatch.setattr("sibyl_core.logging.configure_logging", MagicMock())
    monkeypatch.setattr(
        "sibyl.services.settings.load_api_keys_from_db",
        AsyncMock(side_effect=lambda: startup_events.append("settings")),
    )
    monkeypatch.setattr(
        "sibyl.ai.llm.service.install_db_config_source",
        MagicMock(side_effect=lambda: startup_events.append("llm")),
    )
    monkeypatch.setattr(
        "sibyl.core_runtime_ports.install_core_runtime_ports",
        MagicMock(side_effect=lambda: startup_events.append("core_ports")),
    )
    monkeypatch.setattr(
        "sibyl.cache_invalidation.start_cache_invalidation",
        AsyncMock(side_effect=lambda: startup_events.append("cache_invalidation")),
    )
    monkeypatch.setattr(
        "sibyl.services.surreal_connectivity.start_surreal_connectivity_monitor",
        MagicMock(side_effect=lambda: startup_events.append("pool_sweep")),
    )

    async def read_old_queue(used: Any, *, burst: bool) -> None:
        assert used is WorkerSettings
        startup_events.append("old_queue")
        await asyncio.sleep(0 if burst else 60)
        startup_events.append("old_queue_empty")

    monkeypatch.setattr(worker_module, "do_jobs_of_earlier_versions", read_old_queue)
    ctx: dict[str, Any] = {"burst": True} if burst else {}

    await worker_module.startup(ctx)
    await asyncio.sleep(0)
    assert ctx["old_queue"].done() is burst
    ctx["old_queue"].cancel()

    assert "start_time" in ctx
    # The worker runs the same pool health sweep as the API, so dead sockets
    # and retired org clients are handled there too. It also follows settings
    # and LLM config changes made through any API replica. It reads the old
    # queue when it is ready to run jobs, and a burst to the end before its own.
    assert startup_events == [
        "settings",
        "llm",
        "core_ports",
        "cache_invalidation",
        "pool_sweep",
        "old_queue",
        *(["old_queue_empty"] if burst else []),
    ]


@pytest.mark.asyncio
async def test_worker_shutdown_stops_the_pool_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    stopped = AsyncMock()
    pools = MagicMock()
    monkeypatch.setattr(
        "sibyl.services.surreal_connectivity.stop_surreal_connectivity_monitor", stopped
    )
    monkeypatch.setattr("sibyl_core.services.graph_compute.shutdown_compute_pools", pools)

    left = AsyncMock()
    monkeypatch.setattr("sibyl.cache_invalidation.stop_cache_invalidation", left)

    old_queue = asyncio.create_task(asyncio.sleep(60))
    await worker_module.shutdown({"old_queue": old_queue})

    stopped.assert_awaited_once()
    left.assert_awaited_once()
    assert old_queue.cancelled()
    # Queued graph compute steps die with the worker instead of outliving it.
    pools.assert_called_once_with()


@pytest.mark.asyncio
async def test_worker_shutdown_stops_the_compute_pools_when_a_stop_step_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pools = MagicMock()
    monkeypatch.setattr(
        "sibyl.services.surreal_connectivity.stop_surreal_connectivity_monitor", AsyncMock()
    )
    monkeypatch.setattr(
        "sibyl.cache_invalidation.stop_cache_invalidation",
        AsyncMock(side_effect=RuntimeError("bus already closed")),
    )
    monkeypatch.setattr("sibyl_core.services.graph_compute.shutdown_compute_pools", pools)

    with pytest.raises(RuntimeError, match="bus already closed"):
        await worker_module.shutdown({})

    pools.assert_called_once_with()
