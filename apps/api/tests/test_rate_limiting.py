"""Tests for rate limiting configuration.

The cross-replica and frozen-Redis proofs run against a real Redis/Valkey
when SIBYL_LIVE_REDIS_HOST and SIBYL_LIVE_REDIS_PORT are set.
"""

import asyncio
import os
import socket
import time
from collections.abc import Iterator
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from limits import parse
from limits.storage import storage_from_string
from limits.strategies import FixedWindowRateLimiter
from pydantic import SecretStr
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from sibyl import config as config_module
from sibyl.api.app import create_api_app
from sibyl.api.rate_limit import (
    REDIS_STORAGE_SOCKET_TIMEOUT_SECONDS,
    build_limiter,
    limiter,
    storage_options,
)
from sibyl.api.routes import auth as auth_routes, users as user_routes
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import get_auth_context
from sibyl.config import Settings
from sibyl_core.auth import AuthUser

_LOGIN_LIMIT = "5/minute"


# Every route a visitor can use to sign in, or to try a password or a code.
_SIGN_IN_ROUTES = [
    ("POST", "/auth/local/login", 5),
    ("POST", "/auth/local/signup", 10),
    ("POST", "/auth/device", 10),
    ("POST", "/auth/device/token", 60),
    ("GET", "/auth/device/verify", 30),
    ("POST", "/auth/device/verify", 10),
    ("POST", "/users/password/reset", 5),
    ("POST", "/users/password/reset/confirm", 10),
]


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> Iterator[FastAPI]:
    """The real app, with any bearer token accepted as the user it names.

    A blank JWT secret stops the sign-in handlers before the database, and
    the limiter has counted the request by then.
    """
    monkeypatch.setattr(config_module.settings, "jwt_secret", SecretStr(""))
    monkeypatch.setattr("sibyl.auth.middleware.verify_access_token", lambda token: {"sub": token})
    for name in ("request_password_reset_token", "confirm_password_reset_token"):
        monkeypatch.setattr(user_routes, name, AsyncMock())
    limiter.reset()
    yield create_api_app()
    limiter.reset()


def _from(app: FastAPI, address: str) -> TestClient:
    return TestClient(app, client=(address, 40000), raise_server_exceptions=False)


class TestWhatALimitCounts:
    @pytest.mark.parametrize(("method", "path", "limit"), _SIGN_IN_ROUTES)
    def test_a_sign_in_route_counts_the_address_whatever_token_comes_with_it(
        self, api: FastAPI, method: str, path: str, limit: int
    ) -> None:
        body = {"email": "a@example.com", "token": "reset-token", "new_password": "long-enough-1"}

        def attempt(client: TestClient, user: str) -> int:
            headers = {"Authorization": f"Bearer {user}"}
            payload = None if method == "GET" else body
            return client.request(method, path, json=payload, headers=headers).status_code

        guesser = _from(api, "198.51.100.10")
        statuses = [attempt(guesser, f"account-{index}") for index in range(limit)]
        assert 429 not in statuses, statuses
        assert attempt(guesser, "one-more-account") == 429
        assert attempt(_from(api, "198.51.100.20"), "one-more-account") != 429

    @pytest.mark.parametrize(
        ("method", "path"), [("POST", "/users/me/password"), ("PATCH", "/auth/me")]
    )
    def test_a_password_change_counts_the_account_wherever_it_comes_from(
        self, api: FastAPI, monkeypatch: pytest.MonkeyPatch, method: str, path: str
    ) -> None:
        context = AuthContext(
            user=AuthUser(id=uuid4(), email="a@example.com"),
            organization=None,
            org_role=None,
            scopes=frozenset(),
        )
        api.dependency_overrides[get_auth_context] = lambda: context
        refused = AsyncMock(side_effect=HTTPException(status_code=401))
        monkeypatch.setattr(user_routes, "update_auth_user", refused)
        monkeypatch.setattr(auth_routes, "update_auth_user", refused)
        body = {"current_password": "a guess", "new_password": "long-enough-1"}

        def attempt(address: str, account: str) -> int:
            headers = {"Authorization": f"Bearer {account}"}
            client = _from(api, address)
            return client.request(method, path, json=body, headers=headers).status_code

        statuses = [attempt(f"198.51.100.{index + 1}", "account") for index in range(10)]
        assert statuses == [401] * 10
        assert attempt("198.51.100.99", "account") == 429
        assert attempt("198.51.100.99", "someone-else") == 401


def _live_redis() -> tuple[str, int]:
    host = os.environ.get("SIBYL_LIVE_REDIS_HOST", "")
    port = os.environ.get("SIBYL_LIVE_REDIS_PORT", "")
    if not host or not port:
        pytest.skip("Redis-backed rate-limit tests need SIBYL_LIVE_REDIS_HOST/PORT")
    return host, int(port)


def _admitted(storage_uri: str, *, replicas: int, requests_per_replica: int, key: str) -> int:
    """Requests the replicas admit together, each with its own limiter storage."""
    limit = parse(_LOGIN_LIMIT)
    limiters = [FixedWindowRateLimiter(storage_from_string(storage_uri)) for _ in range(replicas)]
    return sum(limiter.hit(limit, key) for limiter in limiters for _ in range(requests_per_replica))


class TestRateLimitsAcrossReplicas:
    """Every replica counts against one limit once coordination is Redis."""

    def test_in_memory_counters_admit_the_limit_once_per_replica(self) -> None:
        storage = Settings(_env_file=None, coordination_backend="local").rate_limit_storage

        admitted = _admitted(storage, replicas=3, requests_per_replica=5, key=uuid4().hex)

        assert admitted == 15
        assert storage == "memory://"

    def test_derived_redis_storage_admits_the_limit_once_across_replicas(self) -> None:
        host, port = _live_redis()
        storage = Settings(
            _env_file=None, coordination_backend="redis", redis_host=host, redis_port=port
        ).rate_limit_storage

        admitted = _admitted(storage, replicas=3, requests_per_replica=5, key=uuid4().hex)

        assert admitted == 5
        assert storage == f"redis://{host}:{port}/4"


def _closed_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


# The timeouts allow a stall of one second: one wait to connect and one for the answer.
# Without them it lasts about as long as the pause of a frozen Redis, which is 6
# seconds. What lies between leaves room for a busy runner, on both sides.
_BOUNDED_STALL_SECONDS = 3.0


async def _limited_logins(storage_uri: str, *, attempts: int) -> tuple[list[int], float]:
    """POST a 5/minute login ``attempts`` times; return the statuses and the
    longest the event loop went without running another task meanwhile."""
    limiter = build_limiter(storage_uri)
    app = FastAPI()
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # type: ignore[arg-type]

    @app.post("/login")
    @limiter.limit(_LOGIN_LIMIT)
    async def login(request: Request) -> dict[str, bool]:
        return {"ok": True}

    last_beat = time.monotonic()
    longest_stall = 0.0

    async def heartbeat() -> None:
        nonlocal last_beat, longest_stall
        while True:
            now = time.monotonic()
            longest_stall = max(longest_stall, now - last_beat)
            last_beat = now
            await asyncio.sleep(0.02)

    beat = asyncio.create_task(heartbeat())
    await asyncio.sleep(0.05)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    statuses: list[int] = []
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://replica") as client:
            for _ in range(attempts):
                statuses.append((await client.post("/login")).status_code)
                await asyncio.sleep(0.05)
    finally:
        beat.cancel()
    return statuses, longest_stall


async def test_switching_the_limits_off_admits_every_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sibyl.api.rate_limit.settings.rate_limit_enabled", False)

    statuses, _ = await _limited_logins("memory://", attempts=7)

    assert statuses == [200] * 7


class TestRateLimitsWhenRedisFails:
    """An outage degrades to per-replica limits, never to errors or a stalled loop."""

    def test_redis_storages_get_bounded_sockets_and_others_none(self) -> None:
        bounded = {
            "socket_connect_timeout": REDIS_STORAGE_SOCKET_TIMEOUT_SECONDS,
            "socket_timeout": REDIS_STORAGE_SOCKET_TIMEOUT_SECONDS,
        }
        for uri in (
            "redis://valkey:6379/4",
            "rediss://:pw@valkey:6380/4",
            "redis+sentinel://sentinel:26379/main",
            "valkey://valkey:6379/4",
        ):
            assert storage_options(uri) == bounded, uri
        assert storage_options("memory://") == {}
        assert limiter._in_memory_fallback_enabled is True

    async def test_refused_redis_still_limits_and_never_errors(self) -> None:
        statuses, stall = await _limited_logins(f"redis://127.0.0.1:{_closed_port()}/4", attempts=7)

        assert statuses == [200] * 5 + [429] * 2
        assert stall < 1.0

    async def test_silent_redis_host_cannot_stall_the_event_loop(self) -> None:
        # 10.255.255.1 is unroutable: a connect there gets no answer at all,
        # which without a connect timeout blocks on the kernel's SYN retries.
        statuses, stall = await _limited_logins("redis://10.255.255.1:6379/4", attempts=7)

        assert statuses == [200] * 5 + [429] * 2
        assert stall < _BOUNDED_STALL_SECONDS

    async def test_frozen_redis_cannot_stall_the_event_loop(self) -> None:
        """A Redis that accepts connections and then answers nothing."""
        import redis

        host, port = _live_redis()
        # Every client's commands wait out the pause, the limiter's and UNPAUSE included.
        admin = redis.Redis(host=host, port=port, socket_timeout=10)
        admin.execute_command("CLIENT", "PAUSE", 6000, "ALL")
        try:
            statuses, stall = await _limited_logins(f"redis://{host}:{port}/4", attempts=7)
        finally:
            admin.execute_command("CLIENT", "UNPAUSE")
            admin.close()

        assert statuses == [200] * 5 + [429] * 2
        assert stall < _BOUNDED_STALL_SECONDS
