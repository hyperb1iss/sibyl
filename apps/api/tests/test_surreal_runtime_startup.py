from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl import surreal_runtime_startup


@pytest.fixture(autouse=True)
def reset_schema_bootstrap_status() -> None:
    surreal_runtime_startup.reset_runtime_schema_bootstrap_status()
    yield
    surreal_runtime_startup.reset_runtime_schema_bootstrap_status()


@pytest.mark.asyncio
async def test_bootstrap_surreal_runtime_schemas_runs_auth_and_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bootstrap_auth = AsyncMock()
    bootstrap_content = AsyncMock()

    monkeypatch.setattr(surreal_runtime_startup, "bootstrap_surreal_auth_schema", bootstrap_auth)
    monkeypatch.setattr(
        surreal_runtime_startup,
        "bootstrap_surreal_content_schema",
        bootstrap_content,
    )

    assert await surreal_runtime_startup.bootstrap_surreal_runtime_schemas() is True

    bootstrap_auth.assert_awaited_once()
    bootstrap_content.assert_awaited_once()
    status = surreal_runtime_startup.get_runtime_schema_bootstrap_status()
    assert status.ready is True
    assert status.auth_ready is True
    assert status.content_ready is True


@pytest.mark.asyncio
async def test_bootstrap_surreal_runtime_schemas_records_auth_failure_in_development(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bootstrap_auth = AsyncMock(side_effect=RuntimeError("auth offline"))
    bootstrap_content = AsyncMock()

    monkeypatch.setattr(surreal_runtime_startup, "bootstrap_surreal_auth_schema", bootstrap_auth)
    monkeypatch.setattr(
        surreal_runtime_startup,
        "bootstrap_surreal_content_schema",
        bootstrap_content,
    )

    monkeypatch.setattr(
        surreal_runtime_startup.config_module.settings, "environment", "development"
    )

    assert await surreal_runtime_startup.bootstrap_surreal_runtime_schemas() is False

    bootstrap_auth.assert_awaited_once()
    bootstrap_content.assert_awaited_once()
    status = surreal_runtime_startup.get_runtime_schema_bootstrap_status()
    assert status.ready is False
    assert status.auth_ready is False
    assert status.content_ready is True
    assert [failure.plane for failure in status.failures] == ["auth"]
    assert "auth offline" in status.failures[0].error


@pytest.mark.asyncio
async def test_bootstrap_surreal_runtime_schemas_raises_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bootstrap_auth = AsyncMock(side_effect=RuntimeError("auth offline"))
    bootstrap_content = AsyncMock()

    monkeypatch.setattr(surreal_runtime_startup.config_module.settings, "environment", "production")
    monkeypatch.setattr(surreal_runtime_startup, "bootstrap_surreal_auth_schema", bootstrap_auth)
    monkeypatch.setattr(
        surreal_runtime_startup,
        "bootstrap_surreal_content_schema",
        bootstrap_content,
    )

    with pytest.raises(surreal_runtime_startup.RuntimeSchemaBootstrapError) as exc_info:
        await surreal_runtime_startup.bootstrap_surreal_runtime_schemas()

    bootstrap_auth.assert_awaited_once()
    bootstrap_content.assert_awaited_once()
    assert "auth v" in str(exc_info.value)
    status = surreal_runtime_startup.get_runtime_schema_bootstrap_status()
    assert status.ready is False
    assert status.content_ready is True


@pytest.mark.asyncio
async def test_bootstrap_surreal_auth_schema_closes_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        surreal_runtime_startup.config_module.settings, "surreal_url", "ws://db.example.test/rpc"
    )
    client = SimpleNamespace(close=AsyncMock())
    bootstrap_auth_schema = AsyncMock()
    heal = AsyncMock()

    monkeypatch.setattr(
        "sibyl.persistence.surreal.auth.build_surreal_auth_client",
        lambda: client,
    )
    monkeypatch.setattr("sibyl.persistence.surreal.member_handles.heal_all_member_handles", heal)
    monkeypatch.setattr(
        "sibyl_core.backends.surreal.bootstrap_auth_schema",
        bootstrap_auth_schema,
    )

    await surreal_runtime_startup.bootstrap_surreal_auth_schema()

    bootstrap_auth_schema.assert_awaited_once_with(client)
    heal.assert_awaited_once_with(client)
    client.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_bootstrap_surreal_content_schema_closes_client_after_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        surreal_runtime_startup.config_module.settings, "surreal_url", "ws://db.example.test/rpc"
    )
    client = SimpleNamespace(close=AsyncMock())
    bootstrap_content_schema = AsyncMock(side_effect=RuntimeError("schema failed"))

    monkeypatch.setattr(
        "sibyl.persistence.surreal.content.build_surreal_content_client",
        lambda: client,
    )
    monkeypatch.setattr(
        "sibyl_core.backends.surreal.bootstrap_content_schema",
        bootstrap_content_schema,
    )

    with pytest.raises(RuntimeError, match="schema failed"):
        await surreal_runtime_startup.bootstrap_surreal_content_schema()

    bootstrap_content_schema.assert_awaited_once_with(client)
    client.close.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("url", ["memory://", "mem://", "surrealkv://{folder}"])
async def test_an_embedded_server_serves_requests_from_the_store_it_bootstrapped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, url: str
) -> None:
    """In memory, every client is a store of its own, so the schema has to be in the shared one.

    In a folder, a close that hangs keeps the store locked, and the server would answer that
    it is healthy and fail on every request.
    """
    from sibyl.persistence.surreal import auth, content
    from sibyl.persistence.surreal.auth_runtime import get_server_instance_id
    from sibyl_core.backends.surreal import dedicated_client

    closed: list[object] = []
    close = dedicated_client._close_engine

    async def note(client: Any) -> None:
        closed.append(client)
        await close(client)

    monkeypatch.setattr(dedicated_client, "_close_engine", note)
    monkeypatch.setattr(
        surreal_runtime_startup.config_module.settings,
        "surreal_url",
        url.format(folder=tmp_path / "store"),
    )
    await auth.close_shared_surreal_auth_client()
    await content.close_shared_surreal_content_client()
    try:
        await surreal_runtime_startup.bootstrap_surreal_runtime_schemas()

        assert await get_server_instance_id()
        for client, table in (
            (await auth.get_shared_surreal_auth_client(), "users"),
            (await content.get_shared_surreal_content_client(), "raw_captures"),
        ):
            assert table in str(await client.execute_query("INFO FOR DB;"))
        assert closed == []
    finally:
        await auth.close_shared_surreal_auth_client()
        await content.close_shared_surreal_content_client()


@pytest.mark.asyncio
async def test_a_failed_index_rebuild_stops_startup_even_in_development(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sibyl_core.backends.surreal.index_engine import IndexReadinessError

    monkeypatch.setattr(
        surreal_runtime_startup.config_module.settings, "environment", "development"
    )
    monkeypatch.setattr(surreal_runtime_startup, "bootstrap_surreal_auth_schema", AsyncMock())
    monkeypatch.setattr(
        surreal_runtime_startup,
        "bootstrap_surreal_content_schema",
        AsyncMock(side_effect=IndexReadinessError("REBUILD INDEX raw_uuid ON raw failed")),
    )

    with pytest.raises(surreal_runtime_startup.RuntimeSchemaBootstrapError) as exc_info:
        await surreal_runtime_startup.bootstrap_surreal_runtime_schemas()

    assert "REBUILD INDEX raw_uuid" in str(exc_info.value)
    assert surreal_runtime_startup.get_runtime_schema_bootstrap_status().ready is False
