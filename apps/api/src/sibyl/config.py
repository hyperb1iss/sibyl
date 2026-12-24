"""Configuration management for Sibyl MCP Server."""

import base64
import contextlib
import os
import secrets
from datetime import UTC, datetime
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote, urlsplit, urlunsplit

import structlog
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from sibyl.cron_schedule import parse_cron
from sibyl_core.backends.s3_archive_store import parse_s3_archive_url
from sibyl_core.backends.s3_receipt_store import parse_s3_receipt_url
from sibyl_core.backends.surreal.url_schemes import (
    is_embedded_surreal_url,
    production_surreal_url_problem,
    unsupported_surreal_url_reason,
)
from sibyl_core.integration import is_clean_server_url

_log = structlog.get_logger()

# Persisted auto-generated JWT key (same pattern as settings.key in crypto.py)
_JWT_KEY_FILE = Path.home() / ".sibyl" / "jwt.key"
_EXTRA_OIDC_PROVIDER_NAMES = {"github", "google"}
_EXTRA_OIDC_ISSUER_HOSTS = {"github.com", "accounts.google.com"}
DEFAULT_LOCAL_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_LOCAL_EMBEDDING_DIMENSIONS = 384
# Matches the HS256 output width, and what `openssl rand -hex 32` produces.
MINIMUM_PRODUCTION_JWT_SECRET_BYTES = 32
# Redis database that holds rate-limit counters when the storage URL is
# derived from the coordination settings; the Helm chart's rateLimitDb default.
RATE_LIMIT_REDIS_DB = 4
_OPENAI_GRAPH_EMBEDDING_MODEL = "text-embedding-3-small"
_OPENAI_GRAPH_EMBEDDING_DIMENSIONS = 1024
_LOCAL_EMBEDDING_MODEL_DIMENSIONS = {
    "all-minilm-l6-v2": DEFAULT_LOCAL_EMBEDDING_DIMENSIONS,
    DEFAULT_LOCAL_EMBEDDING_MODEL.lower(): DEFAULT_LOCAL_EMBEDDING_DIMENSIONS,
    "baai/bge-m3": 1024,
    "bge-m3": 1024,
}


def _local_embedding_dimensions(model: str) -> int | None:
    return _LOCAL_EMBEDDING_MODEL_DIMENSIONS.get(model.strip().lower())


def _url_host(host: str) -> str:
    """A bind host as it appears in a URL: wildcards become localhost, IPv6 is bracketed."""
    host = host.strip()
    if host in {"0.0.0.0", "::", "[::]", ""}:
        return "localhost"
    if host.startswith("["):
        return host
    try:
        address = ip_address(host)
    except ValueError:
        return host
    if address.version == 6:
        # RFC 6874: a zone ID's % is itself percent-encoded inside the brackets.
        return f"[{host.replace('%', '%25')}]"
    return host


class OIDCProviderSettings(BaseModel):
    name: str
    issuer: str
    client_id: str
    client_secret_env: str
    organization_slug: str
    scopes: list[str] = Field(default_factory=lambda: ["openid", "profile", "email"])
    role_claim_override: str | None = None

    @field_validator("name", "issuer", "client_id", "client_secret_env", "organization_slug")
    @classmethod
    def strip_required_string(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("OIDC provider fields must not be empty")
        return stripped

    @field_validator("role_claim_override")
    @classmethod
    def strip_optional_string(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None

    @field_validator("scopes")
    @classmethod
    def normalize_scopes(cls, value: list[str]) -> list[str]:
        scopes = [scope.strip() for scope in value if scope.strip()]
        if "openid" not in scopes:
            raise ValueError("OIDC provider scopes must include openid")
        return scopes

    @property
    def is_extra_provider(self) -> bool:
        normalized_name = self.name.strip().lower().replace("_", "-")
        issuer_host = urlsplit(self.issuer).netloc.lower()
        return (
            normalized_name in _EXTRA_OIDC_PROVIDER_NAMES or issuer_host in _EXTRA_OIDC_ISSUER_HOSTS
        )


class OIDCSettings(BaseModel):
    providers: list[OIDCProviderSettings] = Field(default_factory=list)
    role_claim: str = "roles"
    redirect_uri_base: str = ""
    session_minutes: int = Field(default=60, ge=5, le=1440)
    silent_refresh_enabled: bool = False
    extra_providers_enabled: bool = False

    @field_validator("role_claim", "redirect_uri_base")
    @classmethod
    def strip_string(cls, value: str) -> str:
        return value.strip()

    @model_validator(mode="after")
    def validate_provider_names(self) -> "OIDCSettings":
        names = [provider.name.lower() for provider in self.providers]
        if len(names) != len(set(names)):
            raise ValueError("OIDC provider names must be unique")
        return self


class EvalIssuerSettings(BaseModel):
    """Server-owned trust for one experiment's outcome issuer."""

    issuer_id: str = Field(min_length=1)
    organization_id: str = Field(min_length=1)
    experiment_id: str = Field(min_length=1)
    experiment_revision: str = Field(min_length=1)
    public_key_base64: str
    controller_policy_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("public_key_base64")
    @classmethod
    def validate_public_key(cls, value: str) -> str:
        try:
            decoded = base64.b64decode(value, validate=True)
        except ValueError as exc:
            raise ValueError("eval issuer public key must be base64") from exc
        if len(decoded) != 32:
            raise ValueError("eval issuer requires a 32-byte Ed25519 public key")
        return value


def _get_or_create_jwt_secret() -> str:
    """Read persisted JWT secret from ~/.sibyl/jwt.key, or generate and save one."""
    if _JWT_KEY_FILE.exists():
        try:
            key = _JWT_KEY_FILE.read_text().strip()
            if key:
                return key
        except Exception as e:
            _log.warning("Failed to read JWT key file", error=str(e))

    key = secrets.token_hex(32)
    _log.info("Auto-generated JWT secret for development", path=str(_JWT_KEY_FILE))
    try:
        _JWT_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
        _JWT_KEY_FILE.write_text(key)
        _JWT_KEY_FILE.chmod(0o600)
    except Exception as e:
        _log.warning("Failed to persist JWT key", error=str(e))

    return key


def _redis_url_with_password(url: str, password: str) -> str:
    """Inject the Redis password into a redis:// URL when it omits auth."""
    parsed = urlsplit(url)
    if parsed.scheme != "redis" or "@" in parsed.netloc or not password:
        return url

    return urlunsplit(
        (
            parsed.scheme,
            f":{quote(password, safe='')}@{parsed.netloc}",
            parsed.path,
            parsed.query,
            parsed.fragment,
        )
    )


# Peers trusted to report the client address when nothing is configured. Both
# loopback forms, matching uvicorn 0.53 and later, so a local proxy counts
# the same whether it reaches the server over IPv4 or IPv6.
LOOPBACK_FORWARDED_ALLOW_IPS = ("127.0.0.1", "::1")
TRUST_EVERY_FORWARDING_PEER = "*"


def parse_forwarded_allow_ips(value: object) -> list[str]:
    """Normalize trusted proxy entries: IPs and CIDRs, or `*` alone.

    Returns an empty list for empty input. Uvicorn quietly treats anything it
    cannot parse as a literal that never matches a peer address, so a typo
    would silently leave every login on the proxy's bucket. Rejecting it here
    makes the mistake fail at startup.
    """
    if value is None:
        entries: list[str] = []
    elif isinstance(value, str):
        entries = value.split(",")
    elif isinstance(value, list | tuple):
        entries = [str(item) for item in value]
    else:
        raise ValueError("forwarded_allow_ips must be a comma-separated string or a list")

    cleaned = [entry.strip() for entry in entries if entry.strip()]
    if TRUST_EVERY_FORWARDING_PEER in cleaned:
        if len(cleaned) > 1:
            raise ValueError(
                "forwarded_allow_ips '*' trusts every peer and cannot be combined with other entries"
            )
        return [TRUST_EVERY_FORWARDING_PEER]

    normalized: list[str] = []
    for entry in cleaned:
        try:
            # Strict, like uvicorn: a range with host bits set would parse here but
            # match nothing there, so both sides must reject it.
            address = ip_network(entry) if "/" in entry else ip_address(entry)
        except ValueError as exc:
            hint = ""
            if "/" in entry:
                with contextlib.suppress(ValueError):
                    hint = f" (did you mean {ip_network(entry, strict=False)}?)"
            raise ValueError(
                f"forwarded_allow_ips entry {entry!r} is not an IP address or CIDR range{hint}"
            ) from exc
        normalized.append(str(address))
    return list(dict.fromkeys(normalized))


def _default_forwarded_allow_ips() -> list[str]:
    # Only consulted while SIBYL_FORWARDED_ALLOW_IPS is unset. Sibyl always hands
    # uvicorn an explicit list, which makes uvicorn ignore its own variable, so
    # deployments that already set FORWARDED_ALLOW_IPS keep working through here.
    try:
        configured = parse_forwarded_allow_ips(os.environ.get("FORWARDED_ALLOW_IPS"))
    except ValueError as exc:
        raise ValueError(f"FORWARDED_ALLOW_IPS: {exc}") from exc
    return configured or list(LOOPBACK_FORWARDED_ALLOW_IPS)


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_prefix="SIBYL_",
        extra="ignore",
        # A validation error would otherwise print the whole settings input,
        # API keys and database passwords included.
        hide_input_in_errors=True,
    )

    # Server configuration
    environment: Literal["development", "staging", "production"] = Field(
        default="development",
        description="Runtime environment (development, staging, production)",
    )
    server_name: str = Field(default="sibyl", description="MCP server name")
    server_host: str = Field(default="localhost", description="Server bind host")
    server_port: int = Field(default=3334, description="Server bind port")
    minimum_client_version: str | None = Field(
        default=None,
        description=(
            "Oldest CLI version this server accepts. Advertised to clients, which refuse "
            "to run below it. Unset means no floor is enforced: drift is still reported, "
            "but an old client is never blocked. Raise it deliberately when a breaking "
            "change lands, never as a routine release step."
        ),
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO",
        description="Logging level",
    )
    store: Literal["surreal"] = Field(
        default="surreal",
        description="Active persistence runtime for this process",
    )
    auth_store: Literal["surreal"] = Field(
        default="surreal",
        description="Active auth persistence runtime for this process",
    )
    coordination_backend: Literal["auto", "local", "redis"] = Field(
        default="auto",
        description="Coordination backend for jobs, locks, pub/sub, and pending state",
    )
    # Read at runtime through CoreConfig; declared here so a malformed URL
    # stops the server at startup instead of at the first validation.
    validation_receipt_url: str = Field(
        default="",
        description="s3://bucket[/prefix][?region=name] shared validation receipt store",
    )

    # Auth configuration
    disable_auth: bool = Field(
        default=False,
        description="Disable auth enforcement (dev mode only)",
    )
    public_signups_enabled: bool = Field(
        default=False,
        description="Allow self-serve local account creation after initial setup",
    )
    local_auth_enabled: bool = Field(
        default=False,
        description="Enable local username/password login outside setup and break-glass flows",
    )
    break_glass_enabled: bool = Field(
        default=False,
        description="Treat local auth as an active break-glass access path",
    )

    @property
    def sso_only_instance(self) -> bool:
        """Identity is delegated entirely to OIDC.

        On such an instance the first SSO login IS the setup, so setup
        mode must never unlock local signup, local login, or
        unauthenticated configuration: that window is claimable by
        whoever reaches the URL first (#456).
        """
        return bool(self.oidc.providers) and not self.local_auth_enabled

    break_glass_allowed_ips: list[str] = Field(
        default_factory=list,
        description="Optional CIDR ranges allowed to use break-glass local auth",
    )
    break_glass_expires_at: datetime | None = Field(
        default=None,
        description="UTC timestamp after which break-glass local auth is denied",
    )
    oidc: OIDCSettings = Field(
        default_factory=OIDCSettings,
        description="OpenID Connect provider and session settings",
    )

    @field_validator("break_glass_allowed_ips")
    @classmethod
    def validate_break_glass_allowed_ips(cls, value: list[str]) -> list[str]:
        cidrs = [cidr.strip() for cidr in value if cidr.strip()]
        for cidr in cidrs:
            ip_network(cidr, strict=False)
        return cidrs

    @field_validator("break_glass_expires_at")
    @classmethod
    def normalize_break_glass_expires_at(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def validate_security_settings(self) -> "Settings":
        """Prevent insecure settings in production."""
        if "auth_store" not in self.model_fields_set:
            object.__setattr__(self, "auth_store", "surreal")
        if "local_auth_enabled" not in self.model_fields_set and self.environment == "development":
            object.__setattr__(self, "local_auth_enabled", True)
        if self.environment == "production":
            if self.disable_auth:
                raise ValueError(
                    "CRITICAL: disable_auth=True is forbidden in production environment. "
                    "Set SIBYL_ENVIRONMENT=development to use disable_auth for testing."
                )
            if self.auth_store == "surreal" and (
                problem := production_surreal_url_problem(
                    self.resolved_surreal_url,
                    allow_embedded_single_writer=self.allow_embedded_single_writer,
                )
            ):
                raise ValueError(f"CRITICAL: {problem}")
            if self.cookie_secure is False:
                raise ValueError(
                    "CRITICAL: cookie_secure=False is forbidden in production. "
                    "Use Secure cookies for production auth sessions."
                )
            if self.auth_store == "surreal":
                insecure_pairs = {
                    ("root", "sibyl_dev"),
                    ("root", "root"),
                    ("change-me", "change-me-strong-password"),
                }
                if (
                    self.surreal_username,
                    self.surreal_password.get_secret_value(),
                ) in insecure_pairs:
                    raise ValueError(
                        "CRITICAL: Default SurrealDB credentials are forbidden in production. "
                        "Set SIBYL_SURREAL_USERNAME and SIBYL_SURREAL_PASSWORD to secure values."
                    )
        return self

    @model_validator(mode="after")
    def validate_oidc_settings(self) -> "Settings":
        if not self.oidc.extra_providers_enabled:
            blocked = [
                provider.name for provider in self.oidc.providers if provider.is_extra_provider
            ]
            if blocked:
                joined = ", ".join(sorted(blocked))
                raise ValueError(
                    f"OIDC extra providers require oidc.extra_providers_enabled=true: {joined}"
                )
        return self

    jwt_secret: SecretStr = Field(
        default=SecretStr(""),
        description="JWT signing secret (required for auth)",
    )
    jwt_algorithm: str = Field(default="HS256", description="JWT signing algorithm")
    eval_issuers: list[EvalIssuerSettings] = Field(
        default_factory=list,
        description="Trusted outcome issuers scoped to registered eval experiments",
    )
    access_token_expire_minutes: int = Field(
        default=60, ge=5, le=1440, description="Access token TTL (minutes, default 1 hour)"
    )
    refresh_token_expire_days: int = Field(
        default=30, ge=1, le=365, description="Refresh token TTL (days, default 30 days)"
    )

    github_client_id: SecretStr = Field(default=SecretStr(""), description="GitHub OAuth client id")
    github_client_secret: SecretStr = Field(
        default=SecretStr(""), description="GitHub OAuth client secret"
    )

    # Public URL - single source of truth for all external URLs
    # When using Kong/ingress, both API and frontend are on the same domain
    public_url: str = Field(
        default="http://localhost:3337",
        description="Public base URL for the application (used for OAuth callbacks, redirects)",
    )

    # These are derived from public_url by default but can be overridden if needed
    server_url: str = Field(
        default="",
        description="Override API base URL (defaults to public_url)",
    )
    frontend_url: str = Field(
        default="",
        description="Override frontend base URL (defaults to public_url)",
    )

    @model_validator(mode="after")
    def derive_urls_from_public(self) -> "Settings":
        """Derive server_url and frontend_url from public_url if not explicitly set."""
        if not self.server_url:
            if "public_url" in self.model_fields_set:
                object.__setattr__(self, "server_url", self.public_url.rstrip("/"))
            else:
                object.__setattr__(
                    self, "server_url", f"http://{_url_host(self.server_host)}:{self.server_port}"
                )
        if not self.frontend_url:
            object.__setattr__(self, "frontend_url", self.public_url.rstrip("/") + "/")
        # Every connect surface hands these URLs to users and their shells, so
        # credentials, queries, fragments and whitespace are refused at boot.
        for field in ("public_url", "server_url", "frontend_url"):
            value = getattr(self, field)
            if value and not is_clean_server_url(value):
                raise ValueError(
                    f"{field} must be an http(s) URL without credentials, a query, a "
                    f"fragment or whitespace, not {value!r}"
                )
        return self

    cookie_domain: str | None = Field(
        default=None,
        description="Cookie domain override (optional; defaults to host-only cookies)",
    )
    cookie_secure: bool | None = Field(
        default=None,
        description="Force Secure cookies on/off (default: auto based on server_url https)",
    )
    allow_embedded_single_writer: bool = Field(
        default=False,
        description="Allow embedded SurrealDB storage in production for explicit single-writer mode",
    )

    password_pepper: SecretStr = Field(
        default=SecretStr(""),
        description="Optional password pepper to harden hash storage (recommended in prod)",
    )
    password_iterations: int = Field(
        default=310_000,
        ge=100_000,
        le=2_000_000,
        description="PBKDF2-HMAC-SHA256 iterations for local passwords",
    )

    mcp_auth_mode: Literal["auto", "on", "off"] = Field(
        default="auto",
        description=("Require Bearer auth for MCP endpoints. auto=enforce when JWT secret is set."),
    )

    # Rate limiting configuration
    rate_limit_enabled: bool = Field(
        default=True,
        description="Enable rate limiting on API endpoints",
    )
    rate_limit_default: str = Field(
        default="100/minute",
        description="Default rate limit for API endpoints (e.g., '100/minute', '1000/hour')",
    )
    rate_limit_storage: str = Field(
        default="memory://",
        description=(
            "Rate limit storage backend (memory://, redis://host:port/db). Unset under Redis "
            "coordination, it derives redis://<redis_host>:<redis_port>/4 so every replica "
            "counts against one limit; unset otherwise, it is memory://."
        ),
    )
    forwarded_allow_ips: Annotated[list[str], NoDecode] = Field(
        default_factory=_default_forwarded_allow_ips,
        validate_default=True,
        description=(
            "Comma-separated IPs and CIDR ranges of reverse proxies trusted to report the "
            "client address through X-Forwarded-For. Rate limits, audit logs, sessions, and "
            "the break-glass allowlist all key on the address this resolves. Empty means "
            "loopback only; while unset, uvicorn's own FORWARDED_ALLOW_IPS applies if set. "
            "'*' trusts every peer, so any client can choose its address."
        ),
    )

    @field_validator("forwarded_allow_ips", mode="before")
    @classmethod
    def normalize_forwarded_allow_ips(cls, value: object) -> list[str]:
        # A set value wins even when it is empty, which means loopback only. The
        # default factory has already applied FORWARDED_ALLOW_IPS when it is unset.
        return parse_forwarded_allow_ips(value) or list(LOOPBACK_FORWARDED_ALLOW_IPS)

    metrics_scrape_token: SecretStr = Field(
        default=SecretStr(""),
        description="Bearer token required for the root /metrics scrape endpoint outside local dev",
    )

    # Email configuration
    resend_api_key: SecretStr = Field(
        default=SecretStr(""),
        description="Resend API key for transactional emails",
    )
    smtp_host: str = Field(default="", description="SMTP host for transactional emails")
    smtp_port: int = Field(default=587, ge=1, le=65535, description="SMTP port")
    smtp_username: str = Field(default="", description="SMTP authentication username")
    smtp_password: SecretStr = Field(
        default=SecretStr(""),
        description="SMTP authentication password",
    )
    smtp_starttls: bool = Field(default=True, description="Use STARTTLS for SMTP")
    smtp_ssl: bool = Field(default=False, description="Use implicit TLS for SMTP")
    smtp_timeout_seconds: float = Field(
        default=20.0,
        ge=1.0,
        le=120.0,
        description="SMTP connection timeout in seconds",
    )
    email_from: str = Field(
        default="Sibyl <noreply@sibyl.dev>",
        description="Default from address for emails",
    )
    email_outbox_path: str = Field(
        default="",
        description="Optional JSONL outbox path for local/staging email capture",
    )

    redis_jobs_db: int = Field(
        default=1,
        description="Redis database number for job queue",
    )
    redis_host: str = Field(
        default="127.0.0.1",
        description="Redis/Valkey host for jobs, locks, and pub/sub",
    )
    redis_port: int = Field(default=6381, description="Redis/Valkey port")
    redis_password: SecretStr = Field(
        default=SecretStr(""),
        description="Redis/Valkey password",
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
    surreal_token: SecretStr = Field(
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
    # organization, so they start larger than a per-org graph pool. Keep these
    # in step with CoreConfig.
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
    surreal_pool_health_interval_seconds: float = Field(
        default=30.0,
        gt=0.0,
        description=(
            "Seconds between shared SurrealDB pool health sweeps, which drop dead "
            "sockets so a request never pays the reconnect."
        ),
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

    # Anthropic configuration (SIBYL_ANTHROPIC_API_KEY or ANTHROPIC_API_KEY)
    anthropic_api_key: SecretStr = Field(
        default=SecretStr(""),
        description="Anthropic API key",
    )

    # OpenAI configuration (SIBYL_OPENAI_API_KEY or OPENAI_API_KEY)
    openai_api_key: SecretStr = Field(
        default=SecretStr(""), description="OpenAI API key for embeddings"
    )

    # Gemini configuration (SIBYL_GEMINI_API_KEY, GEMINI_API_KEY, or GOOGLE_API_KEY)
    gemini_api_key: SecretStr = Field(
        default=SecretStr(""), description="Gemini API key for Google embeddings"
    )

    @model_validator(mode="after")
    def check_api_key_fallbacks(self) -> "Settings":
        """Fall back to non-prefixed env vars for API keys."""
        if "auth_store" not in self.model_fields_set:
            object.__setattr__(self, "auth_store", "surreal")
        if "local_auth_enabled" not in self.model_fields_set and self.environment == "development":
            object.__setattr__(self, "local_auth_enabled", True)

        # Anthropic: check ANTHROPIC_API_KEY if SIBYL_ANTHROPIC_API_KEY not set
        if not self.anthropic_api_key.get_secret_value():
            fallback = os.environ.get("ANTHROPIC_API_KEY", "")
            if fallback:
                object.__setattr__(self, "anthropic_api_key", SecretStr(fallback))

        # OpenAI: check OPENAI_API_KEY if SIBYL_OPENAI_API_KEY not set
        if not self.openai_api_key.get_secret_value():
            fallback = os.environ.get("OPENAI_API_KEY", "")
            if fallback:
                object.__setattr__(self, "openai_api_key", SecretStr(fallback))

        # Gemini: check GEMINI_API_KEY then GOOGLE_API_KEY if SIBYL_GEMINI_API_KEY not set
        if not self.gemini_api_key.get_secret_value():
            fallback = os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", "")
            if fallback:
                object.__setattr__(self, "gemini_api_key", SecretStr(fallback))

        # GitHub OAuth: fall back to non-prefixed env vars
        if not self.github_client_id.get_secret_value():
            fallback = os.environ.get("GITHUB_CLIENT_ID", "")
            if fallback:
                object.__setattr__(self, "github_client_id", SecretStr(fallback))

        if not self.github_client_secret.get_secret_value():
            fallback = os.environ.get("GITHUB_CLIENT_SECRET", "")
            if fallback:
                object.__setattr__(self, "github_client_secret", SecretStr(fallback))

        # JWT: fall back to non-prefixed env vars, auto-generate in dev
        if not self.jwt_secret.get_secret_value():
            fallback = os.environ.get("JWT_SECRET", "")
            if fallback:
                object.__setattr__(self, "jwt_secret", SecretStr(fallback))
            elif self.environment != "production":
                object.__setattr__(self, "jwt_secret", SecretStr(_get_or_create_jwt_secret()))

        if self.surreal_url and self.surreal_data_dir:
            raise ValueError("Configure only one of surreal_url or surreal_data_dir")
        if self.surreal_url and (reason := unsupported_surreal_url_reason(self.surreal_url)):
            raise ValueError(reason)
        if self.validation_receipt_url:
            parse_s3_receipt_url(self.validation_receipt_url)
        if self.backup_archive_url:
            archives = parse_s3_archive_url(self.backup_archive_url)
            if self.validation_receipt_url and archives.overlaps(
                parse_s3_receipt_url(self.validation_receipt_url)
            ):
                # Receipt export lists its whole prefix and retention lists the
                # archive prefix, so neither may contain the other.
                raise ValueError(
                    "Backup archives and validation receipts need separate S3 prefixes"
                )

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

        if "rate_limit_storage" not in self.model_fields_set or not self.rate_limit_storage.strip():
            object.__setattr__(self, "rate_limit_storage", self._default_rate_limit_storage())

        if self.rate_limit_storage.startswith("redis://"):
            storage_url = _redis_url_with_password(
                self.rate_limit_storage,
                self.redis_password_value,
            )
            object.__setattr__(self, "rate_limit_storage", storage_url)

        return self

    @model_validator(mode="after")
    def validate_production_auth_posture(self) -> "Settings":
        """Refuse to boot production with a weak signing key or MCP auth off.

        Runs after check_api_key_fallbacks so the non-prefixed JWT_SECRET
        fallback has already been applied.
        """
        if self.environment != "production":
            return self

        raw = self.jwt_secret.get_secret_value()
        secret = raw.strip()

        if not secret:
            raise ValueError(
                "CRITICAL: A JWT secret is required in production. Without it sessions "
                "are signed with an empty key and MCP auth disables itself under the "
                "default mcp_auth_mode=auto. Generate one with `openssl rand -hex 32` "
                "and set SIBYL_JWT_SECRET, or set SIBYL_ENVIRONMENT=development to use "
                "the generated development secret."
            )
        # Rejected rather than trimmed: silently trimming would change the signing
        # key, so a rolling upgrade would leave old and new revisions unable to
        # verify each other's tokens.
        if secret != raw:
            raise ValueError(
                "CRITICAL: The production JWT secret has leading or trailing whitespace, "
                "which usually means a trailing newline from `$(cat secret.txt)` or a "
                "file-projected Kubernetes Secret. Remove it and restart. The value is "
                "used exactly as given, so trimming it here would change every signature."
            )
        if len(secret.encode()) < MINIMUM_PRODUCTION_JWT_SECRET_BYTES:
            raise ValueError(
                f"CRITICAL: The production JWT secret is {len(secret.encode())} bytes; "
                f"at least {MINIMUM_PRODUCTION_JWT_SECRET_BYTES} are required. HS256 "
                "signatures are only as strong as the key, so a short one is forgeable. "
                "Generate a replacement with `openssl rand -hex 32`."
            )
        if self.mcp_auth_mode == "off":
            raise ValueError(
                "CRITICAL: mcp_auth_mode=off is forbidden in production. It serves every "
                'MCP tool unauthenticated. Use "auto" or "on", or set '
                "SIBYL_ENVIRONMENT=development for a local unauthenticated endpoint."
            )
        return self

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
    auto_extract_entities: bool = Field(
        default=False,
        description="Queue LLM-powered entity extraction for prose-bearing memories",
    )
    memory_extraction_max_queue_depth: int = Field(
        default=250,
        ge=1,
        description="Maximum pending job depth before memory extraction enqueue backpressure",
    )
    memory_extraction_max_sources_per_job: int = Field(
        default=24,
        ge=1,
        le=100,
        description="Maximum memory sources in one LLM extraction job",
    )
    memory_extraction_max_source_chars: int = Field(
        default=12_000,
        ge=500,
        le=50_000,
        description="Maximum characters sent to extraction from a single memory source",
    )
    memory_extraction_max_job_chars: int = Field(
        default=192_000,
        ge=1_000,
        le=500_000,
        description="Maximum source characters in one memory extraction job",
    )
    memory_extraction_max_entities_per_source: int = Field(
        default=4,
        ge=1,
        le=12,
        description="Maximum extracted graph entities requested per memory source",
    )
    memory_extraction_max_concurrency: int = Field(
        default=2,
        ge=1,
        le=10,
        description="Maximum concurrent LLM calls inside one memory extraction job",
    )
    worker_max_jobs: int | None = Field(
        default=None,
        ge=1,
        le=1024,
        description="Override maximum concurrent background jobs; defaults to CPU and DB pool scale.",
    )
    local_queue_shutdown_grace_seconds: float = Field(
        default=30.0,
        ge=0.0,
        le=3600.0,
        description="Seconds local queue shutdown waits for in-process jobs to drain.",
    )
    memory_extraction_max_tokens: int = Field(
        default=8192,
        ge=256,
        le=8192,
        description="Maximum output tokens for one memory extraction LLM call",
    )
    operational_note_distillation_max_tokens: int = Field(
        default=2048,
        ge=256,
        le=8192,
        description="Maximum output tokens for one operational note distillation call",
    )
    raw_capture_changefeed_poll_enabled: bool = Field(
        default=True,
        description="Poll raw_captures CHANGEFEED and enqueue incremental promotion",
    )
    raw_capture_live_query_enabled: bool = Field(
        default=False,
        description="Use SurrealDB live queries for raw_captures realtime promotion hints",
    )
    raw_capture_live_query_retry_seconds: float = Field(
        default=5.0,
        ge=0.1,
        le=300.0,
        description="Seconds to wait before reconnecting the raw capture live query",
    )
    net_thread_idle_minutes: int = Field(
        default=30,
        ge=1,
        le=10_080,
        description="Minutes a sibylnet thread stays quiet before it is distilled into memory",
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
    # Independent per-request allocation and native transport resources.
    archive_import_compressed_bytes: int = Field(default=16 * 1024**2, ge=1)
    archive_import_inflated_bytes: int = Field(default=32 * 1024**2, ge=1)
    archive_import_member_bytes: int = Field(default=32 * 1024**2, ge=1)
    archive_import_members: int = Field(default=16, ge=1)
    archive_import_json_depth: int = Field(default=32, ge=1)
    archive_import_json_scalar_bytes: int = Field(default=16 * 1024**2, ge=1)
    archive_import_json_nodes: int = Field(default=1_000_000, ge=1)
    archive_import_parsed_rows: int = Field(default=50_000, ge=1)
    archive_import_encoded_artifact_bytes: int = Field(default=48 * 1024**2, ge=1)
    archive_import_encoded_plan_bytes: int = Field(default=16 * 1024**2, ge=1)
    archive_import_metadata_transaction_bytes: int | None = Field(
        default=None,
        ge=1,
        description=(
            "Full native archive metadata request budget. Defaults to 4 MiB for "
            "HTTP or 64 MiB for WebSocket/embedded. Expand with the deployment's "
            "native RPC body and worker memory resources."
        ),
    )
    archive_import_options_bytes: int = Field(default=1024**2, ge=1)
    archive_import_header_bytes: int = Field(default=16 * 1024, ge=1)
    archive_import_request_bytes: int | None = Field(
        default=None,
        ge=1,
        description="Physical archive upload budget; otherwise derived from part budgets.",
    )

    source_import_dir: Path = Field(
        default=Path("./source-imports"),
        description="Directory containing local source archives that API imports may read",
    )

    # Backup configuration
    backup_dir: Path = Field(
        default_factory=lambda: Path.home() / ".sibyl" / "backups",
        description=(
            "Directory of backup archives; every API and worker process must mount the same one"
        ),
    )
    backup_free_space_reserve_mb: int = Field(
        default=512,
        ge=0,
        description=(
            "MiB a directory archive store keeps free for other writers on its volume; "
            "a backup that would eat into it is refused before it starts"
        ),
    )
    backup_archive_url: str = Field(
        default="",
        description=(
            "s3://bucket[/prefix][?region=name] backup archive store shared by every replica; "
            "replaces backup_dir when set"
        ),
    )
    backup_retention_days: int = Field(
        default=30,
        ge=1,
        le=365,
        description="Number of days to retain backups before auto-cleanup",
    )
    backup_schedule: str = Field(
        default="0 2 * * *",
        description="Cron schedule for automatic backups (default: 2 AM daily)",
    )
    backup_enabled: bool = Field(
        default=True,
        description="Enable scheduled automatic backups",
    )

    @model_validator(mode="after")
    def check_backup_schedule(self) -> "Settings":
        """Refuse a schedule no backup would run on, before the server starts."""
        if self.backup_enabled:
            try:
                parse_cron(self.backup_schedule)
            except ValueError as exc:
                raise ValueError(f"SIBYL_BACKUP_SCHEDULE {self.backup_schedule!r}: {exc}") from exc
        return self

    @property
    def redis_password_value(self) -> str:
        """Resolve the active Redis password."""
        return self.redis_password.get_secret_value()

    @property
    def redis_url(self) -> str:
        """Construct Redis/Valkey connection URL."""
        auth = f":{self.redis_password_value}@" if self.redis_password_value else ""
        return f"redis://{auth}{self.redis_host}:{self.redis_port}"

    @property
    def resolved_surreal_url(self) -> str:
        """Construct the effective SurrealDB connection URL."""
        if self.surreal_url:
            return self.surreal_url
        if self.surreal_data_dir:
            return f"surrealkv://{self.surreal_data_dir}"
        return "memory://"

    def surreal_client_pool_size(self, client_kind: Literal["auth", "content", "graph"]) -> int:
        """Return the configured pool size for a SurrealDB client kind."""
        override = {
            "auth": self.surreal_auth_pool_size,
            "content": self.surreal_content_pool_size,
            "graph": self.surreal_graph_pool_size,
        }[client_kind]
        return override or self.surreal_pool_size

    def effective_surreal_client_pool_size(
        self, client_kind: Literal["auth", "content", "graph"]
    ) -> int:
        if is_embedded_surreal_url(self.resolved_surreal_url):
            return 1
        return self.surreal_client_pool_size(client_kind)

    @property
    def resolved_worker_max_jobs(self) -> int:
        if self.worker_max_jobs is not None:
            return self.worker_max_jobs

        cpu_scaled = max(1, (os.cpu_count() or 1) * 2)
        content_pool_size = self.effective_surreal_client_pool_size("content")
        return min(max(3, cpu_scaled), content_pool_size)

    @property
    def fully_surreal(self) -> bool:
        """Whether both the main store and auth runtime are fully Surreal-backed."""
        return True

    @property
    def resolved_coordination_backend(self) -> Literal["local", "redis"]:
        """Resolve the active coordination backend for this runtime."""
        if self.coordination_backend != "auto":
            return self.coordination_backend

        redis_fields = {"redis_host", "redis_port", "redis_password", "redis_jobs_db"}
        return "redis" if self.model_fields_set & redis_fields else "local"

    def _default_rate_limit_storage(self) -> str:
        """Where rate-limit counters live when no storage is configured.

        A single process counts in memory. Under Redis coordination there may
        be several API replicas, and in-memory counters would let every one of
        them admit the full limit, so they share the coordination Redis.
        """
        if self.resolved_coordination_backend != "redis":
            return "memory://"
        host = self.redis_host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"redis://{host}:{self.redis_port}/{RATE_LIMIT_REDIS_DB}"


# Global settings instance
settings = Settings()


def reload_settings_from_env() -> Settings:
    """Reload the global settings instances from current environment variables.

    The core library keeps its own config instance, and the graph client reads
    its SurrealDB URL from there, so both are refreshed. Otherwise the embedded
    daemon's graph stays on the import-time default (memory://) and is lost on
    every restart while auth and content persist.
    """
    from sibyl_core.config import reload_core_config_from_env

    refreshed = Settings()
    settings.__dict__.update(refreshed.__dict__)
    reload_core_config_from_env()
    return settings
