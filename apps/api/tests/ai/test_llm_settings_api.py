from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from pydantic import SecretStr
from starlette.requests import Request

from sibyl.ai.llm import routes
from sibyl.api.errors import http_exception_payload
from sibyl.services.settings import SettingsService
from sibyl_core.ai.llm.config import ConfigField, LLMSurface, ResolvedLLMConfig
from sibyl_core.ai.validation import SurfaceTestResult


class FakeConfigSource:
    def __init__(self, resolved: ResolvedLLMConfig) -> None:
        self.resolved = resolved
        self.invalidated: list[LLMSurface | None] = []

    async def resolve(self, surface: LLMSurface) -> ResolvedLLMConfig:
        return self.resolved.model_copy(update={"surface": surface})

    async def invalidate(self, surface: LLMSurface | None = None) -> None:
        self.invalidated.append(surface)


class FakeSettingsService:
    def __init__(self, values: dict[str, tuple[str | None, str]] | None = None) -> None:
        self.values = values or {}
        self.set_calls: list[tuple[str, str]] = []
        self.delete_calls: list[str] = []

    async def get_with_source(self, key: str) -> tuple[str | None, str]:
        return self.values.get(key, (None, "none"))

    async def set(
        self,
        key: str,
        value: str,
        *,
        is_secret: bool | None = None,
        description: str | None = None,
    ) -> None:
        del is_secret, description
        self.set_calls.append((key, value))
        self.values[key] = (value, "database")

    async def delete(self, key: str) -> bool:
        self.delete_calls.append(key)
        self.values[key] = (None, "none")
        return True


def _request() -> Request:
    return Request({"type": "http", "method": "GET", "path": "/settings/ai/llm", "headers": []})


@pytest.mark.asyncio
async def test_get_llm_settings_returns_instance_wide_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes, "require_settings_owner", AsyncMock())
    monkeypatch.setattr(routes, "get_config_source", lambda: FakeConfigSource(_resolved()))
    monkeypatch.setattr(routes, "get_settings_service", FakeSettingsService)

    response = await routes.get_llm_settings(_request())

    assert response.scope == "instance_wide"
    assert set(response.surfaces) == {
        LLMSurface.DEFAULT,
        LLMSurface.CRAWLER,
        LLMSurface.MEMORY,
        LLMSurface.SYNTHESIS,
    }
    assert response.surfaces[LLMSurface.CRAWLER].api_key.configured is True
    assert response.surfaces[LLMSurface.CRAWLER].api_key.masked is not None
    assert response.budgets.monthly_user_tokens.value == 1_000_000
    assert response.budgets.monthly_org_tokens.value == 30_000_000


@pytest.mark.asyncio
async def test_update_llm_surface_writes_db_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = AsyncMock()
    monkeypatch.setattr(routes, "require_settings_owner", AsyncMock())
    monkeypatch.setattr(routes, "get_config_source", lambda: FakeConfigSource(_resolved()))
    monkeypatch.setattr(routes, "get_settings_service", lambda: service)
    monkeypatch.setattr(routes, "invalidate_llm_runtime", AsyncMock())

    response = await routes.update_llm_surface(
        _request(),
        LLMSurface.CRAWLER,
        routes.UpdateLLMSurfaceRequest(model="claude-sonnet-4-6", temperature=0.2),
    )

    service.set_llm_setting.assert_any_await("crawler", "model", "claude-sonnet-4-6")
    service.set_llm_setting.assert_any_await("crawler", "temperature", 0.2)
    assert response.warning is None


@pytest.mark.asyncio
async def test_a_null_removes_the_saved_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings page sends null for a field that was emptied."""
    removed = AsyncMock(return_value=True)
    saved = AsyncMock()
    service = SettingsService(session_factory=AsyncMock())
    monkeypatch.setattr(service, "delete", removed)
    monkeypatch.setattr(service, "set", saved)
    monkeypatch.setattr(routes, "require_settings_owner", AsyncMock())
    monkeypatch.setattr(routes, "get_config_source", lambda: FakeConfigSource(_resolved()))
    monkeypatch.setattr(routes, "get_settings_service", lambda: service)
    monkeypatch.setattr(routes, "invalidate_llm_runtime", AsyncMock())
    app = FastAPI()
    app.include_router(routes.router)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://settings.test"
    ) as client:
        answer = await client.put(
            "/settings/ai/llm/crawler", json={"max_tokens": None, "temperature": None}
        )

    assert answer.status_code == 200, answer.text
    assert {call.args[0] for call in removed.await_args_list} == {
        "llm.crawler.max_tokens",
        "llm.crawler.temperature",
    }
    saved.assert_not_awaited()


@pytest.mark.asyncio
async def test_update_llm_surface_rejects_env_locked_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes, "require_settings_owner", AsyncMock())
    resolved = _resolved(
        model=ConfigField(
            value="claude-haiku-4-5",
            source="env",
            locked_by_env=True,
            env_var="SIBYL_LLM_CRAWLER_MODEL",
        )
    )
    monkeypatch.setattr(routes, "get_config_source", lambda: FakeConfigSource(resolved))

    with pytest.raises(HTTPException) as exc_info:
        await routes.update_llm_surface(
            _request(),
            LLMSurface.CRAWLER,
            routes.UpdateLLMSurfaceRequest(model="claude-sonnet-4-6"),
        )

    assert exc_info.value.status_code == 409
    payload = http_exception_payload(exc_info.value, "req")
    assert payload["error"] == "locked_by_env"
    assert payload["details"] == {
        "fields": [{"field": "model", "env_var": "SIBYL_LLM_CRAWLER_MODEL"}]
    }


@pytest.mark.asyncio
async def test_llm_surface_test_delegates_to_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes, "require_settings_owner", AsyncMock())
    result = SurfaceTestResult(
        surface=LLMSurface.CRAWLER,
        provider="anthropic",
        model="claude-haiku-4-5-20251001",
        status="valid",
        valid=True,
        latency_ms=12.0,
        parsed_output={"ok": True},
    )
    probe = AsyncMock(return_value=result)
    monkeypatch.setattr(routes, "test_surface_config", probe)
    monkeypatch.setattr(routes, "get_config_source", lambda: FakeConfigSource(_resolved()))

    response = await routes.test_llm_surface(_request(), LLMSurface.CRAWLER)

    assert response is result
    probe.assert_awaited_once()


@pytest.mark.asyncio
async def test_update_llm_budget_writes_db_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = FakeSettingsService()
    monkeypatch.setattr(routes, "require_settings_owner", AsyncMock())
    monkeypatch.setattr(routes, "get_settings_service", lambda: service)

    response = await routes.update_llm_budget(
        _request(),
        routes.UpdateLLMBudgetRequest(
            monthly_user_tokens=1234,
            monthly_org_tokens=5678,
        ),
    )

    assert set(service.set_calls) == {
        ("llm.budget.monthly_user_tokens", "1234"),
        ("llm.budget.monthly_org_tokens", "5678"),
    }
    assert response.budgets.monthly_user_tokens.value == 1234
    assert response.budgets.monthly_org_tokens.value == 5678


@pytest.mark.asyncio
async def test_llm_settings_routes_reject_non_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    async def reject(_: Request) -> None:
        raise HTTPException(status_code=403, detail="forbidden")

    monkeypatch.setattr(routes, "require_settings_owner", reject)

    with pytest.raises(HTTPException) as exc_info:
        await routes.get_llm_settings(_request())

    assert exc_info.value.status_code == 403


def _resolved(**overrides: ConfigField | object) -> ResolvedLLMConfig:
    values = {
        "surface": LLMSurface.CRAWLER,
        "provider": ConfigField(value="anthropic", source="default"),
        "model": ConfigField(value="claude-haiku-4-5", source="default"),
        "temperature": ConfigField(value=0.0, source="default"),
        "max_tokens": ConfigField(value=None, source="default"),
        "timeout_seconds": ConfigField(value=60.0, source="default"),
        "api_key": ConfigField(value=SecretStr("anthropic-key"), source="db"),
    }
    values.update(overrides)
    return ResolvedLLMConfig(**values)
