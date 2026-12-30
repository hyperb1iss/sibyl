"""Bootstrap Surreal runtime schemas during startup."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Literal, Protocol

import structlog

from sibyl import config as config_module

log = structlog.get_logger()


@dataclass(frozen=True, slots=True)
class SchemaBootstrapFailure:
    plane: Literal["auth", "content"]
    target_version: int
    error: str


@dataclass(frozen=True, slots=True)
class RuntimeSchemaBootstrapStatus:
    attempted: bool = False
    auth_ready: bool = False
    content_ready: bool = False
    failures: tuple[SchemaBootstrapFailure, ...] = ()

    @property
    def ready(self) -> bool:
        return self.attempted and self.auth_ready and self.content_ready and not self.failures


class RuntimeSchemaBootstrapError(RuntimeError):
    def __init__(self, status: RuntimeSchemaBootstrapStatus) -> None:
        self.status = status
        failures = ", ".join(
            f"{failure.plane} v{failure.target_version}: {failure.error}"
            for failure in status.failures
        )
        super().__init__(f"Surreal schema bootstrap failed: {failures}")


@dataclass(slots=True)
class _RuntimeSchemaBootstrapState:
    status: RuntimeSchemaBootstrapStatus = field(default_factory=RuntimeSchemaBootstrapStatus)


_schema_bootstrap_state = _RuntimeSchemaBootstrapState()


def get_runtime_schema_bootstrap_status() -> RuntimeSchemaBootstrapStatus:
    return _schema_bootstrap_state.status


def reset_runtime_schema_bootstrap_status() -> None:
    _schema_bootstrap_state.status = RuntimeSchemaBootstrapStatus()


class _Closable(Protocol):
    async def close(self) -> None: ...


@asynccontextmanager
async def _schema_client[C: _Closable](
    build: Callable[[], C], shared: Callable[[], Awaitable[C]]
) -> AsyncGenerator[C]:
    """The client to build a schema through.

    An embedded store is built through the shared client that serves requests
    afterwards. In memory it lives and dies with its client. In a folder it
    would close and open again here, and a store whose close was abandoned
    can't be opened again by the same process. A SurrealDB server keeps what a
    client of its own wrote.
    """
    from sibyl_core.backends.surreal.url_schemes import is_embedded_surreal_url

    if is_embedded_surreal_url(config_module.settings.resolved_surreal_url):
        yield await shared()
        return
    client = build()
    try:
        yield client
    finally:
        await client.close()


async def bootstrap_surreal_auth_schema() -> None:
    from sibyl.persistence.surreal.auth import (
        build_surreal_auth_client,
        get_shared_surreal_auth_client,
    )
    from sibyl.persistence.surreal.member_handles import heal_all_member_handles
    from sibyl_core.backends.surreal import bootstrap_auth_schema

    async with _schema_client(build_surreal_auth_client, get_shared_surreal_auth_client) as client:
        await bootstrap_auth_schema(client)
        # Members from before handles, or left without one of their own, get
        # one now, each organization under its handle lock.
        await heal_all_member_handles(client)


async def bootstrap_surreal_content_schema() -> None:
    from sibyl.persistence.surreal.content import (
        build_surreal_content_client,
        get_shared_surreal_content_client,
    )
    from sibyl_core.backends.surreal import bootstrap_content_schema

    async with _schema_client(
        build_surreal_content_client, get_shared_surreal_content_client
    ) as client:
        await bootstrap_content_schema(client)


async def bootstrap_surreal_runtime_schemas() -> bool:
    from sibyl_core.backends.surreal.auth_schema import AUTH_SCHEMA_CURRENT_VERSION
    from sibyl_core.backends.surreal.content_schema import CONTENT_SCHEMA_CURRENT_VERSION
    from sibyl_core.backends.surreal.index_engine import IndexReadinessError

    failures: list[SchemaBootstrapFailure] = []
    auth_ready = False
    content_ready = False
    # A database whose indexes could not be rebuilt answers range queries
    # wrongly, so that failure stops startup in every environment.
    index_readiness_failed = False

    try:
        log.info("Bootstrapping Surreal auth schema", target_version=AUTH_SCHEMA_CURRENT_VERSION)
        await bootstrap_surreal_auth_schema()
        auth_ready = True
    except Exception as exc:
        index_readiness_failed |= isinstance(exc, IndexReadinessError)
        failures.append(
            SchemaBootstrapFailure(
                plane="auth",
                target_version=AUTH_SCHEMA_CURRENT_VERSION,
                error=str(exc),
            )
        )
        log.exception(
            "Surreal auth schema bootstrap failed",
            plane="auth",
            target_version=AUTH_SCHEMA_CURRENT_VERSION,
            error=str(exc),
            remediation="run `sibyld db init` to retry the pending migrations",
        )

    try:
        log.info(
            "Bootstrapping Surreal content schema",
            target_version=CONTENT_SCHEMA_CURRENT_VERSION,
        )
        await bootstrap_surreal_content_schema()
        content_ready = True
    except Exception as exc:
        index_readiness_failed |= isinstance(exc, IndexReadinessError)
        failures.append(
            SchemaBootstrapFailure(
                plane="content",
                target_version=CONTENT_SCHEMA_CURRENT_VERSION,
                error=str(exc),
            )
        )
        log.exception(
            "Surreal content schema bootstrap failed",
            plane="content",
            target_version=CONTENT_SCHEMA_CURRENT_VERSION,
            error=str(exc),
            remediation="run `sibyld db init` to retry the pending migrations",
        )

    _schema_bootstrap_state.status = RuntimeSchemaBootstrapStatus(
        attempted=True,
        auth_ready=auth_ready,
        content_ready=content_ready,
        failures=tuple(failures),
    )
    if failures and (index_readiness_failed or config_module.settings.environment != "development"):
        raise RuntimeSchemaBootstrapError(_schema_bootstrap_state.status)
    return _schema_bootstrap_state.status.ready


__all__ = [
    "RuntimeSchemaBootstrapError",
    "RuntimeSchemaBootstrapStatus",
    "SchemaBootstrapFailure",
    "bootstrap_surreal_auth_schema",
    "bootstrap_surreal_content_schema",
    "bootstrap_surreal_runtime_schemas",
    "get_runtime_schema_bootstrap_status",
    "reset_runtime_schema_bootstrap_status",
]
