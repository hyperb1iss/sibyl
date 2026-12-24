"""Auth-related CLI commands."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import threading
import time
import webbrowser
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

import typer
from rich.markup import escape

from sibyl_cli.auth_store import (
    auth_file_lock,
    clear_tokens,
    credential_scope,
    normalize_api_url,
    read_server_credentials,
    set_tokens,
    unwritable_store_problem,
)
from sibyl_cli.client import (
    SibylClient,
    SibylClientError,
    clear_client_cache,
    get_client,
    resolve_api_base_url,
)
from sibyl_cli.client_transport import _environment_auth_token
from sibyl_cli.common import (
    AlwaysJsonOption,
    console,
    create_table,
    error,
    info,
    notice,
    print_json,
    run_async,
    success,
    warn,
)

app = typer.Typer(help="Authentication and credentials")
CLI_AUTH_SCOPE = "mcp api:read api:write"


def _issuer_url_from_api_url(api_url: str) -> str:
    parts = urlsplit(api_url)
    path = parts.path.rstrip("/")
    path = path.removesuffix("/api")
    return urlunsplit((parts.scheme, parts.netloc, path, "", ""))


def _pkce_s256(code_verifier: str) -> str:
    sha256 = hashlib.sha256(code_verifier.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(sha256).decode("utf-8").rstrip("=")


def _effective_context_name(context_name: str | None = None) -> str | None:
    """Resolve the context every other command would use for this invocation."""
    from sibyl_cli import config_store

    return context_name or config_store.resolve_context_name()


def _compute_api_url(server: str | None, *, context_name: str | None = None) -> str:
    """Resolve the server an auth command should act on.

    An explicit --server/URL wins; everything else defers to the client's
    resolver, so the token lands under the key later commands read back.
    """
    if server and server.strip():
        raw = server.strip().rstrip("/")
        if raw.endswith("/api"):
            return normalize_api_url(raw)
        return normalize_api_url(raw + "/api")

    return normalize_api_url(resolve_api_base_url(_effective_context_name(context_name)))


def _current_credential_scope(context_name: str | None = None) -> str | None:
    from sibyl_cli import config_store

    resolved = _effective_context_name(context_name)
    ctx = config_store.get_context(resolved) if resolved else None
    if ctx is None:
        return None
    return credential_scope(ctx.name, ctx.org_slug)


def _login_credential_scope(context_name: str | None = None) -> str | None:
    if not context_name:
        return _current_credential_scope()
    return _current_credential_scope(context_name) or credential_scope(context_name, None)


def _contexts_for_server(api_url: str) -> list[str]:
    from sibyl_cli import config_store

    target = normalize_api_url(api_url)
    return [
        ctx.name
        for ctx in config_store.list_contexts()
        if normalize_api_url(f"{ctx.server_url}/api") == target
    ]


def _context_for_server(api_url: str) -> str | None:
    """Find the configured context that points at this API URL, if any.

    Several contexts can share one server and differ only by org, so config
    order must not decide which credential a login overwrites. The selected
    context wins whenever it points at the target; otherwise an ambiguous
    server is a question for the user, not a guess.
    """
    matches = _contexts_for_server(api_url)
    if not matches:
        return None

    selected = _effective_context_name()
    if selected and selected in matches:
        return selected
    if len(matches) > 1:
        error(
            f"{escape(api_url)} is configured by more than one context: "
            f"{escape(', '.join(sorted(matches)))}."
        )
        notice("Name the one you mean: sibyl -C <name> auth ...")
        raise typer.Exit(1)
    return matches[0]


def _scope_for_login_target(
    api_url: str,
    *,
    context_name: str | None,
    explicit_target: bool,
) -> str | None:
    """Derive the credential scope from the server the login actually targets.

    Credentials are keyed by server URL *and* scope, so a scope taken from the
    ambient selection while the URL comes from an explicit argument produces a
    key nothing reads back. An explicit target therefore defines its own scope.
    """
    if context_name:
        return _login_credential_scope(context_name)
    if not explicit_target:
        return _current_credential_scope()

    matched = _context_for_server(api_url)
    ambient = _effective_context_name()
    if ambient and ambient != matched:
        warn(
            f"Logging in to {escape(api_url)}, which is not the selected context "
            f"'{escape(ambient)}'. Storing the credential for "
            f"{escape(matched or 'this server')}."
        )
    return _current_credential_scope(matched) if matched else None


def _scope_for_server(api_url: str, server: str | None) -> str | None:
    """The scope a command's --server names, or the selected context's without one."""
    if not server:
        return _current_credential_scope()
    matched = _context_for_server(api_url)
    return _current_credential_scope(matched) if matched else None


def _login_target_context(api_url: str, explicit_target: bool) -> str | None:
    """The context a login without --context stored its credential for."""
    if not explicit_target:
        return _effective_context_name()
    return _context_for_server(api_url)


def _load_oauth_metadata(*, issuer_url: str, insecure: bool = False) -> dict:
    import httpx

    resp = httpx.get(
        issuer_url.rstrip("/") + "/.well-known/oauth-authorization-server",
        timeout=10,
        verify=not insecure,
    )
    resp.raise_for_status()
    return resp.json()


def _start_callback_server() -> tuple[HTTPServer, str, threading.Event, dict[str, str]]:
    result: dict[str, str] = {}
    done = threading.Event()

    class CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            _ = format, args  # Suppress logging

        def do_GET(self) -> None:
            parts = urlsplit(self.path)
            qs = parse_qs(parts.query)
            code = (qs.get("code") or [""])[0]
            state = (qs.get("state") or [""])[0]
            if code:
                result["code"] = code
            if state:
                result["state"] = state

            body = (
                "Sibyl auth complete. You can close this tab and return to your terminal."
                if code
                else "Missing code. You can close this tab and try again."
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))
            done.set()

    httpd = HTTPServer(("127.0.0.1", 0), CallbackHandler)
    port = int(httpd.server_address[1])
    redirect_uri = f"http://127.0.0.1:{port}/callback"

    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, redirect_uri, done, result


def _register_oauth_client(
    *,
    registration_endpoint: str,
    redirect_uri: str,
    insecure: bool = False,
) -> tuple[str, str]:
    import httpx

    reg_payload = {
        "redirect_uris": [redirect_uri],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "scope": CLI_AUTH_SCOPE,
        "client_name": "sibyl-cli",
    }

    reg_resp = httpx.post(registration_endpoint, json=reg_payload, timeout=10, verify=not insecure)
    if reg_resp.status_code >= 400:
        reg_payload["token_endpoint_auth_method"] = "client_secret_post"
        reg_resp = httpx.post(
            registration_endpoint, json=reg_payload, timeout=10, verify=not insecure
        )
    reg_resp.raise_for_status()

    reg = reg_resp.json()
    client_id = str(reg.get("client_id", "")).strip()
    client_secret = str(reg.get("client_secret", "")).strip()
    if not client_id:
        raise ValueError("Client registration response missing client_id")
    return client_id, client_secret


def _exchange_oauth_code(
    *,
    token_endpoint: str,
    code: str,
    redirect_uri: str,
    client_id: str,
    client_secret: str,
    code_verifier: str,
    resource: str,
    insecure: bool = False,
) -> dict:
    import httpx

    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": code_verifier,
        "resource": resource,
    }
    if client_secret:
        data["client_secret"] = client_secret

    token_resp = httpx.post(token_endpoint, data=data, timeout=15, verify=not insecure)
    token_resp.raise_for_status()
    return token_resp.json()


@contextmanager
def _saving_login() -> Generator[None]:
    """End the command plainly when the store refuses a finished login."""
    try:
        yield
    except OSError as exc:
        error(
            f"The login could not be saved: {escape(unwritable_store_problem(exc))}. "
            "Run the login again from a shell that can write there."
        )
        raise typer.Exit(1) from exc


def _persist_tokens(
    *,
    api_url: str,
    access_token: str,
    refresh_token: str | None = None,
    expires_in: int | None = None,
    credential_scope_name: str | None = None,
) -> None:
    """Persist access token and optionally refresh token for the server."""
    from sibyl_cli.pending_identity import warm_pending_replay_identity

    with _saving_login():
        set_tokens(
            api_url,
            access_token,
            refresh_token=refresh_token,
            expires_in=expires_in,
            credential_scope=credential_scope_name,
        )
    warm_pending_replay_identity(
        api_url,
        access_token,
        credential_scope=credential_scope_name,
    )


class _DeviceLoginError(RuntimeError):
    def __init__(self, message: str, payload: dict | None = None):
        super().__init__(message)
        self.payload = payload


def _start_device_flow(*, api_url: str, insecure: bool = False) -> tuple[str, str, str, int, int]:
    import httpx

    start_url = api_url.rstrip("/") + "/auth/device"
    resp = httpx.post(
        start_url,
        json={
            "client_name": "sibyl-cli",
            "scope": CLI_AUTH_SCOPE,
            "interval": 5,
            "expires_in": 600,
        },
        timeout=10,
        verify=not insecure,
    )
    resp.raise_for_status()
    start = resp.json()

    device_code = str(start.get("device_code", "")).strip()
    user_code = str(start.get("user_code", "")).strip()
    verify = (
        str(start.get("verification_uri_complete", "")).strip()
        or str(start.get("verification_uri", "")).strip()
    )
    interval = int(start.get("interval") or 5)
    expires_in = int(start.get("expires_in") or 600)

    if not device_code or not user_code or not verify:
        raise _DeviceLoginError("Server returned an invalid device auth payload", start)

    return device_code, user_code, verify, interval, expires_in


def _poll_device_token(
    *,
    token_url: str,
    device_code: str,
    interval: int,
    deadline: float,
    insecure: bool = False,
) -> dict:
    import httpx

    poll_interval = max(1, interval)
    while (remaining := deadline - time.monotonic()) > 0:
        token_resp = httpx.post(
            token_url,
            data={
                "device_code": device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
            timeout=min(15, max(1, remaining)),
            verify=not insecure,
        )
        data = token_resp.json()

        if token_resp.status_code < 400 and isinstance(data, dict) and data.get("access_token"):
            return data

        err = str(data.get("error", "")).strip() if isinstance(data, dict) else ""
        if err in {"authorization_pending", "slow_down", ""}:
            if err == "slow_down":
                poll_interval = min(60, poll_interval + 2)
            time.sleep(max(0, min(poll_interval, deadline - time.monotonic())))
            continue

        raise _DeviceLoginError(
            f"Device login failed: {err or 'unknown'}", data if isinstance(data, dict) else None
        )

    raise TimeoutError("Timed out waiting for approval")


class _OAuthLoginError(RuntimeError):
    def __init__(self, message: str, payload: dict | None = None):
        super().__init__(message)
        self.payload = payload


def _oauth_pkce_login(
    *,
    api_url: str,
    no_browser: bool,
    timeout_seconds: int,
    insecure: bool = False,
    credential_scope_name: str | None = None,
) -> tuple[str, str, str, int | None]:
    issuer_url = _issuer_url_from_api_url(api_url)
    resource = issuer_url.rstrip("/") + "/mcp"

    meta = _load_oauth_metadata(issuer_url=issuer_url, insecure=insecure)
    authorization_endpoint = str(meta.get("authorization_endpoint", "")).strip()
    token_endpoint = str(meta.get("token_endpoint", "")).strip()
    registration_endpoint = str(meta.get("registration_endpoint", "")).strip()
    if not authorization_endpoint or not token_endpoint or not registration_endpoint:
        raise _OAuthLoginError(
            "OAuth metadata missing authorization/token/registration endpoints", meta
        )

    httpd, redirect_uri, done, result = _start_callback_server()
    try:
        client_id, client_secret = _register_oauth_client(
            registration_endpoint=registration_endpoint,
            redirect_uri=redirect_uri,
            insecure=insecure,
        )
    except Exception as e:
        httpd.shutdown()
        raise _OAuthLoginError(f"OAuth setup failed: {e}") from e

    state = secrets.token_urlsafe(16)
    code_verifier = secrets.token_urlsafe(64)
    code_challenge = _pkce_s256(code_verifier)

    auth_url = (
        authorization_endpoint
        + "?"
        + urlencode(
            {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                "state": state,
                "scope": CLI_AUTH_SCOPE,
                "resource": resource,
            }
        )
    )

    if no_browser:
        console.print("Open this URL on this machine to log in:")
        typer.echo(auth_url)
    else:
        webbrowser.open(auth_url, new=1, autoraise=True)

    if not done.wait(timeout=timeout_seconds):
        httpd.shutdown()
        raise TimeoutError("Timed out waiting for browser login")

    httpd.shutdown()
    code = result.get("code", "").strip()
    returned_state = result.get("state", "").strip()
    if not code or returned_state != state:
        raise _OAuthLoginError("OAuth callback missing code or state mismatch")

    tok = _exchange_oauth_code(
        token_endpoint=token_endpoint,
        code=code,
        redirect_uri=redirect_uri,
        client_id=client_id,
        client_secret=client_secret,
        code_verifier=code_verifier,
        resource=resource,
        insecure=insecure,
    )

    access_token = str(tok.get("access_token", "")).strip()
    refresh_token = str(tok.get("refresh_token", "")).strip()
    expires_in = tok.get("expires_in")
    expires_in_int = int(expires_in) if expires_in else None
    if not access_token:
        raise _OAuthLoginError("Token response missing access_token", tok)

    # Store OAuth metadata. The caller persists the token response once after
    # the login method returns so one successful login creates one lineage.
    from sibyl_cli.auth_store import write_server_credentials

    with _saving_login(), auth_file_lock():
        write_server_credentials(
            api_url,
            {
                "oauth_client_id": client_id,
                "oauth_client_secret": client_secret,
                "issuer_url": issuer_url,
            },
            credential_scope=credential_scope_name,
        )
    return access_token, refresh_token, issuer_url, expires_in_int


def _local_password_login(
    *,
    api_url: str,
    email: str,
    password: str,
    break_glass_reason: str | None = None,
) -> dict:
    client = SibylClient(base_url=api_url, auth_token="")

    @run_async
    async def _run() -> dict:
        try:
            return await client.local_login(
                email=email,
                password=password,
                break_glass_reason=break_glass_reason,
            )
        finally:
            await client.close()

    return _run()


def _login_via_device_flow(
    *, api_url: str, no_browser: bool, timeout_seconds: int, insecure: bool = False
) -> dict:
    """Execute device authorization flow. Returns token response dict."""
    token_url = api_url.rstrip("/") + "/auth/device/token"
    device_code, user_code, verify, interval, expires_in = _start_device_flow(
        api_url=api_url, insecure=insecure
    )

    info(f"User code: {escape(user_code)}")
    if no_browser:
        console.print("Open this URL in any browser to approve:")
        typer.echo(verify)
    else:
        webbrowser.open(verify, new=1, autoraise=True)
        info(f"Opened browser to approve: {escape(verify)}")

    deadline = time.monotonic() + min(timeout_seconds, expires_in)
    tok = _poll_device_token(
        token_url=token_url,
        device_code=device_code,
        interval=interval,
        deadline=deadline,
        insecure=insecure,
    )
    access_token = str(tok.get("access_token", "")).strip()
    if not access_token:
        raise _DeviceLoginError("Token response missing access_token", tok)
    return tok


def _login_via_oauth(
    *,
    api_url: str,
    no_browser: bool,
    timeout_seconds: int,
    insecure: bool = False,
    credential_scope_name: str | None = None,
) -> dict:
    """Execute OAuth PKCE flow. Returns token response dict."""
    access_token, refresh_token, _issuer, expires_in = _oauth_pkce_login(
        api_url=api_url,
        no_browser=no_browser,
        timeout_seconds=timeout_seconds,
        insecure=insecure,
        credential_scope_name=credential_scope_name,
    )
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "expires_in": expires_in,
    }


def _login_via_local_password(
    *,
    api_url: str,
    email: str,
    password: str,
    break_glass_reason: str | None = None,
) -> dict:
    """Execute local password login. Returns token response dict."""
    result = _local_password_login(
        api_url=api_url,
        email=email,
        password=password,
        break_glass_reason=break_glass_reason,
    )
    token = str(result.get("access_token", "")).strip()
    if not token:
        raise _OAuthLoginError("Local login response missing access_token", result)
    return result


def _login_auto(
    *,
    api_url: str,
    no_browser: bool,
    timeout_seconds: int,
    email: str | None,
    password: str | None,
    break_glass_reason: str | None = None,
    insecure: bool = False,
    credential_scope_name: str | None = None,
) -> None:
    """Log in and save the credentials, or exit.

    Preference order:
    1) Local password login when email/password are provided
    2) Device authorization flow (best for remote/headless)
    3) OAuth PKCE (MCP authorization server)
    """
    import httpx

    # 1) Local password login when explicitly requested with credentials.
    if email or password:
        if not email or not password:
            error("Local login requires both --email and --password.")
            raise typer.Exit(1)
        try:
            tok = _login_via_local_password(
                api_url=api_url,
                email=email,
                password=password,
                break_glass_reason=break_glass_reason,
            )
        except SibylClientError as e:
            error(escape(str(e)))
            raise typer.Exit(1) from e
        except _OAuthLoginError as e:
            error(escape(str(e)))
            if e.payload is not None:
                print_json(e.payload)
            raise typer.Exit(1) from e

        _persist_tokens(
            api_url=api_url,
            access_token=tok["access_token"],
            refresh_token=tok.get("refresh_token"),
            expires_in=tok.get("expires_in"),
            credential_scope_name=credential_scope_name,
        )
        _warn_if_env_token_overrides_login()
        success(f"Login complete (saved credentials for {escape(api_url)})")
        return

    # 2) Device flow (preferred for browser-based login)
    started = time.monotonic()
    try:
        tok = _login_via_device_flow(
            api_url=api_url,
            no_browser=no_browser,
            timeout_seconds=timeout_seconds,
            insecure=insecure,
        )
        _persist_tokens(
            api_url=api_url,
            access_token=tok["access_token"],
            refresh_token=tok.get("refresh_token"),
            expires_in=tok.get("expires_in"),
            credential_scope_name=credential_scope_name,
        )
        _warn_if_env_token_overrides_login()
        success(f"Login complete (saved credentials for {escape(api_url)})")
        return
    except TimeoutError as e:
        error("Timed out waiting for approval")
        raise typer.Exit(1) from e
    except httpx.HTTPStatusError as e:
        # Not supported on server -> fall through to OAuth.
        if e.response.status_code not in {404, 405}:
            error(f"Device login failed: {escape(str(e))}")
            raise typer.Exit(1) from e
    except _DeviceLoginError as e:
        error(escape(str(e)))
        if e.payload is not None:
            print_json(e.payload)
        raise typer.Exit(1) from e
    except typer.Exit:
        # The login succeeded but could not be saved; another method would only
        # end the same way.
        raise
    except Exception as e:
        # Best-effort fall-through to OAuth when device flow isn't available.
        info(f"Device login unavailable ({type(e).__name__}); trying OAuth login.")

    # 3) OAuth PKCE
    try:
        tok = _login_via_oauth(
            api_url=api_url,
            no_browser=no_browser,
            timeout_seconds=max(1, timeout_seconds - int(time.monotonic() - started)),
            insecure=insecure,
            credential_scope_name=credential_scope_name,
        )
        _persist_tokens(
            api_url=api_url,
            access_token=tok["access_token"],
            refresh_token=tok.get("refresh_token"),
            expires_in=tok.get("expires_in"),
            credential_scope_name=credential_scope_name,
        )
        _warn_if_env_token_overrides_login()
        success(f"Login complete (saved credentials for {escape(api_url)})")
        return
    except TimeoutError as e:
        error("Timed out waiting for browser login")
        raise typer.Exit(1) from e
    except httpx.HTTPStatusError as e:
        if e.response.status_code not in {404, 405}:
            error(f"OAuth login failed: {escape(str(e))}")
            raise typer.Exit(1) from e
    except _OAuthLoginError as e:
        # OAuth isn't available / misconfigured -> try local.
        if e.payload is not None:
            info("OAuth not available; falling back to local login if credentials provided.")
        else:
            info("OAuth not available; falling back to local login if credentials provided.")
    except typer.Exit:
        raise
    except Exception as e:
        info(
            f"OAuth login unavailable ({type(e).__name__}); falling back to local login if credentials provided."
        )

    error(
        "No supported login methods detected for this server (need device/oauth, or provide --email/--password)."
    )
    raise typer.Exit(1)


def _settle_login_org(api_url: str, context_name: str | None, saved_scope: str | None) -> None:
    """Land a fresh login in the org its context means.

    A device or OAuth login receives a token for whatever org the server picks,
    which on a team server is the caller's auto-created personal org, so every
    later command silently acts there. A context that names an org is switched
    to it. A context without one adopts the caller's only team org, and several
    team orgs are the caller's choice, not a guess.

    Every request here carries the token this login just saved: an ambient
    SIBYL_AUTH_TOKEN could belong to another user, and switching with it would
    store that user's credential under this context.
    """
    from sibyl_cli import config_store
    from sibyl_cli.org import pin_context_org, store_org_tokens

    ctx = config_store.get_context(context_name) if context_name else None
    if ctx is None:
        return
    saved = read_server_credentials(api_url, credential_scope=saved_scope)
    saved_token = str(saved.get("access_token") or "").strip()
    if not saved_token:
        return
    client = SibylClient(base_url=api_url, auth_token=saved_token, context_name=ctx.name)

    @run_async
    async def _identity() -> tuple[dict, dict]:
        try:
            me = await client._request("GET", "/auth/me", _replay_pending=False)
            orgs = await client._request("GET", "/orgs", _replay_pending=False)
            return me, orgs
        finally:
            await client.close()

    @run_async
    async def _switch(slug: str) -> dict:
        try:
            return await client._request(
                "POST",
                f"/orgs/{slug}/switch",
                _buffer_pending=False,
                _replay_pending=False,
            )
        finally:
            await client.close()

    try:
        me, listing = _identity()
    except SibylClientError as e:
        warn(f"Signed in, but could not confirm which org this login uses: {escape(str(e))}")
        return

    current = me.get("organization") or {}
    orgs = [org for org in listing.get("orgs") or [] if isinstance(org, dict)]
    pinned = (ctx.org_slug or "").strip()
    if pinned:
        if current.get("slug") == pinned:
            return
        target_slug = pinned
    else:
        current_org = next((org for org in orgs if org.get("id") == current.get("id")), None)
        if current_org is None or not current_org.get("is_personal"):
            return
        teams = [org for org in orgs if not org.get("is_personal")]
        if not teams:
            return
        if len(teams) > 1:
            warn(
                f"Signed in to your personal org. This server also has team orgs: "
                f"{escape(', '.join(str(org.get('slug')) for org in teams))}."
            )
            info(f"Work in one with: sibyl -C {escape(ctx.name)} org switch <slug>")
            return
        target_slug = str(teams[0].get("slug") or "")
        if not target_slug:
            return

    try:
        switched = _switch(target_slug)
    except SibylClientError as e:
        warn(f"Signed in, but could not switch to org '{escape(target_slug)}': {escape(str(e))}")
        return
    token = str(switched.get("access_token") or "").strip()
    if not token:
        warn(f"Signed in, but the switch to org '{escape(target_slug)}' returned no token")
        return
    try:
        expires_in = int(switched["expires_in"]) if switched.get("expires_in") is not None else None
    except (TypeError, ValueError):
        # An unreadable expiry only costs the early-refresh hint; the switch
        # itself succeeded and the login must not fail after saving.
        expires_in = None
    store_org_tokens(
        client.base_url,
        token,
        refresh_token=str(switched.get("refresh_token") or "").strip() or None,
        expires_in=expires_in,
        scope_name=credential_scope(ctx.name, target_slug),
    )
    pin_context_org(ctx.name, target_slug)
    clear_client_cache()
    organization = switched.get("organization") or {}
    org_name = str(organization.get("name") or target_slug)
    success(f"Using org {escape(org_name)} ({escape(target_slug)})")


def _warn_if_env_token_overrides_login() -> None:
    if os.environ.get("SIBYL_AUTH_TOKEN", "").strip():
        warn(
            "SIBYL_AUTH_TOKEN is set and will override saved login credentials. "
            "Unset it to use this login."
        )
    return


@app.command("status")
def status_cmd(
    json_output: bool = typer.Option(
        False,
        "--json",
        "-j",
        help="Print the signed-in user and organization as JSON instead of status lines",
    ),
) -> None:
    """Show auth status for the current context."""
    from sibyl_cli import config_store

    ctx = config_store.resolve_effective_context()
    api_url = _compute_api_url(None)
    scope = _current_credential_scope()
    creds = read_server_credentials(api_url, credential_scope=scope)
    token = str(creds.get("access_token") or "").strip()
    refresh = str(creds.get("refresh_token") or "").strip()
    expires_at = creds.get("access_token_expires_at")

    # Requests prefer a SIBYL_AUTH_TOKEN bound to this server over a stored
    # login, so the status answers for whichever credential they would send.
    env_token = _environment_auth_token(api_url)
    if not token and not env_token:
        error("No auth token found (set one with: sibyl auth set-token <token>)")
        raise typer.Exit(1)

    if not json_output and env_token:
        info(f"Using SIBYL_AUTH_TOKEN (server: {escape(api_url)})")
    elif not json_output:
        if expires_at is not None and time.time() >= int(expires_at):
            info(f"Stored access token is expired (server: {escape(api_url)})")
        elif expires_at is not None:
            remaining = max(0, int(int(expires_at) - time.time()))
            info(f"Stored access token expires in {remaining}s (server: {escape(api_url)})")
        else:
            info(f"Stored access token has no saved expiry (server: {escape(api_url)})")

        if refresh:
            info("Refresh token found")
        else:
            info("No refresh token saved; automatic renewal is unavailable")

    client = SibylClient(base_url=api_url, context_name=ctx.name if ctx else None)

    @run_async
    async def _run() -> dict:
        try:
            return await client.get("/auth/me")
        finally:
            await client.close()

    try:
        me = _run()
    except SibylClientError as e:
        error(escape(str(e)))
        raise typer.Exit(1) from e

    if json_output:
        print_json(me)
        return
    success(f"Auth is valid (server: {escape(api_url)})")


@app.command("set-token")
def set_token_cmd(
    token: str,
    server: str | None = typer.Option(
        None,
        "--server",
        "-s",
        help="Server URL to set token for (defaults to active context)",
    ),
) -> None:
    """Set an auth token for a server."""
    api_url = _compute_api_url(server)
    _persist_tokens(
        api_url=api_url,
        access_token=token.strip(),
        credential_scope_name=_scope_for_server(api_url, server),
    )
    success(f"Auth token saved for {escape(api_url)}; refresh credentials cleared")


@app.command("logout")
def logout_cmd(
    server: str | None = typer.Option(
        None,
        "--server",
        "-s",
        help="Server URL to clear tokens for (defaults to active context)",
    ),
    all_servers: bool = typer.Option(
        False,
        "--all",
        "-a",
        help="Clear tokens for ALL servers",
    ),
) -> None:
    """Log out: clear the saved tokens for a server."""
    from sibyl_cli.auth_store import clear_all_tokens

    if all_servers:
        clear_all_tokens()
        success("All auth tokens cleared")
    else:
        api_url = _compute_api_url(server)
        clear_tokens(api_url, credential_scope=_scope_for_server(api_url, server))
        success(f"Auth tokens cleared for {escape(api_url)}")


@app.command("login")
def login_cmd(
    url: str = typer.Argument(
        "",
        help="Server URL (e.g. https://sibyl.example.com). If omitted, uses active context or default.",
    ),
    server: str | None = typer.Option(
        None,
        "--server",
        "-s",
        help="Server base URL (alias for positional URL)",
    ),
    context: str | None = typer.Option(
        None,
        "--context",
        "-c",
        help="Name of the context to create or update for this server",
    ),
    no_browser: bool = typer.Option(
        False, "--no-browser", help="Print the login URL and wait, without opening a browser"
    ),
    timeout_seconds: int = typer.Option(
        600, "--timeout", min=1, help="Seconds to wait for approval"
    ),
    email: str | None = typer.Option(None, "--email", "-e", help="Email, for password login"),
    password: str | None = typer.Option(
        None, "--password", "-p", help="Password, for password login"
    ),
    break_glass_reason: str | None = typer.Option(
        None,
        "--break-glass-reason",
        help="Reason, when the server allows password login only in an emergency",
    ),
    insecure: bool = typer.Option(
        False,
        "--insecure",
        "-k",
        help="Disable SSL certificate verification (for self-signed certs)",
    ),
    use: bool = typer.Option(
        False,
        "--use",
        "-u",
        help="Make a newly created --context the active context",
    ),
) -> None:
    """Login to a Sibyl server and save credentials.

    A new --context becomes active only with --use or when no context is
    active yet, so logging in to a team server never redirects the commands
    other sessions on this machine are running.

    Examples:
        sibyl auth login                           # Login to active context or default
        sibyl auth login https://sibyl.example.com # Login to specific server
        sibyl auth login https://prod.com -c prod  # Login and create 'prod' context
    """
    # Positional URL takes precedence over --server option
    effective_server = url.strip() if url.strip() else server
    api_url = _compute_api_url(effective_server, context_name=context)
    scope = _scope_for_login_target(
        api_url,
        context_name=context,
        explicit_target=bool(effective_server),
    )

    # Perform login
    _login_auto(
        api_url=api_url,
        no_browser=no_browser,
        timeout_seconds=timeout_seconds,
        email=email,
        password=password,
        break_glass_reason=break_glass_reason,
        insecure=insecure,
        credential_scope_name=scope,
    )

    # Create/update context if requested
    if context:
        from sibyl_cli.config_store import (
            create_context,
            get_active_context_name,
            get_context,
            update_context,
        )

        # Extract base server URL from api_url (remove /api suffix)
        parts = urlsplit(api_url)
        path = parts.path.rstrip("/").removesuffix("/api")
        server_url = urlunsplit((parts.scheme, parts.netloc, path, "", ""))

        existing = get_context(context)
        if existing:
            update_context(context, server_url=server_url, insecure=insecure)
            info(f"Updated context '{escape(context)}' with server {escape(server_url)}")
        else:
            active = get_active_context_name()
            activate = use or not active
            create_context(
                name=context, server_url=server_url, set_active=activate, insecure=insecure
            )
            if activate:
                success(f"Created context '{escape(context)}' and set as active")
            else:
                success(
                    f"Created context '{escape(context)}'; "
                    f"the active context is still '{escape(str(active))}'"
                )
                info(
                    f"Target it with: sibyl -C {escape(context)} <command>, or make it active "
                    f"with: sibyl config context use {escape(context)}"
                )

        clear_client_cache()

    _settle_login_org(
        api_url,
        context or _login_target_context(api_url, bool(effective_server)),
        scope,
    )


@app.command("local-signup")
def local_signup_cmd(
    email: str = typer.Option(..., "--email", "-e", help="Email address"),
    password: str = typer.Option(..., "--password", "-p", help="Password (min 8 chars)"),
    name: str = typer.Option(..., "--name", "-n", help="Display name"),
    json_output: AlwaysJsonOption = False,
) -> None:
    """Create a local user and save the returned access token."""
    client = get_client()

    @run_async
    async def _run() -> dict:
        return await client.local_signup(email=email, password=password, name=name)

    try:
        result = _run()
        token = str(result.get("access_token", "")).strip()
        if token:
            _persist_tokens(
                api_url=_compute_api_url(None),
                access_token=token,
                refresh_token=result.get("refresh_token"),
                expires_in=result.get("expires_in"),
                credential_scope_name=_current_credential_scope(),
            )
            notice("Auth tokens saved to ~/.sibyl/auth.json")
        print_json(result)
    except SibylClientError as e:
        error(escape(str(e)))
        raise typer.Exit(1) from e


api_key_app = typer.Typer(help="API keys")
app.add_typer(api_key_app, name="api-key")


# Fields a listed key may carry into output. The key secret is shown only once,
# at creation, so this allowlist keeps any field the server adds later out of the
# terminal and out of pipes.
API_KEY_LIST_FIELDS: tuple[str, ...] = (
    "id",
    "name",
    "prefix",
    "scopes",
    "project_ids",
    "memory_space_ids",
    "created_at",
    "expires_at",
    "last_used_at",
    "revoked_at",
)


def _listed_api_keys(result: object) -> list[dict[str, object]]:
    """Project the server's key listing onto the allowlist.

    A listing that is not an object holding a list of key objects is a server
    fault, and reporting it as "no keys" would hide that, so it raises instead.
    """
    raw_keys = result.get("keys") if isinstance(result, Mapping) else None
    if not isinstance(raw_keys, list) or not all(isinstance(key, Mapping) for key in raw_keys):
        raise SibylClientError(
            "Server returned a malformed API key listing; expected a list of keys.",
            error_code="api_key_listing_invalid",
        )
    return [
        {field: key[field] for field in API_KEY_LIST_FIELDS if field in key} for key in raw_keys
    ]


def _parse_timestamp(value: object) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _short_date(value: object) -> str:
    return str(value)[:10] if value else "-"


def _api_key_limits(key: Mapping[str, object]) -> str:
    limits: list[str] = []
    for field, singular, plural in (
        ("project_ids", "project", "projects"),
        ("memory_space_ids", "space", "spaces"),
    ):
        ids = key.get(field)
        count = len(ids) if isinstance(ids, list) else 0
        if count:
            limits.append(f"{count} {singular if count == 1 else plural}")
    return ", ".join(limits) or "-"


def _api_key_status(key: Mapping[str, object], now: datetime) -> str:
    if key.get("revoked_at"):
        return "revoked"
    raw_expiry = key.get("expires_at")
    if not raw_expiry:
        return "active"
    expires_at = _parse_timestamp(raw_expiry)
    if expires_at is None:
        return "unknown"
    return "expired" if expires_at <= now else "active"


@api_key_app.command("list")
def api_key_list(
    json_output: bool = typer.Option(False, "--json", "-j", help="Print JSON"),
) -> None:
    """List your API keys in the active organization."""
    client = get_client()

    @run_async
    async def _run() -> list[dict[str, object]]:
        return _listed_api_keys(await client.list_api_keys())

    try:
        keys = _run()
    except SibylClientError as e:
        error(escape(str(e)))
        raise typer.Exit(1) from e

    if json_output:
        print_json({"keys": keys})
        return

    if not keys:
        info("No API keys found")
        return

    now = datetime.now(UTC)
    table = create_table(
        "API Keys",
        "Name",
        "ID",
        "Prefix",
        "Scopes",
        "Limits",
        "Created",
        "Last Used",
        "Expires",
        "Status",
    )
    for key in keys:
        scopes = key.get("scopes")
        cells = (
            str(key.get("name") or ""),
            str(key.get("id") or ""),
            str(key.get("prefix") or ""),
            ", ".join(str(scope) for scope in scopes) if isinstance(scopes, list) else "",
            _api_key_limits(key),
            _short_date(key.get("created_at")),
            _short_date(key.get("last_used_at")),
            _short_date(key.get("expires_at")),
            _api_key_status(key, now),
        )
        # Key names are free text; unescaped brackets would parse as Rich markup.
        table.add_row(*(escape(cell) for cell in cells))
    console.print(table)


@api_key_app.command("create")
def api_key_create(
    name: str = typer.Option(..., "--name", "-n", help="Display name for this key"),
    live: bool = typer.Option(True, "--live/--test", help="Use sk_live_ (default) or sk_test_"),
    scopes: str = typer.Option(
        "mcp",
        "--scopes",
        help="Comma-separated scopes (default: mcp)",
    ),
    projects: str | None = typer.Option(
        None,
        "--projects",
        help="Comma-separated graph project IDs this key may access",
    ),
    memory_spaces: str | None = typer.Option(
        None,
        "--memory-spaces",
        help="Comma-separated memory-space IDs this key may access",
    ),
    expires_days: int | None = typer.Option(
        None,
        "--expires-days",
        help="Optional expiry in days (1-365)",
        min=1,
        max=365,
    ),
    json_output: AlwaysJsonOption = False,
) -> None:
    """Create an API key. The secret prints once."""
    client = get_client()

    @run_async
    async def _run() -> dict:
        scope_list: list[str] = []
        for raw_scope in (scopes or "").split(","):
            scope = str(raw_scope.strip())
            if scope:
                scope_list.append(scope)
        project_ids: list[str] = [
            project.strip() for project in (projects or "").split(",") if project.strip()
        ]
        memory_space_ids: list[str] = [
            space.strip() for space in (memory_spaces or "").split(",") if space.strip()
        ]
        return await client.create_api_key(
            name=name,
            live=live,
            scopes=scope_list,
            project_ids=project_ids,
            memory_space_ids=memory_space_ids,
            expires_days=expires_days,
        )

    try:
        result = _run()
        print_json(result)
    except SibylClientError as e:
        error(escape(str(e)))
        raise typer.Exit(1) from e


@api_key_app.command("revoke")
def api_key_revoke(api_key_id: str, json_output: AlwaysJsonOption = False) -> None:
    """Revoke an API key. It stops working at once."""
    client = get_client()

    @run_async
    async def _run() -> dict:
        return await client.revoke_api_key(api_key_id)

    try:
        result = _run()
        print_json(result)
    except SibylClientError as e:
        error(escape(str(e)))
        raise typer.Exit(1) from e
