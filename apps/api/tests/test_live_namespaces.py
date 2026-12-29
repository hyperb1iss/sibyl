"""The cleanup of live tests, against a server that refuses the removal."""

import pytest

from tests import live_namespaces

CONFLICT = "Transaction conflict: Write conflict. This transaction can be retried"


class _Server:
    def __init__(self, *refusals: str) -> None:
        self.refusals = list(refusals)
        self.removals = 0
        self.closed = False

    async def signin(self, credentials: dict[str, str]) -> None:
        assert credentials == {"username": "root", "password": "secret"}

    async def query_raw(self, statement: str, _params: dict[str, object]) -> dict[str, object]:
        assert statement == "REMOVE NAMESPACE IF EXISTS org_test;"
        self.removals += 1
        if self.refusals:
            return {"result": [{"status": "ERR", "result": self.refusals.pop(0)}]}
        return {"result": [{"status": "OK", "result": None}]}

    async def close(self) -> None:
        self.closed = True


async def _drop(monkeypatch: pytest.MonkeyPatch, server: _Server) -> None:
    async def no_wait(_seconds: float) -> None:
        return None

    monkeypatch.setattr(live_namespaces, "AsyncSurreal", lambda _url: server)
    monkeypatch.setattr(live_namespaces.asyncio, "sleep", no_wait)
    await live_namespaces.drop_namespace(
        "ws://db/rpc", "org_test", username="root", password="secret"
    )


async def test_a_conflict_the_server_says_to_retry_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _Server(CONFLICT, CONFLICT)

    await _drop(monkeypatch, server)

    assert server.removals == 3
    assert server.closed


async def test_any_other_failure_is_raised_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server("IAM error: Not enough permissions", CONFLICT)

    with pytest.raises(RuntimeError, match="Not enough permissions"):
        await _drop(monkeypatch, server)

    assert server.removals == 1
    assert server.closed


async def test_a_conflict_that_never_clears_is_raised(monkeypatch: pytest.MonkeyPatch) -> None:
    server = _Server(*[CONFLICT] * 20)

    with pytest.raises(RuntimeError, match="can be retried"):
        await _drop(monkeypatch, server)

    assert server.removals == 5
    assert server.closed
