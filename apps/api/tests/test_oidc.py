from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx2
import pytest
from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi.testclient import TestClient
from joserfc import jwt as jose_jwt
from joserfc.jwk import RSAKey
from structlog.testing import capture_logs

from sibyl import config as config_module
from sibyl.api.app import create_api_app
from sibyl.api.routes import auth as auth_routes
from sibyl.auth import oidc
from sibyl.config import OIDCProviderSettings, OIDCSettings
from sibyl_core.auth import OrganizationRole


class FakeRequest:
    def __init__(
        self,
        *,
        query_params: dict[str, str] | None = None,
        cookies: dict[str, str] | None = None,
    ) -> None:
        self.query_params = query_params or {}
        self.cookies = cookies or {}
        self.headers = {}
        self.client = SimpleNamespace(host="127.0.0.1")


def _provider() -> OIDCProviderSettings:
    return OIDCProviderSettings(
        name="entra",
        issuer="https://login.microsoftonline.com/tenant/v2.0",
        client_id="sibyl-client",
        client_secret_env="SIBYL_OIDC_ENTRA_CLIENT_SECRET",
        organization_slug="acme",
    )


def _install_provider(monkeypatch: pytest.MonkeyPatch) -> OIDCProviderSettings:
    provider = _provider()
    monkeypatch.setattr(
        config_module.settings,
        "oidc",
        OIDCSettings(providers=[provider], session_minutes=15),
    )
    return provider


def _set_cookie_headers(response) -> list[str]:
    return [value.decode() for name, value in response.raw_headers if name.lower() == b"set-cookie"]


def test_oidc_provider_list_exposes_configured_enterprise_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _install_provider(monkeypatch)

    providers = oidc.enabled_oidc_providers()

    assert providers[0].name == provider.name
    assert providers[0].label == "Entra"
    assert providers[0].login_url == "/api/auth/oidc/entra/login"


def test_oidc_role_claim_supports_dotted_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_module.settings, "oidc", OIDCSettings(role_claim="resource.roles"))

    role = oidc.extract_sibyl_role(
        {"resource": {"roles": ["Sibyl.Member"]}},
        provider=_provider(),
    )

    assert role is OrganizationRole.MEMBER


@pytest.mark.parametrize(
    "claims",
    [
        ["Sibyl.Member", "Sibyl.Admin"],
        ["Sibyl.Admin", "Sibyl.Member"],
    ],
)
def test_oidc_role_claim_uses_deterministic_privilege_precedence(claims: list[str]) -> None:
    role = oidc.extract_sibyl_role({"roles": claims}, provider=_provider())

    assert role is OrganizationRole.ADMIN


def test_oidc_stable_subject_uses_entra_tenant_object_id() -> None:
    subject_key = oidc.stable_subject_key(
        provider=_provider(),
        claims={
            "iss": "https://login.microsoftonline.com/tenant/v2.0",
            "sub": "pairwise-subject",
            "tid": "tenant-id",
            "oid": "object-id",
            "email": "not-used@example.com",
        },
    )

    assert subject_key == "entra:tenant-id:object-id"


def test_oidc_id_token_verification_uses_provider_jwks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _provider()
    seen: dict[str, object] = {}

    class FakeJWKClient:
        def __init__(self, jwks_uri: str) -> None:
            seen["jwks_uri"] = jwks_uri

        def get_signing_key_from_jwt(self, token: str):
            seen["token"] = token
            return SimpleNamespace(key="public-key")

    def fake_decode(*args, **kwargs):
        seen["decode"] = (args, kwargs)
        return {
            "iss": provider.issuer,
            "sub": "subject",
            "roles": ["Sibyl.Admin"],
        }

    monkeypatch.setattr(oidc.jwt, "PyJWKClient", FakeJWKClient)
    monkeypatch.setattr(oidc.jwt, "decode", fake_decode)

    claims = oidc.verify_id_token(
        "id-token",
        provider=provider,
        jwks_uri="https://issuer.example/jwks",
    )

    assert claims["sub"] == "subject"
    assert seen["jwks_uri"] == "https://issuer.example/jwks"
    args, kwargs = seen["decode"]
    assert args[0] == "id-token"
    assert args[1] == "public-key"
    assert kwargs["audience"] == provider.client_id
    assert kwargs["issuer"] == provider.issuer


@pytest.mark.asyncio
async def test_oidc_callback_sets_access_cookie_without_refresh_cookie(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = _install_provider(monkeypatch)
    identity = oidc.OIDCClaims(
        provider=provider,
        claims={"sub": "subject", "roles": ["Sibyl.Member"]},
        subject_key="oidc:issuer:subject",
        subject="subject",
        issuer=provider.issuer,
        role=OrganizationRole.MEMBER,
    )
    issued = SimpleNamespace(
        user=SimpleNamespace(id=uuid4(), email="nova@example.com", name="Nova"),
        organization=SimpleNamespace(id=uuid4(), slug="sibyl", name="Sibyl"),
        session_id=uuid4(),
        access_token="oidc-access-token",
        access_expires=datetime.now(UTC) + timedelta(minutes=15),
    )

    monkeypatch.setattr(auth_routes, "oidc_callback_claims", AsyncMock(return_value=identity))
    monkeypatch.setattr(auth_routes, "provision_oidc_user", AsyncMock(return_value=issued))

    response = await auth_routes.oidc_callback(
        request=FakeRequest(query_params={"code": "auth-code"}),
        provider_name="entra",
    )

    headers = _set_cookie_headers(response)
    assert response.status_code == 302
    assert any(
        header.startswith(f"{auth_routes.ACCESS_TOKEN_COOKIE}=oidc-access-token")
        for header in headers
    )
    assert not any(header.startswith(f"{auth_routes.REFRESH_TOKEN_COOKIE}=") for header in headers)


def _provider_answers(monkeypatch: pytest.MonkeyPatch, **answer: object) -> None:
    client = SimpleNamespace(
        authorize_access_token=AsyncMock(**answer), authorize_redirect=AsyncMock(**answer)
    )
    monkeypatch.setattr(oidc, "get_oauth_client", lambda _provider: client)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("answer", "code", "reason"),
    [
        (
            {"return_value": {"userinfo": {"sub": "subject"}}},
            "oidc_missing_role",
            "missing a Sibyl role",
        ),
        # The sign-in was left open too long, or finished twice.
        (
            {"side_effect": OAuthError("mismatching_state")},
            "authentication_failed",
            "mismatching_state",
        ),
        (
            {"side_effect": httpx2.ConnectError("no route")},
            "authentication_failed",
            "ConnectError('no route')",
        ),
    ],
    ids=["no_role", "stale", "provider_down"],
)
async def test_a_refused_provider_sign_in_ends_on_the_login_page(
    monkeypatch: pytest.MonkeyPatch, answer: dict[str, object], code: str, reason: str
) -> None:
    """The person sees a code; whoever runs the server finds the reason in the log."""
    _install_provider(monkeypatch)
    _provider_answers(monkeypatch, **answer)
    provision = AsyncMock()
    monkeypatch.setattr(auth_routes, "provision_oidc_user", provision)
    monkeypatch.setattr(config_module.settings, "frontend_url", "https://sibyl.example.com/")

    with capture_logs() as logs:
        response = await auth_routes.oidc_callback(
            request=FakeRequest(query_params={"code": "auth-code"}), provider_name="entra"
        )

    (line,) = logs
    assert (line["event"], line["log_level"]) == ("provider_sign_in_refused", "warning")
    assert line["error"] == code
    assert reason in line["reason"]
    assert response.status_code == 302
    assert response.headers["location"] == f"https://sibyl.example.com/login?error={code}"
    assert _set_cookie_headers(response) == []
    provision.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_sign_in_the_provider_refuses_keeps_its_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_provider(monkeypatch)

    response = await auth_routes.oidc_callback(
        request=FakeRequest(query_params={"error": "access_denied"}), provider_name="entra"
    )

    assert response.headers["location"].endswith("/login?error=access_denied")


@pytest.mark.asyncio
async def test_a_callback_address_cannot_write_a_log_line_of_its_own(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_provider(monkeypatch)
    forged = "denied\r\n12:00:00 | info | signed_in user=ada\x1b[2K\u2028"

    with capture_logs() as logs:
        await auth_routes.oidc_callback(
            request=FakeRequest(query_params={"error": forged, "error_description": forged}),
            provider_name="entra",
        )

    (line,) = logs
    for written in (line["error"], line["reason"]):
        assert "signed_in user=ada" in written
        assert written.isascii()
        assert written.isprintable()


@pytest.mark.asyncio
async def test_a_sign_in_the_provider_does_not_answer_ends_on_the_login_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_provider(monkeypatch)
    _provider_answers(monkeypatch, side_effect=httpx2.ConnectError("refused"))

    response = await auth_routes.oidc_login(request=FakeRequest(), provider_name="entra")

    assert response.status_code == 302
    assert response.headers["location"].endswith("/login?error=authentication_failed")


SIGNING_KEY = RSAKey.generate_key(2048, {"kid": "k"})


def _provider_server(monkeypatch: pytest.MonkeyPatch, *, html: str = "", **claims: object) -> None:
    """A provider authlib really talks to: ``html`` is the page it answers with a web page."""
    provider = _install_provider(monkeypatch)
    issuer = provider.issuer
    nonces: list[str] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        page = request.url.path.rpartition("/")[2]
        if page == html:
            return httpx2.Response(200, html="<h1>please sign in to the wifi</h1>")
        if page == "openid-configuration":
            urls = {"token_endpoint": f"{issuer}/token", "jwks_uri": f"{issuer}/jwks"}
            return httpx2.Response(
                200, json={"issuer": issuer, "authorization_endpoint": f"{issuer}/auth", **urls}
            )
        if page == "jwks":
            return httpx2.Response(200, json={"keys": [SIGNING_KEY.as_dict(private=False)]})
        now = int(time.time())
        token = {"iss": issuer, "aud": provider.client_id, "sub": "s", "iat": now, "exp": now + 300}
        signed = jose_jwt.encode(
            {"alg": "RS256", "kid": "k"}, {**token, "nonce": nonces[-1], **claims}, SIGNING_KEY
        )
        return httpx2.Response(
            200, json={"access_token": "at", "token_type": "Bearer", "id_token": signed}
        )

    def client(_provider: OIDCProviderSettings):
        app = OAuth().register(
            name=provider.name,
            client_id=provider.client_id,
            client_secret="secret",
            server_metadata_url=f"{issuer}/openid-configuration",
            client_kwargs={"scope": "openid", "transport": httpx2.MockTransport(answer)},
        )
        create_url = app.create_authorization_url

        async def remember_nonce(*args: object, **kwargs: object) -> dict[str, str]:
            started = await create_url(*args, **kwargs)
            nonces.append(started["nonce"])
            return started

        app.create_authorization_url = remember_nonce
        return app

    monkeypatch.setattr(oidc, "get_oauth_client", client)


@pytest.mark.parametrize(
    ("answers", "code"),
    [
        ({"iss": "https://elsewhere.example"}, "oidc_id_token_invalid"),
        ({"aud": "another-app"}, "oidc_id_token_invalid"),
        ({"exp": 1}, "oidc_id_token_invalid"),
        ({"html": "openid-configuration"}, "authentication_failed"),
        ({"html": "token"}, "authentication_failed"),
        ({"html": "jwks"}, "authentication_failed"),
    ],
    ids=["issuer", "audience", "expired", "html_discovery", "html_token", "html_keys"],
)
def test_a_provider_answer_we_cannot_use_ends_on_the_login_page(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, str], code: str
) -> None:
    _provider_server(monkeypatch, **answers)
    # Not a `with` block, so the app's lifespan does not start.
    browser = TestClient(
        create_api_app(),
        base_url="https://testserver",
        follow_redirects=False,
        raise_server_exceptions=False,
    )

    response = browser.get("/auth/oidc/entra/login")
    if "/login?error=" not in response.headers["location"]:
        state = httpx2.URL(response.headers["location"]).params["state"]
        response = browser.get(f"/auth/oidc/entra/callback?code=c&state={state}")

    assert response.status_code == 302, response.text
    assert response.headers["location"].endswith(f"/login?error={code}")
