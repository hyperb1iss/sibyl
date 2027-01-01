"""A provider that takes a request and never answers must not hold up its caller."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Literal

import pytest

from sibyl_core.embeddings import providers
from sibyl_core.embeddings.provenance import provider_error_fields


@pytest.fixture
async def silent_server() -> AsyncIterator[str]:
    async def listen(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await asyncio.sleep(60)
        finally:
            writer.close()

    server = await asyncio.start_server(listen, "127.0.0.1", 0)
    host, port = server.sockets[0].getsockname()
    yield f"http://{host}:{port}"
    server.close()


@pytest.mark.parametrize(
    ("provider", "address"),
    [("openai", "OPENAI_BASE_URL"), ("gemini", "GOOGLE_GEMINI_BASE_URL")],
)
async def test_a_silent_provider_is_given_up_on(
    monkeypatch: pytest.MonkeyPatch,
    silent_server: str,
    provider: Literal["openai", "gemini"],
    address: str,
) -> None:
    monkeypatch.setenv(address, silent_server)
    monkeypatch.setattr(providers, "EMBEDDING_TIMEOUT_SECONDS", 0.2)
    metadata = providers.EmbeddingMetadata(
        provider=provider,
        model="test-model",
        dimensions=8,
        cache_namespace="timeouts",
        tokenizer_estimate_method="provider-default",
    )
    create = {
        "openai": providers.OpenAIEmbeddingProvider,
        "gemini": providers.GeminiEmbeddingProvider,
    }[provider]
    started = time.monotonic()

    with pytest.raises(Exception) as failure:
        await asyncio.wait_for(
            create(metadata=metadata, api_key="fixture").embed_texts(["hello"]), timeout=15
        )

    assert time.monotonic() - started < 10, "gave up only because the test did"
    # Transient means that the vector is tried again later.
    assert provider_error_fields(failure.value)["error_kind"] == "transient"
