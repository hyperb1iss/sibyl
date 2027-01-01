"""The client that reads folders gives up on a provider that never answers."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from openai import Timeout

from sibyl.crawler import embedder
from sibyl.crawler.embedder import EmbeddingService, ResolvedEmbeddingConfig
from sibyl_core.embeddings.providers import EMBEDDING_TIMEOUT_SECONDS


async def test_both_clients_have_a_time_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = SimpleNamespace(
        get_gemini_key=AsyncMock(return_value="fixture"),
        get_openai_key=AsyncMock(return_value="fixture"),
    )
    monkeypatch.setattr(embedder, "get_settings_service", lambda: keys)
    service = EmbeddingService()

    openai = await service._get_client(ResolvedEmbeddingConfig("openai", "test-model", 8))
    gemini = await service._get_client(ResolvedEmbeddingConfig("gemini", "test-model", 8))

    assert openai.timeout == Timeout(EMBEDDING_TIMEOUT_SECONDS, connect=5.0)
    assert gemini._api_client._http_options.timeout == EMBEDDING_TIMEOUT_SECONDS * 1000
