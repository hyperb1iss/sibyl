"""Shared runtime service lifecycle for Sibyl ASGI applications."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any, Literal

from sibyl import gc_tuning
from sibyl.config import settings
from sibyl_core.services.graph_compute import shutdown_compute_pools


class RuntimeServices:
    """Start and stop the shared runtime services used by API and MCP apps."""

    def __init__(self, *, log: Any) -> None:
        self._log = log
        self._coordination_backend: Literal["local", "redis"] = (
            settings.resolved_coordination_backend
        )
        self._queue_backend = "unknown"
        self._broker_initialized = False
        self._scheduler_initialized = False
        self._pubsub_initialized = False
        self._cache_invalidation_initialized = False
        self._locks_initialized = False
        self._live_queries_initialized = False
        self._scope_backfill_notice: asyncio.Task[None] | None = None

    async def startup(self) -> None:
        self._coordination_backend = settings.resolved_coordination_backend

        require_shared_settings_key()
        if await bootstrap_surreal_runtime_schemas():
            # A replica whose store is not ready serves nothing until restarted,
            # so the shared-key check needs the store only when it is.
            await verify_shared_settings_key()
        await load_runtime_settings_from_db()
        install_llm_db_config_source()
        install_core_runtime_ports()

        from sibyl.services.surreal_connectivity import initialize_shared_surreal_connectivity

        await initialize_shared_surreal_connectivity()
        await self._startup_broker()
        await self._startup_scheduler()
        await self._startup_pubsub()
        await self._startup_cache_invalidation()
        await self._startup_locks()
        await self._startup_live_queries()
        await self._recover_stuck_sources()
        self._start_scope_backfill_notice()
        # Last, so the frozen heap is everything startup built and nothing more.
        gc_tuning.tune_gc_for_long_running_process()

    async def shutdown(self) -> None:
        await self._stop_scope_backfill_notice()
        await self._drain_deferred_usage_stamps()
        await self._shutdown_live_queries()
        await self._shutdown_scheduler()
        await self._shutdown_broker()
        await self._stop_surreal_connectivity()
        await self._close_shared_surreal_clients()
        await self._shutdown_pubsub()
        await self._shutdown_cache_invalidation()
        await self._shutdown_locks()
        # Last: queued graph steps belong to requests that are shutting down.
        shutdown_compute_pools()

    async def _drain_deferred_usage_stamps(self) -> None:
        """Let scheduled exposure stamps land before their clients close."""
        try:
            from sibyl_core.tools.usage_exposure import drain_pending_exposure_stamps

            drained = await drain_pending_exposure_stamps()
        except Exception as e:
            self._log.warning("Deferred usage stamps not drained", error=str(e))
            return
        if drained:
            self._log.info("Deferred usage stamps drained", count=drained)

    async def _startup_broker(self) -> None:
        try:
            from sibyl.coordination.broker import get_broker, get_queue_backend

            self._queue_backend = get_queue_backend()
            await get_broker().startup()
            self._broker_initialized = True
            self._log.info(
                "Coordination broker ready",
                backend=self._coordination_backend,
                queue_backend=self._queue_backend,
            )
        except Exception as e:
            self._log.warning(
                "Coordination broker unavailable",
                backend=self._coordination_backend,
                queue_backend=self._queue_backend,
                error=str(e),
            )

    async def _startup_scheduler(self) -> None:
        try:
            from sibyl.coordination.scheduler import get_scheduler

            await get_scheduler().startup()
            self._scheduler_initialized = True
            self._log.info("Coordination scheduler ready", backend=self._coordination_backend)
        except Exception as e:
            self._log.warning(
                "Coordination scheduler unavailable",
                backend=self._coordination_backend,
                error=str(e),
            )

    async def _startup_pubsub(self) -> None:
        try:
            from sibyl.api.pubsub import init_pubsub
            from sibyl.api.websocket import enable_pubsub, local_broadcast

            await init_pubsub(local_broadcast)
            enable_pubsub()
            self._pubsub_initialized = True
            self._log.info("Coordination event bus ready", backend=self._coordination_backend)
        except Exception as e:
            self._log.warning(
                "Coordination event bus unavailable",
                backend=self._coordination_backend,
                error=str(e),
            )

    async def _startup_cache_invalidation(self) -> None:
        try:
            from sibyl.cache_invalidation import start_cache_invalidation

            broadcasting = await start_cache_invalidation()
            self._cache_invalidation_initialized = broadcasting
            self._log.info(
                "Cache invalidation ready",
                backend=self._coordination_backend,
                cross_replica=broadcasting,
            )
        except Exception as e:
            self._log.warning(
                "Cross-replica cache invalidation unavailable",
                backend=self._coordination_backend,
                error=str(e),
            )

    async def _startup_locks(self) -> None:
        try:
            from sibyl.locks import init_locks

            await init_locks()
            self._locks_initialized = True
            self._log.info("Coordination locks ready", backend=self._coordination_backend)
        except Exception as e:
            self._log.warning(
                "Coordination locks unavailable",
                backend=self._coordination_backend,
                error=str(e),
            )

    async def _startup_live_queries(self) -> None:
        try:
            from sibyl.services.raw_capture_live import start_raw_capture_live_query

            self._live_queries_initialized = await start_raw_capture_live_query()
            if self._live_queries_initialized:
                self._log.info("Raw capture live query ready")
        except Exception as e:
            self._log.warning("Raw capture live query unavailable", error=str(e))

    async def _recover_stuck_sources(self) -> None:
        try:
            from sibyl.api.routes.admin import recover_stuck_sources

            await recover_stuck_sources()
        except Exception as e:
            self._log.warning("Startup source recovery failed", error=str(e))

    def _start_scope_backfill_notice(self) -> None:
        """Count in the background, so a large graph never delays startup."""
        from sibyl.services.scope_backfill_notice import log_scope_backfill_notices

        self._scope_backfill_notice = asyncio.create_task(log_scope_backfill_notices())

    async def _stop_scope_backfill_notice(self) -> None:
        if (notice := self._scope_backfill_notice) is None:
            return
        notice.cancel()
        with suppress(asyncio.CancelledError):
            await notice

    async def _shutdown_scheduler(self) -> None:
        if not self._scheduler_initialized:
            return

        try:
            from sibyl.coordination.scheduler import get_scheduler

            await get_scheduler().shutdown()
        except Exception as e:
            self._log.debug("Scheduler shutdown error", error=str(e))

    async def _shutdown_broker(self) -> None:
        if not self._broker_initialized:
            return

        try:
            from sibyl.coordination.broker import get_broker

            await get_broker().shutdown()
        except Exception as e:
            self._log.debug("Broker shutdown error", error=str(e))

    async def _stop_surreal_connectivity(self) -> None:
        from sibyl.services.surreal_connectivity import stop_surreal_connectivity_monitor

        await stop_surreal_connectivity_monitor()

    async def _close_shared_surreal_clients(self) -> None:
        errors: dict[str, str] = {}

        try:
            from sibyl.persistence.surreal.auth import close_shared_surreal_auth_client

            await close_shared_surreal_auth_client()
        except Exception as e:
            errors["auth"] = str(e)

        try:
            from sibyl.persistence.surreal.content import close_shared_surreal_content_client

            await close_shared_surreal_content_client()
        except Exception as e:
            errors["content"] = str(e)

        if errors:
            self._log.debug("Shared Surreal client shutdown errors", errors=errors)

    async def _shutdown_pubsub(self) -> None:
        if not self._pubsub_initialized:
            return

        try:
            from sibyl.api.pubsub import shutdown_pubsub
            from sibyl.api.websocket import disable_pubsub, get_manager

            disable_pubsub()
            await get_manager().shutdown()
            await shutdown_pubsub()
        except Exception as e:
            self._log.debug("Pub/sub shutdown error", error=str(e))

    async def _shutdown_cache_invalidation(self) -> None:
        if not self._cache_invalidation_initialized:
            return

        try:
            from sibyl.cache_invalidation import stop_cache_invalidation

            await stop_cache_invalidation()
        except Exception as e:
            self._log.debug("Cache invalidation shutdown error", error=str(e))

    async def _shutdown_live_queries(self) -> None:
        if not self._live_queries_initialized:
            return

        try:
            from sibyl.services.raw_capture_live import stop_raw_capture_live_query

            await stop_raw_capture_live_query()
        except Exception as e:
            self._log.debug("Raw capture live query shutdown error", error=str(e))

    async def _shutdown_locks(self) -> None:
        if not self._locks_initialized:
            return

        try:
            from sibyl.locks import shutdown_locks

            await shutdown_locks()
        except Exception as e:
            self._log.debug("Lock shutdown error", error=str(e))


def require_shared_settings_key() -> None:
    from sibyl.crypto import require_shared_settings_key as require_key

    require_key()


async def verify_shared_settings_key() -> None:
    from sibyl.services.settings_key import verify_shared_settings_key as verify_key

    await verify_key()


async def bootstrap_surreal_runtime_schemas() -> bool:
    from sibyl.surreal_runtime_startup import bootstrap_surreal_runtime_schemas as bootstrap

    return await bootstrap()


async def load_runtime_settings_from_db() -> list[str]:
    from sibyl.services.settings import load_runtime_settings_from_db as load_settings

    return await load_settings()


def install_llm_db_config_source() -> None:
    from sibyl.ai.llm.service import install_db_config_source

    install_db_config_source()


def install_core_runtime_ports() -> None:
    from sibyl.core_runtime_ports import install_core_runtime_ports as install_ports

    install_ports()
