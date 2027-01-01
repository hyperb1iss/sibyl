"""Native embedding contracts for Surreal-backed graph paths."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import math
import os
import threading
import weakref
from collections import OrderedDict
from collections.abc import Generator, Sequence
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from typing import Any, Literal, Protocol, cast

import structlog

from sibyl_core.credentials import env_credential
from sibyl_core.embeddings.gemini import (
    build_gemini_contents,
    format_gemini_embedding_text,
)
from sibyl_core.embeddings.provenance import EMBEDDING_STAMP_VERSION, STAMP_VERSION_FIELD
from sibyl_core.models.entities import Entity, Relationship

log = structlog.get_logger()

type EmbeddingInputKind = Literal["query", "document"]
type EmbeddingProviderName = Literal["openai", "gemini", "local", "bedrock"]
type _ConfiguredProviderCacheKey = tuple[EmbeddingProviderName, str, int, str]

#: How long one request may wait for its answer. Left to themselves, OpenAI's
#: client waits ten minutes and Gemini's for ever, and a job waits with them.
EMBEDDING_TIMEOUT_SECONDS = 60.0
#: How long OpenAI may take to accept a connection, which is its client's own
#: default. A search waits for this before it falls back to words.
_OPENAI_CONNECT_TIMEOUT_SECONDS = 5.0

_OPENAI_EMBEDDING_INPUT_MAX_TOKENS = 6000
_OPENAI_EMBEDDING_REQUEST_MAX_TOKENS = 240_000
_OPENAI_EMBEDDING_REQUEST_MAX_ITEMS = 2000
_OPENAI_EMBEDDING_FALLBACK_MAX_CHARS = 12_000
_OPENAI_EMBEDDING_EMPTY_TEXT = "[empty]"
_OPENAI_EMBEDDING_TRUNCATION_MARKER = "\n...[truncated for embedding]...\n"
_LOCAL_EMBEDDING_EMPTY_TEXT = "[empty]"
DEFAULT_LOCAL_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_LOCAL_EMBEDDING_DIMENSIONS = 384
OPENAI_GRAPH_EMBEDDING_MODEL = "text-embedding-3-small"
OPENAI_GRAPH_EMBEDDING_DIMENSIONS = 1024
_OPENAI_GRAPH_EMBEDDING_MODEL = OPENAI_GRAPH_EMBEDDING_MODEL
_OPENAI_GRAPH_EMBEDDING_DIMENSIONS = OPENAI_GRAPH_EMBEDDING_DIMENSIONS
_LOCAL_EMBEDDING_MODEL_DIMENSIONS = {
    "all-minilm-l6-v2": DEFAULT_LOCAL_EMBEDDING_DIMENSIONS,
    DEFAULT_LOCAL_EMBEDDING_MODEL.lower(): DEFAULT_LOCAL_EMBEDDING_DIMENSIONS,
    "baai/bge-m3": 1024,
    "bge-m3": 1024,
}
_configured_provider_cache: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop,
    dict[_ConfiguredProviderCacheKey, EmbeddingProvider],
] = weakref.WeakKeyDictionary()
_configured_provider_lock = threading.Lock()
_embedding_usage_collector: ContextVar[dict[str, str | int | float] | None] = ContextVar(
    "embedding_usage_collector",
    default=None,
)
_EMBEDDING_USAGE_COUNTERS = (
    "requests",
    "inputs",
    "prompt_tokens",
    "total_tokens",
    "cost_reported_requests",
    "cost_usd",
)


@dataclass(frozen=True, slots=True)
class EmbeddingMetadata:
    provider: str
    model: str
    dimensions: int
    cache_namespace: str
    tokenizer_estimate_method: str
    text_version: str = "native-graph-v1"
    normalize: bool = True
    input_kind_sensitive: bool = True

    def to_dict(self) -> dict[str, str | int | bool]:
        """The stamp stored beside every vector this provider produces.

        It carries the stamp version so a stamp from this release is never
        mistaken for one the previous release left.
        """
        return {**asdict(self), STAMP_VERSION_FIELD: EMBEDDING_STAMP_VERSION}


class EmbeddingProvider(Protocol):
    @property
    def metadata(self) -> EmbeddingMetadata: ...

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_kind: EmbeddingInputKind = "document",
    ) -> list[list[float]]: ...


class DeterministicEmbeddingProvider:
    def __init__(self, metadata: EmbeddingMetadata | None = None) -> None:
        self._metadata = metadata or EmbeddingMetadata(
            provider="deterministic",
            model="sha256-v1",
            dimensions=8,
            cache_namespace="native-test",
            tokenizer_estimate_method="utf8-byte-length",
        )
        if self._metadata.dimensions <= 0:
            raise ValueError("embedding dimensions must be positive")

    @property
    def metadata(self) -> EmbeddingMetadata:
        return self._metadata

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_kind: EmbeddingInputKind = "document",
    ) -> list[list[float]]:
        return [
            _deterministic_vector(text, input_kind=input_kind, metadata=self.metadata)
            for text in texts
        ]


def openai_embedding_client(api_key: str | None) -> Any:
    from openai import AsyncOpenAI, Timeout

    # A bare number would stand for the connection too.
    timeout = Timeout(EMBEDDING_TIMEOUT_SECONDS, connect=_OPENAI_CONNECT_TIMEOUT_SECONDS)
    return AsyncOpenAI(api_key=api_key or None, timeout=timeout)


def gemini_embedding_client(api_key: str | None) -> Any:
    from google import genai
    from google.genai import types

    # It counts in milliseconds.
    options = types.HttpOptions(timeout=int(EMBEDDING_TIMEOUT_SECONDS * 1000))
    return genai.Client(api_key=api_key, http_options=options)


class OpenAIEmbeddingProvider:
    def __init__(
        self,
        *,
        metadata: EmbeddingMetadata,
        api_key: str | None = None,
        client: Any | None = None,
    ) -> None:
        self._metadata = replace(metadata, input_kind_sensitive=False)
        self._client = client or openai_embedding_client(api_key)
        self._usage_lock = threading.Lock()
        self._usage: dict[str, int | float] = {
            "requests": 0,
            "inputs": 0,
            "prompt_tokens": 0,
            "total_tokens": 0,
            "cost_reported_requests": 0,
            "cost_usd": 0.0,
        }

    @property
    def metadata(self) -> EmbeddingMetadata:
        return self._metadata

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_kind: EmbeddingInputKind = "document",
    ) -> list[list[float]]:
        del input_kind
        if not texts:
            return []
        # Tokenizing runs off the event loop: the first call loads the BPE
        # (hundreds of milliseconds) and a 50 KB body encodes in the hundreds
        # of milliseconds too, both of which stalled every other request.
        prepared = await asyncio.to_thread(self._prepare_texts, list(texts))
        embeddings: list[list[float]] = []
        for input_batch in _openai_embedding_batches(
            [text for text, _token_count in prepared],
            [token_count for _text, token_count in prepared],
        ):
            result = await self._client.embeddings.create(
                model=self.metadata.model,
                input=input_batch,
                dimensions=self.metadata.dimensions,
            )
            self._record_usage(result, input_count=len(input_batch))
            embeddings.extend([list(item.embedding) for item in result.data])
        return embeddings

    def _prepare_texts(self, texts: list[str]) -> list[tuple[str, int]]:
        return [_prepare_openai_embedding_text(text, model=self.metadata.model) for text in texts]

    def usage_snapshot(self) -> dict[str, str | int | float]:
        with self._usage_lock:
            usage = dict(self._usage)
        return {
            "provider": self.metadata.provider,
            "model": self.metadata.model,
            **usage,
        }

    def _record_usage(self, response: Any, *, input_count: int) -> None:
        usage = getattr(response, "usage", None)
        prompt_tokens = _required_usage_counter(usage, "prompt_tokens")
        total_tokens = _required_usage_counter(usage, "total_tokens")
        if prompt_tokens == 0 or total_tokens != prompt_tokens:
            raise RuntimeError(
                "embedding provider returned inconsistent prompt and total token usage"
            )
        cost = _optional_usage_cost(usage, "cost")
        with self._usage_lock:
            self._usage["requests"] += 1
            self._usage["inputs"] += input_count
            self._usage["prompt_tokens"] += prompt_tokens
            self._usage["total_tokens"] += total_tokens
            if cost is not None:
                self._usage["cost_reported_requests"] += 1
                self._usage["cost_usd"] += cost
        collector = _embedding_usage_collector.get()
        if collector is not None:
            _record_usage_totals(
                collector,
                provider=self.metadata.provider,
                model=self.metadata.model,
                input_count=input_count,
                prompt_tokens=prompt_tokens,
                total_tokens=total_tokens,
                cost=cost,
            )


class GeminiEmbeddingProvider:
    def __init__(
        self,
        *,
        metadata: EmbeddingMetadata,
        api_key: str | None = None,
        client: Any | None = None,
    ) -> None:
        self._metadata = metadata
        self._client = client or gemini_embedding_client(api_key)

    @property
    def metadata(self) -> EmbeddingMetadata:
        return self._metadata

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_kind: EmbeddingInputKind = "document",
    ) -> list[list[float]]:
        if not texts:
            return []
        from google.genai import types

        kind = "query" if input_kind == "query" else "document"
        formatted = [
            format_gemini_embedding_text(
                text,
                model=self.metadata.model,
                kind=kind,
            )
            for text in texts
        ]
        result = await self._client.aio.models.embed_content(
            model=self.metadata.model,
            contents=cast(Any, build_gemini_contents(formatted)),
            config=types.EmbedContentConfig(output_dimensionality=self.metadata.dimensions),
        )
        if not result.embeddings:
            raise ValueError("No embeddings returned from Gemini API")
        embeddings = []
        for embedding in result.embeddings:
            if not embedding.values:
                raise ValueError("Empty embedding returned from Gemini API")
            embeddings.append(list(embedding.values))
        return embeddings


class LocalSentenceTransformerEmbeddingProvider:
    def __init__(
        self,
        *,
        metadata: EmbeddingMetadata,
        client: Any | None = None,
    ) -> None:
        self._metadata = replace(
            metadata,
            provider="local",
            tokenizer_estimate_method="sentence-transformers",
            input_kind_sensitive=False,
        )
        self._client = client
        self._load_lock = threading.Lock()
        self._encode_lock = threading.Lock()
        if self._client is None and not sentence_transformers_available():
            raise RuntimeError(
                "local graph embedding provider requires the optional "
                "`sentence-transformers` dependency; install the `reranking` "
                "extra, or set SIBYL_GRAPH_EMBEDDING_PROVIDER=openai"
            )
        self._validate_client_dimensions(self._client)

    @property
    def metadata(self) -> EmbeddingMetadata:
        return self._metadata

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_kind: EmbeddingInputKind = "document",
    ) -> list[list[float]]:
        del input_kind
        if not texts:
            return []
        prepared = [text.strip() or _LOCAL_EMBEDDING_EMPTY_TEXT for text in texts]
        embeddings = await asyncio.to_thread(self._embed_texts_sync, prepared)
        collector = _embedding_usage_collector.get()
        if collector is not None:
            _record_usage_totals(
                collector,
                provider=self.metadata.provider,
                model=self.metadata.model,
                input_count=len(prepared),
                prompt_tokens=0,
                total_tokens=0,
                cost=None,
            )
        return embeddings

    def _embed_texts_sync(self, texts: Sequence[str]) -> list[list[float]]:
        client = self._get_client_sync()
        with self._encode_lock:
            result = client.encode(
                list(texts),
                normalize_embeddings=self.metadata.normalize,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
        return _coerce_embedding_matrix(
            result,
            expected_count=len(texts),
            dimensions=self.metadata.dimensions,
        )

    def _get_client_sync(self) -> Any:
        if self._client is not None:
            return self._client
        with self._load_lock:
            if self._client is None:
                try:
                    from sentence_transformers import SentenceTransformer
                except ImportError as exc:
                    raise RuntimeError(
                        "local graph embedding provider requires the optional "
                        "`sentence-transformers` dependency; install the `reranking` "
                        "extra, or set SIBYL_GRAPH_EMBEDDING_PROVIDER=openai"
                    ) from exc
                self._client = SentenceTransformer(self.metadata.model)
                self._validate_client_dimensions(self._client)
        return self._client

    def _validate_client_dimensions(self, client: Any | None) -> None:
        if client is None:
            return
        actual_dimensions = _sentence_transformer_dimensions(client)
        if actual_dimensions is not None and actual_dimensions != self.metadata.dimensions:
            raise ValueError(
                "local embedding model "
                f"{self.metadata.model!r} produces {actual_dimensions} dimensions, "
                f"but SIBYL_GRAPH_EMBEDDING_DIMENSIONS is {self.metadata.dimensions}"
            )


class _EmbeddingCacheState:
    """One LRU and one in-flight table for a vector space on one event loop."""

    __slots__ = ("cache", "lock", "max_size", "pending")

    def __init__(self, max_size: int) -> None:
        self.cache: OrderedDict[str, list[float]] = OrderedDict()
        self.pending: dict[str, asyncio.Future[list[float]]] = {}
        self.lock = asyncio.Lock()
        self.max_size = max_size


# Vectors from two providers in the same space are interchangeable, so their
# caches are one: the raw-memory and document providers embed the same query
# at the same model and dimensions, and a /api/search embedded it twice when
# each provider kept a cache of its own under its namespace. Keyed per event
# loop like the configured providers, so a cache never carries a lock or a
# future into another loop.
_embedding_cache_states: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[str, _EmbeddingCacheState]
] = weakref.WeakKeyDictionary()
_embedding_cache_states_lock = threading.Lock()


def embedding_space_key(metadata: EmbeddingMetadata) -> str:
    """What makes two providers' vectors interchangeable: the stamp minus its namespace."""
    return "\x1f".join(
        (
            metadata.provider,
            metadata.model,
            str(metadata.dimensions),
            metadata.text_version,
            metadata.tokenizer_estimate_method,
            f"normalize={metadata.normalize}",
            f"input_kind_sensitive={metadata.input_kind_sensitive}",
        )
    )


def _embedding_cache_state(metadata: EmbeddingMetadata, *, max_size: int) -> _EmbeddingCacheState:
    loop = asyncio.get_running_loop()
    key = embedding_space_key(metadata)
    with _embedding_cache_states_lock:
        states = _embedding_cache_states.setdefault(loop, {})
        state = states.get(key)
        if state is None:
            state = states[key] = _EmbeddingCacheState(max_size)
        elif max_size > state.max_size:
            state.max_size = max_size
        return state


class CachedEmbeddingProvider:
    def __init__(
        self,
        provider: EmbeddingProvider,
        *,
        max_size: int = 1000,
        stats: dict[str, int] | None = None,
    ) -> None:
        self._provider = provider
        self._max_size = max_size
        self._stats = stats

    @property
    def metadata(self) -> EmbeddingMetadata:
        return self._provider.metadata

    def _state(self) -> _EmbeddingCacheState:
        return _embedding_cache_state(self.metadata, max_size=self._max_size)

    async def embed_texts(
        self,
        texts: Sequence[str],
        *,
        input_kind: EmbeddingInputKind = "document",
    ) -> list[list[float]]:
        results: list[list[float] | None] = [None] * len(texts)
        missing: list[tuple[int, str, str, asyncio.Future[list[float]]]] = []
        pending: list[tuple[int, asyncio.Future[list[float]]]] = []
        state = self._state()

        async with state.lock:
            for index, text in enumerate(texts):
                cache_key = embedding_cache_key(
                    self.metadata,
                    text,
                    input_kind=input_kind,
                )
                if cache_key in state.cache:
                    _increment_stat(self._stats, "hits")
                    state.cache.move_to_end(cache_key)
                    results[index] = state.cache[cache_key]
                elif cache_key in state.pending:
                    pending.append((index, state.pending[cache_key]))
                else:
                    future = asyncio.get_running_loop().create_future()
                    state.pending[cache_key] = future
                    missing.append((index, text, cache_key, future))

        if missing:
            _increment_stat(self._stats, "misses", len(missing))
            try:
                new_embeddings = await self._provider.embed_texts(
                    [text for _, text, _, _ in missing],
                    input_kind=input_kind,
                )
                if len(new_embeddings) != len(missing):
                    raise ValueError(
                        "embedding provider returned "
                        f"{len(new_embeddings)} vectors for {len(missing)} texts"
                    )
            except asyncio.CancelledError:
                async with state.lock:
                    for _index, _text, cache_key, future in missing:
                        state.pending.pop(cache_key, None)
                        future.cancel()
                raise
            except Exception as exc:
                async with state.lock:
                    for _index, _text, cache_key, future in missing:
                        state.pending.pop(cache_key, None)
                        _set_future_exception(future, exc)
                raise

            async with state.lock:
                for (index, _text, cache_key, future), embedding in zip(
                    missing,
                    new_embeddings,
                    strict=True,
                ):
                    vector = [float(value) for value in embedding]
                    state.cache[cache_key] = vector
                    state.cache.move_to_end(cache_key)
                    state.pending.pop(cache_key, None)
                    if not future.done():
                        future.set_result(vector)
                    results[index] = vector
                while len(state.cache) > state.max_size:
                    state.cache.popitem(last=False)
                    _increment_stat(self._stats, "evictions")

        abandoned: list[int] = []
        for index, future in pending:
            try:
                # Shielded, so a caller that gives up does not cancel the vector
                # for everyone else who waits on it.
                results[index] = await asyncio.shield(future)
            except asyncio.CancelledError:
                task = asyncio.current_task()
                if not future.cancelled() or (task is not None and task.cancelling()):
                    raise
                # The caller that was embedding this text was cancelled. This
                # one was not, so the text still needs a vector.
                abandoned.append(index)
        if abandoned:
            embeddings = await self.embed_texts(
                [texts[index] for index in abandoned], input_kind=input_kind
            )
            for index, embedding in zip(abandoned, embeddings, strict=True):
                results[index] = embedding

        if any(result is None for result in results):
            raise ValueError("embedding cache did not resolve every requested text")
        return cast(list[list[float]], results)

    def cache_size(self) -> int:
        return len(self._state().cache)

    def clear_cache(self) -> None:
        self._state().cache.clear()

    def usage_snapshot(self) -> dict[str, str | int | float]:
        snapshot = getattr(self._provider, "usage_snapshot", None)
        if callable(snapshot):
            return dict(snapshot())
        return _empty_embedding_usage(self.metadata)


def embedding_usage_snapshot(
    provider: EmbeddingProvider | None,
) -> dict[str, str | int | float]:
    if provider is None:
        return {}
    snapshot = getattr(provider, "usage_snapshot", None)
    if callable(snapshot):
        return dict(snapshot())
    return _empty_embedding_usage(provider.metadata)


@contextmanager
def capture_embedding_usage(
    provider: EmbeddingProvider | None,
) -> Generator[dict[str, str | int | float]]:
    usage = {} if provider is None else _empty_embedding_usage(provider.metadata)
    token = _embedding_usage_collector.set(usage)
    try:
        yield usage
    finally:
        _embedding_usage_collector.reset(token)


def embedding_usage_delta(
    before: dict[str, str | int | float],
    after: dict[str, str | int | float],
) -> dict[str, str | int | float]:
    if not after:
        return {}
    delta: dict[str, str | int | float] = {
        "provider": str(after.get("provider") or before.get("provider") or "unknown"),
        "model": str(after.get("model") or before.get("model") or "unknown"),
    }
    for field_name in _EMBEDDING_USAGE_COUNTERS:
        current = _numeric_usage_value(after.get(field_name))
        previous = _numeric_usage_value(before.get(field_name))
        value = max(current - previous, 0.0)
        delta[field_name] = value if field_name == "cost_usd" else int(value)
    return delta


def _empty_embedding_usage(metadata: EmbeddingMetadata) -> dict[str, str | int | float]:
    return {
        "provider": metadata.provider,
        "model": metadata.model,
        "requests": 0,
        "inputs": 0,
        "prompt_tokens": 0,
        "total_tokens": 0,
        "cost_reported_requests": 0,
        "cost_usd": 0.0,
    }


def _usage_value(usage: Any, field_name: str) -> Any:
    if usage is None:
        return None
    value = usage.get(field_name) if isinstance(usage, dict) else getattr(usage, field_name, None)
    if value is None:
        model_extra = getattr(usage, "model_extra", None)
        if isinstance(model_extra, dict):
            value = model_extra.get(field_name)
    return value


def _required_usage_counter(usage: Any, field_name: str) -> int:
    value = _usage_value(usage, field_name)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RuntimeError(f"embedding provider returned invalid {field_name} usage counter")
    return value


def _optional_usage_cost(usage: Any, field_name: str) -> float | None:
    value = _usage_value(usage, field_name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise RuntimeError("embedding provider returned invalid cost usage")
    number = float(value)
    if not math.isfinite(number) or number < 0.0:
        raise RuntimeError("embedding provider returned invalid cost usage")
    return number


def _numeric_usage_value(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return 0.0
    number = float(value)
    return number if math.isfinite(number) else 0.0


def _record_usage_totals(
    usage: dict[str, str | int | float],
    *,
    provider: str,
    model: str,
    input_count: int,
    prompt_tokens: int,
    total_tokens: int,
    cost: float | None,
) -> None:
    previous_provider = usage.get("provider")
    previous_model = usage.get("model")
    usage["provider"] = provider if previous_provider in (None, provider) else "mixed"
    usage["model"] = model if previous_model in (None, model) else "mixed"
    usage["requests"] = int(usage.get("requests", 0)) + 1
    usage["inputs"] = int(usage.get("inputs", 0)) + input_count
    usage["prompt_tokens"] = int(usage.get("prompt_tokens", 0)) + prompt_tokens
    usage["total_tokens"] = int(usage.get("total_tokens", 0)) + total_tokens
    if cost is not None:
        usage["cost_reported_requests"] = int(usage.get("cost_reported_requests", 0)) + 1
        usage["cost_usd"] = float(usage.get("cost_usd", 0.0)) + cost


def create_embedding_provider(
    *,
    provider: EmbeddingProviderName,
    model: str,
    dimensions: int,
    cache_namespace: str,
    api_key: str | None = None,
    client: Any | None = None,
    max_cache_size: int = 1000,
    tokenizer_estimate_method: str = "provider-default",
) -> EmbeddingProvider:
    metadata = EmbeddingMetadata(
        provider=provider,
        model=model,
        dimensions=dimensions,
        cache_namespace=cache_namespace,
        tokenizer_estimate_method=tokenizer_estimate_method,
    )
    if provider == "local":
        return CachedEmbeddingProvider(
            LocalSentenceTransformerEmbeddingProvider(
                metadata=metadata,
                client=client,
            ),
            max_size=max_cache_size,
        )
    if provider == "gemini":
        return CachedEmbeddingProvider(
            GeminiEmbeddingProvider(
                metadata=metadata,
                api_key=api_key,
                client=client,
            ),
            max_size=max_cache_size,
        )
    if provider == "bedrock":
        from sibyl_core.embeddings.bedrock import BedrockEmbeddingProvider

        return CachedEmbeddingProvider(
            BedrockEmbeddingProvider(metadata=metadata, client=client),
            max_size=max_cache_size,
        )
    return CachedEmbeddingProvider(
        OpenAIEmbeddingProvider(
            metadata=metadata,
            api_key=api_key,
            client=client,
        ),
        max_size=max_cache_size,
    )


def embedding_api_key(provider: Literal["gemini", "openai"]) -> str:
    """The key embedding calls to this provider send, or ``""`` without one."""
    from sibyl_core.config import settings

    if provider == "gemini":
        from_env = env_credential("SIBYL_GEMINI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY")
        return from_env or settings.gemini_api_key.get_secret_value()
    from_env = env_credential("SIBYL_OPENAI_API_KEY", "OPENAI_API_KEY")
    return from_env or settings.openai_api_key.get_secret_value()


def configured_embedding_provider() -> EmbeddingProvider | None:
    from sibyl_core.config import settings

    if os.getenv("SIBYL_MOCK_LLM", "").strip().lower() in {"1", "true", "yes", "on"}:
        dimensions_raw = os.getenv("SIBYL_GRAPH_EMBEDDING_DIMENSIONS", "").strip()
        dimensions = int(dimensions_raw) if dimensions_raw else settings.graph_embedding_dimensions
        return DeterministicEmbeddingProvider(
            EmbeddingMetadata(
                provider="deterministic",
                model="mock-llm-v1",
                dimensions=dimensions,
                cache_namespace="graph-mock",
                tokenizer_estimate_method="sha256",
            )
        )

    provider = (
        os.getenv("SIBYL_GRAPH_EMBEDDING_PROVIDER") or settings.graph_embedding_provider
    ).strip()
    if provider not in ("bedrock", "gemini", "local", "openai"):
        raise ValueError(f"unsupported native graph embedding provider: {provider}")

    model = _configured_graph_embedding_model(provider)
    dimensions = _configured_graph_embedding_dimensions(provider, model)

    if provider == "local" and not sentence_transformers_available():
        log.info("graph_embeddings_disabled", provider=provider, reason="missing_dependency")
        return None

    cache_identity = "local"
    if provider == "bedrock":
        from sibyl_core.ai.bedrock import bedrock_region_configured, resolve_bedrock_settings

        # A missing region disables graph embeddings like a missing key does;
        # any other bad Bedrock setting is a misconfiguration and raises.
        if not bedrock_region_configured():
            log.info("graph_embeddings_disabled", provider=provider, reason="missing_region")
            return None
        cache_identity = resolve_bedrock_settings().fingerprint
        api_key = ""
    elif provider == "local":
        api_key = ""
    else:
        api_key = embedding_api_key(provider)

    if provider in ("gemini", "openai") and not api_key:
        log.info("graph_embeddings_disabled", provider=provider, reason="missing_key")
        return None

    provider_name = provider
    cache_entry = _configured_provider_cache_entry(
        provider=provider_name,
        model=model,
        dimensions=dimensions,
        cache_identity=api_key or cache_identity,
    )
    if cache_entry is None:
        return create_embedding_provider(
            provider=provider_name,
            model=model,
            dimensions=dimensions,
            cache_namespace="graph",
            api_key=api_key,
            max_cache_size=2000,
        )

    loop, cache_key = cache_entry
    with _configured_provider_lock:
        loop_cache = _configured_provider_cache.setdefault(loop, {})
        cached = loop_cache.get(cache_key)
        if cached is not None:
            return cached
        created = create_embedding_provider(
            provider=provider_name,
            model=model,
            dimensions=dimensions,
            cache_namespace="graph",
            api_key=api_key,
            max_cache_size=2000,
        )
        loop_cache[cache_key] = created
        return created


def _configured_provider_cache_entry(
    *,
    provider: EmbeddingProviderName,
    model: str,
    dimensions: int,
    cache_identity: str,
) -> tuple[asyncio.AbstractEventLoop, _ConfiguredProviderCacheKey] | None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None
    identity_fingerprint = hashlib.sha256(cache_identity.encode()).hexdigest()
    return loop, (provider, model, dimensions, identity_fingerprint)


def _configured_graph_embedding_model(provider: str) -> str:
    from sibyl_core.config import settings

    model = os.getenv("SIBYL_GRAPH_EMBEDDING_MODEL", "").strip()
    if model:
        return model
    configured = settings.graph_embedding_model.strip()
    if provider == "gemini" and configured == _OPENAI_GRAPH_EMBEDDING_MODEL:
        return "gemini-embedding-2"
    if provider == "bedrock" and configured == _OPENAI_GRAPH_EMBEDDING_MODEL:
        from sibyl_core.ai.bedrock import DEFAULT_BEDROCK_EMBEDDING_MODEL

        return DEFAULT_BEDROCK_EMBEDDING_MODEL
    if provider == "local" and configured == _OPENAI_GRAPH_EMBEDDING_MODEL:
        return DEFAULT_LOCAL_EMBEDDING_MODEL
    return configured


def _configured_graph_embedding_dimensions(provider: str, model: str) -> int:
    from sibyl_core.config import settings

    dimensions_raw = os.getenv("SIBYL_GRAPH_EMBEDDING_DIMENSIONS", "").strip()
    if dimensions_raw:
        return int(dimensions_raw)
    if provider == "local":
        local_dimensions = local_embedding_dimensions(model)
        if (
            local_dimensions is not None
            and settings.graph_embedding_dimensions == _OPENAI_GRAPH_EMBEDDING_DIMENSIONS
        ):
            return local_dimensions
    return settings.graph_embedding_dimensions


def local_embedding_dimensions(model: str) -> int | None:
    return _LOCAL_EMBEDDING_MODEL_DIMENSIONS.get(model.strip().lower())


def sentence_transformers_available() -> bool:
    try:
        return importlib.util.find_spec("sentence_transformers") is not None
    except (ImportError, ValueError):
        return False


def _sentence_transformer_dimensions(client: Any) -> int | None:
    for method_name in (
        "get_embedding_dimension",
        "get_sentence_embedding_dimension",
    ):
        get_dimensions = getattr(client, method_name, None)
        if not callable(get_dimensions):
            continue
        dimensions = get_dimensions()
        if isinstance(dimensions, bool) or dimensions is None:
            continue
        return int(dimensions)
    return None


def _coerce_embedding_matrix(
    value: Any,
    *,
    expected_count: int,
    dimensions: int,
) -> list[list[float]]:
    raw = value.tolist() if hasattr(value, "tolist") else value
    rows = [raw] if expected_count == 1 and _is_numeric_vector(raw) else list(raw)
    if len(rows) != expected_count:
        raise ValueError(
            f"local embedding provider returned {len(rows)} vectors for {expected_count} texts"
        )
    return [_coerce_embedding_vector(row, dimensions=dimensions) for row in rows]


def _is_numeric_vector(value: Any) -> bool:
    if isinstance(value, str | bytes):
        return False
    try:
        values = list(value)
    except TypeError:
        return False
    return all(isinstance(item, int | float) and not isinstance(item, bool) for item in values)


def _coerce_embedding_vector(value: Any, *, dimensions: int) -> list[float]:
    try:
        vector = list(value)
    except TypeError as exc:
        raise ValueError("local embedding provider returned a non-vector result") from exc
    if len(vector) != dimensions:
        raise ValueError(
            f"local embedding provider returned {len(vector)} dimensions, expected {dimensions}"
        )
    if any(not isinstance(item, int | float) or isinstance(item, bool) for item in vector):
        raise ValueError("local embedding provider returned non-numeric vector values")
    return [float(item) for item in vector]


def _prepare_openai_embedding_text(text: str, *, model: str) -> tuple[str, int]:
    cleaned = text.strip()
    if not cleaned:
        return _OPENAI_EMBEDDING_EMPTY_TEXT, 1

    encoding = _openai_embedding_encoding(model)
    if encoding is None:
        prepared = _truncate_openai_embedding_text_chars(cleaned)
        return prepared, _estimate_openai_token_count(prepared)

    tokens = _encode_openai_embedding_text(encoding, cleaned)
    if len(tokens) <= _OPENAI_EMBEDDING_INPUT_MAX_TOKENS:
        return cleaned, len(tokens)

    marker_tokens = _encode_openai_embedding_text(
        encoding,
        _OPENAI_EMBEDDING_TRUNCATION_MARKER,
    )
    budget = max(_OPENAI_EMBEDDING_INPUT_MAX_TOKENS - len(marker_tokens), 1)
    head_count = max(1, budget * 3 // 4)
    tail_count = max(1, budget - head_count)
    truncated_tokens = [
        *tokens[:head_count],
        *marker_tokens,
        *tokens[-tail_count:],
    ]
    return encoding.decode(truncated_tokens), len(truncated_tokens)


@lru_cache(maxsize=16)
def _openai_embedding_encoding(model: str) -> Any | None:
    try:
        import tiktoken
    except ImportError:
        return None

    try:
        return tiktoken.encoding_for_model(model)
    except KeyError:
        return tiktoken.get_encoding("cl100k_base")


def _encode_openai_embedding_text(encoding: Any, text: str) -> list[int]:
    return list(encoding.encode(text, disallowed_special=()))


def _truncate_openai_embedding_text_chars(text: str) -> str:
    if len(text) <= _OPENAI_EMBEDDING_FALLBACK_MAX_CHARS:
        return text
    marker = _OPENAI_EMBEDDING_TRUNCATION_MARKER
    budget = max(_OPENAI_EMBEDDING_FALLBACK_MAX_CHARS - len(marker), 1)
    head_chars = max(1, budget * 3 // 4)
    tail_chars = max(1, budget - head_chars)
    return f"{text[:head_chars].rstrip()}{marker}{text[-tail_chars:].lstrip()}"


def _estimate_openai_token_count(text: str) -> int:
    return max(math.ceil(len(text) / 4), 1)


def _openai_embedding_batches(
    texts: Sequence[str],
    token_counts: Sequence[int],
) -> list[list[str]]:
    batches: list[list[str]] = []
    current: list[str] = []
    current_tokens = 0
    for text, token_count in zip(texts, token_counts, strict=True):
        next_count = max(token_count, 1)
        if current and (
            current_tokens + next_count > _OPENAI_EMBEDDING_REQUEST_MAX_TOKENS
            or len(current) >= _OPENAI_EMBEDDING_REQUEST_MAX_ITEMS
        ):
            batches.append(current)
            current = []
            current_tokens = 0
        current.append(text)
        current_tokens += next_count
    if current:
        batches.append(current)
    return batches


def embedding_cache_key(
    metadata: EmbeddingMetadata,
    text: str,
    *,
    input_kind: EmbeddingInputKind,
) -> str:
    # The namespace labels the provider, never the vector: two providers in
    # one space share their cache (`_embedding_cache_state`), so it is no part
    # of the key.
    kind_bucket = input_kind if metadata.input_kind_sensitive else "shared"
    payload = "\x1f".join((embedding_space_key(metadata), kind_bucket, text.strip()))
    return hashlib.sha256(payload.encode()).hexdigest()


def entity_embedding_text(entity: Entity) -> str:
    parts = [
        entity.entity_type.value,
        entity.name,
        entity.description,
        entity.content,
        str(entity.metadata.get("summary") or ""),
    ]
    return "\n".join(part for part in parts if part)


def relationship_embedding_text(relationship: Relationship) -> str:
    fact = relationship.metadata.get("fact")
    if isinstance(fact, str) and fact.strip():
        return fact.strip()
    return (
        f"{relationship.source_id} "
        f"{relationship.relationship_type.value.lower()} "
        f"{relationship.target_id}"
    )


def _deterministic_vector(
    text: str,
    *,
    input_kind: EmbeddingInputKind,
    metadata: EmbeddingMetadata,
) -> list[float]:
    seed = (
        f"{metadata.cache_namespace}:{metadata.provider}:{metadata.model}:"
        f"{metadata.text_version}:{input_kind}:{text}"
    )
    values: list[float] = []
    for index in range(metadata.dimensions):
        digest = hashlib.sha256(f"{seed}:{index}".encode()).digest()
        unit = int.from_bytes(digest[:8], "big") / ((1 << 64) - 1)
        values.append((unit * 2.0) - 1.0)
    if not metadata.normalize:
        return [round(value, 8) for value in values]
    norm = math.sqrt(sum(value * value for value in values))
    if norm == 0:
        return [0.0 for _ in values]
    return [round(value / norm, 8) for value in values]


def _increment_stat(
    stats: dict[str, int] | None,
    key: str,
    amount: int = 1,
) -> None:
    if stats is not None:
        stats[key] = stats.get(key, 0) + amount


def _set_future_exception(
    future: asyncio.Future[list[float]],
    exc: BaseException,
) -> None:
    if future.done():
        return
    future.set_exception(exc)
    with suppress(BaseException):
        future.exception()


__all__ = [
    "OPENAI_GRAPH_EMBEDDING_DIMENSIONS",
    "OPENAI_GRAPH_EMBEDDING_MODEL",
    "CachedEmbeddingProvider",
    "DeterministicEmbeddingProvider",
    "EmbeddingInputKind",
    "EmbeddingMetadata",
    "EmbeddingProvider",
    "EmbeddingProviderName",
    "GeminiEmbeddingProvider",
    "LocalSentenceTransformerEmbeddingProvider",
    "OpenAIEmbeddingProvider",
    "capture_embedding_usage",
    "configured_embedding_provider",
    "create_embedding_provider",
    "embedding_cache_key",
    "embedding_usage_delta",
    "embedding_usage_snapshot",
    "entity_embedding_text",
    "local_embedding_dimensions",
    "relationship_embedding_text",
    "sentence_transformers_available",
]
