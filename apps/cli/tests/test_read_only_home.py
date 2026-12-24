"""A sandbox that mounts the home directory read-only can still recall memory.

The server replaces a refresh token the moment it is used, so the rule under
test is twofold: a valid login keeps working without a single local write, and
a renewal that could not be saved is never sent.
"""

from __future__ import annotations

import errno
import json
import os
import time
from collections.abc import AsyncGenerator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from sibyl_cli import auth, auth_store, client_auth, net, pending_writes
from sibyl_cli.client import SibylClient, SibylClientError, clear_client_cache
from sibyl_cli.main import app

SERVER = "http://sibyl.test"
API_URL = f"{SERVER}/api"
LINEAGE = "credential:lineage"
IDENTITY = {
    "version": 1,
    "server_instance_id": "00000000-0000-0000-0000-000000000001",
    "user_id": "00000000-0000-0000-0000-000000000002",
    "organization_id": "00000000-0000-0000-0000-000000000003",
    "credential": {
        "kind": "session",
        "api_key_id": None,
        "scopes": [],
        "project_ids": None,
        "memory_space_ids": None,
        "memory_scope_keys": None,
    },
}


class Server:
    """Answers every request and remembers which token each one carried."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []
        self.can_renew = True

    def __call__(self, request: httpx.Request) -> httpx.Response:
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        path = request.url.path.removeprefix("/api")
        self.requests.append((path, token))
        if path == "/auth/refresh" or path.endswith("/switch"):
            if not self.can_renew:
                return httpx.Response(503, json={"detail": "Try again later"})
            return httpx.Response(
                200,
                json={
                    "access_token": "access-2",
                    "refresh_token": "refresh-2",
                    "expires_in": 3600,
                },
            )
        if path == "/auth/replay-identity":
            return httpx.Response(200, json=IDENTITY)
        return httpx.Response(200, json={"markdown": "# Pack"})


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[Server]:
    handler = Server()
    real_client = httpx.AsyncClient

    def client_for_server(**kwargs: Any) -> httpx.AsyncClient:
        return real_client(**{**kwargs, "transport": httpx.MockTransport(handler)})

    monkeypatch.setattr(httpx, "AsyncClient", client_for_server)
    monkeypatch.setenv("SIBYL_API_URL", API_URL)
    clear_client_cache()
    yield handler
    clear_client_cache()


def _sign_in(*, expires_in: int, access_token: str = "access-1", lineage: str = LINEAGE) -> Path:
    path = auth_store.auth_path()
    path.parent.mkdir(mode=0o700, exist_ok=True)
    credentials = {
        "access_token": access_token,
        "refresh_token": "refresh-1",
        "access_token_expires_at": int(time.time()) + expires_in,
        "pending_replay_scope": lineage,
    }
    path.write_text(json.dumps({"servers": {API_URL: credentials}}), encoding="utf-8")
    return path


@pytest.fixture
def make_read_only(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Refuse every write below a directory the way a sandboxed filesystem does.

    Permission bits would not do: the CLI repairs those on a directory it owns.
    """

    def refuse(root: Path, code: int = errno.EROFS) -> None:
        real_open = os.open

        def guarded(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
            writes = flags & (os.O_CREAT | os.O_WRONLY | os.O_RDWR)
            if writes and str(path).startswith(str(root)):
                raise OSError(code, os.strerror(code), str(path))
            return real_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", guarded)

    return refuse


@pytest.mark.parametrize("code", [errno.EROFS, errno.EPERM, errno.EACCES])
def test_expired_login_in_a_read_only_home_fails_with_one_actionable_line(
    server: Server, make_read_only: Callable[..., None], code: int
) -> None:
    store = _sign_in(expires_in=-10)
    before = store.read_bytes()
    make_read_only(store.parent, code)

    result = CliRunner().invoke(app, ["context", "goal", "--all"])

    assert result.exit_code == 1
    message = " ".join(result.output.split())
    assert "token_refresh_failed" in message
    assert "is read-only here" in message
    assert "Run 'sibyl auth status' outside the sandbox, then retry." in message
    assert "Errno" not in message
    assert "auth login" not in message
    assert server.requests == []
    assert store.read_bytes() == before


def _refuse_new_files(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EROFS, os.strerror(errno.EROFS))

    monkeypatch.setattr(auth_store.tempfile, "mkstemp", refuse)


def _refuse_rename_over_mounted_store(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.EBUSY, os.strerror(errno.EBUSY))

    monkeypatch.setattr(auth_store.os, "rename", refuse)


@pytest.mark.parametrize("obstacle", [_refuse_new_files, _refuse_rename_over_mounted_store])
def test_refresh_token_is_not_spent_when_only_the_lock_is_writable(
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
    obstacle: Callable[[pytest.MonkeyPatch], None],
) -> None:
    store = _sign_in(expires_in=-10)
    before = store.read_bytes()
    obstacle(monkeypatch)

    result = CliRunner().invoke(app, ["context", "goal", "--all"])

    assert result.exit_code == 1
    assert "outside the sandbox" in " ".join(result.output.split())
    assert server.requests == []
    assert store.read_bytes() == before


def test_auth_status_explains_a_login_that_cannot_be_renewed_here(
    server: Server, make_read_only: Callable[..., None]
) -> None:
    store = _sign_in(expires_in=-10)
    make_read_only(store.parent)

    result = CliRunner().invoke(app, ["auth", "status"])

    assert result.exit_code == 1
    message = " ".join(result.output.split())
    assert "is read-only here" in message
    assert "outside the sandbox" in message
    assert server.requests == []


def _refuse_everything(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> int:
        raise OSError(errno.EROFS, os.strerror(errno.EROFS))

    monkeypatch.setattr(auth_store.os, "open", refuse)


@pytest.mark.parametrize("obstacle", [_refuse_everything, _refuse_new_files])
@pytest.mark.parametrize(
    "command",
    [
        ["auth", "login"],
        ["auth", "login", "--email", "a@example.com", "--password", "pw"],
        ["auth", "set-token", "issued"],
    ],
    ids=["device", "password", "set-token"],
)
def test_login_that_cannot_be_saved_says_so_and_stops(
    monkeypatch: pytest.MonkeyPatch,
    server: Server,
    command: list[str],
    obstacle: Callable[[pytest.MonkeyPatch], None],
) -> None:
    store = _sign_in(expires_in=3600)
    before = store.read_bytes()
    issued = {"access_token": "issued", "refresh_token": "issued-refresh", "expires_in": 3600}
    monkeypatch.setattr(auth, "_login_via_device_flow", lambda **_kwargs: issued)
    monkeypatch.setattr(auth, "_login_via_local_password", lambda **_kwargs: issued)
    monkeypatch.setattr(
        auth,
        "_login_via_oauth",
        lambda **_kwargs: pytest.fail("a finished login must not start another one"),
    )
    obstacle(monkeypatch)

    result = CliRunner().invoke(app, command)

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    message = " ".join(result.output.split())
    assert "The login could not be saved" in message
    assert "is read-only here" in message
    assert "unavailable" not in message
    assert "issued" not in message
    assert store.read_bytes() == before


@pytest.mark.parametrize(
    ("command", "problem"),
    [
        (["auth", "logout"], "The login could not be cleared"),
        (["auth", "logout", "--all"], "The login could not be cleared"),
        (["org", "switch", "acme"], "The login could not be saved"),
    ],
    ids=["logout", "logout_all", "org_switch"],
)
def test_changing_the_login_in_a_read_only_home_fails_with_one_plain_line(
    server: Server, make_read_only: Callable[..., None], command: list[str], problem: str
) -> None:
    store = _sign_in(expires_in=3600)
    before = store.read_bytes()
    make_read_only(store.parent)

    result = CliRunner().invoke(app, command)

    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    message = " ".join(result.output.split())
    assert problem in message
    assert "is read-only here" in message
    assert store.read_bytes() == before


def test_writable_home_still_renews_and_saves_the_replacement(server: Server) -> None:
    store = _sign_in(expires_in=-10)

    result = CliRunner().invoke(app, ["context", "goal", "--all", "--full"])

    assert result.exit_code == 0
    assert "# Pack" in result.stdout
    assert server.requests == [("/auth/refresh", ""), ("/context/pack", "access-2")]
    saved = json.loads(store.read_text())["servers"][API_URL]
    assert (saved["access_token"], saved["refresh_token"]) == ("access-2", "refresh-2")
    assert saved["pending_replay_scope"] == LINEAGE
    assert store.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("expires_in", [3600, 30])
def test_unexpired_login_recalls_from_a_read_only_home(
    server: Server, make_read_only: Callable[..., None], expires_in: int
) -> None:
    store = _sign_in(expires_in=expires_in)
    make_read_only(store.parent.parent)

    result = CliRunner().invoke(app, ["context", "goal", "--all", "--full"])

    assert result.exit_code == 0
    assert "# Pack" in result.stdout
    assert server.requests == [("/context/pack", "access-1")]


@pytest.mark.asyncio
async def test_early_renewal_refused_by_an_account_change_stops_the_command(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sign_in(expires_in=30)
    real_lock = auth_store.async_auth_file_lock

    @asynccontextmanager
    async def lock_won_after_another_login() -> AsyncGenerator[None]:
        _sign_in(expires_in=3600, access_token="someone-else", lineage="credential:other")
        async with real_lock():
            yield

    monkeypatch.setattr(client_auth, "async_auth_file_lock", lock_won_after_another_login)

    async with SibylClient() as client:
        with pytest.raises(SibylClientError) as caught:
            await client.post("/entities", json={"name": "Written as the previous account"})

    assert "Stored credentials changed" in str(caught.value.detail)
    assert server.requests == []


@pytest.mark.asyncio
async def test_token_and_expiry_are_judged_from_one_read(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another login landing between two reads would lend this token its expiry."""
    _sign_in(expires_in=30)
    client = SibylClient()
    real_read = auth_store.read_server_credentials
    refused = False

    async def refuse() -> tuple[bool, str | None]:
        nonlocal refused
        _sign_in(expires_in=-1)
        refused = True
        return False, "Renewal refused"

    def another_login_lands_after_a_read(*args: Any, **kwargs: Any) -> dict[str, Any]:
        creds = real_read(*args, **kwargs)
        if refused:
            _sign_in(expires_in=3600, access_token="someone-else", lineage="credential:other")
        return creds

    monkeypatch.setattr(client, "_refresh_token", refuse)
    monkeypatch.setattr(auth_store, "read_server_credentials", another_login_lands_after_a_read)

    with pytest.raises(SibylClientError, match="Renewal refused"):
        await client.post("/entities", json={"name": "Written as the previous account"})

    assert server.requests == []


def test_failed_renewal_leaves_a_symlinked_store_shared(server: Server, tmp_path: Path) -> None:
    link = _sign_in(expires_in=-10)
    shared = tmp_path / "auth.json"
    link.rename(shared)
    link.symlink_to(shared)
    before = shared.read_bytes()
    server.can_renew = False

    result = CliRunner().invoke(app, ["context", "goal", "--all"])

    assert result.exit_code == 1
    assert server.requests == [("/auth/refresh", "")]
    assert link.is_symlink()
    assert shared.read_bytes() == before


@pytest.mark.asyncio
async def test_read_only_home_uses_a_login_renewed_outside(
    server: Server, make_read_only: Callable[..., None]
) -> None:
    store = _sign_in(expires_in=-10)
    client = SibylClient()
    _sign_in(expires_in=3600, access_token="renewed-elsewhere")
    make_read_only(store.parent)

    assert await client._refresh_token() == (True, None)

    assert client.auth_token == "renewed-elsewhere"
    assert server.requests == []


@pytest.mark.asyncio
async def test_write_survives_a_store_that_cannot_cache_its_owner(
    server: Server, make_read_only: Callable[..., None]
) -> None:
    store = _sign_in(expires_in=3600)
    make_read_only(store.parent)

    async with SibylClient() as client:
        await client.post("/entities", json={"name": "Kept"})

    assert server.requests == [("/auth/replay-identity", "access-1"), ("/entities", "access-1")]
    assert pending_writes.list_pending_writes() == []


@pytest.mark.asyncio
async def test_write_that_cannot_be_queued_is_refused_before_it_is_sent(
    server: Server, make_read_only: Callable[..., None]
) -> None:
    _sign_in(expires_in=3600)
    make_read_only(pending_writes.pending_writes_dir().parent)

    async with SibylClient() as client:
        with pytest.raises(SibylClientError, match="Nothing was sent") as caught:
            await client.post("/entities", json={"name": "Lost otherwise"})

    assert "outside the sandbox" in str(caught.value)
    assert [path for path, _token in server.requests] == ["/auth/replay-identity"]


def _metrics_path_is_a_directory(metrics: Path) -> None:
    metrics.mkdir(parents=True)


def _metrics_file_is_malformed(metrics: Path) -> None:
    metrics.parent.mkdir(parents=True, exist_ok=True)
    metrics.write_text("[]", encoding="utf-8")


@pytest.mark.parametrize(
    "break_metrics", [_metrics_path_is_a_directory, _metrics_file_is_malformed]
)
@pytest.mark.asyncio
async def test_write_is_sent_once_when_its_metrics_cannot_be_saved(
    server: Server, break_metrics: Callable[[Path], None]
) -> None:
    _sign_in(expires_in=3600)
    break_metrics(pending_writes.pending_metrics_path())

    async with SibylClient() as client:
        await client.post("/entities", json={"name": "Kept"})

    assert [path for path, _token in server.requests].count("/entities") == 1
    assert pending_writes.list_pending_writes() == []


@pytest.mark.parametrize("command", ["retry", "discard"])
@pytest.mark.parametrize(
    "break_metrics", [_metrics_path_is_a_directory, _metrics_file_is_malformed]
)
def test_queued_write_leaves_the_queue_when_its_metrics_cannot_be_saved(
    server: Server, command: str, break_metrics: Callable[[Path], None]
) -> None:
    _sign_in(expires_in=3600)
    queued = pending_writes.create_pending_write(
        method="POST",
        path="/entities",
        base_url=API_URL,
        json_payload={"name": "Kept"},
        params=None,
        replay_scope=LINEAGE,
    )
    pending_writes.pending_metrics_path().unlink()
    break_metrics(pending_writes.pending_metrics_path())

    result = CliRunner().invoke(app, ["pending-writes", command, str(queued["id"])])

    assert result.exit_code == 0, result.output
    assert ("Sent" if command == "retry" else "Discarded 1") in result.output
    assert pending_writes.list_pending_writes() == []


def test_queue_that_cannot_be_tidied_still_lists(monkeypatch: pytest.MonkeyPatch) -> None:
    stranded = pending_writes.create_pending_write(
        method="POST", path="/search", base_url=API_URL, json_payload={}, params=None
    )

    def refuse(self: Path, missing_ok: bool = False) -> None:
        raise OSError(errno.EROFS, os.strerror(errno.EROFS), str(self))

    monkeypatch.setattr(Path, "unlink", refuse)

    assert [item["id"] for item in pending_writes.list_pending_writes()] == [stranded["id"]]


def test_reading_messages_succeeds_when_the_place_cannot_be_saved(
    make_read_only: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    place = net.WatchCursor(context=None, server=SERVER, channels=["@me"], thread=None)
    place.save("cursor-1")
    make_read_only(place.path.parent)

    place.save("cursor-2")

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Your place was not saved" in captured.err
    assert place.load() == "cursor-1"
