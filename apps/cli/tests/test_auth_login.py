from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
import typer
from typer.testing import CliRunner

from sibyl_cli import auth, auth_store, config_store
from sibyl_cli.client import SibylClient, SibylClientError, clear_client_cache, get_client
from sibyl_cli.main import app

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _plain(text: str) -> str:
    return _ANSI_RE.sub("", text)


def test_device_no_browser_prints_the_url_and_waits_for_approval(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        auth,
        "_start_device_flow",
        lambda **_kwargs: ("device-code", "USER-CODE", "https://verify.test", 5, 600),
    )

    def fail_open(*_args: object, **_kwargs: object) -> bool:
        raise AssertionError("--no-browser must not open a browser")

    waits: list[float] = []

    def approve(*, deadline: float, **_kwargs: object) -> dict:
        waits.append(deadline - auth.time.monotonic())
        return {"access_token": "approved"}

    monkeypatch.setattr(auth.webbrowser, "open", fail_open)
    monkeypatch.setattr(auth, "_poll_device_token", approve)

    token = auth._login_via_device_flow(
        api_url="http://testserver/api",
        no_browser=True,
        timeout_seconds=180,
    )

    assert token == {"access_token": "approved"}
    assert 170 < waits[0] <= 180
    output = capsys.readouterr().out
    assert "USER-CODE" in output
    assert "https://verify.test" in output


def test_device_login_requests_cli_rest_scopes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []

    class Response:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {
                "device_code": "device-code",
                "user_code": "USER-CODE",
                "verification_uri": "https://verify.test",
                "interval": 5,
                "expires_in": 600,
            }

    def post(_url: str, **kwargs: object) -> Response:
        payload = kwargs.get("json")
        assert isinstance(payload, dict)
        calls.append(payload)
        return Response()

    import httpx

    monkeypatch.setattr(httpx, "post", post)

    auth._start_device_flow(api_url="http://testserver/api")

    assert calls[0]["scope"] == auth.CLI_AUTH_SCOPE


def test_oauth_registration_requests_cli_rest_scopes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, object]] = []

    class Response:
        status_code = 201

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {"client_id": "client-id"}

    def post(_url: str, **kwargs: object) -> Response:
        payload = kwargs.get("json")
        assert isinstance(payload, dict)
        calls.append(payload)
        return Response()

    import httpx

    monkeypatch.setattr(httpx, "post", post)

    auth._register_oauth_client(
        registration_endpoint="http://testserver/register",
        redirect_uri="http://127.0.0.1/callback",
    )

    assert calls[0]["scope"] == auth.CLI_AUTH_SCOPE


def test_login_context_uses_existing_org_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runner = CliRunner()
    calls: list[dict[str, object]] = []

    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    config_store.create_context(
        "server-1",
        "https://old.example",
        org_slug="alice-example",
        set_active=True,
    )
    monkeypatch.setattr(auth, "_login_auto", lambda **kwargs: calls.append(kwargs))

    result = runner.invoke(
        app,
        [
            "auth",
            "login",
            "https://sibyl.example.com",
            "--context",
            "server-1",
        ],
    )

    assert result.exit_code == 0
    assert calls[0]["credential_scope_name"] == "context:server-1:org:alice-example"
    ctx = config_store.get_context("server-1")
    assert ctx is not None
    assert ctx.server_url == "https://sibyl.example.com"
    assert ctx.org_slug == "alice-example"


def test_login_auto_warns_when_env_token_overrides_saved_credentials(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    writes: list[dict[str, object]] = []

    monkeypatch.setenv("SIBYL_AUTH_TOKEN", "sk_live_mcp_only")
    monkeypatch.setattr(
        auth,
        "_login_via_device_flow",
        lambda **_kwargs: {"access_token": "access-token", "refresh_token": "refresh-token"},
    )
    monkeypatch.setattr(auth, "_persist_tokens", lambda **kwargs: writes.append(kwargs))

    auth._login_auto(
        api_url="http://testserver/api",
        no_browser=False,
        timeout_seconds=180,
        email=None,
        password=None,
    )

    output = _plain(capsys.readouterr().out)
    assert writes[0]["access_token"] == "access-token"
    assert "SIBYL_AUTH_TOKEN is set and will override saved login credentials" in output


def test_login_auto_oauth_preserves_access_token_expiry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    writes: list[dict[str, object]] = []

    def device_unavailable(**_kwargs: object) -> dict:
        raise RuntimeError("device auth unavailable")

    def oauth_login(**_kwargs: object) -> tuple[str, str, str, int]:
        return "access-token", "refresh-token", "http://testserver", 3600

    def persist_tokens(**kwargs: object) -> None:
        writes.append(kwargs)

    monkeypatch.setattr(auth, "_login_via_device_flow", device_unavailable)
    monkeypatch.setattr(auth, "_oauth_pkce_login", oauth_login)
    monkeypatch.setattr(auth, "_persist_tokens", persist_tokens)

    auth._login_auto(
        api_url="http://testserver/api",
        no_browser=False,
        timeout_seconds=180,
        email=None,
        password=None,
    )

    assert writes == [
        {
            "api_url": "http://testserver/api",
            "access_token": "access-token",
            "refresh_token": "refresh-token",
            "expires_in": 3600,
            "credential_scope_name": None,
        }
    ]


def _approve_oauth_login(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeServer:
        def shutdown(self) -> None:
            return None

    class FakeDone:
        def wait(self, *, timeout: int) -> bool:
            assert timeout == 30
            return True

    monkeypatch.setattr(
        auth,
        "_load_oauth_metadata",
        lambda **_kwargs: {
            "authorization_endpoint": "http://issuer/authorize",
            "token_endpoint": "http://issuer/token",
            "registration_endpoint": "http://issuer/register",
        },
    )
    monkeypatch.setattr(
        auth,
        "_start_callback_server",
        lambda: (
            FakeServer(),
            "http://127.0.0.1/callback",
            FakeDone(),
            {"code": "code", "state": "state"},
        ),
    )
    monkeypatch.setattr(auth, "_register_oauth_client", lambda **_kwargs: ("client", "secret"))
    monkeypatch.setattr(auth.secrets, "token_urlsafe", lambda _length: "state")
    monkeypatch.setattr(auth.webbrowser, "open", lambda *_args, **_kwargs: True)
    monkeypatch.setattr(
        auth,
        "_exchange_oauth_code",
        lambda **_kwargs: {
            "access_token": "access-token",
            "refresh_token": "refresh-token",
            "expires_in": 3600,
        },
    )


def test_oauth_pkce_returns_tokens_without_persisting_them_twice(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    metadata_writes: list[dict[str, object]] = []
    _approve_oauth_login(monkeypatch)
    monkeypatch.setattr(
        auth,
        "set_tokens",
        lambda *_args, **_kwargs: pytest.fail("PKCE helper must not persist tokens"),
    )
    monkeypatch.setattr(
        "sibyl_cli.auth_store.write_server_credentials",
        lambda *args, **kwargs: metadata_writes.append({"args": args, **kwargs}),
    )

    result = auth._oauth_pkce_login(
        api_url="http://testserver/api",
        no_browser=False,
        timeout_seconds=30,
        credential_scope_name="context:local:org:work",
    )

    assert result == ("access-token", "refresh-token", "http://testserver", 3600)
    assert len(metadata_writes) == 1


def test_oauth_login_keeps_a_login_another_process_renews_meanwhile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    renewed_url = "http://elsewhere/api"
    auth_store.set_tokens(renewed_url, "access-1", "refresh-1")
    _approve_oauth_login(monkeypatch)
    renewal = threading.Thread(
        target=auth_store.set_tokens, args=(renewed_url, "access-2", "refresh-2"), daemon=True
    )
    real_write = auth_store.write_auth_data

    def renew_between_read_and_write(data: dict[str, object], path: Path | None = None) -> None:
        if renewal.ident is None:
            renewal.start()
            renewal.join(timeout=0.3)
        real_write(data, path)

    monkeypatch.setattr(auth_store, "write_auth_data", renew_between_read_and_write)

    auth._oauth_pkce_login(api_url="http://testserver/api", no_browser=False, timeout_seconds=30)
    renewal.join(timeout=10)

    assert auth_store.get_refresh_token(renewed_url) == "refresh-2"
    saved = auth_store.read_server_credentials("http://testserver/api")
    assert saved["oauth_client_id"] == "client"


def test_oauth_login_that_cannot_be_saved_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def device_unavailable(**_kwargs: object) -> dict:
        raise RuntimeError("no device endpoint")

    def refuse(*_args: object, **_kwargs: object) -> int:
        raise PermissionError(1, "Operation not permitted")

    _approve_oauth_login(monkeypatch)
    monkeypatch.setattr(auth, "_login_via_device_flow", device_unavailable)
    monkeypatch.setattr(auth_store.os, "open", refuse)

    with pytest.raises(typer.Exit) as exc:
        auth._login_auto(
            api_url="http://testserver/api",
            no_browser=False,
            timeout_seconds=30,
            email=None,
            password=None,
        )

    assert exc.value.exit_code == 1
    output = " ".join(_plain(capsys.readouterr().err).split())
    assert "The login could not be saved" in output
    assert "OAuth login unavailable" not in output
    assert "No supported login methods" not in output


def test_login_auto_passes_break_glass_reason_to_local_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    writes: list[dict[str, object]] = []

    def local_login(**kwargs: object) -> dict:
        calls.append(kwargs)
        return {"access_token": "access-token", "refresh_token": "refresh-token"}

    def persist_tokens(**kwargs: object) -> None:
        writes.append(kwargs)

    monkeypatch.setattr(
        auth,
        "_login_via_device_flow",
        lambda **_kwargs: pytest.fail("explicit local login must not start device flow"),
    )
    monkeypatch.setattr(
        auth,
        "_login_via_oauth",
        lambda **_kwargs: pytest.fail("explicit local login must not start OAuth"),
    )
    monkeypatch.setattr(auth, "_login_via_local_password", local_login)
    monkeypatch.setattr(auth, "_persist_tokens", persist_tokens)

    auth._login_auto(
        api_url="http://testserver/api",
        no_browser=False,
        timeout_seconds=180,
        email="break-glass@example.com",
        password="super-secret",
        break_glass_reason="INC-123 IdP outage",
    )

    assert calls == [
        {
            "api_url": "http://testserver/api",
            "email": "break-glass@example.com",
            "password": "super-secret",
            "break_glass_reason": "INC-123 IdP outage",
        }
    ]
    assert writes[0]["access_token"] == "access-token"


def test_login_auto_requires_complete_local_credentials(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        auth,
        "_login_via_device_flow",
        lambda **_kwargs: pytest.fail("partial local credentials must not start device flow"),
    )
    monkeypatch.setattr(
        auth,
        "_login_via_oauth",
        lambda **_kwargs: pytest.fail("partial local credentials must not start OAuth"),
    )
    monkeypatch.setattr(
        auth,
        "_login_via_local_password",
        lambda **_kwargs: pytest.fail("partial local credentials must not call local login"),
    )

    with pytest.raises(typer.Exit) as exc:
        auth._login_auto(
            api_url="http://testserver/api",
            no_browser=False,
            timeout_seconds=180,
            email="alice@example.com",
            password=None,
        )

    assert exc.value.exit_code == 1
    assert "Local login requires both --email and --password." in _plain(capsys.readouterr().err)


def test_login_auto_exits_non_zero_when_local_login_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def rejected(**_kwargs: object) -> dict:
        raise SibylClientError("API error: invalid credentials", status_code=401)

    monkeypatch.setattr(auth, "_login_via_local_password", rejected)
    monkeypatch.setattr(
        auth,
        "_persist_tokens",
        lambda **_kwargs: pytest.fail("a rejected login must not persist tokens"),
    )

    with pytest.raises(typer.Exit) as exc:
        auth._login_auto(
            api_url="http://testserver/api",
            no_browser=False,
            timeout_seconds=180,
            email="alice@example.com",
            password="wrong",
        )

    assert exc.value.exit_code == 1
    assert "invalid credentials" in _plain(capsys.readouterr().err)


def test_auth_status_exits_non_zero_without_a_stored_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SIBYL_AUTH_TOKEN", raising=False)
    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(auth_store.Path, "home", lambda: tmp_path)

    result = CliRunner().invoke(auth.app, ["status"])

    assert result.exit_code == 1
    assert "No auth token found" in _plain(result.output)


def test_login_resolves_the_same_server_as_every_other_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An active context outranks SIBYL_API_URL for auth exactly as it does for the client."""
    calls: list[dict[str, object]] = []

    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    config_store.create_context("prod", "https://sibyl.example.com", set_active=True)
    monkeypatch.setenv("SIBYL_API_URL", "http://localhost:3334/api")
    monkeypatch.setattr(auth, "_login_auto", lambda **kwargs: calls.append(kwargs))

    result = CliRunner().invoke(app, ["auth", "login"])

    assert result.exit_code == 0
    assert calls[0]["api_url"] == "https://sibyl.example.com/api"
    assert calls[0]["api_url"] == SibylClient().base_url


def test_paired_automation_url_and_token_override_the_interactive_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    config_store.create_context("prod", "https://sibyl.example.com", set_active=True)
    monkeypatch.setenv("SIBYL_API_URL", "http://localhost:3344/api")
    monkeypatch.setenv("SIBYL_AUTH_TOKEN", "automation-token")

    clear_client_cache()
    try:
        assert get_client().base_url == "http://localhost:3344/api"
    finally:
        clear_client_cache()


@pytest.mark.parametrize("selection", ["context", "base_url", "environment", "flag"])
@pytest.mark.parametrize("stored", [True, False])
def test_foreign_automation_credentials_do_not_follow_an_explicit_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    selection: str,
    stored: bool,
) -> None:
    from sibyl_cli import state

    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(state, "_context_override", None)
    monkeypatch.setattr(state, "_ignore_selection", False)
    monkeypatch.delenv("SIBYL_CONTEXT", raising=False)
    config_store.create_context("prod", "https://sibyl.example.com", org_slug="acme")
    monkeypatch.setenv("SIBYL_API_URL", "http://localhost:3344/api")
    monkeypatch.setenv("SIBYL_AUTH_TOKEN", "automation-token")
    scope = None if selection == "base_url" else "context:prod:org:acme"
    if stored:
        auth_store.set_tokens(
            "https://sibyl.example.com/api",
            "prod-token",
            refresh_token="prod-refresh",
            expires_in=3600,
            credential_scope=scope,
            pending_replay_scope="credential:prod",
        )

    clear_client_cache()
    try:
        if selection == "context":
            client = SibylClient(context_name="prod")
        elif selection == "base_url":
            client = SibylClient(base_url="https://sibyl.example.com/api")
        else:
            if selection == "environment":
                monkeypatch.setenv("SIBYL_CONTEXT", "prod")
            else:
                monkeypatch.setattr(state, "_context_override", "prod")
            client = get_client()
        assert client.base_url == "https://sibyl.example.com/api"
        assert client._default_headers().get("Authorization") == (
            "Bearer prod-token" if stored else None
        )
        assert client._uses_stored_auth is True
        assert client._replay_scope == ("credential:prod" if stored else None)
    finally:
        clear_client_cache()


@pytest.mark.parametrize("paired_url", [None, "https://sibyl.example.com/api/"])
def test_matching_or_unpaired_environment_token_remains_explicit_auth(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    paired_url: str | None,
) -> None:
    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    config_store.create_context("prod", "https://sibyl.example.com", org_slug="acme")
    monkeypatch.setenv("SIBYL_AUTH_TOKEN", "automation-token")
    if paired_url:
        monkeypatch.setenv("SIBYL_API_URL", paired_url)
    else:
        monkeypatch.delenv("SIBYL_API_URL", raising=False)

    client = SibylClient(context_name="prod")

    assert client._default_headers()["Authorization"] == "Bearer automation-token"
    assert client._uses_stored_auth is False


def test_auth_commands_follow_the_context_override_like_the_client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    config_store.create_context("local", "http://localhost:3334", set_active=True)
    config_store.create_context("prod", "https://sibyl.example.com", org_slug="acme")

    monkeypatch.setenv("SIBYL_CONTEXT", "prod")

    assert auth._compute_api_url(None) == "https://sibyl.example.com/api"
    assert auth._current_credential_scope() == "context:prod:org:acme"
    assert auth._compute_api_url(None) == SibylClient(context_name="prod").base_url


def test_an_explicit_login_url_scopes_the_credential_to_that_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pin must not scope a credential for a server the pin does not name."""
    from sibyl_cli import state

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(state, "_context_override", None)
    monkeypatch.setattr(state, "_ignore_selection", False)
    config_store.create_context("prod", "https://prod.example.com", org_slug="acme")
    config_store.create_context("staging", "https://staging.example.com", set_active=True)
    # A directory pin selects prod while the login names staging outright.
    monkeypatch.setattr(config_store, "resolve_context_from_cwd", lambda: "prod")
    monkeypatch.setattr(auth, "_login_auto", lambda **kwargs: calls.append(kwargs))

    result = CliRunner().invoke(app, ["auth", "login", "https://staging.example.com"])

    assert result.exit_code == 0
    assert calls[0]["api_url"] == "https://staging.example.com/api"
    # The scope follows the URL that was logged in to, not the pin.
    assert calls[0]["credential_scope_name"] == "context:staging:org:default"
    assert "not the selected context" in _plain(result.stdout)


def test_an_explicit_url_with_no_matching_context_stores_unscoped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sibyl_cli import state

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(state, "_context_override", None)
    monkeypatch.setattr(state, "_ignore_selection", False)
    config_store.create_context("prod", "https://prod.example.com", set_active=True)
    monkeypatch.setattr(auth, "_login_auto", lambda **kwargs: calls.append(kwargs))

    result = CliRunner().invoke(app, ["auth", "login", "https://elsewhere.example.com"])

    assert result.exit_code == 0
    assert calls[0]["credential_scope_name"] is None


def test_a_login_with_no_explicit_url_still_uses_the_selected_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sibyl_cli import state

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(state, "_context_override", None)
    monkeypatch.setattr(state, "_ignore_selection", False)
    config_store.create_context(
        "prod", "https://prod.example.com", org_slug="acme", set_active=True
    )
    monkeypatch.setattr(auth, "_login_auto", lambda **kwargs: calls.append(kwargs))

    result = CliRunner().invoke(app, ["auth", "login"])

    assert result.exit_code == 0
    assert calls[0]["api_url"] == "https://prod.example.com/api"
    assert calls[0]["credential_scope_name"] == "context:prod:org:acme"


def test_a_shared_server_scopes_the_login_to_the_selected_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two contexts, one server: config order must not decide whose token this is."""
    from sibyl_cli import state

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(state, "_context_override", None)
    monkeypatch.setattr(state, "_ignore_selection", False)
    config_store.create_context("alpha", "https://shared.example.com", org_slug="alpha-org")
    config_store.create_context(
        "beta", "https://shared.example.com", org_slug="beta-org", set_active=True
    )
    monkeypatch.setattr(auth, "_login_auto", lambda **kwargs: calls.append(kwargs))

    result = CliRunner().invoke(app, ["auth", "login", "https://shared.example.com"])

    assert result.exit_code == 0
    # The scope the next command reads back, not whichever context sorts first.
    assert calls[0]["credential_scope_name"] == auth._current_credential_scope()
    assert calls[0]["credential_scope_name"] == "context:beta:org:beta-org"
    # The selected context agrees with the URL, so there is nothing to warn about.
    assert "not the selected context" not in _plain(result.stdout)


def test_a_shared_server_the_selection_does_not_name_demands_disambiguation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guessing between two candidate credentials would overwrite one of them."""
    from sibyl_cli import state

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(state, "_context_override", None)
    monkeypatch.setattr(state, "_ignore_selection", False)
    config_store.create_context("alpha", "https://shared.example.com", org_slug="alpha-org")
    config_store.create_context("beta", "https://shared.example.com", org_slug="beta-org")
    config_store.create_context("local", "http://localhost:3334", set_active=True)
    monkeypatch.setattr(auth, "_login_auto", lambda **kwargs: calls.append(kwargs))

    result = CliRunner().invoke(app, ["auth", "login", "https://shared.example.com"])

    assert result.exit_code == 1
    assert calls == []
    plain = _plain(result.output)
    assert "alpha" in plain
    assert "beta" in plain


def test_auth_status_json_prints_the_signed_in_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    # A dispatcher reads its own user id from this to skip its own messages.
    me = {"user": {"id": "user-ada", "email": "ada@example.com"}, "organization": {"slug": "acme"}}

    class FakeClient:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def get(self, path: str) -> dict:
            assert path == "/auth/me"
            return me

        async def close(self) -> None:
            pass

    monkeypatch.setattr(config_store, "resolve_effective_context", lambda: None)
    monkeypatch.setattr(auth, "_compute_api_url", lambda _server: "http://testserver/api")
    monkeypatch.setattr(auth, "_current_credential_scope", lambda: None)
    monkeypatch.setattr(
        auth,
        "read_server_credentials",
        lambda *_args, **_kwargs: {"access_token": "tok", "access_token_expires_at": 1},
    )
    monkeypatch.setattr(auth, "SibylClient", FakeClient)

    result = CliRunner().invoke(app, ["auth", "status", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == me


def test_auth_status_json_answers_for_an_environment_token_with_no_stored_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Dispatchers run on SIBYL_AUTH_TOKEN with no saved login, like every net command.
    me = {"user": {"id": "user-ada"}, "organization": {"slug": "acme"}}

    class FakeClient:
        def __init__(self, **_kwargs: object) -> None:
            pass

        async def get(self, path: str) -> dict:
            assert path == "/auth/me"
            return me

        async def close(self) -> None:
            pass

    monkeypatch.setenv("SIBYL_AUTH_TOKEN", "sk_env_token")
    monkeypatch.delenv("SIBYL_API_URL", raising=False)
    monkeypatch.setattr(config_store, "resolve_effective_context", lambda: None)
    monkeypatch.setattr(auth, "_compute_api_url", lambda _server: "http://testserver/api")
    monkeypatch.setattr(auth, "_current_credential_scope", lambda: None)
    monkeypatch.setattr(auth, "read_server_credentials", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(auth, "SibylClient", FakeClient)

    result = CliRunner().invoke(app, ["auth", "status", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == me


def _two_servers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sibyl_cli import state

    monkeypatch.setattr(config_store.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(state, "_context_override", None)
    monkeypatch.setattr(state, "_ignore_selection", False)
    config_store.create_context("home", "https://home.example.com", org_slug="me", set_active=True)
    config_store.create_context("team", "https://team.example.com", org_slug="acme")


def test_set_token_for_another_server_saves_it_for_that_servers_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_servers(tmp_path, monkeypatch)
    saved: list[dict[str, object]] = []
    monkeypatch.setattr(auth, "_persist_tokens", lambda **kwargs: saved.append(kwargs))

    result = CliRunner().invoke(
        app, ["auth", "set-token", "tok", "--server", "https://team.example.com"]
    )

    assert result.exit_code == 0, result.output
    assert saved[0]["credential_scope_name"] == "context:team:org:acme"


def test_logging_out_of_another_server_leaves_nothing_that_still_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A context with no login of its own uses the one saved for its server."""
    _two_servers(tmp_path, monkeypatch)
    monkeypatch.setattr(auth_store.Path, "home", lambda: tmp_path)
    home, team = "https://home.example.com/api", "https://team.example.com/api"
    team_scope = "context:team:org:acme"
    auth_store.write_server_credentials(team, {"access_token": "server"})
    auth_store.write_server_credentials(
        team, {"access_token": "scoped"}, credential_scope=team_scope
    )
    auth_store.write_server_credentials(
        team, {"access_token": "bystander"}, credential_scope="context:other:org:acme"
    )
    auth_store.write_server_credentials(home, {"access_token": "home"})

    result = CliRunner().invoke(app, ["auth", "logout", "--server", "https://team.example.com"])

    assert result.exit_code == 0, result.output
    assert auth_store.read_server_credentials(team, credential_scope=team_scope) == {}
    assert auth_store.read_server_credentials(team) == {}
    other = auth_store.read_server_credentials(team, credential_scope="context:other:org:acme")
    assert other == {"access_token": "bystander"}
    assert auth_store.read_server_credentials(home) == {"access_token": "home"}


@pytest.mark.parametrize("timeout", [1, 11, 32])
def test_device_login_stops_waiting_at_the_timeout(
    timeout: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [100.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        auth.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + seconds)
    )
    monkeypatch.setattr(
        auth,
        "_start_device_flow",
        lambda **_kwargs: ("device-code", "USER-CODE", "https://verify.test", 5, 600),
    )
    pending = MagicMock(status_code=400, json=lambda: {"error": "authorization_pending"})
    monkeypatch.setattr("httpx.post", lambda *_args, **_kwargs: pending)

    with pytest.raises(TimeoutError):
        auth._login_via_device_flow(
            api_url="http://testserver/api", no_browser=True, timeout_seconds=timeout
        )

    assert clock[0] == 100 + timeout


def test_the_browser_login_only_gets_the_time_the_device_login_left(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [100.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: clock[0])

    def drop_out(**_kwargs: object) -> dict[str, str]:
        clock[0] += 40
        raise httpx.ReadTimeout("the server went away")

    browser = MagicMock(side_effect=auth._OAuthLoginError("denied"))
    monkeypatch.setattr(auth, "_login_via_device_flow", drop_out)
    monkeypatch.setattr(auth, "_login_via_oauth", browser)

    with pytest.raises(typer.Exit):
        auth._login_auto(
            api_url="http://testserver/api",
            email=None,
            password=None,
            break_glass_reason=None,
            no_browser=True,
            timeout_seconds=60,
            insecure=False,
            credential_scope_name=None,
        )

    assert browser.call_args.kwargs["timeout_seconds"] == 20
