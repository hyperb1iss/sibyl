from __future__ import annotations

import ast
import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

import sibyl_core.embeddings.providers as embedding_providers
import sibyl_core.retrieval.hybrid as hybrid_module
import sibyl_core.retrieval.query_ranking as query_ranking_module
import sibyl_core.retrieval.search as search_module
from sibyl_core.auth.memory_policy import memory_scope_policy_key
from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema
from sibyl_core.embeddings.providers import (
    CachedEmbeddingProvider,
    DeterministicEmbeddingProvider,
    EmbeddingMetadata,
    OpenAIEmbeddingProvider,
    capture_embedding_usage,
    configured_embedding_provider,
    create_embedding_provider,
    embedding_usage_delta,
    embedding_usage_snapshot,
)
from sibyl_core.memory_pipeline.capture import MemoryCaptureRequest, MemoryCaptureService
from sibyl_core.memory_pipeline.retrieval import CandidateSourceResult
from sibyl_core.models.context import ContextFacet
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.retrieval import _search_candidates as candidate_module
from sibyl_core.retrieval import _search_database as database_module
from sibyl_core.retrieval import _search_expansion as expansion_module
from sibyl_core.retrieval import _search_fusion as fusion_module
from sibyl_core.retrieval import _search_plan as plan_module
from sibyl_core.retrieval import _search_sources as source_module
from sibyl_core.retrieval.candidates import (
    CandidateKind,
    CandidateScope,
    RetrievalCandidate,
    VectorCandidateFetch,
)
from sibyl_core.retrieval.search import (
    DEFAULT_FILTER_SELECTIVITY_THRESHOLD,
    MAX_RETRIEVAL_LIMIT,
    MIN_CANDIDATES_PER_SIGNAL,
    CandidateLimits,
    FusionBackend,
    RetrievalSignal,
    build_context_retrieval_plan,
    coerce_fusion_backend,
    fusion_backend_from_env,
    seed_candidates_per_signal,
)
from sibyl_core.services import content_client
from sibyl_core.services.content_raw_persistence import remember_raw_memory
from sibyl_core.services.graph import (
    EntityManager,
    RelationshipManager,
    SurrealGraphClient,
    prepare_graph_schema,
)
from sibyl_core.services.graph_runtime import GraphRuntime
from sibyl_core.services.surreal_content import MemoryScope, RawMemory, RawMemoryRecallResult


class _FakeSentenceTransformer:
    def __init__(self, *, dimensions: int = 3) -> None:
        self.dimensions = dimensions
        self.dimension_requests: list[str] = []
        self.requests: list[tuple[list[str], dict[str, object]]] = []

    def get_embedding_dimension(self) -> int:
        self.dimension_requests.append("current")
        return self.dimensions

    def get_sentence_embedding_dimension(self) -> int:
        self.dimension_requests.append("legacy")
        return self.dimensions

    def encode(self, texts: list[str], **kwargs: object) -> list[list[float]]:
        self.requests.append((list(texts), dict(kwargs)))
        return [
            [float(index + 1), 0.0, 0.0][: self.dimensions] for index, _text in enumerate(texts)
        ]


@pytest.mark.asyncio
async def test_openai_embedding_provider_records_response_usage() -> None:
    class Embeddings:
        async def create(self, **kwargs: object) -> SimpleNamespace:
            inputs = kwargs["input"]
            assert isinstance(inputs, list)
            return SimpleNamespace(
                data=[SimpleNamespace(embedding=[0.1, 0.2]) for _ in inputs],
                usage=SimpleNamespace(prompt_tokens=7, total_tokens=7, cost=0.0001),
            )

    metadata = EmbeddingMetadata(
        provider="openai",
        model="text-embedding-test",
        dimensions=2,
        cache_namespace="usage-test",
        tokenizer_estimate_method="test",
    )
    provider = CachedEmbeddingProvider(
        OpenAIEmbeddingProvider(
            metadata=metadata,
            client=SimpleNamespace(embeddings=Embeddings()),
        )
    )
    before = embedding_usage_snapshot(provider)
    with capture_embedding_usage(provider) as captured:
        assert await provider.embed_texts(["alpha", "beta"]) == [[0.1, 0.2], [0.1, 0.2]]

    expected_usage = {
        "provider": "openai",
        "model": "text-embedding-test",
        "requests": 1,
        "inputs": 2,
        "prompt_tokens": 7,
        "total_tokens": 7,
        "cost_reported_requests": 1,
        "cost_usd": 0.0001,
    }
    assert captured == expected_usage
    assert embedding_usage_delta(before, embedding_usage_snapshot(provider)) == expected_usage


@pytest.mark.asyncio
async def test_openai_embedding_usage_restores_provenance_into_empty_capture() -> None:
    class Embeddings:
        async def create(self, **kwargs: object) -> SimpleNamespace:
            inputs = kwargs["input"]
            assert isinstance(inputs, list)
            return SimpleNamespace(
                data=[SimpleNamespace(embedding=[0.1, 0.2]) for _ in inputs],
                usage=SimpleNamespace(prompt_tokens=7, total_tokens=7),
            )

    metadata = EmbeddingMetadata(
        provider="openai",
        model="text-embedding-3-small",
        dimensions=2,
        cache_namespace="usage-test",
        tokenizer_estimate_method="test",
    )
    provider = OpenAIEmbeddingProvider(
        metadata=metadata,
        client=SimpleNamespace(embeddings=Embeddings()),
    )

    with capture_embedding_usage(None) as captured:
        await provider.embed_texts(["alpha", "beta"])

    assert captured["provider"] == "openai"
    assert captured["model"] == "text-embedding-3-small"
    assert captured["requests"] == 1
    assert captured["prompt_tokens"] == 7


@pytest.mark.parametrize(
    ("usage_override", "message"),
    [
        ({"prompt_tokens": 7.5}, "prompt_tokens"),
        ({"prompt_tokens": -1}, "prompt_tokens"),
        ({"total_tokens": 8}, "inconsistent"),
        ({"prompt_tokens": 0, "total_tokens": 0}, "inconsistent"),
        ({"cost": True}, "cost"),
        ({"cost": "invalid"}, "cost"),
        ({"cost": float("nan")}, "cost"),
        ({"cost": -0.001}, "cost"),
    ],
)
@pytest.mark.asyncio
async def test_openai_embedding_provider_rejects_malformed_usage(
    usage_override: dict[str, object],
    message: str,
) -> None:
    class Embeddings:
        async def create(self, **kwargs: object) -> SimpleNamespace:
            inputs = kwargs["input"]
            assert isinstance(inputs, list)
            usage = {"prompt_tokens": 7, "total_tokens": 7, **usage_override}
            return SimpleNamespace(
                data=[SimpleNamespace(embedding=[0.1, 0.2]) for _ in inputs],
                usage=SimpleNamespace(**usage),
            )

    provider = OpenAIEmbeddingProvider(
        metadata=EmbeddingMetadata(
            provider="openai",
            model="text-embedding-test",
            dimensions=2,
            cache_namespace="invalid-usage-test",
            tokenizer_estimate_method="test",
        ),
        client=SimpleNamespace(embeddings=Embeddings()),
    )

    with pytest.raises(RuntimeError, match=message):
        await provider.embed_texts(["alpha"])


def test_embedding_usage_marks_mixed_provenance() -> None:
    usage: dict[str, str | int | float] = {}
    common = {
        "input_count": 1,
        "prompt_tokens": 7,
        "total_tokens": 7,
        "cost": None,
    }

    embedding_providers._record_usage_totals(
        usage,
        provider="openai",
        model="text-embedding-3-small",
        **common,
    )
    embedding_providers._record_usage_totals(
        usage,
        provider="local",
        model="sentence-transformers/all-MiniLM-L6-v2",
        **common,
    )

    assert usage["provider"] == "mixed"
    assert usage["model"] == "mixed"
    assert usage["requests"] == 2
    assert usage["prompt_tokens"] == 14


@pytest.mark.asyncio
async def test_local_sentence_transformer_provider_embeds_with_metadata() -> None:
    client = _FakeSentenceTransformer(dimensions=3)
    provider = create_embedding_provider(
        provider="local",
        model="sentence-transformers/all-MiniLM-L6-v2",
        dimensions=3,
        cache_namespace="graph-local-test",
        client=client,
    )

    with capture_embedding_usage(provider) as usage:
        embeddings = await provider.embed_texts(["  alpha  ", ""], input_kind="query")

    assert provider.metadata.provider == "local"
    assert provider.metadata.cache_namespace == "graph-local-test"
    assert provider.metadata.tokenizer_estimate_method == "sentence-transformers"
    assert provider.metadata.input_kind_sensitive is False
    assert client.dimension_requests == ["current"]
    assert embeddings == [[1.0, 0.0, 0.0], [2.0, 0.0, 0.0]]
    assert client.requests == [
        (
            ["alpha", "[empty]"],
            {
                "normalize_embeddings": True,
                "convert_to_numpy": True,
                "show_progress_bar": False,
            },
        )
    ]
    assert usage == {
        "provider": "local",
        "model": "sentence-transformers/all-MiniLM-L6-v2",
        "requests": 1,
        "inputs": 2,
        "prompt_tokens": 0,
        "total_tokens": 0,
        "cost_reported_requests": 0,
        "cost_usd": 0.0,
    }


def test_local_sentence_transformer_dimensions_support_legacy_clients() -> None:
    client = SimpleNamespace(get_sentence_embedding_dimension=lambda: 3)

    assert embedding_providers._sentence_transformer_dimensions(client) == 3


def test_local_sentence_transformer_provider_rejects_dimension_mismatch() -> None:
    with pytest.raises(ValueError, match="produces 2 dimensions"):
        create_embedding_provider(
            provider="local",
            model="sentence-transformers/all-MiniLM-L6-v2",
            dimensions=3,
            cache_namespace="graph-local-test",
            client=_FakeSentenceTransformer(dimensions=2),
        )


def test_local_sentence_transformer_provider_requires_optional_dependency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(embedding_providers.importlib.util, "find_spec", lambda _name: None)

    with pytest.raises(RuntimeError, match="requires the optional"):
        create_embedding_provider(
            provider="local",
            model="sentence-transformers/all-MiniLM-L6-v2",
            dimensions=384,
            cache_namespace="graph-local-test",
        )


def test_configured_local_embedding_provider_uses_minilm_defaults(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SIBYL_MOCK_LLM", raising=False)
    monkeypatch.setenv("SIBYL_GRAPH_EMBEDDING_PROVIDER", "local")
    monkeypatch.delenv("SIBYL_GRAPH_EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("SIBYL_GRAPH_EMBEDDING_DIMENSIONS", raising=False)
    monkeypatch.setattr(embedding_providers.importlib.util, "find_spec", lambda _name: object())

    provider = configured_embedding_provider()

    assert provider is not None
    assert provider.metadata.provider == "local"
    assert provider.metadata.model == "sentence-transformers/all-MiniLM-L6-v2"
    assert provider.metadata.dimensions == 384
    assert provider.metadata.cache_namespace == "graph"


def test_configured_local_embedding_provider_uses_model_dimensions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SIBYL_MOCK_LLM", raising=False)
    monkeypatch.setenv("SIBYL_GRAPH_EMBEDDING_PROVIDER", "local")
    monkeypatch.setenv("SIBYL_GRAPH_EMBEDDING_MODEL", "BAAI/bge-m3")
    monkeypatch.delenv("SIBYL_GRAPH_EMBEDDING_DIMENSIONS", raising=False)
    monkeypatch.setattr(embedding_providers.importlib.util, "find_spec", lambda _name: object())

    provider = configured_embedding_provider()

    assert provider is not None
    assert provider.metadata.model == "BAAI/bge-m3"
    assert provider.metadata.dimensions == 1024


def test_configured_local_embedding_provider_disables_without_dependency(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SIBYL_MOCK_LLM", raising=False)
    monkeypatch.setenv("SIBYL_GRAPH_EMBEDDING_PROVIDER", "local")
    monkeypatch.delenv("SIBYL_GRAPH_EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("SIBYL_GRAPH_EMBEDDING_DIMENSIONS", raising=False)
    monkeypatch.setattr(embedding_providers.importlib.util, "find_spec", lambda _name: None)

    assert configured_embedding_provider() is None


def test_fusion_backend_defaults_to_python_rrf() -> None:
    assert coerce_fusion_backend(None) is FusionBackend.PYTHON_RRF
    assert coerce_fusion_backend("") is FusionBackend.PYTHON_RRF
    assert coerce_fusion_backend("invalid") is FusionBackend.PYTHON_RRF
    assert fusion_backend_from_env({}) is FusionBackend.PYTHON_RRF


def test_fusion_backend_accepts_surreal_rrf() -> None:
    assert coerce_fusion_backend("surreal_rrf") is FusionBackend.SURREAL_RRF
    assert coerce_fusion_backend("SURREAL_RRF") is FusionBackend.SURREAL_RRF
    assert fusion_backend_from_env({"SIBYL_FUSION_BACKEND": "surreal_rrf"}) is (
        FusionBackend.SURREAL_RRF
    )


def test_search_exposes_only_the_intentional_retrieval_contract() -> None:
    assert set(search_module.__all__) == {
        "DEFAULT_CANDIDATES_PER_SIGNAL",
        "DEFAULT_FILTER_SELECTIVITY_THRESHOLD",
        "MAX_RETRIEVAL_LIMIT",
        "MIN_CANDIDATES_PER_SIGNAL",
        "RAW_LEXICAL_LIMIT_DIVISOR",
        "CandidateLimits",
        "FusionBackend",
        "RetrievalPlan",
        "RetrievalSignal",
        "RetrievalWeights",
        "ScopeSpec",
        "SearchFilter",
        "build_context_retrieval_plan",
        "coerce_fusion_backend",
        "context_search",
        "fusion_backend_from_env",
        "seed_candidates_per_signal",
    }


def test_private_search_stage_dependencies_are_acyclic() -> None:
    retrieval_dir = Path(search_module.__file__).parent
    stage_paths = sorted(retrieval_dir.glob("_search_*.py"))
    stage_names = {path.stem for path in stage_paths}
    dependencies: dict[str, set[str]] = {name: set() for name in stage_names}

    for path in stage_paths:
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for imported in node.names:
                    assert imported.name != "sibyl_core.retrieval.search"
                    if imported.name.startswith("sibyl_core.retrieval._search_"):
                        dependencies[path.stem].add(imported.name.rsplit(".", 1)[-1])
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert module != "sibyl_core.retrieval.search"
                if module.startswith("sibyl_core.retrieval._search_"):
                    dependencies[path.stem].add(module.rsplit(".", 1)[-1])
                if module == "sibyl_core.retrieval":
                    dependencies[path.stem].update(
                        imported.name for imported in node.names if imported.name in stage_names
                    )

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(stage: str) -> None:
        assert stage not in visiting, f"private retrieval import cycle at {stage}"
        if stage in visited:
            return
        visiting.add(stage)
        for dependency in dependencies[stage]:
            visit(dependency)
        visiting.remove(stage)
        visited.add(stage)

    for stage in sorted(stage_names):
        visit(stage)


@pytest.mark.asyncio
async def test_read_only_graph_runtime_disables_schema_preparation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Runtime:
        client = object()

    calls: list[tuple[str, bool]] = []

    async def fake_runtime(organization_id: str, *, ensure_schema: bool) -> Runtime:
        calls.append((organization_id, ensure_schema))
        return Runtime()

    monkeypatch.setattr(database_module, "get_surreal_graph_runtime", fake_runtime)

    runtime = await database_module._get_read_only_graph_runtime("org-123")

    assert isinstance(runtime, Runtime)
    assert calls == [("org-123", False)]


@pytest.mark.asyncio
async def test_read_only_graph_runtime_does_not_reinterpret_runtime_type_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_runtime(_organization_id: str, *, ensure_schema: bool) -> object:
        assert ensure_schema is False
        raise TypeError("runtime exploded")

    monkeypatch.setattr(database_module, "get_surreal_graph_runtime", fake_runtime)

    with pytest.raises(TypeError, match="runtime exploded"):
        await database_module._get_read_only_graph_runtime("org-123")


def test_build_context_retrieval_plan_records_scopes_and_weights() -> None:
    plan = build_context_retrieval_plan(
        query="ship native retrieval",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK, ContextFacet.RECENT_MEMORY],
        facet_types={
            ContextFacet.ACTIVE_WORK: ["task", "epic", "project"],
            ContextFacet.RECENT_MEMORY: ["session", "episode", "note"],
        },
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
        agent_id="nova",
        limit=24,
    )

    assert plan.organization_id == "org-123"
    assert plan.facets == (ContextFacet.ACTIVE_WORK, ContextFacet.RECENT_MEMORY)
    assert plan.facet_types[ContextFacet.ACTIVE_WORK] == ("task", "epic", "project")
    assert [scope.memory_scope for scope in plan.scopes] == [
        MemoryScope.PRIVATE,
        MemoryScope.PROJECT,
        MemoryScope.PRIVATE,
    ]
    assert [scope.policy_reason for scope in plan.scopes] == [
        "private_principal_bound",
        "project_access_verified",
        "agent_diary_private_read_allowed",
    ]
    assert plan.denied_scopes == ()
    assert plan.weights.rrf_k == 60
    assert plan.weights.active_task_state_boost == 1.3
    assert plan.weights.project_match_boost == 1.2
    assert plan.weights.direct_raw_source_boost == 1.4
    assert plan.weights.graph_expansion_only_boost == 0.45
    assert plan.weights.graph_native_signal_boost_cap == 1.2
    assert plan.weights.freshness_boost_cap == 1.5
    assert plan.filter_selectivity_threshold == DEFAULT_FILTER_SELECTIVITY_THRESHOLD
    assert RetrievalSignal.RAW_LEXICAL in plan.signals
    assert RetrievalSignal.GRAPH_EXPANSION in plan.signals
    assert plan.filter_selectivity == 1.0


def _plan_lane_limits(limit: int) -> dict[str, int]:
    plan = build_context_retrieval_plan(
        query="seed budget",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["session", "episode", "note"]},
        principal_id="user-123",
        project=None,
        accessible_projects=None,
        limit=limit,
    )
    return asdict(plan.candidate_limits)


def _flat_cap_lane_limits(limit: int) -> dict[str, int]:
    """The flat-cap rule, restated so the derived rule cannot silently move it.

    A literal copy rather than a call into the module: the point of the range
    below is that the configuration Sibyl ships today survives the derivation,
    and a check that reuses the derivation cannot show that.
    """
    per_signal = max(2, min(8, limit))
    return {
        "raw_lexical": max(1, min(8, limit // 4 or 1)),
        "node_fulltext": per_signal,
        "episode_fulltext": per_signal,
        "edge_fulltext": per_signal,
        "node_vector": per_signal,
        "edge_vector": per_signal,
        "graph_expansion": per_signal,
        "exact_key": per_signal,
    }


@pytest.mark.parametrize("limit", range(1, 9))
def test_seed_budget_keeps_narrow_limits_identical_to_the_flat_cap(limit: int) -> None:
    assert _plan_lane_limits(limit) == _flat_cap_lane_limits(limit)


@pytest.mark.parametrize(("limit", "per_signal", "raw_lexical"), [(24, 24, 6), (28, 28, 7)])
def test_seed_budget_widens_lanes_at_slice_scale_limits(
    limit: int,
    per_signal: int,
    raw_lexical: int,
) -> None:
    lane_limits = _plan_lane_limits(limit)

    assert lane_limits == {
        "raw_lexical": raw_lexical,
        "node_fulltext": per_signal,
        "episode_fulltext": per_signal,
        "edge_fulltext": per_signal,
        "node_vector": per_signal,
        "edge_vector": per_signal,
        "graph_expansion": per_signal,
        "exact_key": per_signal,
    }
    assert lane_limits["node_fulltext"] > _flat_cap_lane_limits(limit)["node_fulltext"]


def test_seed_budget_stops_at_the_deepest_read_context_search_accepts() -> None:
    assert seed_candidates_per_signal(MAX_RETRIEVAL_LIMIT) == MAX_RETRIEVAL_LIMIT
    assert seed_candidates_per_signal(MAX_RETRIEVAL_LIMIT * 4) == MAX_RETRIEVAL_LIMIT
    assert _plan_lane_limits(MAX_RETRIEVAL_LIMIT * 4)["node_fulltext"] == MAX_RETRIEVAL_LIMIT


def test_seed_budget_floors_every_lane_at_a_rankable_pair() -> None:
    assert seed_candidates_per_signal(0) == MIN_CANDIDATES_PER_SIGNAL
    assert seed_candidates_per_signal(1) == MIN_CANDIDATES_PER_SIGNAL
    assert _plan_lane_limits(1)["node_fulltext"] == MIN_CANDIDATES_PER_SIGNAL


def test_seed_budget_rises_monotonically_with_the_requested_limit() -> None:
    widths = [seed_candidates_per_signal(limit) for limit in range(1, MAX_RETRIEVAL_LIMIT + 1)]

    assert widths == sorted(widths)
    assert widths[-1] > widths[0]


def test_query_time_limits_narrow_lanes_but_never_widen_them() -> None:
    limits = CandidateLimits(
        raw_lexical=7,
        node_fulltext=28,
        episode_fulltext=28,
        edge_fulltext=28,
        node_vector=28,
        edge_vector=28,
        graph_expansion=28,
    )

    narrowed = plan_module._candidate_limits_for_limit(limits, 4)
    widened = plan_module._candidate_limits_for_limit(limits, MAX_RETRIEVAL_LIMIT * 2)

    assert narrowed.node_fulltext == 4
    assert narrowed.raw_lexical == 4
    assert widened == limits
    # A plan built at the narrowest layer stays narrow however deep the pack
    # composer's own search limit runs.
    narrow_plan = CandidateLimits(**_flat_cap_lane_limits(8))
    assert plan_module._candidate_limits_for_limit(narrow_plan, 50) == narrow_plan


def test_search_filter_for_plan_carries_requested_entity_types() -> None:
    plan = build_context_retrieval_plan(
        query="task context",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
        limit=6,
    )

    search_filter = plan_module._search_filter_for_plan(
        plan,
        requested_types={"task", "epic"},
    )

    assert search_filter.node_types == ("epic", "task")
    assert search_filter.project_ids == ("project_123",)


def test_build_context_retrieval_plan_denies_unverified_project_scope() -> None:
    plan = build_context_retrieval_plan(
        query="private only",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["session", "episode", "note"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_other"},
        limit=6,
    )

    assert [scope.memory_scope for scope in plan.scopes] == [MemoryScope.PRIVATE]
    assert len(plan.denied_scopes) == 1
    assert plan.denied_scopes[0].memory_scope is MemoryScope.PROJECT
    assert plan.denied_scopes[0].scope_key == "project_123"
    assert plan.denied_scopes[0].reason == "unverified_membership"
    assert plan_module._search_filter_for_plan(plan).project_ids == ()
    assert not candidate_module._candidate_allowed(
        RetrievalCandidate(
            id="task-1",
            type="task",
            name="Denied project task",
            content="Project task should not render.",
            score=1.0,
            source=None,
            metadata={},
            project_id="project_123",
        ),
        plan=plan,
        requested_types=set(),
        facet=None,
    )


def test_memory_scope_policy_key_uses_unit_separator_format() -> None:
    assert memory_scope_policy_key(MemoryScope.PRIVATE, "user-123") == "private\x1fuser-123"
    assert memory_scope_policy_key("project", " project_123 ") == "project\x1fproject_123"
    assert memory_scope_policy_key(MemoryScope.PRIVATE, None) == "private\x1f"


def _scoped_plan(allowed_memory_scope_keys: set[str] | None) -> search_module.RetrievalPlan:
    return build_context_retrieval_plan(
        query="api key scoped retrieval",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["session", "episode", "note"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
        agent_id="nova",
        limit=12,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
    )


def test_build_context_retrieval_plan_skips_scope_filter_when_unset() -> None:
    plan = _scoped_plan(None)

    assert [scope.memory_scope for scope in plan.scopes] == [
        MemoryScope.PRIVATE,
        MemoryScope.PROJECT,
        MemoryScope.PRIVATE,
    ]
    assert not [d for d in plan.denied_scopes if d.reason == "api_key_scope_excluded"]


def test_build_context_retrieval_plan_keeps_scopes_within_api_key_grants() -> None:
    plan = _scoped_plan(
        {
            memory_scope_policy_key(MemoryScope.PRIVATE, "user-123"),
            memory_scope_policy_key(MemoryScope.PROJECT, "project_123"),
        }
    )

    assert [scope.memory_scope for scope in plan.scopes] == [
        MemoryScope.PRIVATE,
        MemoryScope.PROJECT,
        MemoryScope.PRIVATE,
    ]
    assert not [d for d in plan.denied_scopes if d.reason == "api_key_scope_excluded"]


def test_build_context_retrieval_plan_excludes_scopes_outside_api_key_grants() -> None:
    plan = _scoped_plan({memory_scope_policy_key(MemoryScope.PRIVATE, "user-123")})

    assert [scope.memory_scope for scope in plan.scopes] == [
        MemoryScope.PRIVATE,
        MemoryScope.PRIVATE,
    ]
    excluded = [d for d in plan.denied_scopes if d.reason == "api_key_scope_excluded"]
    assert [d.memory_scope for d in excluded] == [MemoryScope.PROJECT]
    assert excluded[0].scope_key == "project_123"
    assert plan_module._search_filter_for_plan(plan).project_ids == ()


def test_build_context_retrieval_plan_excludes_all_scopes_when_no_grant_matches() -> None:
    plan = _scoped_plan({memory_scope_policy_key(MemoryScope.PROJECT, "project_other")})

    assert plan.scopes == ()
    assert {d.reason for d in plan.denied_scopes} == {"api_key_scope_excluded"}


def test_build_context_retrieval_plan_trims_accessible_projects_to_api_key_grants() -> None:
    plan = build_context_retrieval_plan(
        query="unscoped pack",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task", "epic", "project"]},
        principal_id="user-123",
        project=None,
        accessible_projects={"project_123", "project_456"},
        allowed_memory_scope_keys={memory_scope_policy_key(MemoryScope.PRIVATE, "user-123")},
    )

    assert plan.accessible_projects == frozenset()
    assert plan_module._authorized_project_ids(plan) == ()


def test_build_context_retrieval_plan_keeps_granted_accessible_projects() -> None:
    plan = build_context_retrieval_plan(
        query="unscoped pack",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task", "epic", "project"]},
        principal_id="user-123",
        project=None,
        accessible_projects={"project_123", "project_456"},
        allowed_memory_scope_keys={
            memory_scope_policy_key(MemoryScope.PRIVATE, "user-123"),
            memory_scope_policy_key(MemoryScope.PROJECT, "project_123"),
        },
    )

    assert plan.accessible_projects == frozenset({"project_123"})
    assert plan_module._authorized_project_ids(plan) == ("project_123",)
    assert [
        (scope.memory_scope, scope.scope_key)
        for scope in plan.scopes
        if scope.memory_scope is MemoryScope.PROJECT
    ] == [(MemoryScope.PROJECT, "project_123")]


def test_build_context_retrieval_plan_adds_granted_unscoped_project_scope() -> None:
    plan = build_context_retrieval_plan(
        query="unscoped pack",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["raw_memory", "episode", "note"]},
        principal_id="user-123",
        project=None,
        accessible_projects={"project_123", "project_456"},
        allowed_memory_scope_keys={memory_scope_policy_key(MemoryScope.PROJECT, "project_123")},
    )

    assert [
        (scope.memory_scope, scope.scope_key)
        for scope in plan.scopes
        if scope.memory_scope is MemoryScope.PROJECT
    ] == [(MemoryScope.PROJECT, "project_123")]
    assert MemoryScope.PRIVATE not in [scope.memory_scope for scope in plan.scopes]
    excluded = [d for d in plan.denied_scopes if d.reason == "api_key_scope_excluded"]
    assert {(d.memory_scope, d.scope_key) for d in excluded} == {
        (MemoryScope.PRIVATE, None),
        (MemoryScope.PROJECT, "project_456"),
    }


def test_build_context_retrieval_plan_keeps_all_accessible_projects_when_unscoped() -> None:
    plan = build_context_retrieval_plan(
        query="unscoped pack",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task", "epic", "project"]},
        principal_id="user-123",
        project=None,
        accessible_projects={"project_123", "project_456"},
        allowed_memory_scope_keys=None,
    )

    assert plan.accessible_projects == frozenset({"project_123", "project_456"})


def test_retrieval_candidate_contract_metadata_preserves_scope_and_signals() -> None:
    candidate = RetrievalCandidate(
        id="task-123",
        type="task",
        name="Scoped task",
        content="Task content",
        score=1.0,
        source="task-123",
        metadata={"entity_type": "task"},
        kind=CandidateKind.NODE,
        retrieval_signals=(RetrievalSignal.NODE_VECTOR.value,),
        scope=CandidateScope(
            organization_id="org-123",
            project_id="project-123",
            memory_scope="project",
            scope_key="project-123",
            principal_id="user-123",
            visibility="project",
            policy_reason="project_access_verified",
        ),
    )

    metadata = candidate.contract_metadata()

    assert metadata["candidate_kind"] == "node"
    assert metadata["retrieval_signals"] == ["node_vector"]
    assert metadata["candidate_organization_id"] == "org-123"
    assert metadata["candidate_project_id"] == "project-123"
    assert metadata["candidate_memory_scope"] == "project"
    assert metadata["candidate_policy_reason"] == "project_access_verified"


def test_build_context_retrieval_plan_includes_project_less_agent_diary_scope() -> None:
    """An unscoped agent pack must query the project-less diary scope too.

    Agent diaries default to the project-less private scope (that is how
    /memory/raw stores them and how /memory/raw/recall finds them). Scoping
    the diary read to accessible projects only hid project-less diaries from
    context packs whenever the principal had any accessible project.
    """

    plan = build_context_retrieval_plan(
        query="unscoped agent diary",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["session", "episode", "note"]},
        principal_id="user-123",
        project=None,
        accessible_projects={"project_123", "project_456"},
        agent_id="nova",
    )

    diary_scopes = [
        scope
        for scope in plan.scopes
        if scope.memory_scope is MemoryScope.PRIVATE and scope.agent_id == "nova"
    ]
    assert {scope.project_id for scope in diary_scopes} == {None, "project_123", "project_456"}


def test_candidate_from_raw_memory_uses_top_level_project_id_when_metadata_missing() -> None:
    candidate = candidate_module._candidate_from_raw_memory(
        RawMemory(
            id="raw-1",
            organization_id="org-123",
            source_id="agent-diary",
            principal_id="user-123",
            project_id="project_999",
            title="Diary memory",
            raw_content="secret",
            memory_scope=MemoryScope.PRIVATE,
            metadata={"agent_id": "nova"},
        ),
        scope=search_module.ScopeSpec(
            memory_scope=MemoryScope.PRIVATE,
            principal_id="user-123",
            scope_key=None,
            policy_reason="agent_diary_private_read_allowed",
        ),
    )

    assert candidate.project_id == "project_999"


def test_candidate_allowed_denies_private_candidate_without_private_grant() -> None:
    plan = build_context_retrieval_plan(
        query="private memory",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["episode", "note"]},
        principal_id="bob",
        project="project_123",
        accessible_projects={"project_123"},
        allowed_memory_scope_keys={memory_scope_policy_key(MemoryScope.PROJECT, "project_123")},
    )

    assert MemoryScope.PRIVATE not in [scope.memory_scope for scope in plan.scopes]
    assert not candidate_module._candidate_allowed(
        RetrievalCandidate(
            id="entity-1",
            type="note",
            name="Bob private reflection promoted into project",
            content="secret",
            score=1.0,
            source=None,
            metadata={"memory_scope": "private", "scope_key": "bob", "principal_id": "bob"},
            project_id="project_123",
        ),
        plan=plan,
        requested_types=set(),
        facet=None,
    )


def test_candidate_allowed_allows_private_candidate_with_private_grant() -> None:
    plan = build_context_retrieval_plan(
        query="private memory",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["episode", "note"]},
        principal_id="bob",
        project="project_123",
        accessible_projects={"project_123"},
        allowed_memory_scope_keys={
            memory_scope_policy_key(MemoryScope.PRIVATE, "bob"),
            memory_scope_policy_key(MemoryScope.PROJECT, "project_123"),
        },
    )

    assert candidate_module._candidate_allowed(
        RetrievalCandidate(
            id="entity-2",
            type="note",
            name="Bob private reflection promoted into project",
            content="secret",
            score=1.0,
            source=None,
            metadata={"memory_scope": "private", "scope_key": "bob", "principal_id": "bob"},
            project_id="project_123",
        ),
        plan=plan,
        requested_types=set(),
        facet=None,
    )


def test_candidate_allowed_denies_private_scope_key_mismatch() -> None:
    plan = build_context_retrieval_plan(
        query="private memory",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["episode", "note"]},
        principal_id="bob",
        project=None,
        accessible_projects=None,
        agent_id=None,
    )

    assert not candidate_module._candidate_allowed(
        RetrievalCandidate(
            id="entity-1",
            type="note",
            name="Alice private reflection",
            content="secret",
            score=1.0,
            source=None,
            metadata={"memory_scope": "private", "scope_key": "alice"},
            project_id=None,
        ),
        plan=plan,
        requested_types=set(),
        facet=None,
    )


def test_candidate_allowed_allows_private_scope_key_match() -> None:
    plan = build_context_retrieval_plan(
        query="private memory",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["episode", "note"]},
        principal_id="bob",
        project=None,
        accessible_projects=None,
        agent_id=None,
    )

    assert candidate_module._candidate_allowed(
        RetrievalCandidate(
            id="entity-2",
            type="note",
            name="Bob private reflection",
            content="mine",
            score=1.0,
            source=None,
            metadata={"memory_scope": "private", "scope_key": "bob"},
            project_id=None,
        ),
        plan=plan,
        requested_types=set(),
        facet=None,
    )


async def _capture_private_note_metadata(principal_id: str, project_id: str) -> dict[str, object]:
    """Run a real capture and hand back the metadata the graph row would carry."""
    captured: dict[str, object] = {}

    async def remember_raw_memory(_request: MemoryCaptureRequest) -> dict[str, object]:
        return {"id": "raw_private_1"}

    async def create_graph_entity(
        _request: MemoryCaptureRequest,
        metadata: Mapping[str, object],
    ) -> dict[str, object]:
        captured.update(metadata)
        return {"id": "note_private_1"}

    await MemoryCaptureService(
        remember_raw_memory=remember_raw_memory,
        create_graph_entity=create_graph_entity,
    ).capture(
        MemoryCaptureRequest(
            title="Salary negotiation notes",
            content="Numbers I do not want my teammates reading.",
            entity_type="note",
            metadata={"capture_mode": "remember", "project_id": project_id},
            principal_id=principal_id,
        )
    )
    return captured


def _plan_for(principal_id: str, project_id: str) -> search_module.RetrievalPlan:
    return build_context_retrieval_plan(
        query="salary",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["episode", "note"]},
        principal_id=principal_id,
        project=project_id,
        accessible_projects={project_id},
    )


@pytest.mark.asyncio
async def test_captured_private_memory_is_hidden_from_project_co_member() -> None:
    """A private capture must not reach another principal who shares the project.

    Graph rows are filtered by group_id alone, and the project filter passes any
    co-member, so the scope stamped at capture time is the only thing standing
    between a private memory and the rest of the organization.
    """
    metadata = await _capture_private_note_metadata("user-alice", "project_123")

    candidate = candidate_module._candidate_from_node_record(
        {
            "uuid": "note_private_1",
            "name": "Salary negotiation notes",
            "group_id": "org-123",
            "project_id": "project_123",
            "attributes": metadata,
        },
        signal=RetrievalSignal.NODE_FULLTEXT,
        score=1.0,
    )

    assert not candidate_module._candidate_allowed(
        candidate,
        plan=_plan_for("user-bob", "project_123"),
        requested_types=set(),
        facet=None,
    )


@pytest.mark.asyncio
async def test_captured_private_memory_stays_visible_to_its_owner() -> None:
    metadata = await _capture_private_note_metadata("user-alice", "project_123")

    candidate = candidate_module._candidate_from_node_record(
        {
            "uuid": "note_private_1",
            "name": "Salary negotiation notes",
            "group_id": "org-123",
            "project_id": "project_123",
            "attributes": metadata,
        },
        signal=RetrievalSignal.NODE_FULLTEXT,
        score=1.0,
    )

    assert candidate_module._candidate_allowed(
        candidate,
        plan=_plan_for("user-alice", "project_123"),
        requested_types=set(),
        facet=None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("memory_scope", "scope_key", "owner_reads", "co_member_reads"),
    [
        ("private", None, True, False),
        ("project", "project_123", True, True),
        ("team", "team_1", False, False),
        ("organization", None, True, True),
        ("shared", "shared_1", False, False),
        ("public", None, False, False),
    ],
)
async def test_captured_scope_retrieval_matrix(
    memory_scope: str,
    scope_key: str | None,
    owner_reads: bool,
    co_member_reads: bool,
) -> None:
    """Pins which captured scopes graph retrieval can serve back.

    An organization row, which only the server writes, is read by everybody who
    reads its project. This plan names no team, so team denies. Shared and
    public reach the `scope_not_enabled` branch and are read by nobody, their
    own author included.

    Widening this matrix is a policy decision, not a retrieval tweak. Update
    these expectations deliberately rather than to make a failure go away.
    """
    captured: dict[str, object] = {}

    async def remember_raw_memory(_request: MemoryCaptureRequest) -> Mapping[str, object]:
        return {"id": "raw_1"}

    async def create_graph_entity(
        _request: MemoryCaptureRequest,
        metadata: Mapping[str, object],
    ) -> Mapping[str, object]:
        captured.update(metadata)
        return {"id": "entity_1"}

    await MemoryCaptureService(
        remember_raw_memory=remember_raw_memory,
        create_graph_entity=create_graph_entity,
    ).capture(
        MemoryCaptureRequest(
            title="Scoped capture",
            content="Body",
            entity_type="note",
            metadata={"project_id": "project_123"},
            memory_scope=memory_scope,
            scope_key=scope_key,
            principal_id="user-alice",
        )
    )

    def reads(principal_id: str) -> bool:
        candidate = candidate_module._candidate_from_node_record(
            {
                "uuid": "entity_1",
                "name": "Scoped capture",
                "group_id": "org-123",
                "project_id": "project_123",
                "attributes": captured,
            },
            signal=RetrievalSignal.NODE_FULLTEXT,
            score=1.0,
        )
        return candidate_module._candidate_allowed(
            candidate,
            plan=_plan_for(principal_id, "project_123"),
            requested_types=set(),
            facet=None,
        )

    assert reads("user-alice") is owner_reads
    assert reads("user-bob") is co_member_reads


async def _captured_episode_attributes(
    *,
    memory_scope: str,
    scope_key: str | None,
    project_id: str = "project_p",
    principal_id: str = "user-alice",
) -> dict[str, object]:
    """Run a real episode capture and hand back the attributes its entity row carries."""
    captured: dict[str, object] = {}

    async def remember_raw_memory(_request: MemoryCaptureRequest) -> Mapping[str, object]:
        return {"id": "raw_episode_1"}

    async def create_graph_entity(
        _request: MemoryCaptureRequest,
        metadata: Mapping[str, object],
    ) -> Mapping[str, object]:
        captured.update(metadata)
        return {"id": "episode-in-p"}

    await MemoryCaptureService(
        remember_raw_memory=remember_raw_memory,
        create_graph_entity=create_graph_entity,
    ).capture(
        MemoryCaptureRequest(
            title="Pool exhaustion postmortem",
            content="The API ran out of pooled connections under load.",
            entity_type="episode",
            metadata={"capture_mode": "remember", "project_id": project_id},
            memory_scope=memory_scope,
            scope_key=scope_key,
            principal_id=principal_id,
        )
    )
    return captured


async def _captured_native_episode(
    *,
    memory_scope: str,
    scope_key: str | None,
    project_id: str = "project_p",
    principal_id: str = "user-alice",
) -> RetrievalCandidate:
    """Capture an episode for real and read its entity row back as the lanes would."""
    attributes = await _captured_episode_attributes(
        memory_scope=memory_scope,
        scope_key=scope_key,
        project_id=project_id,
        principal_id=principal_id,
    )
    candidate = candidate_module._candidate_from_node_record(
        {
            "uuid": "episode-in-p",
            "name": "Pool exhaustion postmortem",
            "entity_type": "episode",
            "content": "The API ran out of pooled connections under load.",
            "group_id": "org-123",
            "project_id": project_id,
            "attributes": attributes,
        },
        signal=RetrievalSignal.NODE_FULLTEXT,
        score=1.0,
    )
    assert candidate.type == "episode"
    assert candidate.kind is CandidateKind.NODE
    return candidate


@pytest.fixture
async def native_episode_runtime(monkeypatch) -> AsyncIterator[SimpleNamespace]:
    """Use stored captures and graph rows for the final publication read gate."""
    group_id = f"native-episode-{uuid4().hex}"
    client = SurrealGraphClient(group_id=group_id, url="memory://")
    content = SurrealContentClient(url="memory://", namespace=f"episode_{uuid4().hex}")
    try:
        await prepare_graph_schema(client)
        await bootstrap_content_schema(content, reset=True)
        runtime = GraphRuntime(
            client,
            EntityManager(client, group_id=group_id),
            RelationshipManager(client, group_id=group_id),
        )
        calls = []
        execute = client.execute_query

        async def recorded_query(query, **params):
            calls.append((query, params))
            return await execute(query, **params)

        @asynccontextmanager
        async def content_session():
            yield content

        monkeypatch.setattr(client, "execute_query", recorded_query)
        monkeypatch.setattr(content_client, "surreal_content_client", content_session)
        monkeypatch.setattr(
            database_module, "get_surreal_graph_runtime", AsyncMock(return_value=runtime)
        )
        yield SimpleNamespace(runtime=runtime, calls=calls, group_id=group_id)
    finally:
        await client.close()
        await content.close()


async def _persisted_native_row(
    store,
    identifier,
    *,
    entity_type="episode",
    project_id="project_p",
    scope=("project", "project_p", "user-alice"),
):
    """Write the capture and graph row through the real capture service."""
    content = f"connection pool exhaustion {identifier}"
    if scope is None:
        await store.runtime.entity_manager.create_direct(
            Entity(
                id=identifier,
                entity_type=EntityType(entity_type),
                name=identifier,
                content=content,
                metadata={"project_id": project_id},
                project_id=project_id,
            ),
            generate_embedding=False,
        )
    else:
        memory_scope, scope_key, principal_id = scope

        async def remember(request):
            memory = await remember_raw_memory(
                organization_id=store.group_id,
                principal_id=request.principal_id,
                source_id=f"source-{identifier}",
                raw_content=request.content,
                memory_scope=request.memory_scope,
                scope_key=request.scope_key,
                metadata={"project_id": project_id},
                embedding_provider=None,
            )
            return {"id": memory.id, "source_id": memory.source_id}

        async def publish(request, metadata):
            await store.runtime.entity_manager.create_direct(
                Entity(
                    id=identifier,
                    entity_type=EntityType(entity_type),
                    name=request.title,
                    content=request.content,
                    metadata=dict(metadata),
                    project_id=project_id,
                ),
                generate_embedding=False,
            )
            return {"id": identifier}

        await MemoryCaptureService(
            remember_raw_memory=remember, create_graph_entity=publish
        ).capture(
            MemoryCaptureRequest(
                title=identifier,
                content=content,
                entity_type=entity_type,
                memory_scope=memory_scope,
                scope_key=scope_key,
                principal_id=principal_id,
                metadata={"project_id": project_id},
            )
        )
    entity = await store.runtime.entity_manager.get(identifier)
    assert entity is not None and entity.observed_revision is not None
    return {
        "uuid": entity.id,
        "name": entity.name,
        "entity_type": entity.entity_type.value,
        "content": entity.content,
        "group_id": entity.organization_id,
        "project_id": entity.metadata.get("project_id"),
        "attributes": entity.metadata,
        "revision": entity.observed_revision,
        "created_at": entity.created_at,
    }


def _episode_plan(
    principal_id: str,
    project_id: str | None,
    accessible_projects: set[str] | None,
    *,
    organization_id: str = "org-123",
) -> search_module.RetrievalPlan:
    return build_context_retrieval_plan(
        query="connection pool exhaustion",
        organization_id=organization_id,
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["episode"]},
        principal_id=principal_id,
        project=project_id,
        accessible_projects=accessible_projects,
    )


def _episode_admitted(candidate: RetrievalCandidate, plan: search_module.RetrievalPlan) -> bool:
    return candidate_module._candidate_allowed(
        candidate,
        plan=plan,
        requested_types=set(),
        facet=None,
    )


@pytest.mark.asyncio
async def test_native_project_episode_serves_its_own_project_and_no_other() -> None:
    episode = await _captured_native_episode(memory_scope="project", scope_key="project_p")

    assert _episode_admitted(episode, _episode_plan("user-alice", "project_p", {"project_p"}))
    assert _episode_admitted(episode, _episode_plan("user-bob", "project_p", {"project_p"}))
    # Membership in P is not enough once the search names Q.
    assert not _episode_admitted(
        episode, _episode_plan("user-alice", "project_q", {"project_p", "project_q"})
    )
    assert not _episode_admitted(episode, _episode_plan("user-bob", "project_q", {"project_q"}))
    assert not _episode_admitted(episode, _episode_plan("user-bob", None, {"project_q"}))


@pytest.mark.asyncio
async def test_native_private_episode_stays_with_its_owner_inside_a_project() -> None:
    episode = await _captured_native_episode(memory_scope="private", scope_key=None)

    assert _episode_admitted(episode, _episode_plan("user-alice", "project_p", {"project_p"}))
    assert not _episode_admitted(episode, _episode_plan("user-bob", "project_p", {"project_p"}))
    assert not _episode_admitted(episode, _episode_plan("user-bob", None, {"project_p"}))


def test_archived_episode_names_no_reader_and_reaches_none() -> None:
    """An archived episode row holds no scope, no project and no writer."""
    archived = _archived_episode_seed()

    assert archived.kind is CandidateKind.EPISODE
    assert not _episode_admitted(archived, _episode_plan("user-alice", None, None))
    assert not _episode_admitted(archived, _episode_plan("user-alice", "project_p", {"project_p"}))
    assert not _episode_admitted(archived, _episode_plan("user-alice", None, {"project_p"}))
    assert not _episode_admitted(archived, _episode_plan("user-alice", None, set()))


@pytest.mark.asyncio
async def test_project_search_serves_native_episodes_from_that_project_only(
    monkeypatch: pytest.MonkeyPatch,
    native_episode_runtime,
) -> None:
    store = native_episode_runtime
    episode = candidate_module._candidate_from_node_record(
        await _persisted_native_row(store, "episode-in-p"),
        signal=RetrievalSignal.NODE_FULLTEXT,
        score=1.0,
    )

    async def fake_node_fulltext(**_kwargs: object) -> list[RetrievalCandidate]:
        # Returned whatever the filter says, so the admission check is what
        # decides; the database's own project clause is asserted below.
        return [episode]

    async def no_raw_memories(**_kwargs: object) -> list[RawMemory]:
        return []

    monkeypatch.setattr(source_module, "_node_fulltext_candidates", fake_node_fulltext)
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=4,
            cache_namespace="retrieval-test",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )

    async def result_ids(plan: search_module.RetrievalPlan) -> list[str]:
        response = await search_module.context_search(
            plan=plan,
            types=["episode"],
            facet=ContextFacet.RECENT_MEMORY,
            limit=5,
            embedding_provider=provider,
            raw_memory_recall_fn=no_raw_memories,
        )
        assert response.filters["candidate_source_degraded"] is False
        return [result.id for result in response.results]

    assert await result_ids(
        _episode_plan("user-bob", "project_p", {"project_p"}, organization_id=store.group_id)
    ) == ["episode-in-p"]
    entity_reads = [
        params
        for query, params in store.calls
        if "FROM entity" in query and "project_ids" in params
    ]
    assert entity_reads
    assert all(params.get("project_ids") == ["project_p"] for params in entity_reads)

    assert (
        await result_ids(
            _episode_plan(
                "user-alice",
                "project_q",
                {"project_p", "project_q"},
                organization_id=store.group_id,
            )
        )
        == []
    )


# Seeds a reader may or may not see, each with the neighbours only it leads to.
_SCOPED_EXPANSION_EDGES = {
    "seed-q": ["n-ok", "n-alice-private", "n-p-episode"],
    "seed-p": ["n-via-p"],
    "seed-alice-private-q": ["n-via-private"],
}


async def _scoped_expansion_search(
    monkeypatch: pytest.MonkeyPatch,
    store,
    *,
    seeds: tuple[str, ...],
    plan: search_module.RetrievalPlan,
) -> tuple[set[str], list[str]]:
    scopes = {
        "seed-q": ("project_q", ("project", "project_q", "user-carol")),
        "seed-p": ("project_p", ("project", "project_p", "user-alice")),
        "seed-alice-private-q": ("project_q", ("private", None, "user-alice")),
        "n-ok": ("project_q", ("project", "project_q", "user-carol")),
        "n-alice-private": ("project_q", ("private", None, "user-alice")),
        "n-p-episode": ("project_p", ("project", "project_p", "user-alice")),
        "n-via-p": ("project_q", None),
        "n-via-private": ("project_q", None),
    }
    rows = {
        identifier: await _persisted_native_row(
            store,
            identifier,
            project_id=project,
            scope=scope,
            entity_type="topic" if scope is None else "episode",
        )
        for identifier, (project, scope) in scopes.items()
    }
    await store.runtime.relationship_manager.create_direct_bulk(
        [
            Relationship(
                id=f"mentions-{source}-{target}",
                source_id=source,
                target_id=target,
                relationship_type=RelationshipType.MENTIONS,
            )
            for source, targets in _SCOPED_EXPANSION_EDGES.items()
            for target in targets
        ],
        generate_embeddings=False,
    )

    async def fake_node_fulltext(**_kwargs: object) -> list[RetrievalCandidate]:
        return [
            candidate_module._candidate_from_node_record(
                rows[uuid], signal=RetrievalSignal.NODE_FULLTEXT, score=1.0
            )
            for uuid in seeds
        ]

    async def no_raw_memories(**_kwargs: object) -> list[RawMemory]:
        return []

    monkeypatch.setattr(source_module, "_node_fulltext_candidates", fake_node_fulltext)
    response = await search_module.context_search(
        plan=plan,
        types=["episode", "topic"],
        facet=ContextFacet.RECENT_MEMORY,
        limit=12,
        raw_memory_recall_fn=no_raw_memories,
    )
    walked = [
        str(source)
        for query, params in store.calls
        if "FROM relates_to" in query
        for source in (params.get("source_uuids") or [])
    ]
    return {result.id for result in response.results}, walked


def _scoped_expansion_plan(
    principal_id: str,
    project_id: str | None,
    accessible_projects: set[str],
    *,
    organization_id: str = "org-123",
) -> search_module.RetrievalPlan:
    return build_context_retrieval_plan(
        query="connection pool exhaustion",
        organization_id=organization_id,
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["episode", "topic"]},
        principal_id=principal_id,
        project=project_id,
        accessible_projects=accessible_projects,
        limit=12,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("project_id", [None, "project_q"])
async def test_expansion_never_carries_a_non_member_to_a_native_episode(
    monkeypatch: pytest.MonkeyPatch,
    project_id: str | None,
    native_episode_runtime,
) -> None:
    ids, walked = await _scoped_expansion_search(
        monkeypatch,
        native_episode_runtime,
        seeds=("seed-q", "seed-p", "seed-alice-private-q"),
        plan=_scoped_expansion_plan(
            "user-bob", project_id, {"project_q"}, organization_id=native_episode_runtime.group_id
        ),
    )

    assert {"seed-q", "n-ok"} <= ids
    for forbidden in (
        "seed-p",
        "seed-alice-private-q",
        "n-alice-private",
        "n-p-episode",
        "n-via-p",
        "n-via-private",
    ):
        assert forbidden not in ids
    assert "seed-q" in walked
    assert "seed-p" not in walked
    assert "seed-alice-private-q" not in walked


@pytest.mark.asyncio
async def test_expansion_follows_an_owner_through_their_private_native_episode(
    monkeypatch: pytest.MonkeyPatch,
    native_episode_runtime,
) -> None:
    ids, walked = await _scoped_expansion_search(
        monkeypatch,
        native_episode_runtime,
        seeds=("seed-alice-private-q",),
        plan=_scoped_expansion_plan(
            "user-alice",
            "project_q",
            {"project_q"},
            organization_id=native_episode_runtime.group_id,
        ),
    )

    assert {"seed-alice-private-q", "n-via-private"} <= ids
    assert set(walked) == {"seed-alice-private-q"}


def test_build_context_retrieval_plan_requires_principal() -> None:
    plan = build_context_retrieval_plan(
        query="no principal",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["session", "episode", "note"]},
        principal_id=None,
        project="project_123",
        accessible_projects={"project_123"},
        agent_id="nova",
    )

    assert plan.scopes == ()
    assert [decision.reason for decision in plan.denied_scopes] == [
        "principal_mismatch",
        "principal_mismatch",
        "principal_mismatch",
    ]


def test_candidate_allowed_rejects_cross_project_claim_edge() -> None:
    plan = build_context_retrieval_plan(
        query="edge permissions",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["claim"]},
        principal_id="user-123",
        project="project_A",
        accessible_projects={"project_A"},
    )
    candidate = RetrievalCandidate(
        id="edge-1",
        type="claim",
        kind=CandidateKind.EDGE,
        name="Cross-project relationship",
        content="Sensitive relationship",
        score=1.0,
        source=None,
        metadata={
            "source_node_project_id": "project_A",
            "target_node_project_id": "project_B",
        },
        project_id=None,
    )

    assert not candidate_module._candidate_allowed(
        candidate,
        plan=plan,
        requested_types=set(),
        facet=None,
    )


def test_candidate_allowed_accepts_claim_edge_when_both_endpoints_accessible() -> None:
    plan = build_context_retrieval_plan(
        query="edge permissions",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["claim"]},
        principal_id="user-123",
        project="project_A",
        accessible_projects={"project_A"},
    )
    candidate = RetrievalCandidate(
        id="edge-1",
        type="claim",
        kind=CandidateKind.EDGE,
        name="In-project relationship",
        content="Safe relationship",
        score=1.0,
        source=None,
        metadata={
            "source_node_project_id": "project_A",
            "target_node_project_id": "project_A",
        },
        project_id=None,
    )

    assert candidate_module._candidate_allowed(
        candidate,
        plan=plan,
        requested_types=set(),
        facet=None,
    )


def test_candidate_allowed_treats_relationship_as_edge_claim_alias() -> None:
    plan = build_context_retrieval_plan(
        query="edge permissions",
        organization_id="org-123",
        facets=[ContextFacet.DOMAIN],
        facet_types={ContextFacet.DOMAIN: ["relationship"]},
        principal_id="user-123",
        project="project_A",
        accessible_projects={"project_A"},
    )
    candidate = RetrievalCandidate(
        id="edge-1",
        type="claim",
        kind=CandidateKind.EDGE,
        name="In-project relationship",
        content="Safe relationship",
        score=1.0,
        source=None,
        metadata={
            "relationship": "RELATED_TO",
            "source_node_project_id": "project_A",
            "target_node_project_id": "project_A",
        },
        project_id=None,
    )

    assert candidate_module._candidate_allowed(
        candidate,
        plan=plan,
        requested_types={"relationship"},
        facet=ContextFacet.DOMAIN,
    )


def test_plan_estimates_project_filter_selectivity() -> None:
    accessible_projects = {f"project_{index}" for index in range(20)}
    plan = build_context_retrieval_plan(
        query="selective vector filter",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_0",
        accessible_projects=accessible_projects,
    )

    assert plan.filter_selectivity == 1 / len(accessible_projects)


def test_vector_only_candidates_demote_under_selective_project_filter() -> None:
    accessible_projects = {f"project_{index}" for index in range(20)}
    plan = build_context_retrieval_plan(
        query="selective vector filter",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_0",
        accessible_projects=accessible_projects,
    )
    vector_candidate = RetrievalCandidate(
        id="vector-only",
        type="task",
        name="Vector only",
        content="A weak vector-only match.",
        score=1.0,
        source=None,
        metadata={},
        project_id="project_0",
    )
    lexical_candidate = RetrievalCandidate(
        id="lexical",
        type="task",
        name="Lexical",
        content="A grounded lexical match.",
        score=1.0,
        source=None,
        metadata={},
        project_id="project_0",
    )

    ranked = fusion_module._fuse_candidates(
        [
            (RetrievalSignal.NODE_VECTOR, [vector_candidate]),
            (RetrievalSignal.NODE_FULLTEXT, [lexical_candidate]),
        ],
        plan=plan,
        limit=2,
    )

    assert [candidate.id for candidate, _, _ in ranked] == ["lexical", "vector-only"]
    assert ranked[1][2]["vector_only_demoted"] is True
    assert ranked[1][2]["filter_selectivity"] == plan.filter_selectivity


def test_vector_matches_with_lexical_signal_do_not_demote() -> None:
    accessible_projects = {f"project_{index}" for index in range(20)}
    plan = build_context_retrieval_plan(
        query="selective vector filter",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_0",
        accessible_projects=accessible_projects,
    )
    candidate = RetrievalCandidate(
        id="shared",
        type="task",
        name="Shared",
        content="A vector hit with lexical corroboration.",
        score=1.0,
        source=None,
        metadata={},
        project_id="project_0",
    )

    ranked = fusion_module._fuse_candidates(
        [
            (RetrievalSignal.NODE_VECTOR, [candidate]),
            (RetrievalSignal.NODE_FULLTEXT, [candidate]),
        ],
        plan=plan,
        limit=1,
    )

    assert "vector_only_demoted" not in ranked[0][2]


def test_graph_expansion_only_sessions_demote_below_direct_hits() -> None:
    plan = build_context_retrieval_plan(
        query="coffee limit",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["session"]},
        principal_id="user-123",
        project=None,
        accessible_projects=None,
    )
    graph_candidate = RetrievalCandidate(
        id="graph-only",
        type="session",
        name="Graph only",
        content="A session found only through projected memory graph expansion.",
        score=1.0,
        source=None,
        metadata={},
    )
    direct_candidate = RetrievalCandidate(
        id="direct",
        type="session",
        name="Direct",
        content="A direct lexical session hit.",
        score=1.0,
        source=None,
        metadata={},
    )

    ranked = fusion_module._fuse_candidates(
        [
            (RetrievalSignal.GRAPH_EXPANSION, [graph_candidate]),
            (RetrievalSignal.NODE_FULLTEXT, [direct_candidate]),
        ],
        plan=plan,
        limit=2,
    )

    assert [candidate.id for candidate, _, _ in ranked] == ["direct", "graph-only"]
    assert ranked[1][2]["graph_expansion_only_demoted"] is True
    assert ranked[1][2]["graph_expansion_only_multiplier"] == 0.45


def test_fused_cut_counts_distinct_items_when_the_caller_names_them() -> None:
    def fused(identifier: str, name: str, score: float) -> fusion_module.FusedCandidate:
        candidate = RetrievalCandidate(
            id=identifier,
            type="episode",
            name=name,
            content="",
            score=score,
            source=None,
            metadata={},
        )
        return (candidate, score, {})

    ranked = [
        fused("raw_memory:a", "A", 0.9),
        fused("episode-a", "A", 0.8),
        fused("b", "B", 0.7),
        fused("unnamed", "", 0.6),
        fused("c", "C", 0.5),
        fused("episode-b", "B", 0.4),
    ]

    def cut(limit: int, *, by_name: bool) -> list[str]:
        kept = fusion_module._cut_at_distinct_items(
            ranked,
            limit=limit,
            distinct_key=(lambda candidate: candidate.name) if by_name else None,
        )
        return [entry[0].id for entry in kept]

    assert cut(2, by_name=False) == ["raw_memory:a", "episode-a"]
    # A copy of an item already kept rides along without spending the budget,
    # and a copy ranked past the cut stays out.
    assert cut(2, by_name=True) == ["raw_memory:a", "episode-a", "b"]
    # A row with no key is its own item.
    assert cut(3, by_name=True) == ["raw_memory:a", "episode-a", "b", "unnamed"]
    assert cut(4, by_name=True) == [
        "raw_memory:a",
        "episode-a",
        "b",
        "unnamed",
        "c",
        "episode-b",
    ]


def test_fused_cut_caps_rows_that_ride_along_on_a_kept_key() -> None:
    def fused(identifier: str, name: str) -> fusion_module.FusedCandidate:
        candidate = RetrievalCandidate(
            id=identifier,
            type="episode",
            name=name,
            content="",
            score=1.0,
            source=None,
            metadata={},
        )
        return (candidate, 1.0, {})

    # One name seen in a thousand projects, then the distinct items behind it.
    ranked = [
        *(fused(f"shared-{index}", "Shared name") for index in range(1000)),
        *(fused(f"distinct-{index}", f"Distinct {index}") for index in range(10)),
    ]

    kept = fusion_module._cut_at_distinct_items(
        ranked,
        limit=4,
        distinct_key=lambda candidate: candidate.name,
    )

    ids = [entry[0].id for entry in kept]
    # The first row of the shared key plus at most `limit` riders, and the
    # skipped riders do not stop the cut from reaching the distinct items.
    assert ids == [
        "shared-0",
        "shared-1",
        "shared-2",
        "shared-3",
        "shared-4",
        "distinct-0",
        "distinct-1",
        "distinct-2",
    ]
    assert len(kept) <= 2 * 4


def test_graph_path_metadata_survives_fusion_with_direct_hit() -> None:
    plan = build_context_retrieval_plan(
        query="surreal live query decision",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
    )
    direct_candidate = RetrievalCandidate(
        id="shared",
        type="task",
        name="Shared Task",
        content="Direct lexical task hit.",
        score=1.0,
        source=None,
        metadata={},
        project_id="project_123",
    )
    graph_candidate = RetrievalCandidate(
        id="shared",
        type="task",
        name="Shared Task via path",
        content="Same task reached through the decision graph.",
        score=1.0,
        source=None,
        metadata={
            "graph_expansion_depth": 1,
            "graph_expansion_relationship": "DECIDES",
            "graph_expansion_score": 1.0,
        },
        project_id="project_123",
    )

    [(candidate, score, fusion_metadata)] = fusion_module._fuse_candidates(
        [
            (RetrievalSignal.NODE_FULLTEXT, [direct_candidate]),
            (RetrievalSignal.GRAPH_EXPANSION, [graph_candidate]),
        ],
        plan=plan,
        limit=1,
    )
    result = fusion_module._search_result_from_candidate(
        candidate,
        score=score,
        fusion_metadata=fusion_metadata,
        include_content=True,
    )

    assert candidate is direct_candidate
    assert fusion_metadata["graph_expansion_relationship"] == "DECIDES"
    assert fusion_metadata["graph_native_signal_boost"] == pytest.approx(1.2)
    assert result.metadata["graph_expansion_depth"] == 1
    assert result.metadata["graph_expansion_relationship"] == "DECIDES"
    assert result.metadata["graph_expansion_score"] == 1.0
    assert result.metadata["graph_native_signal_boost"] == pytest.approx(1.2)


def test_native_predicate_receipt_counts_labels_and_directions() -> None:
    incoming = RetrievalCandidate(
        id="successor",
        type="decision",
        name="Current successor",
        content="current",
        score=0.95,
        source=None,
        metadata={
            "graph_expansion_relationship": "SUPERSEDES",
            "graph_expansion_direction": "incoming",
        },
    )
    outgoing = RetrievalCandidate(
        id="contradiction",
        type="decision",
        name="Contested evidence",
        content="contested",
        score=0.64,
        source=None,
        metadata={
            "graph_expansion_relationship": "CONTRADICTS",
            "graph_expansion_direction": "outgoing",
        },
    )

    receipt = expansion_module._predicate_hop_receipt(
        [(RetrievalSignal.GRAPH_EXPANSION, [incoming, outgoing])]
    )

    assert receipt == {
        "predicate_hops": {
            "total": 2,
            "by_predicate": {"supersedes": 1, "contradicts": 1},
            "by_direction": {"incoming": 1, "outgoing": 1},
        }
    }


def test_graph_native_signal_boost_skips_graph_only_hits() -> None:
    plan = build_context_retrieval_plan(
        query="surreal live query decision",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
    )
    graph_candidate = RetrievalCandidate(
        id="graph-only",
        type="task",
        name="Graph-only Task",
        content="Only reached through graph expansion.",
        score=1.0,
        source=None,
        metadata={
            "graph_expansion_depth": 1,
            "graph_expansion_relationship": "DECIDES",
            "graph_expansion_score": 1.0,
        },
        project_id="project_123",
    )

    [(candidate, score, fusion_metadata)] = fusion_module._fuse_candidates(
        [(RetrievalSignal.GRAPH_EXPANSION, [graph_candidate])],
        plan=plan,
        limit=1,
    )
    result = fusion_module._search_result_from_candidate(
        candidate,
        score=score,
        fusion_metadata=fusion_metadata,
        include_content=True,
    )

    assert "graph_native_signal_boost" not in fusion_metadata
    assert result.metadata["graph_expansion_only_demoted"] is True
    assert result.metadata["graph_expansion_only_multiplier"] == 0.45
    assert "graph_native_signal_boost" not in result.metadata


class _RrfClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        return [
            {"id": "shared", "rrf_score": 0.05},
            {"id": "lexical", "rff_score": 0.01},
        ]


class _FailingRrfClient:
    async def execute_query(self, _query: str, **_params: object) -> list[dict[str, object]]:
        raise RuntimeError("search::rrf unavailable")


class _RrfOnlyFailingClient:
    async def execute_query(self, query: str, **_params: object) -> list[dict[str, object]]:
        if "search::rrf" in query:
            raise RuntimeError("search::rrf unavailable")
        return []


class _SurrealErrorEnvelopeClient:
    async def execute_query(self, _query: str, **_params: object) -> list[dict[str, object]]:
        return [{"status": "ERR", "result": "fulltext index unavailable", "time": "1ms"}]


class _NodeFulltextClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        rows_by_field = {
            "name": [
                self._row("shared", score=0.8, day=1),
                self._row("name-only", score=0.9, day=2),
            ],
            "summary": [self._row("summary-only", score=0.9, day=3)],
            "description": [],
            "content": [
                self._row("shared", score=0.95, day=1),
                self._row("content-only", score=0.85, day=4),
            ],
        }
        field = next(
            field for field in source_module.NODE_FULLTEXT_FIELDS if f"{field} @0@" in query
        )
        return rows_by_field[field]

    @staticmethod
    def _row(uuid: str, *, score: float, day: int) -> dict[str, object]:
        return {
            "uuid": uuid,
            "name": uuid,
            "entity_type": "note",
            "content": uuid,
            "group_id": "org-123",
            "project_id": "project_123",
            "attributes": {},
            "created_at": datetime(2026, 8, day, tzinfo=UTC),
            "score": score,
        }


@pytest.mark.asyncio
async def test_node_fulltext_queries_each_index_and_merges_global_top_k() -> None:
    client = _NodeFulltextClient()
    plan = build_context_retrieval_plan(
        query="surreal replay verification",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["note"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
    )
    search_filter = search_module.SearchFilter(
        node_types=("note",),
        project_ids=("project_123",),
    )

    assert (
        await source_module._node_fulltext_candidates(
            client=client,
            plan=plan,
            search_filter=search_filter,
            limit=0,
        )
        == []
    )
    assert client.calls == []

    candidates = await source_module._node_fulltext_candidates(
        client=client,
        plan=plan,
        search_filter=search_filter,
        limit=3,
    )

    assert [(candidate.id, candidate.score) for candidate in candidates] == [
        ("shared", 0.95),
        ("summary-only", 0.9),
        ("name-only", 0.9),
    ]
    assert len(client.calls) == len(source_module.NODE_FULLTEXT_FIELDS)
    for field in source_module.NODE_FULLTEXT_FIELDS:
        [(query, params)] = [call for call in client.calls if f"{field} @0@" in call[0]]
        assert all(
            other == field or f"{other} @" not in query
            for other in source_module.NODE_FULLTEXT_FIELDS
        )
        assert params["limit"] == 3
        assert params["node_types"] == ["note"]
        assert params["project_ids"] == ["project_123"]


@pytest.mark.asyncio
async def test_surreal_rrf_backend_uses_database_fusion_scores() -> None:
    plan = build_context_retrieval_plan(
        query="surreal rrf",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
    )
    lexical = RetrievalCandidate(
        id="lexical",
        type="task",
        name="Lexical",
        content="A lexical-only result.",
        score=0.9,
        source=None,
        metadata={},
        project_id="project_123",
    )
    shared = RetrievalCandidate(
        id="shared",
        type="task",
        name="Shared",
        content="A result in both lists.",
        score=0.8,
        source=None,
        metadata={},
        project_id="project_123",
    )
    client = _RrfClient()

    fusion = await fusion_module._fuse_candidates_for_plan(
        client=client,
        source_lists=[
            (RetrievalSignal.NODE_FULLTEXT, [lexical, shared]),
            (RetrievalSignal.NODE_VECTOR, [shared]),
        ],
        plan=plan,
        limit=2,
        fusion_backend=FusionBackend.SURREAL_RRF,
    )
    ranked = fusion.candidates

    assert fusion.actual_backend is FusionBackend.SURREAL_RRF
    assert [candidate.id for candidate, _, _ in ranked] == ["shared", "lexical"]
    query, params = client.calls[0]
    assert "search::rrf($lists, $limit, $k)" in query
    assert params["limit"] == 2
    assert params["k"] == 60
    assert ranked[0][2]["fusion_backend"] == "surreal_rrf"
    assert ranked[0][2]["ranks"] == {"node_fulltext": 2, "node_vector": 1}


@pytest.mark.asyncio
async def test_surreal_rrf_backend_falls_back_to_python_rrf_on_error() -> None:
    plan = build_context_retrieval_plan(
        query="surreal rrf fallback",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project=None,
        accessible_projects=None,
    )
    candidate = RetrievalCandidate(
        id="candidate",
        type="task",
        name="Candidate",
        content="Fallback result.",
        score=0.9,
        source=None,
        metadata={},
    )
    failures: list[search_module.CandidateSourceFailure] = []

    fusion = await fusion_module._fuse_candidates_for_plan(
        client=_FailingRrfClient(),
        source_lists=[(RetrievalSignal.NODE_FULLTEXT, [candidate])],
        plan=plan,
        limit=1,
        fusion_backend=FusionBackend.SURREAL_RRF,
        fusion_failures=failures,
    )
    ranked = fusion.candidates

    assert fusion.actual_backend is FusionBackend.PYTHON_RRF
    assert ranked[0][0].id == "candidate"
    assert ranked[0][2]["fusion_backend"] == "python_rrf"
    assert [failure.as_metadata() for failure in failures] == [
        {"source": "surreal_rrf", "error_type": "RuntimeError"}
    ]


@pytest.mark.asyncio
async def test_surreal_rrf_empty_fallback_reports_actual_backend() -> None:
    plan = build_context_retrieval_plan(
        query="surreal rrf empty fallback",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project=None,
        accessible_projects=None,
    )
    candidate = RetrievalCandidate(
        id="candidate",
        type="task",
        name="Candidate",
        content="Fallback result.",
        score=0.9,
        source=None,
        metadata={},
    )
    failures: list[search_module.CandidateSourceFailure] = []

    fusion = await fusion_module._fuse_candidates_for_plan(
        client=_FailingRrfClient(),
        source_lists=[(RetrievalSignal.NODE_FULLTEXT, [candidate])],
        plan=plan,
        limit=0,
        fusion_backend=FusionBackend.SURREAL_RRF,
        fusion_failures=failures,
    )
    metadata = search_module._fusion_receipt_metadata(
        requested_backend=FusionBackend.SURREAL_RRF,
        actual_backend=fusion.actual_backend,
        failures=failures,
    )

    assert fusion.candidates == []
    assert metadata["fusion_backend"] == "python_rrf"
    assert metadata["fusion_backend_requested"] == "surreal_rrf"
    assert metadata["fusion_backend_actual"] == "python_rrf"
    assert metadata["fusion_degraded"] is True
    assert metadata["fusion_failures"] == [{"source": "surreal_rrf", "error_type": "RuntimeError"}]


@pytest.mark.asyncio
async def test_candidate_source_reports_surreal_error_envelope() -> None:
    plan = build_context_retrieval_plan(
        query="active task followup",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project=None,
        accessible_projects=None,
    )

    gathered = await search_module._gather_candidate_sources(
        source_module._empty_candidate_source(),
        [
            (
                RetrievalSignal.NODE_FULLTEXT,
                source_module._node_fulltext_candidates(
                    client=_SurrealErrorEnvelopeClient(),
                    plan=plan,
                    search_filter=search_module.SearchFilter(),
                    limit=3,
                ),
            )
        ],
    )
    raw_source, graph_sources, _raw_failures, _raw_metadata = gathered

    assert raw_source.failure is None
    assert graph_sources[0].failure is not None
    assert graph_sources[0].failure.as_metadata() == {
        "source": "node_fulltext",
        "error_type": "SurrealQueryError",
    }


@pytest.mark.asyncio
async def test_deterministic_embedding_provider_batches_stably() -> None:
    metadata = EmbeddingMetadata(
        provider="deterministic",
        model="unit-test",
        dimensions=4,
        cache_namespace="retrieval-test",
        tokenizer_estimate_method="utf8-byte-length",
    )
    provider = DeterministicEmbeddingProvider(metadata)

    first, second = await provider.embed_texts(["alpha", "alpha"], input_kind="query")

    assert first == second
    assert len(first) == 4
    assert provider.metadata.to_dict() == {
        "provider": "deterministic",
        "model": "unit-test",
        "dimensions": 4,
        "cache_namespace": "retrieval-test",
        "tokenizer_estimate_method": "utf8-byte-length",
        "text_version": "native-graph-v1",
        "normalize": True,
        "input_kind_sensitive": True,
        "stamp_version": 2,
    }


class _VectorClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        if "FROM entity" in query and "name_embedding" in query:
            return [
                {
                    "uuid": "task-vector",
                    "name": "Vector Task",
                    "entity_type": "task",
                    "content": "native vector task",
                    "project_id": "project_123",
                    "attributes": {},
                    "created_at": None,
                    "score": 0.81,
                }
            ]
        if "FROM relates_to" in query and "fact_embedding" in query:
            return [
                {
                    "uuid": "edge-vector",
                    "name": "RELATED_TO",
                    "fact": "native vector relationship",
                    "group_id": "org-123",
                    "episodes": [],
                    "attributes": {"project_id": "project_123"},
                    "created_at": None,
                    "expired_at": None,
                    "valid_at": None,
                    "invalid_at": None,
                    "source_node_uuid": "task-vector",
                    "target_node_uuid": "pattern-vector",
                    "score": 0.72,
                }
            ]
        return []


class _FacetSearchClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        return []


class _GraphExpansionClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        if "FROM mentions" in query:
            return [{"uuid": "mentioned-node"}]
        if 'out.entity_type = "community"' in query or "target_id IN $community_uuids" in query:
            return []
        if "FROM relates_to" in query:
            return [{"uuid": "related-node"}]
        if "FROM entity" in query:
            return [
                {
                    "uuid": "related-node",
                    "name": "Related Task",
                    "entity_type": "task",
                    "content": "nearby task context",
                    "project_id": "project_123",
                    "attributes": {},
                    "created_at": None,
                },
                {
                    "uuid": "mentioned-node",
                    "name": "Mentioned Task",
                    "entity_type": "task",
                    "content": "episode-mentioned task context",
                    "project_id": "project_123",
                    "attributes": {},
                    "created_at": None,
                },
            ]
        return []


class _WeightedGraphExpansionClient:
    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        if "FROM mentions" in query:
            return []
        if 'out.entity_type = "community"' in query or "target_id IN $community_uuids" in query:
            return []
        if "FROM relates_to" in query:
            rows = [
                {"uuid": "generic-node", "relationship": "RELATED_TO"},
                {"uuid": "decision-node", "relationship": "DECIDES"},
            ]
            return rows[: int(params.get("limit", len(rows)))]
        if "FROM entity" in query:
            return [
                {
                    "uuid": "generic-node",
                    "name": "Generic Context",
                    "entity_type": "task",
                    "content": "generic nearby context",
                    "project_id": "project_123",
                    "attributes": {},
                    "created_at": None,
                },
                {
                    "uuid": "decision-node",
                    "name": "Decision Context",
                    "entity_type": "decision",
                    "content": "high-signal decision context",
                    "project_id": "project_123",
                    "attributes": {},
                    "created_at": None,
                },
            ]
        return []


class _OverlappingGraphExpansionClient:
    async def execute_query(self, query: str, **_params: object) -> list[dict[str, object]]:
        if "FROM mentions" in query:
            return [{"uuid": "shared-node"}]
        if 'out.entity_type = "community"' in query or "target_id IN $community_uuids" in query:
            return []
        if "FROM relates_to" in query:
            return [{"uuid": "shared-node", "relationship": "DECIDES"}]
        if "FROM entity" in query:
            return [
                {
                    "uuid": "shared-node",
                    "name": "Shared Context",
                    "entity_type": "decision",
                    "content": "same node reached through two graph paths",
                    "project_id": "project_123",
                    "attributes": {},
                    "created_at": None,
                }
            ]
        return []


class _DepthGraphExpansionClient:
    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        if "FROM mentions" in query:
            return []
        if 'out.entity_type = "community"' in query or "target_id IN $community_uuids" in query:
            return []
        if "FROM relates_to" in query:
            source_uuids = params.get("source_uuids")
            if source_uuids == ["task-seed"]:
                return [{"uuid": "intermediate-node", "relationship": "RELATED_TO"}]
            if source_uuids == ["intermediate-node"]:
                return [{"uuid": "decision-node", "relationship": "DECIDES"}]
            return []
        if "FROM entity" in query:
            return [
                {
                    "uuid": "intermediate-node",
                    "name": "Intermediate Context",
                    "entity_type": "task",
                    "content": "first-hop generic context",
                    "project_id": "project_123",
                    "attributes": {},
                    "created_at": None,
                },
                {
                    "uuid": "decision-node",
                    "name": "Decision Context",
                    "entity_type": "decision",
                    "content": "second-hop decision context",
                    "project_id": "project_123",
                    "attributes": {},
                    "created_at": None,
                },
            ]
        return []


class _CommunityGraphExpansionClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        if "FROM mentions" in query:
            return []
        if 'out.entity_type = "community"' in query:
            assert params["source_uuids"] == ["task-seed"]
            return [{"uuid": "community-auth"}]
        if "target_id IN $community_uuids" in query:
            assert params["community_uuids"] == ["community-auth"]
            assert params["source_uuids"] == ["task-seed"]
            return [{"uuid": "community-peer", "community_id": "community-auth"}]
        if "FROM relates_to" in query:
            return [{"uuid": "generic-node", "relationship": "RELATED_TO"}]
        if "FROM entity" in query:
            return [
                {
                    "uuid": "generic-node",
                    "name": "Generic Context",
                    "entity_type": "task",
                    "content": "generic nearby context",
                    "project_id": "project_123",
                    "attributes": {},
                    "created_at": None,
                },
                {
                    "uuid": "community-peer",
                    "name": "Community Peer",
                    "entity_type": "task",
                    "content": "shared community context",
                    "project_id": "project_123",
                    "attributes": {},
                    "created_at": None,
                },
            ]
        return []


_EPISODE_MENTION_TOPICS: dict[str, dict[str, object]] = {
    "native-topic": {
        "uuid": "native-topic",
        "name": "Connection Pooling",
        "entity_type": "topic",
        "content": "topic mentioned by a native episode",
        "created_by": "user-123",
        "attributes": {},
        "created_at": None,
    },
    "archived-topic": {
        "uuid": "archived-topic",
        "name": "Backoff Strategy",
        "entity_type": "topic",
        "content": "topic mentioned by an archived episode",
        "created_by": "user-123",
        "attributes": {},
        "created_at": None,
    },
}


class _EpisodeMentionsGraphClient:
    """A graph holding both shapes of episode, each with its mentions where it lives.

    A native episode is an ``entity`` row whose topics hang off ``relates_to``
    MENTIONS edges. An archived episode is an ``episode`` row whose topics live
    in the ``mentions`` table, which only archive restore writes.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        if "FROM mentions" in query:
            episode_uuids = params.get("episode_uuids") or []
            return [{"uuid": "archived-topic"}] if "archived-episode" in episode_uuids else []
        if 'out.entity_type = "community"' in query or "target_id IN $community_uuids" in query:
            return []
        if "FROM relates_to" in query:
            source_uuids = params.get("source_uuids") or []
            if "native-episode" in source_uuids:
                return [{"uuid": "native-topic", "relationship": "MENTIONS"}]
            return []
        if "FROM entity" in query and "uuid IN $uuids" in query:
            topics = _EPISODE_MENTION_TOPICS
            return [dict(topics[uuid]) for uuid in params.get("uuids") or [] if uuid in topics]
        return []


def _native_episode_seed() -> RetrievalCandidate:
    return candidate_module._candidate_from_node_record(
        {
            "uuid": "native-episode",
            "name": "Pool exhaustion postmortem",
            "entity_type": "episode",
            "content": "The API ran out of pooled connections under load.",
            "group_id": "org-123",
            "created_by": "user-123",
            "attributes": {},
        },
        signal=RetrievalSignal.NODE_FULLTEXT,
        score=1.0,
    )


def _archived_episode_seed() -> RetrievalCandidate:
    return candidate_module._candidate_from_episode_record(
        {
            "uuid": "archived-episode",
            "name": "Retry storm",
            "content": "Clients retried without jitter and stampeded the API.",
            "group_id": "org-123",
        },
        signal=RetrievalSignal.EPISODE_FULLTEXT,
        score=1.0,
    )


def _organization_episode_plan() -> plan_module.RetrievalPlan:
    # Organization-wide, because a project-scoped plan withholds every
    # episode-typed candidate before it can seed the walk.
    return build_context_retrieval_plan(
        query="connection pool exhaustion",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["episode", "topic"]},
        principal_id="user-123",
        project=None,
        accessible_projects=None,
        limit=12,
    )


@pytest.mark.asyncio
async def test_context_search_pushes_facet_types_into_graph_queries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = build_context_retrieval_plan(
        query="active task followup",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
        limit=12,
    )
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=4,
            cache_namespace="retrieval-test",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )
    client = _FacetSearchClient()

    class Runtime:
        pass

    runtime = Runtime()
    runtime.client = client

    async def fake_runtime(_organization_id: str, **_kwargs: object) -> Runtime:
        return runtime

    async def fake_raw_recall(**_kwargs: object) -> list[RawMemory]:
        raise AssertionError("active-work facet should not recall raw memories")

    monkeypatch.setattr(database_module, "get_surreal_graph_runtime", fake_runtime)

    response = await search_module.context_search(
        plan=plan,
        types=["task"],
        facet=ContextFacet.ACTIVE_WORK,
        limit=3,
        embedding_provider=provider,
        raw_memory_recall_fn=fake_raw_recall,
    )

    assert response.filters["vector_status"] == "empty"
    assert response.filters["vector_degraded"] is False
    assert response.filters["vector_candidate_count"] == 0
    assert response.filters["candidate_source_degraded"] is False
    assert response.filters["candidate_source_failure_count"] == 0
    stage_timings = response.filters["stage_timings_ms"]
    assert set(stage_timings) == {
        "runtime_setup",
        "lexical_candidates",
        "vector_candidates",
        "graph_expansion",
        "candidate_filtering",
        "fusion",
        "query_coverage",
        "materialization",
        "total",
    }
    assert all(value >= 0 for value in stage_timings.values())
    assert stage_timings["total"] >= max(stage_timings.values())
    assert client.calls
    assert all("FROM relates_to" not in query for query, _ in client.calls)
    assert all("FROM episode" not in query for query, _ in client.calls)
    # The vector lane's readiness check reads the sweep state, not entities.
    search_calls = [
        (query, params)
        for query, params in client.calls
        if not str(params.get("key", "")).startswith("embedding_states:")
    ]
    assert all(params["node_types"] == ["task"] for _, params in search_calls)
    assert all(params["limit"] == 3 for _, params in search_calls)
    assert any("entity_type IN $node_types" in query for query, _ in client.calls)
    assert any("name_embedding <|3, 40|> $query_embedding" in query for query, _ in client.calls)


@pytest.mark.asyncio
async def test_context_search_reports_graph_expansion_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = build_context_retrieval_plan(
        query="active task followup",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
        limit=12,
    )
    candidate = RetrievalCandidate(
        id="task-direct",
        type="task",
        name="Direct Task",
        content="direct task context",
        score=1.0,
        source=None,
        metadata={},
        project_id="project_123",
    )

    class Runtime:
        client = _FacetSearchClient()

    async def fake_runtime(_organization_id: str, **_kwargs: object) -> Runtime:
        return Runtime()

    async def fake_node_fulltext(**_kwargs: object) -> list[RetrievalCandidate]:
        return [candidate]

    async def fake_graph_expansion(**_kwargs: object) -> list[RetrievalCandidate]:
        raise RuntimeError("bfs unavailable")

    monkeypatch.setattr(database_module, "get_surreal_graph_runtime", fake_runtime)
    monkeypatch.setattr(source_module, "_node_fulltext_candidates", fake_node_fulltext)
    monkeypatch.setattr(expansion_module, "_graph_expansion_candidates", fake_graph_expansion)

    response = await search_module.context_search(
        plan=plan,
        types=["task"],
        facet=ContextFacet.ACTIVE_WORK,
        limit=3,
        raw_memory_recall_fn=lambda **_kwargs: [],
    )

    assert [result.id for result in response.results] == ["task-direct"]
    assert response.filters["candidate_source_degraded"] is True
    assert response.filters["candidate_source_failure_count"] == 1
    assert response.filters["candidate_source_failures"] == [
        {"source": "graph_expansion", "error_type": "RuntimeError"}
    ]


@pytest.mark.asyncio
async def test_context_search_reports_raw_recall_source_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = build_context_retrieval_plan(
        query="mailbox surrealdb",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["raw_memory"]},
        principal_id="user-123",
        project=None,
        accessible_projects=None,
        limit=8,
    )
    raw_memory = RawMemory(
        id="memory-1",
        organization_id="org-123",
        source_id="source-mail-1",
        principal_id="user-123",
        memory_scope=MemoryScope.PRIVATE,
        title="Mailbox thread",
        raw_content="SurrealDB recall notes",
        score=0.91,
    )

    class Runtime:
        client = _FacetSearchClient()

    async def fake_runtime(_organization_id: str, **_kwargs: object) -> Runtime:
        return Runtime()

    async def fake_raw_recall(**_kwargs: object) -> RawMemoryRecallResult:
        return RawMemoryRecallResult(
            memories=(raw_memory,),
            sources=(
                CandidateSourceResult.failed("raw_fulltext", "RuntimeError"),
                CandidateSourceResult.success("raw_lexical", [raw_memory]),
            ),
        )

    monkeypatch.setattr(database_module, "get_surreal_graph_runtime", fake_runtime)

    response = await search_module.context_search(
        plan=plan,
        types=["raw_memory"],
        facet=ContextFacet.RECENT_MEMORY,
        limit=3,
        raw_memory_recall_fn=fake_raw_recall,
    )

    assert [result.id for result in response.results] == ["raw_memory:memory-1"]
    assert response.filters["raw_recall_degraded"] is True
    assert response.filters["raw_recall_failure_count"] == 1
    assert response.filters["candidate_source_degraded"] is True
    assert response.filters["candidate_source_failure_count"] == 1
    assert response.filters["candidate_source_failures"] == [
        {"source": "raw_fulltext", "error_type": "RuntimeError"}
    ]


@pytest.mark.asyncio
async def test_context_search_reports_surreal_rrf_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = build_context_retrieval_plan(
        query="active task followup",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
        limit=12,
    )
    candidate = RetrievalCandidate(
        id="task-direct",
        type="task",
        name="Direct Task",
        content="direct task context",
        score=1.0,
        source=None,
        metadata={},
        project_id="project_123",
    )

    class Runtime:
        client = _RrfOnlyFailingClient()

    async def fake_runtime(_organization_id: str, **_kwargs: object) -> Runtime:
        return Runtime()

    async def fake_node_fulltext(**_kwargs: object) -> list[RetrievalCandidate]:
        return [candidate]

    async def fake_graph_expansion(**_kwargs: object) -> list[RetrievalCandidate]:
        return []

    monkeypatch.setenv("SIBYL_FUSION_BACKEND", "surreal_rrf")
    monkeypatch.setattr(database_module, "get_surreal_graph_runtime", fake_runtime)
    monkeypatch.setattr(source_module, "_node_fulltext_candidates", fake_node_fulltext)
    monkeypatch.setattr(expansion_module, "_graph_expansion_candidates", fake_graph_expansion)

    response = await search_module.context_search(
        plan=plan,
        types=["task"],
        facet=ContextFacet.ACTIVE_WORK,
        limit=3,
        raw_memory_recall_fn=lambda **_kwargs: [],
    )

    assert [result.id for result in response.results] == ["task-direct"]
    assert response.filters["fusion_backend"] == "python_rrf"
    assert response.filters["fusion_backend_requested"] == "surreal_rrf"
    assert response.filters["fusion_backend_actual"] == "python_rrf"
    assert response.filters["fusion_degraded"] is True
    assert response.filters["fusion_failure_count"] == 1
    assert response.filters["fusion_failures"] == [
        {"source": "surreal_rrf", "error_type": "RuntimeError"}
    ]


@pytest.mark.asyncio
async def test_graph_expansion_skips_mentions_for_entity_seeds_and_limits_edges() -> None:
    plan = build_context_retrieval_plan(
        query="active task followup",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
        limit=12,
    )
    client = _GraphExpansionClient()

    candidates = await expansion_module._graph_expansion_candidates(
        client=client,
        plan=plan,
        search_filter=search_module.SearchFilter(
            node_types=("task",),
            project_ids=("project_123",),
        ),
        seed_candidates=[
            RetrievalCandidate(
                id="task-seed",
                type="task",
                name="Seed Task",
                content="seed",
                score=1.0,
                source=None,
                metadata={},
                project_id="project_123",
            )
        ],
        limit=2,
    )

    assert [candidate.id for candidate in candidates] == ["related-node"]
    assert all("FROM mentions" not in query for query, _ in client.calls)
    relation_calls = [
        (query, params) for query, params in client.calls if "FROM relates_to" in query
    ]
    assert relation_calls
    assert relation_calls[0][1]["limit"] == expansion_module._graph_expansion_fetch_limit(2)
    assert "LIMIT $limit" in relation_calls[0][0]


@pytest.mark.asyncio
async def test_graph_expansion_uses_mentions_for_episode_seeds_with_limit() -> None:
    plan = build_context_retrieval_plan(
        query="recent episode followup",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["episode"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
        limit=12,
    )
    client = _GraphExpansionClient()

    candidates = await expansion_module._graph_expansion_candidates(
        client=client,
        plan=plan,
        search_filter=search_module.SearchFilter(
            node_types=("task",),
            project_ids=("project_123",),
        ),
        seed_candidates=[
            RetrievalCandidate(
                id="episode-seed",
                type="episode",
                name="Seed Episode",
                content="seed",
                score=1.0,
                source=None,
                metadata={},
                project_id="project_123",
                kind=CandidateKind.EPISODE,
            )
        ],
        limit=2,
    )

    assert [candidate.id for candidate in candidates] == ["mentioned-node"]
    assert candidates[0].score == pytest.approx(0.58)
    assert candidates[0].metadata["graph_expansion_relationship"] == "MENTIONS"
    assert candidates[0].metadata["graph_expansion_depth"] == 1
    mention_calls = [(query, params) for query, params in client.calls if "FROM mentions" in query]
    assert mention_calls
    assert mention_calls[0][1]["episode_uuids"] == ["episode-seed"]
    assert mention_calls[0][1]["limit"] == expansion_module._graph_expansion_fetch_limit(2)
    assert "LIMIT $limit" in mention_calls[0][0]


@pytest.mark.asyncio
async def test_graph_expansion_walks_relates_to_mentions_from_native_episode_seeds() -> None:
    seed = _native_episode_seed()
    # The shape the entity lanes actually mint: typed by its entity_type, but
    # a node read from the entity table.
    assert seed.type == "episode"
    assert seed.kind is CandidateKind.NODE
    client = _EpisodeMentionsGraphClient()

    candidates = await expansion_module._graph_expansion_candidates(
        client=client,
        plan=_organization_episode_plan(),
        search_filter=search_module.SearchFilter(),
        seed_candidates=[seed],
        limit=4,
    )

    assert [candidate.id for candidate in candidates] == ["native-topic"]
    assert candidates[0].score == pytest.approx(0.58)
    assert candidates[0].metadata["graph_expansion_relationship"] == "MENTIONS"
    assert candidates[0].metadata["graph_expansion_depth"] == 1
    relation_sources = [
        params["source_uuids"]
        for query, params in client.calls
        if "FROM relates_to" in query and "source_uuids" in params
    ]
    assert ["native-episode"] in relation_sources
    assert all(
        "native-episode" not in (params.get("episode_uuids") or [])
        for query, params in client.calls
        if "FROM mentions" in query
    )


@pytest.mark.asyncio
async def test_graph_expansion_routes_each_episode_shape_to_its_own_mentions() -> None:
    client = _EpisodeMentionsGraphClient()

    candidates = await expansion_module._graph_expansion_candidates(
        client=client,
        plan=_organization_episode_plan(),
        search_filter=search_module.SearchFilter(),
        seed_candidates=[_archived_episode_seed(), _native_episode_seed()],
        limit=4,
    )

    assert sorted(candidate.id for candidate in candidates) == ["archived-topic", "native-topic"]
    assert all(
        candidate.metadata["graph_expansion_relationship"] == "MENTIONS" for candidate in candidates
    )
    mention_episodes = [
        params["episode_uuids"] for query, params in client.calls if "FROM mentions" in query
    ]
    assert mention_episodes == [["archived-episode"]]
    relation_sources = [
        params["source_uuids"]
        for query, params in client.calls
        if "FROM relates_to" in query and "source_uuids" in params
    ]
    assert relation_sources
    assert all(sources == ["native-episode"] for sources in relation_sources)


@pytest.mark.asyncio
async def test_context_search_surfaces_topics_mentioned_by_native_episodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Runtime:
        client = _EpisodeMentionsGraphClient()

    async def fake_runtime(_organization_id: str, **_kwargs: object) -> Runtime:
        return Runtime()

    async def fake_node_fulltext(**_kwargs: object) -> list[RetrievalCandidate]:
        return [_native_episode_seed()]

    async def no_raw_memories(**_kwargs: object) -> list[RawMemory]:
        return []

    monkeypatch.setattr(database_module, "get_surreal_graph_runtime", fake_runtime)
    monkeypatch.setattr(source_module, "_node_fulltext_candidates", fake_node_fulltext)

    response = await search_module.context_search(
        plan=_organization_episode_plan(),
        types=["episode", "topic"],
        facet=ContextFacet.RECENT_MEMORY,
        limit=5,
        raw_memory_recall_fn=no_raw_memories,
    )

    assert response.filters["candidate_source_degraded"] is False

    by_id = {result.id: result for result in response.results}
    assert "native-episode" in by_id
    assert "native-topic" in by_id
    topic_metadata = by_id["native-topic"].metadata
    assert topic_metadata["graph_expansion_relationship"] == "MENTIONS"
    assert RetrievalSignal.GRAPH_EXPANSION.value in topic_metadata["retrieval_signals"]


@pytest.mark.asyncio
async def test_graph_expansion_ranks_typed_edges_above_generic_edges() -> None:
    plan = build_context_retrieval_plan(
        query="active task followup",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
        limit=12,
    )

    candidates = await expansion_module._graph_expansion_candidates(
        client=_WeightedGraphExpansionClient(),
        plan=plan,
        search_filter=search_module.SearchFilter(project_ids=("project_123",)),
        seed_candidates=[
            RetrievalCandidate(
                id="task-seed",
                type="task",
                name="Seed Task",
                content="seed",
                score=1.0,
                source=None,
                metadata={},
                project_id="project_123",
            )
        ],
        limit=2,
    )

    assert [candidate.id for candidate in candidates] == [
        "decision-node",
        "generic-node",
    ]
    assert candidates[0].score > candidates[1].score
    assert candidates[0].metadata["graph_expansion_relationship"] == "DECIDES"
    assert candidates[0].metadata["graph_expansion_depth"] == 1
    assert candidates[1].metadata["graph_expansion_relationship"] == "RELATED_TO"

    limited_candidates = await expansion_module._graph_expansion_candidates(
        client=_WeightedGraphExpansionClient(),
        plan=plan,
        search_filter=search_module.SearchFilter(project_ids=("project_123",)),
        seed_candidates=[
            RetrievalCandidate(
                id="task-seed",
                type="task",
                name="Seed Task",
                content="seed",
                score=1.0,
                source=None,
                metadata={},
                project_id="project_123",
            )
        ],
        limit=1,
    )

    assert [candidate.id for candidate in limited_candidates] == ["decision-node"]


@pytest.mark.asyncio
async def test_graph_expansion_keeps_strongest_same_depth_path() -> None:
    plan = build_context_retrieval_plan(
        query="active task followup",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK, ContextFacet.RECENT_MEMORY],
        facet_types={
            ContextFacet.ACTIVE_WORK: ["task"],
            ContextFacet.RECENT_MEMORY: ["episode"],
        },
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
        limit=12,
    )

    candidates = await expansion_module._graph_expansion_candidates(
        client=_OverlappingGraphExpansionClient(),
        plan=plan,
        search_filter=search_module.SearchFilter(project_ids=("project_123",)),
        seed_candidates=[
            RetrievalCandidate(
                id="episode-seed",
                type="episode",
                name="Seed Episode",
                content="seed",
                score=1.0,
                source=None,
                metadata={},
                project_id="project_123",
                kind=CandidateKind.EPISODE,
            ),
            RetrievalCandidate(
                id="task-seed",
                type="task",
                name="Seed Task",
                content="seed",
                score=1.0,
                source=None,
                metadata={},
                project_id="project_123",
            ),
        ],
        limit=2,
    )

    assert [candidate.id for candidate in candidates] == ["shared-node"]
    assert candidates[0].score == pytest.approx(1.0)
    assert candidates[0].metadata["graph_expansion_relationship"] == "DECIDES"


@pytest.mark.asyncio
async def test_graph_expansion_applies_depth_decay() -> None:
    plan = replace(
        build_context_retrieval_plan(
            query="active task followup",
            organization_id="org-123",
            facets=[ContextFacet.ACTIVE_WORK],
            facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
            principal_id="user-123",
            project="project_123",
            accessible_projects={"project_123"},
            limit=12,
        ),
        graph_expansion_depth=2,
    )

    candidates = await expansion_module._graph_expansion_candidates(
        client=_DepthGraphExpansionClient(),
        plan=plan,
        search_filter=search_module.SearchFilter(project_ids=("project_123",)),
        seed_candidates=[
            RetrievalCandidate(
                id="task-seed",
                type="task",
                name="Seed Task",
                content="seed",
                score=1.0,
                source=None,
                metadata={},
                project_id="project_123",
            )
        ],
        limit=2,
    )

    assert [candidate.id for candidate in candidates] == [
        "decision-node",
        "intermediate-node",
    ]
    assert candidates[0].score == pytest.approx(0.72)
    assert candidates[0].metadata["graph_expansion_relationship"] == "DECIDES"
    assert candidates[0].metadata["graph_expansion_depth"] == 2
    assert candidates[1].score == pytest.approx(0.64)


def test_graph_expansion_path_score_uses_fallback_and_floor() -> None:
    assert expansion_module._graph_expansion_path_score(
        "UNKNOWN_RELATIONSHIP",
        depth=1,
    ) == pytest.approx(0.64)
    assert expansion_module._graph_expansion_path_score(
        "MENTIONS",
        depth=99,
    ) == pytest.approx(0.1)


@pytest.mark.asyncio
async def test_graph_expansion_uses_shared_community_membership() -> None:
    plan = replace(
        build_context_retrieval_plan(
            query="active task followup",
            organization_id="org-123",
            facets=[ContextFacet.ACTIVE_WORK],
            facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
            principal_id="user-123",
            project="project_123",
            accessible_projects={"project_123"},
            limit=12,
        ),
        graph_expansion_depth=2,
    )
    client = _CommunityGraphExpansionClient()

    candidates = await expansion_module._graph_expansion_candidates(
        client=client,
        plan=plan,
        search_filter=search_module.SearchFilter(project_ids=("project_123",)),
        seed_candidates=[
            RetrievalCandidate(
                id="task-seed",
                type="task",
                name="Seed Task",
                content="seed",
                score=1.0,
                source=None,
                metadata={},
                project_id="project_123",
            )
        ],
        limit=4,
    )

    assert [candidate.id for candidate in candidates] == [
        "community-peer",
        "generic-node",
    ]
    assert candidates[0].score == pytest.approx(0.74)
    assert candidates[0].metadata["graph_expansion_relationship"] == "SHARES_COMMUNITY"
    assert candidates[0].metadata["graph_expansion_community_id"] == "community-auth"
    assert sum('out.entity_type = "community"' in query for query, _ in client.calls) == 1
    assert sum("target_id IN $community_uuids" in query for query, _ in client.calls) == 1


@pytest.mark.asyncio
async def test_vector_candidate_sources_use_embedding_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The bracket read; a project small enough to scan is covered in
    # test_edge_vector_project_scan.
    monkeypatch.setattr(source_module, "EDGE_PROJECT_SCAN_ENTITY_LIMIT", -1)
    plan = build_context_retrieval_plan(
        query="native vectors",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
    )
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=4,
            cache_namespace="retrieval-test",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )
    client = _VectorClient()

    node_candidates, edge_candidates = await source_module._vector_candidate_sources(
        client=client,
        plan=plan,
        search_filter=search_module.SearchFilter(project_ids=("project_123",)),
        embedding_provider=provider,
    )

    assert [candidate.id for candidate in node_candidates] == ["task-vector"]
    assert [candidate.id for candidate in edge_candidates] == ["edge-vector"]
    assert node_candidates[0].score == 0.81
    assert edge_candidates[0].score == 0.72
    assert node_candidates[0].metadata["embedding_metadata"] == provider.metadata.to_dict()
    assert edge_candidates[0].metadata["embedding_metadata"] == provider.metadata.to_dict()
    node_query, node_params = next(call for call in client.calls if "name_embedding" in call[0])
    edge_query, edge_params = next(call for call in client.calls if "fact_embedding" in call[0])
    node_knn = plan.candidate_limits.node_vector
    edge_knn = plan.candidate_limits.edge_vector
    assert f"name_embedding <|{node_knn}, 40|> $query_embedding" in node_query
    assert f"fact_embedding <|{edge_knn}, 40|> $query_embedding" in edge_query
    assert len(node_params["query_embedding"]) == 4
    assert len(edge_params["query_embedding"]) == 4
    assert node_params["project_ids"] == ["project_123"]
    assert edge_params["project_ids"] == ["project_123"]


def test_vector_candidate_fetch_metadata_distinguishes_empty_and_failure() -> None:
    empty = VectorCandidateFetch(
        node_candidates=[],
        edge_candidates=[],
        requested=True,
        attempted=True,
    )
    failed = VectorCandidateFetch(
        node_candidates=[],
        edge_candidates=[],
        requested=True,
        attempted=True,
        failures=("embedding:RuntimeError",),
        reason="embedding_failed",
    )

    assert empty.as_metadata() == {
        "vector_status": "empty",
        "vector_requested": True,
        "vector_attempted": True,
        "vector_degraded": False,
        "vector_candidate_count": 0,
    }
    assert failed.as_metadata()["vector_status"] == "embedding_failed"
    assert failed.as_metadata()["vector_degraded"] is True
    assert failed.as_metadata()["vector_failures"] == ["embedding:RuntimeError"]


@pytest.mark.asyncio
async def test_candidate_source_gather_reports_failures() -> None:
    async def failing_raw_source() -> list[RetrievalCandidate]:
        raise RuntimeError("raw source offline")

    async def invalid_graph_source() -> object:
        return object()

    gathered = await search_module._gather_candidate_sources(
        failing_raw_source(),
        [(RetrievalSignal.NODE_FULLTEXT, invalid_graph_source())],
    )
    raw_source, graph_sources, _raw_failures, _raw_metadata = gathered
    metadata = source_module._candidate_source_metadata((raw_source, *graph_sources))

    assert raw_source.degraded is True
    assert graph_sources[0].degraded is True
    assert metadata["candidate_source_degraded"] is True
    assert metadata["candidate_source_failure_count"] == 2
    assert metadata["candidate_source_failures"] == [
        {"source": "raw_lexical", "error_type": "RuntimeError"},
        {"source": "node_fulltext", "error_type": "invalid:object"},
    ]


@pytest.mark.asyncio
async def test_vector_candidate_sources_report_embedding_failure() -> None:
    plan = build_context_retrieval_plan(
        query="native vectors",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
    )

    class FailingProvider:
        metadata = EmbeddingMetadata(
            provider="failing",
            model="unit-test",
            dimensions=4,
            cache_namespace="retrieval-test",
            tokenizer_estimate_method="utf8-byte-length",
        )

        async def embed_texts(self, *_args: object, **_kwargs: object) -> list[list[float]]:
            raise RuntimeError("provider offline")

    result = await source_module._vector_candidate_sources_detailed(
        client=_VectorClient(),
        plan=plan,
        search_filter=search_module.SearchFilter(project_ids=("project_123",)),
        embedding_provider=FailingProvider(),
    )

    assert result.status == "embedding_failed"
    assert result.degraded is True
    assert result.failures == ("embedding:RuntimeError",)


@pytest.mark.asyncio
async def test_vector_candidate_sources_report_partial_query_failure() -> None:
    plan = build_context_retrieval_plan(
        query="native vectors",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
    )
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=4,
            cache_namespace="retrieval-test",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )

    class PartiallyFailingVectorClient(_VectorClient):
        async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
            if "fact_embedding" in query:
                raise RuntimeError("edge index unavailable")
            return await super().execute_query(query, **params)

    result = await source_module._vector_candidate_sources_detailed(
        client=PartiallyFailingVectorClient(),
        plan=plan,
        search_filter=search_module.SearchFilter(project_ids=("project_123",)),
        embedding_provider=provider,
    )

    assert result.status == "partial"
    assert [candidate.id for candidate in result.node_candidates] == ["task-vector"]
    assert result.edge_candidates == []
    assert result.failures == ("edge_vector:RuntimeError",)


@pytest.mark.asyncio
async def test_vector_candidate_sources_use_configured_knn_effort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(source_module, "EDGE_PROJECT_SCAN_ENTITY_LIMIT", -1)
    monkeypatch.setattr(source_module.core_config, "graph_knn_ef", 96)
    plan = build_context_retrieval_plan(
        query="native vectors",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
    )
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=4,
            cache_namespace="retrieval-test",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )
    client = _VectorClient()

    await source_module._vector_candidate_sources(
        client=client,
        plan=plan,
        search_filter=search_module.SearchFilter(project_ids=("project_123",)),
        embedding_provider=provider,
    )

    node_query = next(call for call in client.calls if "name_embedding" in call[0])[0]
    edge_query = next(call for call in client.calls if "fact_embedding" in call[0])[0]
    node_knn = plan.candidate_limits.node_vector
    edge_knn = plan.candidate_limits.edge_vector
    assert f"name_embedding <|{node_knn}, 96|> $query_embedding" in node_query
    assert f"fact_embedding <|{edge_knn}, 96|> $query_embedding" in edge_query


@pytest.mark.asyncio
async def test_vector_lanes_raise_knn_effort_to_the_seed_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(source_module, "EDGE_PROJECT_SCAN_ENTITY_LIMIT", -1)
    # An HNSW read returns at most `ef` rows, so a deep-search plan whose seed
    # budget outruns the configured effort would silently come back short.
    monkeypatch.setattr(source_module.core_config, "graph_knn_ef", 40)
    plan = build_context_retrieval_plan(
        query="deep search vectors",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
        limit=MAX_RETRIEVAL_LIMIT,
    )
    provider = DeterministicEmbeddingProvider(
        EmbeddingMetadata(
            provider="deterministic",
            model="unit-test",
            dimensions=4,
            cache_namespace="retrieval-test",
            tokenizer_estimate_method="utf8-byte-length",
        )
    )
    client = _VectorClient()

    await source_module._vector_candidate_sources(
        client=client,
        plan=plan,
        search_filter=search_module.SearchFilter(project_ids=("project_123",)),
        embedding_provider=provider,
    )

    node_query = next(call for call in client.calls if "name_embedding" in call[0])[0]
    edge_query = next(call for call in client.calls if "fact_embedding" in call[0])[0]
    assert plan.candidate_limits.node_vector == MAX_RETRIEVAL_LIMIT
    assert f"name_embedding <|{MAX_RETRIEVAL_LIMIT}, {MAX_RETRIEVAL_LIMIT}|>" in node_query
    assert f"fact_embedding <|{MAX_RETRIEVAL_LIMIT}, {MAX_RETRIEVAL_LIMIT}|>" in edge_query
    assert source_module.knn_search_effort(8, 40) == 40


def test_node_record_candidates_keep_top_level_provenance_metadata() -> None:
    candidate = candidate_module._candidate_from_node_record(
        {
            "uuid": "procedure-1",
            "name": "Procedure",
            "entity_type": "procedure",
            "content": "Use native Surreal rows.",
            "project_id": "project_123",
            "source_id": "raw_1",
            "source_ids": ["raw_1", "raw_2"],
            "confidence": 0.91,
            "valid_at": "2026-05-13T12:00:00+00:00",
            "valid_from": "2026-05-13T12:00:00+00:00",
            "valid_to": "2026-05-14T12:00:00+00:00",
            "invalid_at": None,
            "created_by": "alice",
            "modified_by": "nova",
            "attributes": {},
        },
        signal=RetrievalSignal.NODE_FULLTEXT,
        score=0.8,
    )

    assert candidate.source == "raw_1"
    assert candidate.project_id == "project_123"
    assert candidate.metadata["source_id"] == "raw_1"
    assert candidate.metadata["source_ids"] == ["raw_1", "raw_2"]
    assert candidate.metadata["confidence"] == 0.91
    assert candidate.metadata["valid_at"] == "2026-05-13T12:00:00+00:00"
    assert candidate.metadata["valid_from"] == "2026-05-13T12:00:00+00:00"
    assert candidate.metadata["valid_to"] == "2026-05-14T12:00:00+00:00"
    assert candidate.metadata["created_by"] == "alice"
    assert candidate.metadata["modified_by"] == "nova"


def test_edge_record_candidates_keep_top_level_temporal_metadata() -> None:
    candidate = candidate_module._candidate_from_edge_record(
        {
            "uuid": "rel-1",
            "name": "SUPPORTS",
            "fact": "Task supports the plan.",
            "group_id": "org-123",
            "project_id": "project_123",
            "source_ids": ["raw_1"],
            "confidence": 0.88,
            "valid_at": "2026-05-13T12:00:00+00:00",
            "valid_to": "2026-05-14T12:00:00+00:00",
            "invalid_at": "2026-05-15T12:00:00+00:00",
            "expired_at": "2026-05-16T12:00:00+00:00",
            "created_by": "alice",
            "modified_by": "nova",
            "episodes": ["episode_1"],
            "source_node_uuid": "task-1",
            "target_node_uuid": "project-1",
            "attributes": {"source_id": "raw_1"},
        },
        signal=RetrievalSignal.EDGE_FULLTEXT,
        score=0.9,
    )

    assert candidate.project_id == "project_123"
    assert candidate.metadata["source_id"] == "raw_1"
    assert candidate.metadata["source_ids"] == ["raw_1"]
    assert candidate.metadata["confidence"] == 0.88
    assert candidate.metadata["valid_at"] == "2026-05-13T12:00:00+00:00"
    assert candidate.metadata["valid_to"] == "2026-05-14T12:00:00+00:00"
    assert candidate.metadata["invalid_at"] == "2026-05-15T12:00:00+00:00"
    assert candidate.metadata["expired_at"] == "2026-05-16T12:00:00+00:00"
    assert candidate.metadata["created_by"] == "alice"
    assert candidate.metadata["modified_by"] == "nova"
    assert candidate.metadata["episodes"] == ["episode_1"]
    assert candidate.metadata["source_node_uuid"] == "task-1"
    assert candidate.metadata["target_node_uuid"] == "project-1"


@pytest.mark.asyncio
async def test_raw_candidates_sort_by_relevance_across_scopes() -> None:
    plan = build_context_retrieval_plan(
        query="What should Nova recall from the diary for delegated handoff? sibyl",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["session", "episode", "note"]},
        principal_id="user-123",
        project=None,
        accessible_projects=None,
        agent_id="nova",
        limit=8,
    )

    async def fake_recall(**kwargs: object) -> list[RawMemory]:
        if kwargs.get("agent_id") == "nova":
            return [
                RawMemory(
                    id="diary-1",
                    organization_id="org-123",
                    source_id="baseline:agent-diary",
                    principal_id="user-123",
                    agent_id="nova",
                    title="Nova Baseline Diary",
                    raw_content="Nova diary says checkpoint Neon Thread for delegated handoff.",
                    capture_surface="agent_diary",
                    metadata={"agent_id": "nova", "memory_kind": "agent_diary"},
                    score=0.7,
                )
            ]
        return [
            RawMemory(
                id="private-1",
                organization_id="org-123",
                source_id="baseline:delegated-recall",
                principal_id="user-123",
                title="Delegated Recall Baseline",
                raw_content="Delegated recall baseline says Obsidian Spire covers storage.",
                score=0.3,
            ),
            RawMemory(
                id="private-2",
                organization_id="org-123",
                source_id="baseline:personal-memory",
                principal_id="user-123",
                title="Personal Baseline Memory",
                raw_content="Personal baseline memory says remember Amethyst Loom.",
                score=0.2,
            ),
        ]

    raw_fetch = await source_module._recall_raw_candidates(
        plan=plan,
        facet=ContextFacet.RECENT_MEMORY,
        requested_types={"session", "episode", "note"},
        limit=2,
        recall_fn=fake_recall,
    )

    assert [candidate.id for candidate in raw_fetch.candidates] == [
        "raw_memory:diary-1",
        "raw_memory:private-1",
        "raw_memory:private-2",
    ]


@pytest.mark.asyncio
async def test_raw_candidates_recall_accessible_project_scopes_concurrently() -> None:
    plan = build_context_retrieval_plan(
        query="parallel project recall",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["raw_memory"]},
        principal_id="user-123",
        project=None,
        accessible_projects={"project_123", "project_456"},
        limit=8,
    )
    started: list[str | None] = []
    gate = asyncio.Event()

    async def fake_recall(**kwargs: object) -> list[RawMemory]:
        scope_key = kwargs.get("scope_key")
        assert scope_key is None or isinstance(scope_key, str)
        started.append(scope_key)
        if len(started) == 3:
            gate.set()
        await gate.wait()
        memory_scope = MemoryScope.PROJECT if scope_key else MemoryScope.PRIVATE
        return [
            RawMemory(
                id=f"memory-{scope_key or 'private'}",
                organization_id="org-123",
                source_id=f"source-{scope_key or 'private'}",
                principal_id="user-123",
                memory_scope=memory_scope,
                scope_key=scope_key,
                title=f"Memory {scope_key or 'private'}",
                raw_content="parallel recall",
                score=0.5,
            )
        ]

    raw_fetch = await asyncio.wait_for(
        source_module._recall_raw_candidates(
            plan=plan,
            facet=ContextFacet.RECENT_MEMORY,
            requested_types={"raw_memory"},
            limit=2,
            recall_fn=fake_recall,
        ),
        timeout=1,
    )

    assert set(started) == {None, "project_123", "project_456"}
    assert {candidate.id for candidate in raw_fetch.candidates} == {
        "raw_memory:memory-private",
        "raw_memory:memory-project_123",
        "raw_memory:memory-project_456",
    }


@pytest.mark.asyncio
async def test_raw_candidates_degrade_failed_scope_without_dropping_successes() -> None:
    plan = build_context_retrieval_plan(
        query="partial project recall",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["raw_memory"]},
        principal_id="user-123",
        project=None,
        accessible_projects={"project_123", "project_456"},
        limit=8,
    )

    async def fake_recall(**kwargs: object) -> list[RawMemory]:
        scope_key = kwargs.get("scope_key")
        if scope_key == "project_456":
            raise RuntimeError("project recall unavailable")
        assert scope_key is None or isinstance(scope_key, str)
        return [
            RawMemory(
                id=f"memory-{scope_key or 'private'}",
                organization_id="org-123",
                source_id=f"source-{scope_key or 'private'}",
                principal_id="user-123",
                memory_scope=MemoryScope.PROJECT if scope_key else MemoryScope.PRIVATE,
                scope_key=scope_key,
                title=f"Memory {scope_key or 'private'}",
                raw_content="partial recall",
                score=0.5,
            )
        ]

    raw_fetch = await source_module._recall_raw_candidates(
        plan=plan,
        facet=ContextFacet.RECENT_MEMORY,
        requested_types={"raw_memory"},
        limit=2,
        recall_fn=fake_recall,
    )

    assert {candidate.id for candidate in raw_fetch.candidates} == {
        "raw_memory:memory-private",
        "raw_memory:memory-project_123",
    }
    assert raw_fetch.metadata["raw_recall_degraded"] is True
    assert raw_fetch.metadata["raw_recall_failure_count"] == 1
    assert raw_fetch.metadata["raw_recall_failures"] == [
        {"source": "raw_scope_recall", "error_type": "RuntimeError"}
    ]


@pytest.mark.asyncio
async def test_raw_candidates_propagate_cancelled_scope() -> None:
    plan = build_context_retrieval_plan(
        query="cancelled project recall",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["raw_memory"]},
        principal_id="user-123",
        project=None,
        accessible_projects={"project_123"},
        limit=8,
    )

    async def fake_recall(**kwargs: object) -> list[RawMemory]:
        if kwargs.get("scope_key") == "project_123":
            raise asyncio.CancelledError
        return [
            RawMemory(
                id="memory-private",
                organization_id="org-123",
                source_id="source-private",
                principal_id="user-123",
                title="Memory private",
                raw_content="cancelled recall",
                score=0.5,
            )
        ]

    with pytest.raises(asyncio.CancelledError):
        await source_module._recall_raw_candidates(
            plan=plan,
            facet=ContextFacet.RECENT_MEMORY,
            requested_types={"raw_memory"},
            limit=2,
            recall_fn=fake_recall,
        )


@pytest.mark.asyncio
async def test_raw_candidates_filter_lifecycle_hidden_memory() -> None:
    plan = build_context_retrieval_plan(
        query="privacy",
        organization_id="org-123",
        facets=[ContextFacet.RECENT_MEMORY],
        facet_types={ContextFacet.RECENT_MEMORY: ["session", "episode", "note"]},
        principal_id="user-123",
        project=None,
        accessible_projects=None,
        limit=8,
    )

    async def fake_recall(**_: object) -> list[RawMemory]:
        return [
            RawMemory(
                id="hidden-1",
                organization_id="org-123",
                source_id="hidden",
                principal_id="user-123",
                title="Hidden memory",
                raw_content="privacy hidden",
                review_state="hidden",
                score=0.9,
            ),
            RawMemory(
                id="visible-1",
                organization_id="org-123",
                source_id="visible",
                principal_id="user-123",
                title="Visible memory",
                raw_content="privacy visible",
                score=0.5,
            ),
            RawMemory(
                id="superseded-1",
                organization_id="org-123",
                source_id="superseded",
                principal_id="user-123",
                title="Superseded memory",
                raw_content="privacy old",
                metadata={"lifecycle_state": "superseded"},
                score=0.4,
            ),
        ]

    raw_fetch = await source_module._recall_raw_candidates(
        plan=plan,
        facet=ContextFacet.RECENT_MEMORY,
        requested_types={"session", "episode", "note"},
        limit=5,
        recall_fn=fake_recall,
    )

    assert [candidate.id for candidate in raw_fetch.candidates] == ["raw_memory:visible-1"]


class _EdgeFulltextClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, object]]] = []

    async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
        self.calls.append((query, params))
        if "fact @0@" in query:
            return [
                {"uuid": "edge-1", "score": 0.9},
                {"uuid": "edge-drop", "score": 0.8},
                {"uuid": "edge-2", "score": 0.7},
                {"uuid": "edge-3", "score": 0.6},
                {"uuid": "edge-4", "score": 0.5},
            ]
        return [
            {
                "uuid": "edge-4",
                "name": "RELATES_TO",
                "fact": "Later match",
                "group_id": "org-123",
                "episodes": [],
                "attributes": {"project_id": "project_123"},
                "created_at": None,
                "expired_at": None,
                "valid_at": None,
                "invalid_at": None,
                "source_node_uuid": "task-4",
                "target_node_uuid": "pattern-4",
            },
            {
                "uuid": "edge-1",
                "name": "RELATES_TO",
                "fact": "Surreal planner warning",
                "group_id": "org-123",
                "episodes": [],
                "attributes": {"project_id": "project_123"},
                "created_at": None,
                "expired_at": None,
                "valid_at": None,
                "invalid_at": None,
                "source_node_uuid": "task-1",
                "target_node_uuid": "pattern-1",
            },
            {
                "uuid": "edge-3",
                "name": "RELATES_TO",
                "fact": "Third match",
                "group_id": "org-123",
                "episodes": [],
                "attributes": {"project_id": "project_123"},
                "created_at": None,
                "expired_at": None,
                "valid_at": None,
                "invalid_at": None,
                "source_node_uuid": "task-3",
                "target_node_uuid": "pattern-3",
            },
            {
                "uuid": "edge-2",
                "name": "RELATES_TO",
                "fact": "Second match",
                "group_id": "org-123",
                "episodes": [],
                "attributes": {"project_id": "project_123"},
                "created_at": None,
                "expired_at": None,
                "valid_at": None,
                "invalid_at": None,
                "source_node_uuid": "task-2",
                "target_node_uuid": "pattern-2",
            },
        ]


@pytest.mark.asyncio
async def test_edge_fulltext_splits_matches_from_relation_hydration() -> None:
    plan = build_context_retrieval_plan(
        query="surreal planner warning",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
    )
    client = _EdgeFulltextClient()

    candidates = await source_module._edge_fulltext_candidates(
        client=client,
        plan=plan,
        search_filter=search_module.SearchFilter(
            project_ids=("project_123",),
            edge_uuids=("edge-1", "edge-2", "edge-3", "edge-4"),
            edge_types=("RELATES_TO",),
        ),
        limit=3,
    )

    assert [candidate.id for candidate in candidates] == ["edge-1", "edge-2", "edge-3"]
    assert [candidate.score for candidate in candidates] == [0.9, 0.7, 0.6]
    match_query = client.calls[0][0]
    hydrate_query = client.calls[1][0]
    assert "fact @0@" in match_query
    assert "attributes.project_id IN $project_ids" in match_query
    assert "in.project_id IN $project_ids" in match_query
    assert "out.project_id IN $project_ids" in match_query
    assert "uuid IN $edge_uuids" in match_query
    assert "name IN $edge_types" in match_query
    assert client.calls[0][1]["match_limit"] == 32
    assert client.calls[0][1]["project_ids"] == ["project_123"]
    assert "fact @0@" not in hydrate_query
    assert hydrate_query.startswith("RETURN array::flatten([")
    assert "uuid IN $match_uuids_0" in hydrate_query
    assert "LIMIT" not in hydrate_query
    assert client.calls[1][1]["match_uuids_0"] == ["edge-1", "edge-2", "edge-3", "edge-4"]


@pytest.mark.asyncio
async def test_edge_fulltext_hydrates_past_32_matches_in_index_served_clumps() -> None:
    """Neither planner index-serves an `IN` list past 32 values."""

    class _ManyMatches:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, object]]] = []

        async def execute_query(self, query: str, **params: object) -> list[dict[str, object]]:
            self.calls.append((query, params))
            if "fact @0@" in query:
                return [
                    {"uuid": f"edge-{index:02d}", "score": 1 - index / 100} for index in range(70)
                ]
            return [
                {
                    "uuid": uuid,
                    "name": "RELATES_TO",
                    "fact": uuid,
                    "group_id": "org-123",
                    "episodes": [],
                    "attributes": {},
                    "source_node_uuid": "a",
                    "target_node_uuid": "b",
                }
                for name, uuids in params.items()
                if name.startswith("match_uuids_")
                for uuid in reversed(cast("list[str]", uuids))
            ]

    plan = build_context_retrieval_plan(
        query="surreal planner warning",
        organization_id="org-123",
        facets=[ContextFacet.ACTIVE_WORK],
        facet_types={ContextFacet.ACTIVE_WORK: ["task"]},
        principal_id="user-123",
        project="project_123",
        accessible_projects={"project_123"},
    )
    client = _ManyMatches()

    candidates = await source_module._edge_fulltext_candidates(
        client=client, plan=plan, search_filter=search_module.SearchFilter(), limit=10
    )

    hydrate_query, hydrate_params = client.calls[1]
    clumps = {name: value for name, value in hydrate_params.items() if name.startswith("match_")}
    assert [len(value) for value in clumps.values()] == [32, 32, 6]
    assert hydrate_query.count("uuid IN $match_uuids_") == 3
    assert [candidate.id for candidate in candidates] == [
        f"edge-{index:02d}" for index in range(10)
    ]


# --- H6: one shared fusion+ranking core across both retrieval surfaces -------


def _fused_entry(
    candidate: RetrievalCandidate,
    score: float,
) -> tuple[RetrievalCandidate, float, dict[str, object]]:
    return (candidate, score, {"sources": [], "ranks": {}, "original_scores": {}})


def test_context_search_and_hybrid_share_one_query_coverage_core() -> None:
    """Both retrieval surfaces route final ranking through the same function."""

    assert (
        hybrid_module.rank_items_by_query_coverage
        is query_ranking_module.rank_items_by_query_coverage
    )
    assert (
        fusion_module.rank_items_by_query_coverage
        is query_ranking_module.rank_items_by_query_coverage
    )


def test_context_query_coverage_reranks_through_shared_core() -> None:
    """context_search's post-fusion pass calls the shared coverage ranker."""

    calls: list[str] = []
    real = query_ranking_module.rank_items_by_query_coverage

    def spy(query, items, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(query)
        return real(query, items, **kwargs)

    strong = RetrievalCandidate(
        id="strong",
        type="session",
        name="Quarterly billing migration notes",
        content="User: my quarterly billing migration notes covered the rollout.",
        score=1.0,
        source=None,
        metadata={},
    )
    weak = RetrievalCandidate(
        id="weak",
        type="session",
        name="Unrelated",
        content="User: we talked about the weather forecast yesterday.",
        score=1.0,
        source=None,
        metadata={},
    )
    fused = [_fused_entry(weak, 0.9), _fused_entry(strong, 0.8)]

    reranked = fusion_module._apply_query_coverage_to_fused(
        "what quarterly billing migration notes did I write",
        fused,
        temporal_target=None,
        ranker=spy,
    )

    assert calls == ["what quarterly billing migration notes did I write"]
    assert reranked[0][0].id == "strong"
    # Fusion metadata is preserved through the rerank for each candidate.
    assert {candidate.id for candidate, _score, _meta in reranked} == {"strong", "weak"}


def test_context_query_coverage_preserves_base_order_for_thin_query() -> None:
    """A query the coverage core cannot act on leaves the fused order intact."""

    first = RetrievalCandidate(
        id="first",
        type="session",
        name="First",
        content="A grounded lexical session hit.",
        score=1.0,
        source=None,
        metadata={},
    )
    second = RetrievalCandidate(
        id="second",
        type="session",
        name="Second",
        content="Another grounded session hit.",
        score=1.0,
        source=None,
        metadata={},
    )
    fused = [_fused_entry(first, 0.9), _fused_entry(second, 0.8)]

    # Single-keyword query: rank_by_query_coverage does not apply, so the
    # shared core returns the prior order unchanged.
    reranked = fusion_module._apply_query_coverage_to_fused(
        "coffee",
        fused,
        temporal_target=None,
    )

    assert [candidate.id for candidate, _score, _meta in reranked] == ["first", "second"]


def test_context_query_coverage_prefers_valid_at_timestamp() -> None:
    fact = RetrievalCandidate(
        id="fact",
        type="event",
        name="Event: Disney Plus free trial",
        content="Evidence: I started a Disney+ free trial last month.",
        score=1.0,
        source=None,
        metadata={"valid_at": "2026/01/08 09:00"},
        created_at=datetime(2026, 5, 1, tzinfo=UTC),
    )
    captured: list[datetime | None] = []

    def spy(query, items, **kwargs):  # type: ignore[no-untyped-def]
        captured.append(kwargs["timestamp_fn"](fact))
        return items, False, False

    fusion_module._apply_query_coverage_to_fused(
        "Which streaming service did I start using most recently?",
        [_fused_entry(fact, 1.0)],
        temporal_target=None,
        ranker=spy,
    )

    assert captured == [datetime(2026, 1, 8, 9, 0, tzinfo=UTC)]


def test_context_query_coverage_promotes_projected_fact_card() -> None:
    candidates = [
        RetrievalCandidate(
            id="streaming-device",
            type="session",
            name="Streaming advice",
            content="User: I asked about streaming device recommendations for my living room.",
            score=1.0,
            source=None,
            metadata={},
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        RetrievalCandidate(
            id="internet-service",
            type="session",
            name="Internet service",
            content="User: I compared internet service bundles for the apartment.",
            score=0.99,
            source=None,
            metadata={},
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        RetrievalCandidate(
            id="media-cabinet",
            type="session",
            name="Media cabinet",
            content="User: I updated media cabinet cable labels.",
            score=0.98,
            source=None,
            metadata={},
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        RetrievalCandidate(
            id="free-trial-reminders",
            type="session",
            name="Trial reminders",
            content="User: I read about free trial cancellation reminders.",
            score=0.97,
            source=None,
            metadata={},
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        RetrievalCandidate(
            id="movie-snacks",
            type="session",
            name="Movie snacks",
            content="User: I planned movie night snacks for Friday.",
            score=0.96,
            source=None,
            metadata={},
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        RetrievalCandidate(
            id="projected-fact",
            type="event",
            name="Event: I started a Disney free trial last month",
            content=(
                "Evidence: I started a Disney+ free trial last month.\n"
                "Actions: use\n"
                "Categories: media, service\n"
                "Relations: recency\n"
                "Terms: started, disney, free, trial"
            ),
            score=0.75,
            source=None,
            metadata={"valid_at": "2026/01/08 09:00"},
            created_at=datetime(2026, 5, 1, tzinfo=UTC),
        ),
    ]

    reranked = fusion_module._apply_query_coverage_to_fused(
        "Which streaming service did I start using most recently?",
        [_fused_entry(candidate, candidate.score) for candidate in candidates],
        temporal_target=datetime(2026, 1, 10, tzinfo=UTC),
    )

    assert "projected-fact" in [candidate.id for candidate, _score, _meta in reranked[:5]]


def test_scope_decisions_includes_project_less_agent_diary_scope() -> None:
    """Agent recall must reach project-less diaries even with accessible projects.

    Regression: when the principal had any accessible project and the query
    named none, the agent scope was built per accessible project only, so a
    project-less agent diary (the default diary scope) was filtered out of
    context packs. The live context-pack eval's agent-diary case caught it.
    """

    decisions = plan_module._scope_decisions(
        principal_id="user-1",
        project=None,
        accessible_projects=frozenset({"project-a", "project-b"}),
        accessible_teams=frozenset(),
        accessible_delegations=frozenset(),
        agent_id="nova",
    )

    agent_scopes = {(proj, agent) for _decision, proj, agent in decisions if agent == "nova"}
    assert (None, "nova") in agent_scopes
    assert ("project-a", "nova") in agent_scopes


def test_hybrid_query_coverage_rerank_matches_direct_core_call() -> None:
    """hybrid_search ranking output is unchanged: the helper now just delegates."""

    results = [
        (
            {
                "id": "weak",
                "name": "Weather chatter",
                "content": "User: we chatted about the weather forecast.",
            },
            0.9,
        ),
        (
            {
                "id": "strong",
                "name": "Quarterly billing migration notes",
                "content": "User: my quarterly billing migration notes covered the rollout.",
            },
            0.8,
        ),
    ]
    query = "what quarterly billing migration notes did I write"

    via_helper = hybrid_module._apply_query_coverage_rerank(query, list(results))
    via_core = query_ranking_module.rank_items_by_query_coverage(
        query,
        list(results),
        text_fn=hybrid_module._entity_text,
        id_fn=hybrid_module._entity_id,
        timestamp_fn=hybrid_module.get_entity_timestamp,
        temporal_target=None,
    )

    assert [entity["id"] for entity, _score in via_helper[0]] == [
        entity["id"] for entity, _score in via_core[0]
    ]
    assert via_helper[1:] == via_core[1:]


def test_query_coverage_refinement_reuses_candidate_text() -> None:
    """The guarded second pass must not re-tokenize via caller text hooks."""

    results = [
        (
            {
                "id": "weak",
                "name": "Weather chatter",
                "content": "User: we chatted about the weather forecast.",
            },
            0.9,
        ),
        (
            {
                "id": "strong",
                "name": "Quarterly billing migration notes",
                "content": "User: my quarterly billing migration notes covered the rollout.",
            },
            0.8,
        ),
    ]
    calls: list[str] = []

    def text_fn(item: dict[str, str]) -> str:
        calls.append(item["id"])
        return hybrid_module._entity_text(item)

    query_ranking_module.rank_items_by_query_coverage(
        "what quarterly billing migration notes did I write",
        list(results),
        text_fn=text_fn,
        id_fn=hybrid_module._entity_id,
        timestamp_fn=hybrid_module.get_entity_timestamp,
        temporal_target=None,
    )

    assert calls == ["weak", "strong"]


def _truncated_description(content: str) -> str:
    """Mirror how writers derive a description: a hard prefix of the content."""
    return content[:500]


def test_record_content_outranks_truncated_attribute_description() -> None:
    """The stored description is a 500-char prefix and must not shadow the row.

    Writers persist ``description`` as ``content[:500]`` while the full text
    lives in the ``content`` column, so resolving the description first serves a
    mid-word fragment and makes the rest of the record unreachable.
    """
    full_content = "Full decision body. " * 100
    row = {
        "uuid": "decision_1",
        "name": "Decision",
        "content": full_content,
        "description": _truncated_description(full_content),
        "summary": _truncated_description(full_content),
        "attributes": {"description": _truncated_description(full_content)},
    }

    resolved = candidate_module._content_for_record(row, row["attributes"])

    assert resolved == full_content
    assert len(resolved) > 500


def test_node_record_candidate_serves_full_content_over_description() -> None:
    """The reorder has to survive the projection, not just the helper."""
    full_content = "Full decision body. " * 100
    candidate = candidate_module._candidate_from_node_record(
        {
            "uuid": "decision_1",
            "name": "Decision",
            "entity_type": "decision",
            "group_id": "org-123",
            "content": full_content,
            "description": _truncated_description(full_content),
            "attributes": {"description": _truncated_description(full_content)},
        },
        signal=RetrievalSignal.NODE_FULLTEXT,
        score=0.9,
    )

    assert candidate.content == full_content


def test_record_content_resolution_falls_back_through_every_carrier() -> None:
    """Preferring content must not break the rows that only have a fallback."""
    cases: list[tuple[dict[str, object], dict[str, object], str]] = [
        ({"content": "row content"}, {}, "row content"),
        ({}, {"content": "attribute content"}, "attribute content"),
        ({}, {"description": "attribute description"}, "attribute description"),
        ({"description": "row description"}, {}, "row description"),
        ({"summary": "row summary"}, {}, "row summary"),
        ({}, {}, ""),
    ]
    for row, attributes, expected in cases:
        assert candidate_module._content_for_record(
            {**row, "attributes": attributes}, attributes
        ) == (expected)


def test_record_content_resolution_skips_empty_carriers() -> None:
    """Empty strings are absent values, not a reason to stop resolving."""
    row = {"content": "", "description": "", "summary": "row summary"}
    attributes: dict[str, object] = {"content": "", "description": ""}

    assert candidate_module._content_for_record({**row, "attributes": attributes}, attributes) == (
        "row summary"
    )


def test_record_content_column_outranks_attribute_content_copy() -> None:
    """Pin which content carrier wins when a row and its attributes disagree.

    Storage resolves this the same way: entity hydration coalesces the column
    first and the schema maintenance pass writes content ?? attributes.content,
    so free-form metadata must not override the canonical column.
    """
    attributes = {"content": "attribute copy"}
    row = {"uuid": "entity_1", "content": "canonical column", "attributes": attributes}

    assert candidate_module._content_for_record(row, attributes) == "canonical column"


@pytest.mark.asyncio
async def test_restamped_span_stops_surfacing_through_search() -> None:
    """Tighten a parent to private: the search lane must drop its spans.

    This runs the real projection cut, the real restamp, and the real retrieval
    candidate gate end to end, because the unit-level stamp assertions cannot
    catch a drift between what the restamp writes and what the search lane
    reads.
    """
    from sibyl_core.models.entities import Entity, EntityType
    from sibyl_core.projection.passages import plan_entity_passages, restamp_entity_passages

    body_lines = ["# Root", ""]
    for index in range(6):
        body_lines.extend([f"## Section {index}", "", " ".join([f"word{index}"] * 60), ""])
    parent = Entity(
        id="decision_search_lane",
        entity_type=EntityType.DECISION,
        name="A long project decision",
        description="short blurb",
        content="\n".join(body_lines),
        organization_id="org-123",
        created_by="user-alice",
        metadata={
            "memory_scope": "project",
            "scope_key": "project_123",
            "project_id": "project_123",
            "principal_id": "user-alice",
        },
    )
    spans, _ = plan_entity_passages(parent, source_id=parent.id, group_id="org-123")
    assert spans

    class _StoreManager:
        def __init__(self, entities: dict[str, Entity]) -> None:
            self.entities = dict(entities)

        async def get(self, entity_id: str) -> Entity:
            try:
                return self.entities[entity_id]
            except KeyError:
                raise KeyError(entity_id) from None

        async def update(self, entity_id: str, updates: dict[str, object]) -> Entity:
            entity = self.entities[entity_id]
            metadata = dict(entity.metadata or {})
            for key, value in (updates.get("metadata") or {}).items():  # type: ignore[union-attr]
                if value is None:
                    metadata.pop(key, None)
                else:
                    metadata[key] = value
            updated = entity.model_copy(update={"metadata": metadata})
            self.entities[entity_id] = updated
            return updated

    manager = _StoreManager({span.id: span for span in spans})
    span_id = spans[0].id

    def surfaces_for(principal_id: str) -> bool:
        span = manager.entities[span_id]
        candidate = candidate_module._candidate_from_node_record(
            {
                "uuid": span.id,
                "name": span.name,
                "content": span.content,
                "group_id": "org-123",
                "project_id": (span.metadata or {}).get("project_id"),
                "attributes": dict(span.metadata or {}),
            },
            signal=RetrievalSignal.NODE_FULLTEXT,
            score=1.0,
        )
        return candidate_module._candidate_allowed(
            candidate,
            plan=_plan_for(principal_id, "project_123"),
            requested_types=set(),
            facet=None,
        )

    # Before the tighten, a project co-member reads the span.
    assert surfaces_for("user-bob") is True

    tightened = parent.model_copy(
        update={"metadata": {"memory_scope": "private", "principal_id": "user-alice"}}
    )
    restamped = await restamp_entity_passages(
        entity_manager=manager,
        source=tightened,
        created_source_id=parent.id,
    )
    assert restamped == len(spans)

    # After it, the same search-lane gate serves the owner and refuses the
    # stranger, and the span text never reaches the candidate list for them.
    assert surfaces_for("user-alice") is True
    assert surfaces_for("user-bob") is False
