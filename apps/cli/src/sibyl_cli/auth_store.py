"""Auth token storage for the CLI.

Tokens are stored under `servers[api_url]` in ~/.sibyl/auth.json. Context-aware
tokens live below `servers[api_url].scopes[context/org]`, with legacy
server-level tokens kept as a fallback for older installs.

Security:
- File permissions are enforced at 0600 (user read/write only)
- Directory permissions are enforced at 0700 (user only)
- Atomic writes prevent partial file corruption
- Token values are redacted in any logging
"""

from __future__ import annotations

import asyncio
import errno
import json
import os
import stat
import tempfile
import time
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager, nullcontext
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

SCOPES_KEY = "scopes"
DEFAULT_SCOPE_PART = "default"
PENDING_REPLAY_SCOPE_KEY = "pending_replay_scope"
_LOCK_RETRY_SECONDS = 0.02
_READ_ONLY_ERRNOS = frozenset({errno.EROFS, errno.EACCES, errno.EPERM})


class AuthStoreNotWritableError(OSError):
    """The credential store cannot be locked or replaced by this process."""


def auth_path() -> Path:
    return Path.home() / ".sibyl" / "auth.json"


def _store_file(path: Path) -> Path:
    """The file a store path names, through any symlink.

    A login can be shared by linking auth.json to one file. A lock beside the
    link would let two homes renew at once, and a rename over the link would
    leave this home a private copy and everyone else a spent refresh token.
    Reads resolve it too, or an update could start from an empty store and
    overwrite the full one.
    """
    return Path(os.path.realpath(path))


def unwritable_store_problem(exc: OSError) -> str:
    """Name the directory that refused a login update, and how."""
    problem = "read-only" if exc.errno in _READ_ONLY_ERRNOS else f"not writable ({exc.strerror})"
    return f"{_store_file(auth_path()).parent} is {problem} here"


def _open_lock_file(path: Path | None) -> int:
    p = path or auth_path()
    store = _store_file(p)
    try:
        _ensure_secure_dir(p.parent)
        return os.open(store.with_name(store.name + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        raise AuthStoreNotWritableError(exc.errno, exc.strerror, str(store.parent)) from exc


def _lock(fd: int, *, wait: bool) -> bool:
    """Take the lock, or say that someone else holds it. Windows has none to take."""
    if os.name != "nt":
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


def _unlock(fd: int) -> None:
    """Release the lock, even if a forked process still has the file open."""
    if os.name != "nt":
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)
    os.close(fd)


@contextmanager
def auth_file_lock(path: Path | None = None) -> Generator[None]:
    """Hold the store for a change that ends before anything else can run."""
    fd = _open_lock_file(path)
    try:
        _lock(fd, wait=True)
        yield
    finally:
        _unlock(fd)


@asynccontextmanager
async def async_auth_file_lock(path: Path | None = None) -> AsyncGenerator[None]:
    """Hold the store from async code.

    A renewal keeps the lock while it waits for the server. Another task of
    the same process that blocked here would stop the event loop the renewal
    needs to finish, and neither would ever end.
    """
    fd = _open_lock_file(path)
    try:
        while not _lock(fd, wait=False):
            await asyncio.sleep(_LOCK_RETRY_SECONDS)
        yield
    finally:
        _unlock(fd)


def _ensure_secure_dir(path: Path) -> None:
    """Ensure directory exists with secure permissions (0700).

    Creates parent directories if needed, all with 0700 permissions.
    On Windows, this is best-effort (no chmod equivalent).
    """
    if path.exists():
        # Verify and fix permissions if needed
        if os.name != "nt":
            try:
                current_mode = stat.S_IMODE(os.stat(path).st_mode)
                if current_mode != 0o700:
                    os.chmod(path, 0o700)
            except OSError:
                pass
        return

    # Create with secure permissions
    if os.name != "nt":
        # Create with umask to ensure 0700
        old_umask = os.umask(0o077)
        try:
            path.mkdir(parents=True, exist_ok=True)
        finally:
            os.umask(old_umask)
    else:
        path.mkdir(parents=True, exist_ok=True)


def _secure_write(path: Path, content: str) -> None:
    """Write file atomically with secure permissions (0600).

    Uses atomic write pattern: write to temp file, then rename.
    This prevents partial writes and race conditions.
    """
    # Only the store's own directory has its mode repaired. A symlink can lead
    # anywhere, a home directory included, and that mode is not ours to change.
    _ensure_secure_dir(path.parent)
    store = _store_file(path)

    if os.name != "nt":
        # Unix: use atomic write with secure permissions
        fd = None
        tmp_path = None
        try:
            # Create temp file in same directory (for atomic rename)
            fd, tmp_path = tempfile.mkstemp(
                dir=store.parent,
                prefix=".auth_",
                suffix=".tmp",
            )
            # Set permissions before writing content
            os.fchmod(fd, 0o600)
            # A bare os.write may stop short on a full disk without raising, and
            # the rename below would then install the truncated copy.
            with os.fdopen(fd, "wb") as file:
                fd = None
                file.write(content.encode("utf-8"))
            # Atomic rename
            os.rename(tmp_path, store)
            tmp_path = None
        finally:
            if fd is not None:
                os.close(fd)
            if tmp_path is not None and os.path.exists(tmp_path):
                os.unlink(tmp_path)
    else:
        # Windows: best-effort (no atomic rename guarantee)
        store.write_text(content, encoding="utf-8")


def read_auth_data(path: Path | None = None) -> dict[str, Any]:
    p = _store_file(path or auth_path())
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_auth_data(data: dict[str, Any], path: Path | None = None) -> None:
    p = path or auth_path()
    content = json.dumps(data, indent=2, sort_keys=True) + "\n"
    _secure_write(p, content)


def require_replaceable_auth_store(path: Path | None = None) -> None:
    """Prove a credential update can be saved before something irreversible needs it.

    Holding the lock is not proof: the lock file may already exist where nothing
    new can be created, and a store mounted on its own cannot be renamed over.
    So this replaces the store with its own bytes, the exact operation that has
    to work next. Call it while holding the lock.
    """
    p = path or auth_path()
    store = _store_file(p)
    try:
        _secure_write(p, store.read_text(encoding="utf-8") if store.exists() else "{}\n")
    except OSError as exc:
        raise AuthStoreNotWritableError(exc.errno, exc.strerror, str(store.parent)) from exc


def normalize_api_url(api_url: str) -> str:
    """Normalize an API base URL key for credential storage."""
    raw = api_url.strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    scheme = parts.scheme or "http"
    netloc = parts.netloc or parts.path
    path = parts.path if parts.netloc else ""
    path = path.rstrip("/")
    return urlunsplit((scheme, netloc, path, "", ""))


def credential_scope(context_name: str | None, org_slug: str | None = None) -> str:
    context = (context_name or "").strip() or DEFAULT_SCOPE_PART
    org = (org_slug or "").strip() or DEFAULT_SCOPE_PART
    return f"context:{context}:org:{org}"


def _split_path_and_scope(
    path: Path | None = None,
    credential_scope: str | None = None,
) -> tuple[Path | None, str | None]:
    if isinstance(path, str):
        return None, path
    return path, credential_scope


def _server_credentials_container(
    data: dict[str, Any],
    api_url: str,
) -> tuple[dict[str, Any], str] | tuple[None, str]:
    servers = data.get("servers")
    if not isinstance(servers, dict):
        servers = {}
    key = normalize_api_url(api_url)
    if not key:
        return None, key
    existing = servers.get(key)
    if not isinstance(existing, dict):
        existing = {}
    servers[key] = existing
    data["servers"] = servers
    return existing, key


def _strip_scopes(creds: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in creds.items() if key != SCOPES_KEY}


def _scope_login(server_creds: dict[str, Any], credential_scope: str) -> dict[str, Any]:
    """What a scope signs in with itself. An entry without a token is no login."""
    scopes = server_creds.get(SCOPES_KEY)
    entry = scopes.get(credential_scope) if isinstance(scopes, dict) else None
    return dict(entry) if isinstance(entry, dict) and entry.get("access_token") else {}


def read_server_credentials(
    api_url: str,
    path: Path | None = None,
    *,
    credential_scope: str | None = None,
    fallback_to_server: bool = True,
) -> dict[str, Any]:
    """Read stored credentials for a specific server API URL."""
    path, credential_scope = _split_path_and_scope(path, credential_scope)
    data = read_auth_data(path)
    key = normalize_api_url(api_url)
    servers = data.get("servers")
    if not isinstance(servers, dict) or not key or not isinstance(servers.get(key), dict):
        return {}
    server_creds = dict(servers[key])
    if credential_scope:
        own_login = _scope_login(server_creds, credential_scope)
        if own_login or not fallback_to_server:
            return own_login
    return _strip_scopes(server_creds)


def login_scope(
    api_url: str,
    path: Path | None = None,
    *,
    credential_scope: str | None = None,
) -> str | None:
    """The scope whose entry this login is read from, or None for the server's own.

    A renewal and anything learned about a login belong in that entry. Every
    context without a login of its own reads the server's, so a copy under one
    context would leave the rest with a refresh token the server has replaced.
    """
    path, credential_scope = _split_path_and_scope(path, credential_scope)
    if not credential_scope:
        return None
    own_login = read_server_credentials(
        api_url, path, credential_scope=credential_scope, fallback_to_server=False
    )
    return credential_scope if own_login else None


def write_server_credentials(
    api_url: str,
    creds: dict[str, Any],
    path: Path | None = None,
    *,
    credential_scope: str | None = None,
) -> None:
    """Write/merge credentials for a specific server API URL."""
    path, credential_scope = _split_path_and_scope(path, credential_scope)
    data = read_auth_data(path)
    container, _key = _server_credentials_container(data, api_url)
    if container is None:
        return
    if credential_scope:
        scopes = container.get(SCOPES_KEY)
        if not isinstance(scopes, dict):
            scopes = {}
        existing = scopes.get(credential_scope)
        scopes[credential_scope] = {**(existing if isinstance(existing, dict) else {}), **creds}
        container[SCOPES_KEY] = scopes
    else:
        container.update(creds)
    write_auth_data(data, path)


def _replace_server_credentials(
    api_url: str,
    creds: dict[str, Any],
    *,
    remove_keys: tuple[str, ...] = (),
    path: Path | None = None,
    credential_scope: str | None = None,
) -> None:
    path, credential_scope = _split_path_and_scope(path, credential_scope)
    data = read_auth_data(path)
    container, _key = _server_credentials_container(data, api_url)
    if container is None:
        return
    if credential_scope:
        scopes = container.get(SCOPES_KEY)
        if not isinstance(scopes, dict):
            scopes = {}
        existing = scopes.get(credential_scope)
        merged = dict(existing if isinstance(existing, dict) else {})
        for remove_key in remove_keys:
            merged.pop(remove_key, None)
        merged.update(creds)
        scopes[credential_scope] = merged
        container[SCOPES_KEY] = scopes
    else:
        for remove_key in remove_keys:
            container.pop(remove_key, None)
        container.update(creds)
    write_auth_data(data, path)


def get_access_token(
    api_url: str,
    path: Path | None = None,
    *,
    credential_scope: str | None = None,
) -> str | None:
    """Get stored access token for a server."""
    creds = read_server_credentials(api_url, path, credential_scope=credential_scope)
    token = creds.get("access_token")
    return str(token) if token else None


def get_refresh_token(
    api_url: str,
    path: Path | None = None,
    *,
    credential_scope: str | None = None,
) -> str | None:
    """Get stored refresh token for a server."""
    creds = read_server_credentials(api_url, path, credential_scope=credential_scope)
    token = creds.get("refresh_token")
    return str(token) if token else None


def get_pending_replay_scope(
    api_url: str,
    path: Path | None = None,
    *,
    credential_scope: str | None = None,
) -> str | None:
    """Get the durable pending-write owner for a stored credential lineage."""
    creds = read_server_credentials(api_url, path, credential_scope=credential_scope)
    replay_scope = creds.get(PENDING_REPLAY_SCOPE_KEY)
    return str(replay_scope) if replay_scope else None


def get_access_token_expires_at(
    api_url: str,
    path: Path | None = None,
    *,
    credential_scope: str | None = None,
) -> int | None:
    """Get access token expiry timestamp for a server."""
    creds = read_server_credentials(api_url, path, credential_scope=credential_scope)
    expires_at = creds.get("access_token_expires_at")
    return int(expires_at) if expires_at is not None else None


def is_access_token_expired(
    api_url: str,
    path: Path | None = None,
    buffer_seconds: int = 60,
    *,
    credential_scope: str | None = None,
) -> bool:
    """Check if access token is expired or about to expire."""
    expires_at = get_access_token_expires_at(api_url, path, credential_scope=credential_scope)
    if expires_at is None:
        return False  # Assume not expired if no expiry stored
    return time.time() >= (expires_at - buffer_seconds)


def is_stored_token_usable(
    api_url: str,
    access_token: str,
    *,
    credential_scope: str | None = None,
) -> bool:
    """Whether the store still holds this token and it has not expired.

    Both answers come from one read. Another process can replace the login
    between two, and its expiry would then vouch for this token.
    """
    creds = read_server_credentials(api_url, credential_scope=credential_scope)
    if creds.get("access_token") != access_token:
        return False
    expires_at = creds.get("access_token_expires_at")
    return expires_at is None or time.time() < int(expires_at)


def set_tokens(
    api_url: str,
    access_token: str,
    refresh_token: str | None = None,
    expires_in: int | None = None,
    path: Path | None = None,
    *,
    lock: bool = True,
    credential_scope: str | None = None,
    pending_replay_scope: str | None = None,
) -> None:
    """Store tokens for a specific server and credential lineage.

    Explicit token writes start a new lineage by default. A server-confirmed
    refresh passes the existing replay scope so queued writes retain their
    owner without rewriting the queue.
    """
    path, credential_scope = _split_path_and_scope(path, credential_scope)
    creds: dict[str, Any] = {
        "access_token": access_token,
        PENDING_REPLAY_SCOPE_KEY: pending_replay_scope or f"credential:{uuid4().hex}",
    }
    # A refresh retains a verified owner; a fresh login must prove its owner
    # again before reusing any cached identity.
    remove_keys: list[str] = [] if pending_replay_scope else ["pending_replay_identity"]
    if refresh_token is not None and refresh_token:
        creds["refresh_token"] = refresh_token
    else:
        remove_keys.append("refresh_token")
    if expires_in is not None:
        creds["access_token_expires_at"] = int(time.time()) + expires_in
    else:
        remove_keys.append("access_token_expires_at")
    if lock:
        with auth_file_lock(path):
            _replace_server_credentials(
                api_url,
                creds,
                remove_keys=tuple(remove_keys),
                path=path,
                credential_scope=credential_scope,
            )
        return
    _replace_server_credentials(
        api_url,
        creds,
        remove_keys=tuple(remove_keys),
        path=path,
        credential_scope=credential_scope,
    )


def cache_pending_replay_identity(
    api_url: str,
    access_token: str,
    identity: dict[str, Any],
    *,
    credential_scope: str | None = None,
    path: Path | None = None,
    lock: bool = True,
) -> bool:
    """Cache a verified identity only if the authenticating token is still current."""
    with auth_file_lock(path) if lock else nullcontext():
        creds = read_server_credentials(api_url, path, credential_scope=credential_scope)
        if creds.get("access_token") != access_token:
            return False
        write_server_credentials(
            api_url,
            {"pending_replay_identity": identity},
            path,
            credential_scope=login_scope(api_url, path, credential_scope=credential_scope),
        )
        return True


def clear_tokens(
    api_url: str,
    path: Path | None = None,
    *,
    credential_scope: str | None = None,
) -> None:
    """Clear the tokens a server or a credential scope logs in with.

    A scope with no login of its own reads the server's, so that one goes too:
    after a logout nothing may still answer for the scope.
    """
    path, credential_scope = _split_path_and_scope(path, credential_scope)
    with auth_file_lock(path):
        data = read_auth_data(path)
        servers = data.get("servers")
        if not isinstance(servers, dict):
            return
        key = normalize_api_url(api_url)
        if not key or key not in servers:
            return
        if credential_scope and isinstance(servers[key], dict):
            scopes = servers[key].get(SCOPES_KEY)
            kept = dict(scopes) if isinstance(scopes, dict) else {}
            kept.pop(credential_scope, None)
            servers[key] = {SCOPES_KEY: kept}
            data["servers"] = servers
            write_auth_data(data, path)
            return
        del servers[key]
        data["servers"] = servers
        write_auth_data(data, path)


def clear_all_tokens(path: Path | None = None) -> None:
    """Clear all stored credentials (all servers)."""
    p = path or auth_path()
    with auth_file_lock(path):
        if p.exists():
            p.unlink()
