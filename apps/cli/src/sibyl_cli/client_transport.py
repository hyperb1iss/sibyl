"""Shared HTTP transport, error handling, and pending-write behavior."""

import os
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any, Self, cast

import httpx

from sibyl_cli import state
from sibyl_cli.auth_store import (
    async_auth_file_lock,
    cache_pending_replay_identity,
    credential_scope,
    get_access_token,
    is_access_token_expired,
    is_stored_token_usable,
    normalize_api_url,
    read_server_credentials,
)
from sibyl_cli.pending_identity import (
    normalize_replay_identity,
    pending_identity_matches,
    stored_replay_identity,
)
from sibyl_cli.pending_writes import (
    PendingFailureCategory,
    PendingMetric,
    bind_pending_write_identity,
    create_pending_write,
    delete_pending_write,
    increment_attempts,
    is_corrupt_pending_write,
    is_read_like_post,
    list_pending_writes,
    pending_replay_lock,
    pending_resources_overlap,
    pending_write_resources,
    read_pending_write,
    record_pending_failure,
    record_pending_metric,
)

# Default server port (matches sibyl-server default)
DEFAULT_SERVER_PORT = 3334
BUFFERED_WRITE_METHODS = {"POST", "PATCH", "DELETE"}
# Finding and reaching the server is quick when there is a network at all, so
# this only has to outlast one lost DNS or SYN packet. Reads keep the client's
# full timeout, since the server may spend seconds compiling a context pack.
CONNECT_TIMEOUT_SECONDS = 8.0
AUTO_REPLAY_LIMIT = 8
AUTO_REPLAY_GRACE_SECONDS = 30.0
AUTO_REPLAY_BACKOFF_BASE_SECONDS = 2.0
AUTO_REPLAY_BACKOFF_MAX_SECONDS = 300.0
PENDING_WRITE_REMEDIATION = (
    "Sign in to the same server, user, and organization, then run 'sibyl pending-writes retry'. "
    "Use 'sibyl pending-writes list' to inspect writes needing attention or legacy ownership."
)
RENEW_OUTSIDE_SANDBOX = "Run 'sibyl auth status' outside the sandbox, then retry."
INIT_REMEDIATION = (
    "Start a server on this machine with 'sibyl up', or run 'sibyl setup <server-url>'."
)


@dataclass
class ErrorPayload:
    message: str
    error: str | None = None
    request_id: str | None = None
    remediation: str | None = None
    details: dict[str, object] | None = None


def _paired_automation_api_url() -> str | None:
    env_url = os.environ.get("SIBYL_API_URL", "").strip()
    env_token = os.environ.get("SIBYL_AUTH_TOKEN", "").strip()
    return env_url if env_url and env_token else None


def resolve_api_base_url(context_name: str | None = None) -> str:
    """Get API URL from context, config file, env var, or default.

    Priority:
    1. Explicit context (if provided)
    2. Paired automation environment (SIBYL_API_URL + SIBYL_AUTH_TOKEN)
    3. Active context's server_url
    4. Environment variable (SIBYL_API_URL)
    5. Legacy config file (server.url)
    6. Default (http://localhost:3334/api)

    This is the single source of truth for CLI server selection. `sibyl auth`
    resolves through it too, so a login stores its token under the same server
    key every later command reads.

    Args:
        context_name: Optional context name to use instead of active context.
    """
    # Lazy import to avoid circular dependency
    from sibyl_cli import config_store

    # 1. If explicit context provided, use that. A named context that does not
    #    exist stops the command rather than falling through, because falling
    #    through retargets the request at whatever server is active.
    if context_name:
        config_store.require_known_context(context_name)
        ctx = config_store.get_context(context_name)
        if ctx:
            return f"{ctx.server_url}/api"

    # 2. A paired URL and token are an explicit, self-contained automation
    #    target. Letting an interactive context override only the URL would
    #    send that token to the wrong server.
    if automation_url := _paired_automation_api_url():
        return automation_url

    # 3. Try active context
    ctx = config_store.get_active_context()
    if ctx:
        return f"{ctx.server_url}/api"

    # 4. Try env var
    if fallback_env_url := os.environ.get("SIBYL_API_URL", "").strip():
        return fallback_env_url

    # 5. Try legacy config file
    if config_store.config_exists():
        url = config_store.get_server_url()
        if url:
            return f"{url}/api"

    # 6. Default
    return f"http://localhost:{DEFAULT_SERVER_PORT}/api"


def _auth_credential_scope(context_name: str | None = None) -> str | None:
    from sibyl_cli import config_store

    ctx = (
        config_store.get_context(context_name)
        if context_name
        else config_store.get_active_context()
    )
    if ctx is None:
        return None
    return credential_scope(ctx.name, ctx.org_slug)


def _environment_auth_token(api_base_url: str) -> str | None:
    """Keep a paired automation credential bound to its selected API URL."""
    token = os.environ.get("SIBYL_AUTH_TOKEN", "").strip()
    if not token:
        return None
    paired_url = _paired_automation_api_url()
    if paired_url and normalize_api_url(paired_url) != normalize_api_url(api_base_url):
        return None
    return token


def _load_default_auth_token(
    api_base_url: str,
    credential_scope_name: str | None = None,
) -> str | None:
    """Load auth token for the given API URL.

    Priority:
    1. SIBYL_AUTH_TOKEN when its paired URL matches (or no URL is provided)
    2. Stored access token for the specific server
    """
    if env_token := _environment_auth_token(api_base_url):
        return env_token

    return get_access_token(api_base_url, credential_scope=credential_scope_name)


class SibylClientError(Exception):
    """Error from Sibyl API."""

    def __init__(
        self,
        message: str,
        status_code: int | None = None,
        detail: str | None = None,
        *,
        error_code: str | None = None,
        request_id: str | None = None,
        remediation: str | None = None,
        details: dict[str, object] | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.detail = detail
        self.error_code = error_code
        self.request_id = request_id
        self.remediation = remediation
        self.details = details or {}


def _parse_error_payload(data: object) -> ErrorPayload:
    if isinstance(data, dict):
        payload = cast("dict[str, object]", data)
        detail = payload.get("detail")
        if isinstance(detail, dict):
            payload = cast("dict[str, object]", detail)

        if payload.get("error") or payload.get("message"):
            details = payload.get("details")
            return ErrorPayload(
                message=str(payload.get("message") or payload.get("error") or "Request failed"),
                error=str(payload["error"]) if payload.get("error") else None,
                request_id=str(payload["request_id"]) if payload.get("request_id") else None,
                remediation=str(payload["remediation"]) if payload.get("remediation") else None,
                details=cast("dict[str, object]", details) if isinstance(details, dict) else None,
            )

        if isinstance(dependencies := payload.get("dependencies"), list):
            return _not_ready_payload(cast("list[object]", dependencies))

        if detail is not None:
            return ErrorPayload(message=_format_error_detail(detail))

    return ErrorPayload(message=_format_error_detail(data))


def _not_ready_payload(dependencies: list[object]) -> ErrorPayload:
    """Name what a readiness check found missing."""
    failing = [
        f"{dependency.get('name')}: {dependency.get('detail') or 'not ready'}"
        for dependency in dependencies
        if isinstance(dependency, dict) and not dependency.get("ready")
    ]
    return ErrorPayload(
        message="; ".join(failing) or "The server is not ready",
        error="not_ready",
        details={"dependencies": dependencies},
    )


def _format_error_detail(detail: object) -> str:
    if isinstance(detail, dict):
        payload = cast("dict[str, object]", detail)
        message = payload.get("message")
        error_code = payload.get("error")
        details = payload.get("details")
        parts: list[str] = []
        if message:
            parts.append(str(message))
        elif error_code:
            parts.append(str(error_code))
        if isinstance(details, dict):
            detail_fields = cast("dict[str, object]", details)
            project_id = detail_fields.get("project_id")
            required_role = detail_fields.get("required_role")
            if project_id:
                parts.append(f"project={project_id}")
            if required_role:
                parts.append(f"required_role={required_role}")
        if parts:
            return " ".join(parts)
    return str(detail)


def _auth_replay_scope(
    stored_replay_scope: str | None,
    auth_token: str | None,
) -> str | None:
    if stored_replay_scope:
        return stored_replay_scope
    if auth_token:
        digest = sha256(auth_token.encode("utf-8")).hexdigest()
        return f"token-sha256:{digest}"
    return None


def _load_default_replay_scope(
    api_base_url: str,
    credential_scope_name: str | None,
    auth_token: str | None,
) -> str | None:
    if _environment_auth_token(api_base_url):
        return _auth_replay_scope(None, auth_token)
    stored_credentials = read_server_credentials(
        api_base_url,
        credential_scope=credential_scope_name,
    )
    stored_token = str(stored_credentials.get("access_token") or "").strip()
    stored_scope = str(stored_credentials.get("pending_replay_scope") or "").strip()
    if stored_token != auth_token:
        stored_scope = ""
    return _auth_replay_scope(stored_scope, auth_token)


def _is_refresh_revoked(message: str | None) -> bool:
    if not message:
        return False
    normalized = message.lower()
    return (
        "session not found" in normalized
        or "revoked" in normalized
        or "invalid refresh token" in normalized
    )


def _should_buffer_request(method: str, path: str) -> bool:
    if method.upper() not in BUFFERED_WRITE_METHODS:
        return False
    # Credentials and principals are never replayed later: a replayed key
    # mint would create a key whose secret nobody ever sees.
    if path.startswith(("/auth/", "/bots")):
        return False
    return not is_read_like_post(path)


def _ready_for_auto_replay(item: dict[str, Any]) -> bool:
    try:
        created_at = datetime.fromisoformat(str(item.get("created_at") or ""))
    except ValueError:
        return False
    if created_at.tzinfo is None:
        return False
    age = datetime.now(UTC) - created_at
    if age.total_seconds() < AUTO_REPLAY_GRACE_SECONDS:
        return False

    attempts = int(item.get("attempts") or 0)
    last_attempt_text = item.get("last_attempt_at")
    if attempts == 0 or not isinstance(last_attempt_text, str):
        return True
    try:
        last_attempt_at = datetime.fromisoformat(last_attempt_text)
    except ValueError:
        return False
    if last_attempt_at.tzinfo is None:
        return False
    backoff_seconds = min(
        AUTO_REPLAY_BACKOFF_BASE_SECONDS * (2 ** min(attempts - 1, 16)),
        AUTO_REPLAY_BACKOFF_MAX_SECONDS,
    )
    return (datetime.now(UTC) - last_attempt_at).total_seconds() >= backoff_seconds


def _requires_initialized_context(method: str, path: str) -> bool:
    if method.upper() not in BUFFERED_WRITE_METHODS:
        return False
    return not path.startswith("/auth/")


# Conflicts that settle nothing. The first two clear by themselves, and the
# third says the write may have landed without its receipt. Every other 409 is
# the server's answer to this body, and the same body draws it again.
_TRANSIENT_CONFLICTS = frozenset({"idempotency_in_progress", "entity_locked"})
_UNSETTLED_CONFLICTS = _TRANSIENT_CONFLICTS | {"idempotency_reconciliation_required"}


def _refused_for_good(exc: SibylClientError) -> bool:
    """Whether the server settled a write by turning it down and changing nothing."""
    category = _failure_category(exc)
    return category == "rejected" or (
        category == "conflict" and exc.error_code not in _UNSETTLED_CONFLICTS
    )


def _failure_category(exc: SibylClientError) -> PendingFailureCategory:
    status = exc.status_code
    if exc.error_code == "pending_dependency":
        return "dependency"
    if exc.error_code == "replay_identity_mismatch":
        # This refusal is the CLI's own: the request never left the machine,
        # so it is an ownership problem to adopt or discard, not a payload
        # the server rejected.
        return "authentication"
    if status == 401 or exc.error_code == "token_refresh_failed":
        return "authentication"
    if status == 409 and exc.error_code in _TRANSIENT_CONFLICTS:
        return "server"
    if status == 409:
        return "conflict"
    if status is not None and 400 <= status < 500 and status not in {408, 429}:
        return "rejected"
    if status is not None:
        return "server"
    return "transport"


def _resolve_pending_write(write_id: str | None, outcome: PendingMetric | None) -> None:
    """Drop a buffered write from the queue and record why it left.

    A replay is accounted by the `retry` command that drives it, so it resolves
    with no outcome of its own here.
    """
    if write_id is None:
        return
    if delete_pending_write(write_id) and outcome is not None:
        record_pending_metric(outcome)


def _refresh_failure_status_code(message: str | None) -> int | None:
    if not message:
        return None
    normalized = message.lower()
    if "temporarily unavailable" in normalized or "timeout" in normalized:
        return 503
    if "revoked" in normalized or "invalid refresh token" in normalized:
        return 401
    return None


def _advise_on_queued_write(exc: SibylClientError) -> None:
    """Point at the login only when the login is what kept a write in the queue.

    Everything else keeps its own words: a server that is down needs no new
    login, and the write goes out by itself once the server answers.
    """
    if _failure_category(exc) == "authentication" and exc.status_code != 503:
        exc.remediation = PENDING_WRITE_REMEDIATION


def _refresh_failure_remediation(
    message: str | None, *, pending_write_id: str | None
) -> str | None:
    if message and RENEW_OUTSIDE_SANDBOX in message:
        return None
    if pending_write_id and _refresh_failure_status_code(message) != 503:
        return PENDING_WRITE_REMEDIATION
    return (
        "Retry once Sibyl is healthy, or run 'sibyl auth login' if the refresh token was revoked."
    )


class ClientTransportMixin:
    """Shared HTTP transport, error handling, and pending-write behavior."""

    # A failed write is queued for replay unless this is False. A bulk import
    # reports its failures and retries by re-running, so it turns this off
    # rather than leaving a queue of writes the person never typed.
    buffer_writes: bool = True

    def _get_insecure_from_context(self, context_name: str | None) -> bool:
        """Get insecure setting from context config."""
        from sibyl_cli import config_store

        if context_name:
            config_store.require_known_context(context_name)
            ctx = config_store.get_context(context_name)
            if ctx:
                return ctx.insecure
        # Check active context
        ctx = config_store.get_active_context()
        if ctx:
            return ctx.insecure
        return False

    def _default_headers(self) -> dict[str, str]:
        from sibyl_cli.version_drift import client_version
        from sibyl_core.version_contract import CLIENT_VERSION_HEADER

        version = client_version()
        headers: dict[str, str] = {
            "Content-Type": "application/json",
            # Named so the server can log or refuse stale callers, and so
            # access logs show which clients are in the field.
            CLIENT_VERSION_HEADER: version,
            "User-Agent": f"sibyl-dev/{version}",
        }
        if self.auth_token:
            headers["Authorization"] = f"Bearer {self.auth_token}"
        return headers

    def _check_version_drift(self, response: httpx.Response) -> None:
        """Report client/server drift, and refuse to run below a declared floor."""
        from sibyl_cli.version_drift import ClientTooOldError, check_response_headers

        try:
            check_response_headers(response.headers, base_url=self.base_url)
        except ClientTooOldError as exc:
            raise SibylClientError(
                str(exc),
                status_code=426,
                error_code="client_too_old",
                remediation=(
                    "Run `sibyl update` to upgrade, or `git pull && moon run install-dev` "
                    "for a source install."
                ),
            ) from exc

    def _http_timeout(self) -> httpx.Timeout:
        return httpx.Timeout(self.timeout, connect=min(self.timeout, CONNECT_TIMEOUT_SECONDS))

    async def _get_client(self) -> httpx.AsyncClient:
        """Get or create async HTTP client."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self._http_timeout(),
                headers=self._default_headers(),
                verify=not self.insecure,
            )
        return self._client

    def _use_token(self, token: str) -> None:
        """Send a renewed login from now on, over the connection already open.

        Other requests may still be waiting on it, and closing it would fail them.
        """
        self.auth_token = token
        if self._client is not None:
            self._client.headers["Authorization"] = f"Bearer {token}"

    async def close(self) -> None:
        """Close the HTTP client."""
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def _ensure_pending_identity(self) -> dict[str, Any] | None:
        """Verify the destination before using a cached owner to send a mutation."""
        if self._identity_checked and self._identity_token == self.auth_token:
            return self._pending_identity
        if not self.auth_token:
            return None
        try:
            data = await self._request("GET", "/auth/replay-identity", _replay_pending=False)
        except SibylClientError as exc:
            if exc.status_code != 404:
                raise
            # Older servers only support replay within the original credential
            # lineage. Never treat a cached durable owner as freshly verified.
            self._pending_identity = None
        else:
            identity = normalize_replay_identity(data)
            if identity is None:
                raise SibylClientError(
                    "Server returned an invalid pending-write identity; no mutation was sent.",
                    error_code="replay_identity_invalid",
                )
            self._pending_identity = identity
            self._owner_identity = identity
            if self._uses_stored_auth:
                # The cache only helps a later offline write name its owner, so
                # a store this process cannot write must not stop this one.
                with suppress(OSError):
                    async with async_auth_file_lock():
                        cache_pending_replay_identity(
                            self.base_url,
                            self.auth_token,
                            identity,
                            credential_scope=self.credential_scope,
                            lock=False,
                        )
        self._identity_checked = True
        self._identity_token = self.auth_token
        return self._pending_identity

    def _buffered_write_owner(self) -> tuple[dict[str, Any] | None, str | None]:
        """Name the owner to stamp on a write about to be buffered, or say why not.

        A write with no owner is unreplayable forever: `pending_identity_matches`
        then falls back to the credential scope, and `set_tokens` mints a fresh
        scope on every login, so the next sign-in strands it permanently. So the
        last verified owner of this credential lineage counts, even when the
        destination is unreachable right now and the identity endpoint cannot be
        asked.
        """
        if self._owner_identity is not None:
            return self._owner_identity, None
        # Checked before the store is consulted: with nobody signed in there is
        # no credential to own the write, and a leftover owner in the store is
        # somebody else's to claim.
        if not self.auth_token:
            return None, f"No credential is signed in for {self.base_url}."
        if not self._uses_stored_auth:
            return None, (
                "The credential was supplied per command, so no durable owner is stored; "
                "sign in with 'sibyl auth login' to make buffered writes replayable."
            )
        cached = stored_replay_identity(
            self.base_url,
            credential_scope=self.credential_scope,
            access_token=self.auth_token,
        )
        if cached is not None:
            self._owner_identity = cached
            return cached, None
        if stored_replay_identity(self.base_url, credential_scope=self.credential_scope):
            # The lineage has an owner, recorded against a token this command
            # never held, so the reason has to say that rather than blame the
            # server for never confirming one.
            return None, (
                "The recorded owner belongs to a credential this command no longer holds; "
                "the write still replays under its credential lineage."
            )
        return None, (
            "This server never confirmed write ownership, so replay is limited to the "
            "credential that buffered the write."
        )

    def _record_pending_failure(self, write_id: str | None, exc: SibylClientError) -> None:
        if write_id is None:
            return
        status = exc.status_code
        category = _failure_category(exc)
        with suppress(FileNotFoundError):
            record_pending_failure(
                write_id,
                category=category,
                status_code=status,
                error_code=exc.error_code,
                message=exc.detail,
            )

    async def _maybe_replay_pending_writes(self, *, ignore_backoff: bool = False) -> None:
        """Replay a bounded batch after this client proves the API is healthy."""
        try:
            if not any(
                item.get("base_url") == self.base_url
                and not is_corrupt_pending_write(item)
                and (
                    item.get("replay_identity") is not None
                    or (
                        self._replay_scope is not None
                        and item.get("replay_scope") == self._replay_scope
                    )
                )
                for item in list_pending_writes()
            ):
                return
            with pending_replay_lock() as acquired:
                if not acquired:
                    return
                identity = await self._ensure_pending_identity()
                matching = [
                    item
                    for item in list_pending_writes()
                    if not is_corrupt_pending_write(item)
                    and str(item.get("base_url")) == self.base_url
                    and pending_identity_matches(
                        item,
                        identity,
                        self._replay_scope,
                        cached_identity=self._owner_identity,
                    )
                ]
                matching.sort(key=lambda item: str(item.get("created_at") or ""))
                blocked: set[str] = set()
                attempted = 0
                for item in matching:
                    resources = pending_write_resources(item)
                    if (
                        pending_resources_overlap(resources, blocked)
                        or item.get("status") == "attention"
                        or (not ignore_backoff and not _ready_for_auto_replay(item))
                    ):
                        blocked.update(resources)
                        continue
                    write_id = str(item["id"])
                    attempted += 1
                    try:
                        current = increment_attempts(write_id)
                        await self._request(
                            str(current["method"]),
                            str(current["path"]),
                            json=current.get("json"),
                            params=current.get("params"),
                            _buffer_pending=False,
                            _pending_write_id=write_id,
                            _idempotency_key=str(current["idempotency_key"]),
                        )
                        record_pending_metric("replayed")
                    except SibylClientError as exc:
                        blocked.update(resources)
                        if exc.status_code == 401 or exc.error_code == "token_refresh_failed":
                            break
                    except (FileNotFoundError, OSError, ValueError):
                        blocked.update(resources)
                    if attempted == AUTO_REPLAY_LIMIT:
                        break
        except Exception:
            return

    async def __aenter__(self) -> Self:
        """Async context manager entry."""
        return self

    async def __aexit__(self, *args: object) -> None:
        """Async context manager exit."""
        await self.close()

    async def _request(
        self,
        method: str,
        path: str,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        *,
        _retry_on_401: bool = True,
        _buffer_pending: bool = True,
        _pending_write_id: str | None = None,
        _pending_write_created: bool = False,
        _idempotency_key: str | None = None,
        _replay_pending: bool = True,
    ) -> dict[str, Any]:
        """Make an HTTP request to the API.

        Args:
            method: HTTP method (GET, POST, PATCH, DELETE)
            path: API path (e.g., /entities, /tasks/123/start)
            json: JSON body for POST/PATCH requests
            params: Query parameters
            _retry_on_401: Internal flag to prevent infinite retry loops

        Returns:
            Response JSON as dict

        Raises:
            SibylClientError: On API errors or connection issues
        """
        method = method.upper()
        if (
            not self._explicit_base_url
            and _requires_initialized_context(method, path)
            and not os.environ.get("SIBYL_API_URL", "").strip()
        ):
            from sibyl_cli import config_store

            if not config_store.config_exists():
                raise SibylClientError(
                    "No Sibyl context is configured; refusing to write to implicit localhost.",
                    remediation=INIT_REMEDIATION,
                )

        pending_write_id = _pending_write_id
        pending_write_created = _pending_write_created
        idempotency_key = _idempotency_key
        # A preview changes nothing, so there is nothing to queue or report.
        body = json or {}
        is_preview = bool(
            body.get("dry_run") or not body.get("persist", True) or not body.get("remember", True)
        )
        is_write = (
            pending_write_id is None and not is_preview and _should_buffer_request(method, path)
        )
        if is_write:
            state.record_write()
        if is_write and _buffer_pending and self.buffer_writes:
            identity_failure: SibylClientError | None = None
            try:
                await self._ensure_pending_identity()
            except SibylClientError as exc:
                identity_failure = exc
            owner, ownership_reason = self._buffered_write_owner()
            try:
                pending = create_pending_write(
                    method=method,
                    path=path,
                    base_url=self.base_url,
                    json_payload=json,
                    params=params,
                    replay_scope=self._replay_scope,
                    replay_identity=owner,
                    ownership_reason=ownership_reason,
                )
            except OSError as exc:
                raise SibylClientError(
                    "Nothing was sent: the local queue that protects this write cannot be "
                    f"written here ({exc.strerror}). Run the command outside the sandbox.",
                    error_code="pending_queue_unwritable",
                ) from exc
            pending_write_id = str(pending["id"])
            pending_write_created = True
            idempotency_key = str(pending["idempotency_key"])
            if identity_failure is not None:
                self._record_pending_failure(pending_write_id, identity_failure)
                _advise_on_queued_write(identity_failure)
                raise identity_failure

        if pending_write_id is not None:
            try:
                identity = await self._ensure_pending_identity()
                pending = read_pending_write(pending_write_id)
                if not pending_identity_matches(
                    pending,
                    identity,
                    self._replay_scope,
                    cached_identity=self._owner_identity,
                ):
                    raise SibylClientError(
                        "Buffered write belongs to a different or unverified identity; "
                        "no mutation was sent.",
                        status_code=403,
                        error_code="replay_identity_mismatch",
                    )
                if identity is not None and pending.get("replay_identity") is None:
                    bind_pending_write_identity(
                        pending_write_id, identity, replay_scope=self._replay_scope
                    )
                resources = pending_write_resources(pending)
                order = (str(pending.get("created_at", "")), pending_write_id)
                for earlier in list_pending_writes():
                    if (
                        is_corrupt_pending_write(earlier)
                        or earlier.get("base_url") != self.base_url
                        or not pending_identity_matches(
                            earlier,
                            identity,
                            self._replay_scope,
                            cached_identity=self._owner_identity,
                        )
                        or (str(earlier.get("created_at", "")), str(earlier["id"])) >= order
                    ):
                        continue
                    if pending_resources_overlap(resources, pending_write_resources(earlier)):
                        raise SibylClientError(
                            "An earlier related write is unresolved; this write remains "
                            "buffered and no mutation was sent. Inspect pending-writes list.",
                            status_code=409,
                            error_code="pending_dependency",
                        )
            except SibylClientError as exc:
                self._record_pending_failure(pending_write_id, exc)
                _advise_on_queued_write(exc)
                raise

        refresh_failure: str | None = None

        # Proactively refresh if token is about to expire.
        if (
            self._uses_stored_auth
            and self.auth_token
            and is_access_token_expired(
                self.base_url,
                credential_scope=self.credential_scope,
            )
        ):
            refreshed, refresh_failure = await self._refresh_token()
            # Renewal starts early, so a token inside that margin still works
            # when the renewal could not happen.
            if not refreshed and not is_stored_token_usable(
                self.base_url,
                self.auth_token,
                credential_scope=self.credential_scope,
            ):
                exc = SibylClientError(
                    "Stored access token is expired and automatic token refresh failed: "
                    f"{refresh_failure}",
                    status_code=_refresh_failure_status_code(refresh_failure),
                    detail=refresh_failure,
                    error_code="token_refresh_failed",
                    remediation=_refresh_failure_remediation(
                        refresh_failure, pending_write_id=pending_write_id
                    ),
                )
                self._record_pending_failure(pending_write_id, exc)
                raise exc

        client = await self._get_client()
        sent_token = self.auth_token

        try:
            headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
            if pending_write_id and self._pending_identity:
                headers["X-Sibyl-Server-Instance"] = self._pending_identity["server_instance_id"]
            response = await client.request(
                method=method,
                url=path,
                json=json,
                params=params,
                headers=headers,
            )
            self._check_version_drift(response)

            # Handle 401 - try to refresh token and retry once, unless another
            # request renewed the login while this one was on its way.
            if response.status_code == 401 and _retry_on_401:
                refreshed = self.auth_token != sent_token
                if not refreshed:
                    refreshed, refresh_failure = await self._refresh_token()
                if refreshed:
                    return await self._request(
                        method,
                        path,
                        json=json,
                        params=params,
                        _retry_on_401=False,
                        _buffer_pending=False,
                        _pending_write_id=pending_write_id,
                        _pending_write_created=pending_write_created,
                        _idempotency_key=idempotency_key,
                        _replay_pending=_replay_pending,
                    )

            # Handle error responses
            if response.status_code >= 400:
                try:
                    payload = _parse_error_payload(response.json())
                except Exception:
                    payload = ErrorPayload(message=response.text)

                detail = payload.message

                if response.status_code == 401:
                    if refresh_failure:
                        detail = f"{detail}\n\nAutomatic token refresh failed: {refresh_failure}"
                    if not payload.remediation:
                        payload.remediation = (
                            PENDING_WRITE_REMEDIATION
                            if pending_write_id
                            else ("Auth required. Run 'sibyl auth login' or set SIBYL_AUTH_TOKEN.")
                        )
                elif response.status_code == 403 and not payload.remediation:
                    payload.remediation = "Access denied. Check org and project permissions."

                exc = SibylClientError(
                    f"API error: {payload.error or detail}: {detail}",
                    status_code=response.status_code,
                    detail=detail,
                    error_code=payload.error,
                    request_id=payload.request_id,
                    remediation=payload.remediation,
                    details=payload.details,
                )
                if (
                    pending_write_id is not None
                    and method.upper() == "DELETE"
                    and response.status_code == 404
                ):
                    # The resource is already gone, which is all a delete asks
                    # for, and there is no body worth keeping. A replay of a
                    # delete that already landed is done; a first attempt at an
                    # id that never existed still reports the 404 to its caller.
                    # An unbuffered delete has no queued write, so its 404 is
                    # simply the caller's answer.
                    if pending_write_created:
                        _resolve_pending_write(pending_write_id, "dropped")
                        raise exc
                    _resolve_pending_write(pending_write_id, None)
                    return {}
                if pending_write_created and _refused_for_good(exc):
                    # The caller is here to read why. Sending the same payload
                    # again draws the same refusal, so a queued copy could
                    # only park and ask for a decision nobody needs to make. A
                    # replay that meets a refusal parks with the reason, since
                    # its caller has moved on.
                    _resolve_pending_write(pending_write_id, "dropped")
                    raise exc
                self._record_pending_failure(pending_write_id, exc)
                if pending_write_id and exc.error_code == "idempotency_reconciliation_required":
                    exc.remediation = (
                        "If the first copy is there, run "
                        f"'sibyl pending-writes discard {pending_write_id}'. If it is not, run "
                        f"'sibyl pending-writes retry {pending_write_id}'."
                    )
                raise exc

            applied_outcome = "completed" if pending_write_created else None

            # Return empty dict for 204 No Content
            if response.status_code == 204:
                _resolve_pending_write(pending_write_id, applied_outcome)
                if _replay_pending and (pending_write_id is None or pending_write_created):
                    await self._maybe_replay_pending_writes()
                return {}

            try:
                data = response.json()
            except ValueError as cause:
                exc = SibylClientError(
                    "Server response could not be decoded; the write outcome is unconfirmed.",
                    status_code=502,
                    error_code="response_unconfirmed",
                )
                self._record_pending_failure(pending_write_id, exc)
                raise exc from cause
            _resolve_pending_write(pending_write_id, applied_outcome)
            if _replay_pending and (pending_write_id is None or pending_write_created):
                await self._maybe_replay_pending_writes()
            return data

        except httpx.ConnectError as e:
            exc = SibylClientError(
                f"Cannot connect to Sibyl API at {self.base_url}. Is the server running?",
                detail=str(e),
            )
            self._record_pending_failure(pending_write_id, exc)
            raise exc from e
        except httpx.ConnectTimeout as e:
            exc = SibylClientError(
                f"Cannot connect to Sibyl API at {self.base_url}: no answer within "
                f"{self._http_timeout().connect:g}s. Is the network reachable from here?",
                detail=str(e),
            )
            self._record_pending_failure(pending_write_id, exc)
            raise exc from e
        except httpx.TimeoutException as e:
            exc = SibylClientError(
                f"Request timed out after {self.timeout}s",
                detail=str(e),
            )
            self._record_pending_failure(pending_write_id, exc)
            raise exc from e
        except httpx.RequestError as e:
            exc = SibylClientError(
                "Connection interrupted; the write outcome is unconfirmed.",
                error_code="response_unconfirmed",
            )
            self._record_pending_failure(pending_write_id, exc)
            raise exc from e

    async def get(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generic GET request."""
        return await self._request("GET", path, params=params)

    async def post(
        self,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generic POST request."""
        return await self._request("POST", path, json=json, params=params)

    async def patch(
        self,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generic PATCH request."""
        return await self._request("PATCH", path, json=json, params=params)

    async def delete(
        self,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generic DELETE request."""
        return await self._request("DELETE", path, json=json, params=params)
