"""Core configuration for Sibyl graph runtimes, LLM, and embedding settings.

This module contains settings required by sibyl-core operations.
Server-specific settings (HTTP and auth middleware) remain in sibyl-server.
"""

import os
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from sibyl_core.backends.surreal.url_schemes import (
    production_surreal_url_problem,
    unsupported_surreal_url_reason,
)
from sibyl_core.credentials import IssuedCredential, env_credential

DEFAULT_LOCAL_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_LOCAL_EMBEDDING_DIMENSIONS = 384
_OPENAI_GRAPH_EMBEDDING_MODEL = "text-embedding-3-small"
_OPENAI_GRAPH_EMBEDDING_DIMENSIONS = 1024
_LOCAL_EMBEDDING_MODEL_DIMENSIONS = {
    "all-minilm-l6-v2": DEFAULT_LOCAL_EMBEDDING_DIMENSIONS,
    DEFAULT_LOCAL_EMBEDDING_MODEL.lower(): DEFAULT_LOCAL_EMBEDDING_DIMENSIONS,
    "baai/bge-m3": 1024,
    "bge-m3": 1024,
}


class CoreConfig(BaseSettings):
    """Core settings for graph operations, LLM, and embeddings.

    These settings are shared across sibyl-core, sibyl-cli, and sibyl-server.
    Server-specific settings are defined separately in sibyl-server.
    """

    model_config = SettingsConfigDict(
        env_prefix="SIBYL_",
        extra="ignore",
        # A validation error would otherwise print the whole settings input,
        # API keys included.
        hide_input_in_errors=True,
    )

    # Environment
    environment: Literal["development", "staging", "production"] = Field(
        default="development",
        description="Runtime environment",
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO",
        description="Logging level",
    )
    server_name: str = Field(
        default="sibyl",
        description="Server/instance name for identification",
    )

    store: Literal["surreal"] = Field(
        default="surreal",
        description="Active persistence runtime for this process",
    )

    validation_receipt_dir: str = Field(
        default_factory=lambda: str(Path.home() / ".sibyl" / "validation-receipts"),
        description="Persistent private receipt directory; share across validation replicas",
    )
    validation_receipt_url: str = Field(
        default="",
        description=(
            "s3://bucket[/prefix][?region=name] receipt store shared across nodes; "
            "replaces validation_receipt_dir when set"
        ),
    )

    # SurrealDB configuration
    surreal_url: str = Field(
        default="",
        description="Explicit SurrealDB connection URL (memory://, surrealkv://, ws://, http://)",
    )
    surreal_data_dir: str = Field(
        default="",
        description="Local SurrealKV data directory when surreal_url is not provided",
    )
    surreal_username: str = Field(
        default="",
        description="SurrealDB username for remote runtimes",
    )
    surreal_password: SecretStr = Field(
        default=SecretStr(""),
        description="SurrealDB password for remote runtimes",
    )
    surreal_token: IssuedCredential = Field(
        default=SecretStr(""),
        description="SurrealDB bearer token for remote runtimes",
    )
    surreal_namespace_prefix: str = Field(
        default="org_",
        description="Namespace prefix for org-scoped SurrealDB data",
    )
    surreal_database: str = Field(
        default="graph",
        description="SurrealDB database name used inside each org namespace",
    )
    surreal_slow_query_ms: float = Field(
        default=500.0,
        ge=0.0,
        description="Log SurrealDB queries at warning level when elapsed time exceeds this threshold.",
    )
    surreal_connect_timeout_seconds: float = Field(
        default=3.0,
        gt=0.0,
        le=120.0,
        description=(
            "Budget for opening one SurrealDB socket, including the websocket handshake. "
            "Applies to remote URLs only; embedded stores open without a budget."
        ),
    )
    surreal_pool_size: int = Field(
        default=8,
        ge=1,
        le=256,
        description=(
            "Concurrent SurrealDB connections per dedicated client. Graph clients are "
            "per organization, so this is the per-org graph pool unless overridden."
        ),
    )
    # The auth and content clients are one pool per process shared by every
    # organization, so they start larger than a per-org graph pool.
    surreal_auth_pool_size: int | None = Field(
        default=16,
        ge=1,
        le=256,
        description=(
            "SurrealDB auth client pool size, shared by all organizations in the process; "
            "unset falls back to surreal_pool_size."
        ),
    )
    surreal_content_pool_size: int | None = Field(
        default=32,
        ge=1,
        le=256,
        description=(
            "SurrealDB content client pool size, shared by all organizations in the "
            "process; unset falls back to surreal_pool_size."
        ),
    )
    surreal_graph_pool_size: int | None = Field(
        default=None,
        ge=1,
        le=256,
        description="Override SurrealDB graph client pool size; defaults to surreal_pool_size.",
    )
    surreal_graph_client_cache_size: int = Field(
        default=64,
        ge=1,
        description="Maximum org-scoped native graph clients kept open per process.",
    )
    surreal_background_client_idle_seconds: float = Field(
        default=300.0,
        ge=0.0,
        description=(
            "How long an organization's background graph pool stays open after its "
            "last background operation, so the next scheduled pass reuses its sockets "
            "instead of handshaking again; 0 closes it as soon as the last user leaves."
        ),
    )
    surreal_background_client_cache_size: int = Field(
        default=64,
        ge=1,
        description=(
            "Most idle background graph pools kept warm per process; the least recently "
            "used beyond this are retired and closed by the pool health sweep."
        ),
    )
    allow_embedded_single_writer: bool = Field(
        default=False,
        description="Allow embedded SurrealDB storage in production for explicit single-writer mode",
    )

    # LLM Provider configuration
    # Mirrors SIBYL_LLM_PROVIDER, which the LLM config source reads per surface.
    # It must accept every provider that source does, or the process fails to
    # start on a valid setting.
    llm_provider: Literal["anthropic", "bedrock", "gemini", "openai"] = Field(
        default="anthropic",
        description="Default LLM provider for every surface",
    )
    llm_model: str = Field(
        default="claude-haiku-5-5",
        description="LLM model for entity extraction",
    )

    consolidation_output_mode: Literal["tool", "native_strict"] = "tool"
    consolidation_openrouter_provider: str | None = None

    consolidation_max_input_chars: int | None = Field(
        default=None,
        gt=0,
        description=(
            "Complete consolidation system, user, and output-schema character budget; "
            "unset uses the memory model's default"
        ),
    )
    consolidation_run_max_tokens: int = Field(
        default=10_000_000,
        gt=0,
        description=(
            "Token ceiling one reflection dream run may reserve across its proposals, "
            "critiques, corrections and individual passes; the run stops admitting work "
            "when the next reservation would cross it"
        ),
    )

    # Anthropic configuration
    anthropic_api_key: IssuedCredential = Field(
        default=SecretStr(""),
        description="Anthropic API key",
    )

    # OpenAI configuration (for embeddings)
    openai_api_key: IssuedCredential = Field(
        default=SecretStr(""),
        description="OpenAI API key for embeddings",
    )
    gemini_api_key: IssuedCredential = Field(
        default=SecretStr(""),
        description="Gemini API key for Google embeddings",
    )

    # Auth primitives used by sibyl-core when the server package is absent.
    jwt_secret: SecretStr = Field(
        default=SecretStr(""),
        description="JWT signing secret",
    )
    jwt_algorithm: str = Field(default="HS256", description="JWT signing algorithm")
    access_token_expire_minutes: int = Field(
        default=60,
        ge=5,
        le=1440,
        description="Access token TTL in minutes",
    )
    refresh_token_expire_days: int = Field(
        default=30,
        ge=1,
        le=365,
        description="Refresh token TTL in days",
    )
    password_pepper: SecretStr = Field(
        default=SecretStr(""),
        description="Optional password pepper",
    )
    password_iterations: int = Field(
        default=310_000,
        ge=100_000,
        le=2_000_000,
        description="PBKDF2-HMAC-SHA256 iterations for local passwords",
    )

    @model_validator(mode="after")
    def check_api_key_fallbacks(self) -> "CoreConfig":
        """Fall back to non-prefixed env vars for API keys."""
        if not self.anthropic_api_key.get_secret_value():
            fallback = env_credential("ANTHROPIC_API_KEY")
            if fallback:
                object.__setattr__(self, "anthropic_api_key", SecretStr(fallback))

        if not self.openai_api_key.get_secret_value():
            fallback = env_credential("OPENAI_API_KEY")
            if fallback:
                object.__setattr__(self, "openai_api_key", SecretStr(fallback))

        if not self.gemini_api_key.get_secret_value():
            fallback = env_credential("GEMINI_API_KEY", "GOOGLE_API_KEY")
            if fallback:
                object.__setattr__(self, "gemini_api_key", SecretStr(fallback))

        if not self.jwt_secret.get_secret_value():
            fallback = os.environ.get("JWT_SECRET", "")
            if fallback:
                object.__setattr__(self, "jwt_secret", SecretStr(fallback))

        if self.graph_embedding_provider == "local":
            if (
                "graph_embedding_model" not in self.model_fields_set
                or self.graph_embedding_model == _OPENAI_GRAPH_EMBEDDING_MODEL
            ):
                object.__setattr__(
                    self,
                    "graph_embedding_model",
                    DEFAULT_LOCAL_EMBEDDING_MODEL,
                )
            if "graph_embedding_dimensions" not in self.model_fields_set:
                dimensions = _local_embedding_dimensions(self.graph_embedding_model)
                if dimensions is not None:
                    object.__setattr__(self, "graph_embedding_dimensions", dimensions)

        _check_bedrock_embedding_dimensions(self)

        # SurrealDB URL checks deliberately stay out of this validator. The
        # client CLI imports this config, and a server URL it never opens
        # must not stop `sibyl --help` from running. The server's Settings
        # refuse a bad URL at startup, and core code that opens a store
        # checks require_serviceable_surreal_url() at that point.

        return self

    # Embedding configuration
    embedding_provider: Literal["openai", "gemini", "bedrock"] = Field(
        default="openai",
        description="Provider for document chunk embeddings",
    )
    embedding_model: str = Field(
        default="text-embedding-3-small",
        description="Document chunk embedding model",
    )
    embedding_dimensions: int = Field(
        default=1536,
        ge=128,
        le=3072,
        description="Document chunk embedding vector dimensions",
    )
    graph_embedding_provider: Literal["openai", "gemini", "local", "bedrock"] = Field(
        default="openai",
        description="Provider for graph node and relationship embeddings",
    )
    graph_embedding_model: str = Field(
        default="text-embedding-3-small",
        description="Graph node and relationship embedding model",
    )
    graph_embedding_dimensions: int = Field(
        default=1024,
        ge=128,
        le=3072,
        description="Graph embedding dimensions; also sizes native Surreal vector indexes",
    )
    graph_embedding_timeout_seconds: float = Field(
        default=20.0,
        ge=0.0,
        le=600.0,
        description="Maximum time to wait for graph embedding provider calls; 0 disables timeout.",
    )
    graph_search_embedding_timeout_seconds: float = Field(
        default=5.0,
        ge=0.0,
        le=120.0,
        description="Maximum time to wait for graph search query embeddings; 0 disables timeout.",
    )
    graph_hnsw_efc: int = Field(
        default=150,
        ge=1,
        le=10_000,
        description="Surreal HNSW graph index EF construction value.",
    )
    graph_hnsw_m: int = Field(
        default=12,
        ge=1,
        le=512,
        description="Surreal HNSW graph index max connections per element.",
    )
    graph_knn_ef: int = Field(
        default=40,
        ge=1,
        le=10_000,
        description=(
            "Floor on the Surreal KNN query effort for graph vector retrieval. An HNSW "
            "read returns at most `ef` rows, so the effective effort is the larger of "
            "this value and the candidate count the lane requested."
        ),
    )

    # Embedding model sweep: re-embeds graph and document chunk vectors whose
    # recorded model differs from the configured one.
    embedding_legacy_vectors: Literal["auto", "adopt", "reembed"] = Field(
        default="auto",
        description=(
            "How the first sweep treats vectors written before Sibyl recorded which model "
            "produced them. auto adopts them only when every recorded vector in the same "
            "plane already matches the configured model; adopt trusts them as the "
            "configured model; reembed replaces them. Read once per plane, then persisted."
        ),
    )
    embedding_sweep_budget_seconds: float = Field(
        default=45.0,
        gt=0.0,
        le=3600.0,
        description="Wall-clock budget one lifecycle pass spends re-embedding one plane.",
    )
    embedding_sweep_page_size: int = Field(
        default=256,
        ge=1,
        le=4096,
        description="Rows the embedding sweep reads from the store per page.",
    )
    embedding_sweep_batch_size: int = Field(
        default=96,
        ge=1,
        le=2048,
        description="Texts the embedding sweep sends to the provider per request.",
    )
    embedding_sweep_concurrency: int = Field(
        default=4,
        ge=1,
        le=64,
        description=(
            "Most embedding requests the sweep keeps in flight; halves on provider "
            "throttling and climbs back after successful requests."
        ),
    )
    embedding_sweep_evidence_wait_seconds: float = Field(
        default=600.0,
        ge=0.0,
        description=(
            "Longest a plane waits for every other organization to publish its "
            "graph evidence (an adoption, or a plane with no evidence of its own) "
            "before it is settled on the evidence published so far; an adoption "
            "settled that way stays provisional until every organization has "
            "published. Organizations still unpublished, and the seconds "
            "remaining, are logged and shown in status."
        ),
    )
    embedding_sweep_verify_interval_seconds: float = Field(
        default=3600.0,
        ge=0.0,
        description=(
            "How long a plane that finished a full sweep for the configured model skips "
            "its table walk. Imports and dimension rebuilds reopen the plane at once."
        ),
    )
    lifecycle_repair_concurrency: int = Field(
        default=4,
        ge=1,
        le=64,
        description=(
            "Organizations the scheduled lifecycle repair pass works on at once. Each "
            "organization still gets its full pass; this only overlaps their waits."
        ),
    )

    # Retrieval: cross-encoder reranking (optional).
    # Requires the `reranking` extra (sentence-transformers); when the extra is
    # absent the path degrades to the fused order rather than raising.
    rerank_enabled: bool = Field(
        default=False,
        description=(
            "Enable cross-encoder reranking after RRF fusion. Optional: requires the "
            "`reranking` extra (sentence-transformers). Adds ~100-200ms latency; no-ops "
            "with a clean fallback when the extra is not installed."
        ),
    )
    rerank_model: str = Field(
        default="cross-encoder/ms-marco-MiniLM-L-6-v2",
        description="Cross-encoder model for reranking (requires the `reranking` extra).",
    )
    rerank_top_k: int = Field(
        default=20,
        ge=1,
        le=100,
        description="Number of top candidates to rerank (rest pass through unchanged).",
    )

    # Retrieval: temporal decay
    temporal_decay_days: float = Field(
        default=365.0,
        gt=0,
        description="Age in days at which the bonus for recent memories has fallen to 37% (1/e).",
    )

    # Ingestion configuration
    chunk_max_tokens: int = Field(
        default=1000,
        description="Maximum tokens per chunk during ingestion",
    )
    chunk_overlap_tokens: int = Field(
        default=100,
        description="Token overlap between chunks",
    )

    @property
    def resolved_surreal_url(self) -> str:
        """Construct the effective SurrealDB connection URL."""
        if self.surreal_url:
            return self.surreal_url
        if self.surreal_data_dir:
            return f"surrealkv://{self.surreal_data_dir}"
        return "memory://"

    def surreal_url_problem(self) -> str | None:
        """Why this config cannot open its SurrealDB store, or None when it can."""
        if self.surreal_url and self.surreal_data_dir:
            return "Configure only one of surreal_url or surreal_data_dir"
        url = self.resolved_surreal_url
        if reason := unsupported_surreal_url_reason(url):
            return reason
        if self.environment == "production" and (
            problem := production_surreal_url_problem(
                url, allow_embedded_single_writer=self.allow_embedded_single_writer
            )
        ):
            return f"CRITICAL: {problem}"
        return None

    def require_serviceable_surreal_url(self) -> str:
        """Return the SurrealDB URL to open, refusing one this runtime must not use."""
        if problem := self.surreal_url_problem():
            raise ValueError(problem)
        return self.resolved_surreal_url

    def surreal_client_pool_size(self, client_kind: Literal["auth", "content", "graph"]) -> int:
        """Return the configured pool size for a SurrealDB client kind."""
        override = {
            "auth": self.surreal_auth_pool_size,
            "content": self.surreal_content_pool_size,
            "graph": self.surreal_graph_pool_size,
        }[client_kind]
        return override or self.surreal_pool_size


def _check_bedrock_embedding_dimensions(config: "CoreConfig") -> None:
    """Refuse to start on a vector size Cohere Embed v4 cannot produce."""
    from sibyl_core.ai.bedrock import COHERE_EMBED_V4_DIMENSIONS

    for provider_field, dimensions_field in (
        ("embedding_provider", "embedding_dimensions"),
        ("graph_embedding_provider", "graph_embedding_dimensions"),
    ):
        dimensions = getattr(config, dimensions_field)
        if (
            getattr(config, provider_field) == "bedrock"
            and dimensions not in COHERE_EMBED_V4_DIMENSIONS
        ):
            supported = ", ".join(str(size) for size in COHERE_EMBED_V4_DIMENSIONS)
            raise ValueError(
                f"SIBYL_{dimensions_field.upper()}={dimensions} cannot be served by Cohere "
                f"Embed v4 on Bedrock; use {supported}"
            )


def _local_embedding_dimensions(model: str) -> int | None:
    return _LOCAL_EMBEDDING_MODEL_DIMENSIONS.get(model.strip().lower())


# Default core config instance
core_config = CoreConfig()

# Alias for backwards compatibility with tools that import 'settings'
settings = core_config


def reload_core_config_from_env() -> CoreConfig:
    """Reload the shared core config in place from current environment variables.

    Modules hold `core_config` by reference, so a caller that sets SIBYL_*
    variables after import (the embedded daemon does) must refresh this
    instance too, or core services keep the import-time values.
    """
    refreshed = CoreConfig()
    core_config.__dict__.update(refreshed.__dict__)
    return core_config
