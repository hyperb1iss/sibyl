"""The embedded daemon serves a fresh signup, its session reads, and a restart.

This drives `sibyld serve --embedded` as a real process on a scratch HOME, the
way `install.sh --daemon` and `sibyl serve` run it. The daemon opens its auth,
content, and graph clients on one SurrealKV directory, which in-process tests
on memory:// never do: separate engines there corrupted each other's reads
(/auth/me answered 500 right after signup) and the graph never reached disk.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx2 as httpx
import pytest

from tests.harness import embedded_daemon as harness
from tests.harness.embedded_daemon import embedded_daemon, expect

pytest.importorskip("surrealdb")

_EMAIL = "nova@example.com"
_PASSWORD = "correct-horse-battery-staple-42"


def test_embedded_daemon_signup_session_reads_and_restart(tmp_path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    log_path = tmp_path / "sibyld.log"

    with (
        embedded_daemon(home, log_path) as base_url,
        httpx.Client(base_url=base_url, timeout=30) as client,
    ):
        expect(
            client.post(
                "/auth/local/signup",
                json={"email": _EMAIL, "password": _PASSWORD, "name": "Nova"},
            ),
            201,
            log_path,
        )
        me = expect(client.get("/auth/me"), 200, log_path).json()
        assert me["user"]["email"] == _EMAIL
        assert me["org_role"] == "owner"
        orgs = expect(client.get("/orgs"), 200, log_path).json()
        assert orgs
        expect(
            client.post(
                "/entities",
                params={"sync": "true"},
                json={
                    "name": "embedded roundtrip probe",
                    "content": "written before the daemon restarts",
                    "entity_type": "episode",
                },
            ),
            201,
            log_path,
        )

    with (
        embedded_daemon(home, log_path) as base_url,
        httpx.Client(base_url=base_url, timeout=30) as client,
    ):
        expect(
            client.post("/auth/local/login", json={"email": _EMAIL, "password": _PASSWORD}),
            200,
            log_path,
        )
        assert expect(client.get("/auth/me"), 200, log_path).json()["user"]["email"] == _EMAIL
        listed = expect(client.get("/entities", params={"limit": 50}), 200, log_path).json()
        names = [entity["name"] for entity in listed["entities"]]
        assert "embedded roundtrip probe" in names

    log_text = log_path.read_text(errors="replace")
    assert "Invalid revision" not in log_text
    assert "unhandled_exception" not in log_text


@contextmanager
def _impostor_health_server() -> Iterator[int]:
    """Answer /api/health with 200 the way some other daemon on the port would."""
    body = json.dumps({"status": "healthy", "runtime": {"commit": "someone-else"}}).encode()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            return None

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield int(server.server_address[1])
    finally:
        server.shutdown()
        server.server_close()


def test_a_port_that_is_already_answering_fails_before_spawning(monkeypatch, tmp_path) -> None:
    with _impostor_health_server() as port:
        monkeypatch.setattr(harness, "_free_port", lambda: port)
        with (
            pytest.raises(pytest.fail.Exception, match="already listening"),
            embedded_daemon(tmp_path / "home", tmp_path / "sibyld.log"),
        ):
            pass


def test_a_healthy_answer_from_another_process_fails_loudly(monkeypatch, tmp_path) -> None:
    # The race the pre-check cannot close: the port is claimed after it is
    # probed. The impostor's 200 must not pass for the daemon's.
    (tmp_path / "home").mkdir()
    with _impostor_health_server() as port:
        monkeypatch.setattr(harness, "_free_port", lambda: port)
        monkeypatch.setattr(harness, "_port_is_answering", lambda _port: False)
        with (
            pytest.raises(pytest.fail.Exception, match="served by another process"),
            embedded_daemon(tmp_path / "home", tmp_path / "sibyld.log"),
        ):
            pass
