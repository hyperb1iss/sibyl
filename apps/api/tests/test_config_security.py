"""Tests for configuration security validation."""

from pathlib import Path

import pytest

from sibyl.api.routes.settings import UpdateSettingsRequest
from sibyl.api.routes.setup import ConfigUpdateRequest
from sibyl.config import Settings

_PROVIDER_KEY_VARIABLES = [
    f"{prefix}{name}"
    for prefix in ("SIBYL_", "")
    for name in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "GITHUB_CLIENT_ID",
        "GITHUB_CLIENT_SECRET",
    )
]


class TestDisableAuthSecurity:
    """Tests for disable_auth security validation."""

    def test_disable_auth_allowed_in_development(self) -> None:
        """disable_auth should be allowed in development environment."""
        settings = Settings(
            environment="development",
            disable_auth=True,
        )
        assert settings.disable_auth is True
        assert settings.environment == "development"

    def test_disable_auth_forbidden_in_production(self) -> None:
        """disable_auth=True should raise error in production."""
        with pytest.raises(ValueError, match="disable_auth=True is forbidden in production"):
            Settings(
                environment="production",
                disable_auth=True,
            )

    def test_disable_auth_allowed_in_staging(self) -> None:
        """disable_auth should be allowed in staging for testing."""
        settings = Settings(
            environment="staging",
            disable_auth=True,
        )
        assert settings.disable_auth is True

    def test_auth_enabled_works_everywhere(self) -> None:
        """disable_auth=False should work in all environments."""
        for env in ["development", "staging", "production"]:
            kwargs: dict[str, object] = {
                "environment": env,
                "disable_auth": False,
                "store": "surreal",
                "auth_store": "surreal",
            }
            if env == "production":
                kwargs["surreal_url"] = "ws://surrealdb:8000/rpc"
                kwargs["jwt_secret"] = "test-jwt-secret-0123456789abcdef0123456789abcdef"
            settings = Settings(**kwargs)  # type: ignore[arg-type]
            assert settings.disable_auth is False

    def test_default_environment_is_development(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Default environment should be development."""
        # Clear env vars to test actual defaults
        monkeypatch.delenv("SIBYL_ENVIRONMENT", raising=False)
        settings = Settings()
        assert settings.environment == "development"

    def test_default_disable_auth_is_false(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Default disable_auth should be False."""
        # Clear env vars to test actual defaults
        monkeypatch.delenv("SIBYL_DISABLE_AUTH", raising=False)
        settings = Settings()
        assert settings.disable_auth is False


class TestEnvironmentValidation:
    """Tests for environment field validation."""

    def test_valid_environments(self) -> None:
        """Valid environments should be accepted."""
        for env in ["development", "staging", "production"]:
            kwargs: dict[str, object] = {
                "environment": env,
                "store": "surreal",
                "auth_store": "surreal",
            }
            if env == "production":
                kwargs["surreal_url"] = "ws://surrealdb:8000/rpc"
                kwargs["jwt_secret"] = "test-jwt-secret-0123456789abcdef0123456789abcdef"
            settings = Settings(**kwargs)  # type: ignore[arg-type]
            assert settings.environment == env

    def test_invalid_environment_rejected(self) -> None:
        """Invalid environment values should be rejected."""
        with pytest.raises(ValueError):
            Settings(environment="dev")  # type: ignore[arg-type]

        with pytest.raises(ValueError):
            Settings(environment="prod")  # type: ignore[arg-type]

        with pytest.raises(ValueError):
            Settings(environment="test")  # type: ignore[arg-type]


class TestProductionPasswordSecurity:
    """Tests for production password validation."""

    def test_in_memory_surreal_forbidden_when_auth_uses_surreal_in_production(self) -> None:
        with pytest.raises(ValueError, match="In-memory SurrealDB is forbidden in production"):
            Settings(
                _env_file=None,
                environment="production",
                store="surreal",
                auth_store="surreal",
                surreal_url="",
            )

    def test_remote_surreal_is_accepted_in_production(self) -> None:
        settings = Settings(
            environment="production",
            store="surreal",
            auth_store="surreal",
            surreal_url="ws://surrealdb:8000/rpc",
            jwt_secret="test-jwt-secret-0123456789abcdef0123456789abcdef",
        )

        assert settings.resolved_surreal_url == "ws://surrealdb:8000/rpc"

    def test_default_surreal_credentials_forbidden_in_production(self) -> None:
        with pytest.raises(ValueError, match="Default SurrealDB credentials are forbidden"):
            Settings(
                environment="production",
                store="surreal",
                auth_store="surreal",
                surreal_url="ws://surrealdb:8000/rpc",
                surreal_username="root",
                surreal_password="sibyl_dev",
            )

    def test_surreal_kv_forbidden_in_production_without_single_writer_opt_in(self) -> None:
        with pytest.raises(ValueError, match="Embedded SurrealDB requires explicit single-writer"):
            Settings(
                _env_file=None,
                environment="production",
                store="surreal",
                auth_store="surreal",
                surreal_url="",
                surreal_data_dir="/var/lib/sibyl/surreal",
                surreal_username="sibyl_admin",
                surreal_password="really_secure_password",
                allow_embedded_single_writer=False,
            )

    def test_surreal_kv_allowed_in_production_with_single_writer_opt_in(self) -> None:
        settings = Settings(
            _env_file=None,
            environment="production",
            store="surreal",
            auth_store="surreal",
            surreal_url="",
            surreal_data_dir="/var/lib/sibyl/surreal",
            surreal_username="sibyl_admin",
            surreal_password="really_secure_password",
            allow_embedded_single_writer=True,
            jwt_secret="test-jwt-secret-0123456789abcdef0123456789abcdef",
        )

        assert settings.resolved_surreal_url == "surrealkv:///var/lib/sibyl/surreal"

    def test_insecure_cookies_forbidden_in_production(self) -> None:
        with pytest.raises(ValueError, match="cookie_secure=False is forbidden"):
            Settings(
                environment="production",
                store="surreal",
                auth_store="surreal",
                surreal_url="ws://surrealdb:8000/rpc",
                surreal_username="sibyl_admin",
                surreal_password="really_secure_password",
                cookie_secure=False,
            )

    def test_placeholder_surreal_credentials_forbidden_in_production(self) -> None:
        with pytest.raises(ValueError, match="Default SurrealDB credentials are forbidden"):
            Settings(
                environment="production",
                store="surreal",
                auth_store="surreal",
                surreal_url="ws://surrealdb:8000/rpc",
                surreal_username="change-me",
                surreal_password="change-me-strong-password",
            )

    def test_non_default_surreal_credentials_allowed_in_production(self) -> None:
        settings = Settings(
            environment="production",
            store="surreal",
            auth_store="surreal",
            surreal_url="ws://surrealdb:8000/rpc",
            surreal_username="sibyl_admin",
            surreal_password="really_secure_password",
            jwt_secret="test-jwt-secret-0123456789abcdef0123456789abcdef",
        )

        assert settings.environment == "production"

    def test_surreal_production_settings_construct(self) -> None:
        """Fully-surreal production settings should construct with a remote URL."""
        settings = Settings(
            environment="production",
            store="surreal",
            auth_store="surreal",
            surreal_url="ws://surrealdb:8000/rpc",
            jwt_secret="test-jwt-secret-0123456789abcdef0123456789abcdef",
        )
        assert settings.environment == "production"


class TestProductionJwtSecret:
    """Tests for the production JWT signing key requirement."""

    def test_missing_jwt_secret_forbidden_in_production(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("JWT_SECRET", raising=False)
        with pytest.raises(ValueError, match="A JWT secret is required in production"):
            Settings(
                _env_file=None,
                environment="production",
                store="surreal",
                auth_store="surreal",
                surreal_url="ws://surrealdb:8000/rpc",
                surreal_username="sibyl_admin",
                surreal_password="really_secure_password",
            )

    def test_non_prefixed_jwt_secret_satisfies_production(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("JWT_SECRET", "fallback-jwt-secret-0123456789abcdef0123456789ab")
        settings = Settings(
            _env_file=None,
            environment="production",
            store="surreal",
            auth_store="surreal",
            surreal_url="ws://surrealdb:8000/rpc",
            surreal_username="sibyl_admin",
            surreal_password="really_secure_password",
        )

        assert (
            settings.jwt_secret.get_secret_value()
            == "fallback-jwt-secret-0123456789abcdef0123456789ab"
        )

    def test_missing_jwt_secret_allowed_outside_production(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("JWT_SECRET", raising=False)
        settings = Settings(_env_file=None, environment="staging")

        assert settings.jwt_secret.get_secret_value()

    def test_short_jwt_secret_forbidden_in_production(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("JWT_SECRET", raising=False)
        with pytest.raises(ValueError, match="at least 32 are required"):
            Settings(
                _env_file=None,
                environment="production",
                store="surreal",
                auth_store="surreal",
                surreal_url="ws://surrealdb:8000/rpc",
                surreal_username="sibyl_admin",
                surreal_password="really_secure_password",
                jwt_secret="x",
            )

    def test_padded_jwt_secret_is_rejected_not_trimmed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Trimming would change the signing key and split a rolling upgrade."""
        monkeypatch.delenv("JWT_SECRET", raising=False)
        for padded in ("a" * 40 + "\n", "  " + "a" * 40, " " + "a" * 40 + " "):
            with pytest.raises(ValueError, match="leading or trailing whitespace"):
                Settings(
                    _env_file=None,
                    environment="production",
                    store="surreal",
                    auth_store="surreal",
                    surreal_url="ws://surrealdb:8000/rpc",
                    surreal_username="sibyl_admin",
                    surreal_password="really_secure_password",
                    jwt_secret=padded,
                )

    def test_clean_jwt_secret_is_preserved_byte_for_byte(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("JWT_SECRET", raising=False)
        key = "a" * 40
        settings = Settings(
            _env_file=None,
            environment="production",
            store="surreal",
            auth_store="surreal",
            surreal_url="ws://surrealdb:8000/rpc",
            surreal_username="sibyl_admin",
            surreal_password="really_secure_password",
            jwt_secret=key,
        )

        assert settings.jwt_secret.get_secret_value() == key

    def test_whitespace_only_jwt_secret_forbidden_in_production(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("JWT_SECRET", raising=False)
        with pytest.raises(ValueError, match="A JWT secret is required in production"):
            Settings(
                _env_file=None,
                environment="production",
                store="surreal",
                auth_store="surreal",
                surreal_url="ws://surrealdb:8000/rpc",
                surreal_username="sibyl_admin",
                surreal_password="really_secure_password",
                jwt_secret="   ",
            )


class TestProductionMcpAuthMode:
    """MCP auth must not be switched off in production."""

    def _production(self, **overrides: object) -> Settings:
        kwargs: dict[str, object] = {
            "_env_file": None,
            "environment": "production",
            "store": "surreal",
            "auth_store": "surreal",
            "surreal_url": "ws://surrealdb:8000/rpc",
            "surreal_username": "sibyl_admin",
            "surreal_password": "really_secure_password",
            "jwt_secret": "a" * 40,
        }
        kwargs.update(overrides)
        return Settings(**kwargs)  # type: ignore[arg-type]

    def test_auth_mode_off_forbidden_in_production(self) -> None:
        with pytest.raises(ValueError, match="mcp_auth_mode=off is forbidden in production"):
            self._production(mcp_auth_mode="off")

    def test_auth_mode_auto_and_on_allowed_in_production(self) -> None:
        for mode in ("auto", "on"):
            assert self._production(mcp_auth_mode=mode).mcp_auth_mode == mode

    def test_auth_mode_off_allowed_outside_production(self) -> None:
        settings = Settings(_env_file=None, environment="development", mcp_auth_mode="off")

        assert settings.mcp_auth_mode == "off"


_JWT = "test-jwt-secret-0123456789abcdef0123456789abcdef"
_MEMORY_BAN = "In-memory SurrealDB is forbidden in production"
_OPT_IN = "single-writer opt-in"


@pytest.mark.parametrize(
    ("url", "embedded", "production", "production_with_opt_in"),
    [
        ("memory://", True, _MEMORY_BAN, _MEMORY_BAN),
        ("mem://", True, _MEMORY_BAN, _MEMORY_BAN),
        ("surrealkv:///var/lib/sibyl", True, _OPT_IN, None),
        ("surrealkv+versioned:///var/lib/sibyl", True, _OPT_IN, None),
        ("file:///var/lib/sibyl", True, _OPT_IN, None),
        ("SURREALKV:///var/lib/sibyl", True, _OPT_IN, None),
        ("ws://surrealdb:8000/rpc", False, None, None),
        ("WS://surrealdb:8000/rpc", False, None, None),
        ("https://surreal.example.com", False, None, None),
    ],
)
def test_api_settings_treat_every_surreal_scheme_consistently(
    url: str, embedded: bool, production: str | None, production_with_opt_in: str | None
) -> None:
    development = Settings(
        _env_file=None,
        environment="development",
        surreal_url=url,
        surreal_pool_size=8,
        worker_max_jobs=None,
    )
    # Embedded stores clamp every client to one connection. Remote URLs keep
    # the per-kind defaults: the shared auth and content pools are larger
    # than a per-org graph pool.
    expected_pools = (
        {"auth": 1, "content": 1, "graph": 1}
        if embedded
        else {"auth": 16, "content": 32, "graph": 8}
    )
    for kind, expected_pool in expected_pools.items():
        assert development.effective_surreal_client_pool_size(kind) == expected_pool
    if embedded:
        # Background jobs share the one embedded connection.
        assert development.resolved_worker_max_jobs == 1

    for opt_in, verdict in ((False, production), (True, production_with_opt_in)):
        kwargs = {
            "_env_file": None,
            "environment": "production",
            "auth_store": "surreal",
            "surreal_url": url,
            "jwt_secret": _JWT,
            "allow_embedded_single_writer": opt_in,
        }
        if verdict is None:
            Settings(**kwargs)
        else:
            with pytest.raises(ValueError, match=verdict):
                Settings(**kwargs)


@pytest.mark.parametrize(
    "url",
    ["rocksdb:///var/lib/sibyl", "tikv://pd:2379", "surrealdb://surreal:8000", "surreal:8000"],
)
def test_api_settings_refuse_urls_the_sdk_cannot_open(url: str) -> None:
    with pytest.raises(ValueError, match="Supported: "):
        Settings(_env_file=None, environment="development", surreal_url=url)


def test_api_settings_refuse_a_receipt_url_before_the_first_validation() -> None:
    accepted = Settings(
        _env_file=None, validation_receipt_url="s3://receipts/prod?region=us-west-2"
    )
    assert accepted.validation_receipt_url == "s3://receipts/prod?region=us-west-2"
    with pytest.raises(ValueError, match="s3:// scheme"):
        Settings(_env_file=None, validation_receipt_url="https://receipts.s3.amazonaws.com/prod")
    with pytest.raises(ValueError, match="only one region"):
        Settings(_env_file=None, validation_receipt_url="s3://receipts/prod?endpoint=minio")


def test_api_settings_check_the_backup_archive_store_at_startup() -> None:
    default = Settings(_env_file=None)
    # The image's working directory is root-owned and read-only under the
    # chart, so the default lives in the service user's home.
    assert default.backup_dir == Path.home() / ".sibyl" / "backups"
    assert default.backup_archive_url == ""
    accepted = Settings(
        _env_file=None,
        backup_archive_url="s3://sibyl/backups?region=us-west-2",
        validation_receipt_url="s3://sibyl/receipts?region=us-west-2",
    )
    assert accepted.backup_archive_url == "s3://sibyl/backups?region=us-west-2"
    with pytest.raises(ValueError, match="Backup archive URL must use the s3:// scheme"):
        Settings(_env_file=None, backup_archive_url="/var/lib/sibyl-backups")
    with pytest.raises(ValueError, match="Backup archive URL may not carry a fragment"):
        Settings(_env_file=None, backup_archive_url="s3://sibyl/backups#x")
    for receipts in ("s3://sibyl/backups", "s3://sibyl", "s3://sibyl/backups/receipts"):
        with pytest.raises(ValueError, match="separate S3 prefixes"):
            Settings(
                _env_file=None,
                backup_archive_url="s3://sibyl/backups",
                validation_receipt_url=receipts,
            )


@pytest.mark.parametrize("value", ["16", "0", "sixteen", ""])
def test_a_server_starts_with_the_settings_of_the_removed_archive_check(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """Somebody who set them for Sibyl 1.11 still has them, whatever they say."""
    monkeypatch.setenv("SIBYL_ARCHIVE_IMPORT_MEMBERS", value)
    monkeypatch.setenv("SIBYL_ARCHIVE_IMPORT_REQUEST_BYTES", value)

    assert not [name for name in Settings().model_dump() if name.startswith("archive_import")]


@pytest.mark.parametrize(
    ("overrides", "shown"),
    [
        ({"surreal_url": "rocksdb:///data/sibyl.db"}, "storage argument for `surreal start`"),
        ({"environment": "production", "surreal_url": "mem://"}, _MEMORY_BAN),
    ],
)
def test_settings_errors_name_the_problem_but_never_a_secret(
    overrides: dict[str, str], shown: str
) -> None:
    secret = "sk-live-api-0123456789abcdefsecret"
    for secret_field in ("openai_api_key", "surreal_password", "jwt_secret"):
        # pydantic abbreviates the input it prints to its head and tail, so
        # the secret goes last, where an unhidden error would show it.
        with pytest.raises(ValueError) as caught:
            Settings(_env_file=None, **overrides, **{secret_field: secret})

        message = str(caught.value)
        assert secret not in message, secret_field
        assert "input_value" not in message
        assert shown in message


@pytest.mark.parametrize(
    ("variable", "field"),
    [
        ("SIBYL_ANTHROPIC_API_KEY", "anthropic_api_key"),
        ("ANTHROPIC_API_KEY", "anthropic_api_key"),
        ("SIBYL_OPENAI_API_KEY", "openai_api_key"),
        ("OPENAI_API_KEY", "openai_api_key"),
        ("SIBYL_GEMINI_API_KEY", "gemini_api_key"),
        ("GEMINI_API_KEY", "gemini_api_key"),
        ("GOOGLE_API_KEY", "gemini_api_key"),
        ("SIBYL_GITHUB_CLIENT_ID", "github_client_id"),
        ("GITHUB_CLIENT_ID", "github_client_id"),
        ("SIBYL_GITHUB_CLIENT_SECRET", "github_client_secret"),
        ("GITHUB_CLIENT_SECRET", "github_client_secret"),
        ("SIBYL_RESEND_API_KEY", "resend_api_key"),
        ("SIBYL_SMTP_PASSWORD", "smtp_password"),
        ("SIBYL_METRICS_SCRAPE_TOKEN", "metrics_scrape_token"),
        ("SIBYL_SURREAL_TOKEN", "surreal_token"),
    ],
)
def test_an_issued_credential_loses_the_newline_its_file_ended_with(
    monkeypatch: pytest.MonkeyPatch, variable: str, field: str
) -> None:
    """In a header the newline is refused, by an error that quotes the credential."""
    for name in (*_PROVIDER_KEY_VARIABLES, variable):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(variable, " issued-credential\n")

    loaded = getattr(Settings(_env_file=None), field)

    assert loaded.get_secret_value() == "issued-credential"


@pytest.mark.parametrize(
    "field", ["jwt_secret", "password_pepper", "surreal_password", "redis_password"]
)
def test_a_secret_shared_with_what_it_already_protects_is_read_as_written(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    """Changing one of these signs everyone out, or locks the server out of its own data."""
    written = "a-secret-that-is-long-enough-for-hs256\n"
    monkeypatch.setenv(f"SIBYL_{field.upper()}", written)

    assert getattr(Settings(_env_file=None), field).get_secret_value() == written


@pytest.mark.parametrize(
    "request_model", [ConfigUpdateRequest, UpdateSettingsRequest], ids=["setup", "settings"]
)
@pytest.mark.parametrize("field", ["openai_api_key", "anthropic_api_key", "gemini_api_key"])
def test_a_pasted_key_loses_its_newline_before_it_is_tried_or_saved(
    request_model: type[ConfigUpdateRequest | UpdateSettingsRequest], field: str
) -> None:
    body = request_model.model_validate({field: " pasted-key\n"})

    assert getattr(body, field) == "pasted-key"
