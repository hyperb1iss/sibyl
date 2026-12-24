"""A command that cannot reach the server reports it once and then exits.

Name resolution cannot be cancelled. A sandbox with no network can leave a
lookup blocked for minutes, and the process must not wait for it.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from sibyl_cli import client_transport
from sibyl_cli.client import SibylClient, SibylClientError
from sibyl_cli.common import run_async

API_URL = "http://sibyl.invalid/api"
# Far longer than the child is allowed to live, so waiting for it is a failure.
LOOKUP_BLOCK_SECONDS = 120
CHILD_LIMIT_SECONDS = 30
BLOCKED_RESOLVER_CLI = f"""
import socket, time
socket.getaddrinfo = lambda *args, **kwargs: time.sleep({LOOKUP_BLOCK_SECONDS})
from sibyl_cli import client_transport
client_transport.CONNECT_TIMEOUT_SECONDS = 0.3
from sibyl_cli.entrypoint import main
main()
"""


def _run_with_blocked_resolver(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", BLOCKED_RESOLVER_CLI, *args],
        check=False,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=CHILD_LIMIT_SECONDS,
        cwd=home,
        env={**os.environ, "HOME": str(home), "SIBYL_API_URL": API_URL},
    )


@pytest.fixture(autouse=True)
def direct_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """A proxy named by IP address would skip the lookup these tests block."""
    for name in list(os.environ):
        if name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    # With no proxy variable at all, macOS falls back to its system settings.
    monkeypatch.setenv("NO_PROXY", "*")


@pytest.fixture
def signed_in_home(tmp_path: Path) -> Path:
    store = tmp_path / ".sibyl" / "auth.json"
    store.parent.mkdir(mode=0o700)
    credentials = {"access_token": "access", "pending_replay_scope": "credential:lineage"}
    store.write_text(json.dumps({"servers": {API_URL: credentials}}), encoding="utf-8")
    return tmp_path


def test_recall_exits_while_the_lookup_is_still_blocked(signed_in_home: Path) -> None:
    result = _run_with_blocked_resolver(signed_in_home, "context", "goal", "--all")

    assert result.returncode == 1
    assert f"Cannot connect to Sibyl API at {API_URL}: no answer within 0.3s" in result.stderr
    assert "executor" not in result.stderr
    assert "Traceback" not in result.stderr


def test_unsent_write_is_queued_before_the_prompt_exit(signed_in_home: Path) -> None:
    result = _run_with_blocked_resolver(
        signed_in_home, "remember", "Kept title", "Kept body", "--no-project"
    )

    assert result.returncode == 1
    assert "Cannot connect to Sibyl API" in result.stderr
    assert "1 buffered write has not reached the server yet" in result.stderr
    [queued] = (signed_in_home / ".config/sibyl/pending_writes").glob("*.json")
    write = json.loads(queued.read_text(encoding="utf-8"))
    assert (write["path"], write["json"]["raw_content"]) == ("/memory/raw", "Kept body")
    assert write["last_failure"]["category"] == "transport"


@pytest.fixture
def blocked_resolver(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    release = threading.Event()

    def blocked(*_args: object, **_kwargs: object) -> list[object]:
        release.wait(LOOKUP_BLOCK_SECONDS)
        raise socket.gaierror(socket.EAI_NONAME, "released")

    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    yield
    release.set()


def test_run_async_returns_while_a_lookup_is_blocked(
    blocked_resolver: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(client_transport, "CONNECT_TIMEOUT_SECONDS", 0.1)

    @run_async
    async def recall() -> None:
        async with SibylClient(base_url=API_URL) as client:
            await client.context_pack(goal="goal")

    started = time.monotonic()
    with pytest.raises(SibylClientError, match="Cannot connect"):
        recall()

    assert time.monotonic() - started < CHILD_LIMIT_SECONDS


def test_lookups_still_resolve_and_still_report_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]

    def resolve(host: str, *_args: object, **_kwargs: object) -> list[object]:
        if host == "known.test":
            return list(answer)
        raise socket.gaierror(socket.EAI_NONAME, "unknown host")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)

    @run_async
    async def lookup(host: str) -> object:
        return await asyncio.get_running_loop().getaddrinfo(host, 80)

    assert lookup("known.test") == answer
    with pytest.raises(socket.gaierror, match="unknown host"):
        lookup("unknown.test")


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot signal one thread")
@pytest.mark.usefixtures("ctrl_c_works")
def test_ctrl_c_stops_a_command_whose_event_loop_is_asleep() -> None:
    """Python only marks a signal as received, so the loop has to be woken to see it.

    One that arrives just before the loop goes to sleep, or on another thread,
    does not interrupt the sleep.
    """
    asleep = threading.Event()

    def press_ctrl_c() -> None:
        asleep.wait()
        signal.pthread_kill(threading.get_ident(), signal.SIGINT)

    @run_async
    async def command() -> None:
        # Runs once this coroutine sleeps, and then the loop has nothing left to do.
        asyncio.get_running_loop().call_soon(asleep.set)
        await asyncio.sleep(5)

    threading.Thread(target=press_ctrl_c, daemon=True).start()
    started = time.monotonic()
    with pytest.raises(KeyboardInterrupt):
        command()

    assert time.monotonic() - started < 4


@pytest.mark.asyncio
async def test_only_connecting_has_the_short_deadline() -> None:
    client = SibylClient(base_url=API_URL)
    timeout = (await client._get_client()).timeout
    await client.close()

    assert timeout.connect == client_transport.CONNECT_TIMEOUT_SECONDS < 10
    assert (timeout.read, timeout.write, timeout.pool) == (30.0, 30.0, 30.0)

    hurried = SibylClient(base_url=API_URL, timeout=2.0)
    assert hurried._http_timeout().connect == 2.0


@pytest.mark.asyncio
async def test_slow_answer_is_not_reported_as_a_missing_network() -> None:
    def too_slow(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("", request=request)

    client = SibylClient(base_url=API_URL)
    client._client = httpx.AsyncClient(base_url=API_URL, transport=httpx.MockTransport(too_slow))

    with pytest.raises(SibylClientError, match=r"Request timed out after 30\.0s"):
        await client.context_pack(goal="goal")
    await client.close()
