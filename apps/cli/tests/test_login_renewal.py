"""Several requests of one command can need a new login at the same time."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from collections.abc import Coroutine, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from sibyl_cli import auth_store
from sibyl_cli.client import SibylClient, clear_client_cache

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


class Server(ThreadingHTTPServer):
    """Accepts only the renewed login, except where a path says otherwise."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.renewals = 0
        self.renewing = threading.Event()
        self.renewed = threading.Event()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}/api"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: Server

    def log_message(self, format: str, *args: object) -> None:
        pass

    def answer(self, status: int, body: dict[str, Any]) -> None:
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def handle_request(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        path = self.path.removeprefix("/api")
        current = self.headers.get("Authorization") == "Bearer access-2"
        if path == "/auth/refresh":
            self.server.renewals += 1
            self.server.renewing.set()
            time.sleep(0.2)
            self.answer(
                200,
                {"access_token": "access-2", "refresh_token": "refresh-2", "expires_in": 3600},
            )
            self.server.renewed.set()
        elif path == "/auth/replay-identity":
            self.server.renewing.wait(5)
            self.answer(200, IDENTITY)
        elif path == "/accepted-late":
            self.server.renewed.wait(5)
            time.sleep(0.2)
            self.answer(200, {"path": path})
        elif path == "/refused-late" and not current:
            self.server.renewed.wait(5)
            time.sleep(0.2)
            self.answer(401, {"detail": "expired"})
        elif current:
            self.answer(200, {"path": path})
        else:
            self.answer(401, {"detail": "expired"})

    do_GET = do_POST = handle_request


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[Server]:
    with Server() as running:
        threading.Thread(target=running.serve_forever, daemon=True).start()
        monkeypatch.setenv("SIBYL_API_URL", running.url)
        clear_client_cache()
        yield running
        clear_client_cache()
        running.shutdown()


def finish(main: Coroutine[Any, Any, Any]) -> Any:
    """Run on another thread, so that a frozen event loop fails the test."""
    results: list[Any] = []
    thread = threading.Thread(target=lambda: results.append(asyncio.run(main)), daemon=True)
    thread.start()
    thread.join(10)
    assert not thread.is_alive(), "the event loop froze"
    return results[0]


async def together(server: Server, *paths: str, write: bool = False) -> list[Any]:
    async with SibylClient() as client:
        requests = [client.get(path) for path in paths]
        if write:
            requests.append(client.post("/entities", json={"name": "Written meanwhile"}))
        return await asyncio.gather(*requests, return_exceptions=True)


@pytest.mark.parametrize("expires_in", [3600, -1], ids=["refused", "expired"])
def test_requests_that_need_a_new_login_share_one_renewal(server: Server, expires_in: int) -> None:
    auth_store.set_tokens(server.url, "access-1", refresh_token="refresh-1", expires_in=expires_in)

    answers = finish(together(server, "/one", "/two", "/three"))

    assert answers == [{"path": "/one"}, {"path": "/two"}, {"path": "/three"}]
    assert server.renewals == 1


def test_a_renewal_leaves_requests_on_their_way_alone(server: Server) -> None:
    auth_store.set_tokens(server.url, "access-1", refresh_token="refresh-1", expires_in=3600)

    answers = finish(together(server, "/accepted-late", "/refused-late", "/one"))

    assert answers == [{"path": "/accepted-late"}, {"path": "/refused-late"}, {"path": "/one"}]
    assert server.renewals == 1


def test_a_write_can_save_its_owner_while_another_request_renews(server: Server) -> None:
    auth_store.set_tokens(server.url, "access-1", refresh_token="refresh-1", expires_in=3600)

    answers = finish(together(server, "/one", write=True))

    assert answers == [{"path": "/one"}, {"path": "/entities"}]
    stored = auth_store.read_server_credentials(server.url)
    assert stored["pending_replay_identity"] == IDENTITY
    assert (stored["access_token"], stored["refresh_token"]) == ("access-2", "refresh-2")


@pytest.mark.skipif(os.name == "nt", reason="Windows takes no lock")
@pytest.mark.parametrize("from_async", [True, False])
def test_a_forked_process_does_not_keep_the_lock(
    monkeypatch: pytest.MonkeyPatch, from_async: bool
) -> None:
    open_lock_file = auth_store._open_lock_file
    opened: list[int] = []

    def open_and_fork(path: Path | None) -> int:
        fd = open_lock_file(path)
        # A fork shares the open file with its parent, exactly as a duplicate does.
        opened.append(os.dup(fd))
        return fd

    async def hold() -> None:
        async with auth_store.async_auth_file_lock():
            pass

    monkeypatch.setattr(auth_store, "_open_lock_file", open_and_fork)
    if from_async:
        asyncio.run(hold())
    else:
        with auth_store.auth_file_lock():
            pass

    opened.append(open_lock_file(None))
    try:
        assert auth_store._lock(opened[-1], wait=False)
    finally:
        for fd in opened:
            os.close(fd)
