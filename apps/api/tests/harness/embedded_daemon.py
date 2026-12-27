"""`sibyld serve --embedded` as a real process on a scratch home, for tests to talk to."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import httpx2 as httpx
import pytest

_STARTUP_TIMEOUT_SECONDS = 90.0


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _port_is_answering(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _daemon_identity(response: httpx.Response) -> object:
    try:
        payload = response.json()
    except ValueError:
        return None
    runtime = payload.get("runtime") if isinstance(payload, dict) else None
    return runtime.get("commit") if isinstance(runtime, dict) else None


def _daemon_env(home: Path) -> dict[str, str]:
    # Built from nothing so provider keys and SIBYL_* settings from the
    # calling shell cannot reach the daemon.
    env = {
        "HOME": str(home),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        # The daemon has to run the sources that the test imports. Without
        # this it would run whatever the environment has installed.
        "PYTHONPATH": os.pathsep.join(entry for entry in sys.path if entry),
        "SIBYL_ENVIRONMENT": "development",
        "SIBYL_JWT_SECRET": "embedded-roundtrip-secret-0123456789abcdef",
        "SIBYL_EMBEDDED_DATA_DIR": str(home / "surreal"),
    }
    if "TMPDIR" in os.environ:
        env["TMPDIR"] = os.environ["TMPDIR"]
    return env


@contextmanager
def embedded_daemon(home: Path, log_path: Path) -> Iterator[str]:
    """Start a daemon and yield its API URL once it, and only it, answers.

    The port is picked free but could be claimed by another process before the
    daemon binds it, so a healthy answer alone does not prove which process
    gave it. Each daemon echoes a nonce through `SIBYL_GIT_COMMIT` in its
    /health runtime block, and anything else on the port fails the test.
    """
    port = _free_port()
    if _port_is_answering(port):
        pytest.fail(f"port {port} was reported free but something is already listening on it")
    base_url = f"http://127.0.0.1:{port}/api"
    nonce = f"embedded-roundtrip-{uuid4().hex}"
    env = {**_daemon_env(home), "SIBYL_GIT_COMMIT": nonce}
    with log_path.open("ab") as log:
        process = subprocess.Popen(  # noqa: S603
            [
                sys.executable,
                "-c",
                "from sibyl.cli import main; main()",
                "serve",
                "--embedded",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
            ],
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    try:
        deadline = time.monotonic() + _STARTUP_TIMEOUT_SECONDS
        while True:
            if process.poll() is not None:
                pytest.fail(
                    f"embedded daemon exited early (code {process.returncode}); if the log "
                    f"shows 'address already in use', another process took port {port}:\n"
                    f"{log_tail(log_path)}"
                )
            try:
                response = httpx.get(f"{base_url}/health", timeout=2)
            except httpx.HTTPError:
                response = None
            if response is not None and response.status_code == 200:
                identity = _daemon_identity(response)
                if identity == nonce:
                    break
                pytest.fail(
                    f"port {port} is served by another process (runtime.commit={identity!r}), "
                    "not the daemon this test started"
                )
            if time.monotonic() > deadline:
                pytest.fail(f"embedded daemon never became healthy:\n{log_tail(log_path)}")
            time.sleep(0.25)
        yield base_url
    finally:
        process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def log_tail(log_path: Path, lines: int = 60) -> str:
    return "\n".join(log_path.read_text(errors="replace").splitlines()[-lines:])


def expect(response: httpx.Response, status: int, log_path: Path) -> httpx.Response:
    assert response.status_code == status, (
        f"{response.request.method} {response.request.url} -> {response.status_code}: "
        f"{response.text[:400]}\n{log_tail(log_path)}"
    )
    return response
