from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from sibyl_cli import pending, pending_writes
from sibyl_cli.client import SibylClient, SibylClientError
from sibyl_cli.main import app as cli_app

TEST_REPLAY_SCOPE = "token-sha256:test"
TEST_IDENTITY = {
    "version": 1,
    "server_instance_id": "11111111-1111-1111-1111-111111111111",
    "user_id": "22222222-2222-2222-2222-222222222222",
    "organization_id": "33333333-3333-3333-3333-333333333333",
    "credential": {
        "kind": "session",
        "api_key_id": None,
        "scopes": [],
        "project_ids": None,
        "memory_space_ids": None,
        "memory_scope_keys": None,
    },
}


def _create_pending(path: str = "/memory/raw") -> dict[str, Any]:
    return pending_writes.create_pending_write(
        method="POST",
        path=path,
        base_url="http://testserver/api",
        json_payload={
            "title": "Visible title",
            "raw_content": "Sensitive body",
            "memory_scope": "private",
        },
        params=None,
        replay_scope=TEST_REPLAY_SCOPE,
    )


def test_pending_writes_list_redacts_payload_body(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    _create_pending()

    result = CliRunner().invoke(pending.app, ["list"])

    assert result.exit_code == 0
    assert "Visible title" in result.stdout
    assert "Sensitive body" not in result.stdout


def test_pending_writes_list_keeps_corrupt_entry_visible_in_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    root = pending_writes.pending_writes_dir()
    root.mkdir(parents=True)
    write_id = "c" * 32
    (root / f"{write_id}.json").write_text("{", encoding="utf-8")

    result = CliRunner().invoke(pending.app, ["list", "--json"])

    assert result.exit_code == 0
    item = json.loads(result.stdout)["pending_writes"][0]
    assert item["id"] == write_id
    assert item["status"] == "corrupt"
    assert item["filename"] == f"{write_id}.json"
    assert "Invalid JSON" in item["error"]


def test_pending_writes_retry_refuses_corrupt_entry_with_remediation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    root = pending_writes.pending_writes_dir()
    root.mkdir(parents=True)
    write_id = "d" * 32
    path = root / f"{write_id}.json"
    path.write_text("{", encoding="utf-8")

    result = CliRunner().invoke(pending.app, ["retry"])

    assert result.exit_code == 1
    assert f"Cannot replay {write_id}.json" in result.output
    assert "Repair" in result.output
    assert f"sibyl pending-writes discard {write_id}" in result.output
    assert path.exists()
    assert pending_writes.pending_write_count() == 1


def test_pending_writes_retry_replays_valid_entries_but_keeps_corrupt_ones(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    valid = _create_pending()
    root = pending_writes.pending_writes_dir()
    corrupt_path = root / f"{'e' * 32}.json"
    corrupt_path.write_text("{", encoding="utf-8")
    calls: list[str] = []

    class FakeClient:
        def __init__(self, *, base_url: str, context_name: str | None = None) -> None:
            self.base_url = base_url
            self.context_name = context_name
            self._replay_scope = TEST_REPLAY_SCOPE
            self._owner_identity = TEST_IDENTITY

        async def _ensure_pending_identity(self) -> dict[str, Any]:
            return TEST_IDENTITY

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            calls.append(path)
            pending_writes.delete_pending_write(str(kwargs["_pending_write_id"]))
            return {"ok": True}

    monkeypatch.setattr(pending, "SibylClient", FakeClient)

    result = CliRunner().invoke(pending.app, ["retry"])

    assert result.exit_code == 1
    assert calls == ["/memory/raw"]
    with pytest.raises(FileNotFoundError):
        pending_writes.resolve_pending_write_path(str(valid["id"]))
    remaining = pending_writes.list_pending_writes()
    assert len(remaining) == 1
    assert remaining[0]["status"] == "corrupt"
    assert corrupt_path.exists()
    assert "1 replayed, 1 unresolved" in result.stdout


@pytest.mark.parametrize(("field", "value"), [("json", []), ("params", {"nested": {}})])
def test_pending_writes_retry_never_sends_an_invalid_request_body(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    field: str,
    value: object,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    item = _create_pending()
    path = pending_writes.resolve_pending_write_path(str(item["id"]))
    stored = json.loads(path.read_text(encoding="utf-8"))
    stored[field] = value
    path.write_text(json.dumps(stored), encoding="utf-8")
    hostile = path.read_bytes()

    class ForbiddenClient:
        def __init__(self, **_kwargs: object) -> None:
            raise AssertionError("invalid pending body reached the HTTP client")

    monkeypatch.setattr(pending, "SibylClient", ForbiddenClient)

    result = CliRunner().invoke(pending.app, ["retry"])

    assert result.exit_code == 1
    assert result.exception is not None
    assert not isinstance(result.exception, AssertionError)
    assert "Cannot replay" in result.output
    assert path.read_bytes() == hostile


def test_noncanonical_queue_filename_gets_manual_exact_path_remediation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    root = pending_writes.pending_writes_dir()
    root.mkdir(parents=True)
    path = root / "not-a-queue-id.json"
    path.write_text("{", encoding="utf-8")

    result = CliRunner().invoke(pending.app, ["retry"])

    assert result.exit_code == 1
    assert "Inspect and remove this exact file manually" in result.output
    assert str(path) in "".join(result.output.split())
    assert "pending-writes discard not-a-queue-id" not in result.output
    assert path.exists()


def test_pending_writes_discard_removes_by_prefix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    item = _create_pending()

    result = CliRunner().invoke(pending.app, ["discard", item["id"][:8]])

    assert result.exit_code == 0
    assert pending_writes.list_pending_writes() == []
    assert pending_writes.read_pending_metrics()["discarded"] == 1


def test_reading_the_queue_drops_reads_an_older_cli_buffered(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A queued search changed nothing, so it leaves without anyone deciding."""
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    _create_pending("/search")
    durable = _create_pending("/memory/raw")

    remaining = pending_writes.list_pending_writes()

    assert [item["id"] for item in remaining] == [durable["id"]]
    assert pending_writes.read_pending_metrics()["dropped"] == 1


def test_pending_writes_claim_binds_and_retries_legacy_entries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    item = pending_writes.create_pending_write(
        method="POST",
        path="/memory/raw",
        base_url="http://testserver/api",
        json_payload={"title": "Legacy", "raw_content": "Sensitive body"},
        params=None,
    )
    pending_writes.increment_attempts(str(item["id"]))
    replayed: list[str] = []
    replay_options: list[bool] = []

    class FakeClient:
        def __init__(self, *, context_name: str | None = None) -> None:
            self.context_name = context_name
            self.base_url = "http://testserver/api"
            self._replay_scope = TEST_REPLAY_SCOPE
            self._owner_identity = TEST_IDENTITY

        async def _ensure_pending_identity(self) -> dict[str, Any]:
            return TEST_IDENTITY

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            assert path == "/auth/me"
            return {
                "user": {"email": "bliss@example.test"},
                "organization": {"slug": "silkcircuit"},
            }

        async def _maybe_replay_pending_writes(self, *, ignore_backoff: bool = False) -> None:
            replay_options.append(ignore_backoff)
            for queued in pending_writes.list_pending_writes():
                if queued.get("replay_scope") == self._replay_scope:
                    replayed.append(str(queued["id"]))
                    pending_writes.delete_pending_write(str(queued["id"]))

    monkeypatch.setattr(pending, "SibylClient", FakeClient)
    monkeypatch.setattr(
        "sibyl_cli.config_store.resolve_context_name",
        lambda: "local",
    )

    result = CliRunner().invoke(pending.app, ["adopt", "--yes"])

    assert result.exit_code == 0
    assert "bliss@example.test" in result.stdout
    assert "silkcircuit" in result.stdout
    assert replayed == [item["id"]]
    assert replay_options == [True]
    assert pending_writes.list_pending_writes() == []


def test_pending_writes_claim_fails_when_replay_lock_is_busy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    item = pending_writes.create_pending_write(
        method="POST",
        path="/memory/raw",
        base_url="http://testserver/api",
        json_payload={"title": "Legacy"},
        params=None,
    )

    class FakeClient:
        def __init__(self, *, context_name: str | None = None) -> None:
            self.context_name = context_name
            self.base_url = "http://testserver/api"
            self._replay_scope = TEST_REPLAY_SCOPE
            self._owner_identity = TEST_IDENTITY

        async def _ensure_pending_identity(self) -> dict[str, Any]:
            return TEST_IDENTITY

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            assert path == "/auth/me"
            return {
                "user": {"email": "bliss@example.test"},
                "organization": {"slug": "silkcircuit"},
            }

        async def _maybe_replay_pending_writes(self, *, ignore_backoff: bool = False) -> None:
            raise AssertionError("claim replay ran without the replay lock")

    monkeypatch.setattr(pending, "SibylClient", FakeClient)
    monkeypatch.setattr(pending, "pending_replay_lock", lambda: nullcontext(False))
    monkeypatch.setattr("sibyl_cli.config_store.resolve_context_name", lambda: "local")

    result = CliRunner().invoke(pending.app, ["adopt", "--yes"])

    assert result.exit_code == 1
    assert "claim did not run" in result.output
    assert pending_writes.read_pending_write(str(item["id"]))["replay_scope"] is None


@pytest.mark.parametrize(
    "claim_error",
    [
        FileNotFoundError("Pending write disappeared"),
        ValueError("Pending write already belongs to another credential"),
    ],
)
def test_pending_writes_claim_reports_a_concurrent_queue_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    claim_error: Exception,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    item = pending_writes.create_pending_write(
        method="POST",
        path="/memory/raw",
        base_url="http://testserver/api",
        json_payload={"title": "Legacy"},
        params=None,
    )

    class FakeClient:
        def __init__(self, *, context_name: str | None = None) -> None:
            self.context_name = context_name
            self.base_url = "http://testserver/api"
            self._replay_scope = TEST_REPLAY_SCOPE
            self._owner_identity = TEST_IDENTITY

        async def _ensure_pending_identity(self) -> dict[str, Any]:
            return TEST_IDENTITY

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            assert path == "/auth/me"
            return {
                "user": {"email": "bliss@example.test"},
                "organization": {"slug": "silkcircuit"},
            }

        async def _maybe_replay_pending_writes(self, *, ignore_backoff: bool = False) -> None:
            raise AssertionError("an unclaimed write reached replay")

    def fail_claim(_write_id: str, _replay_scope: str, **kwargs: Any) -> dict[str, Any]:
        raise claim_error

    monkeypatch.setattr(pending, "SibylClient", FakeClient)
    monkeypatch.setattr(pending, "claim_pending_write_replay_scope", fail_claim)
    monkeypatch.setattr("sibyl_cli.config_store.resolve_context_name", lambda: "local")

    result = CliRunner().invoke(pending.app, ["adopt", "--yes"])

    assert result.exit_code == 1
    assert "Could not claim" in result.output
    assert "Traceback" not in result.output
    assert pending_writes.resolve_pending_write_path(str(item["id"])).exists()


def test_pending_writes_retry_refuses_an_unclaimed_legacy_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    pending_writes.create_pending_write(
        method="POST",
        path="/memory/raw",
        base_url="http://testserver/api",
        json_payload={"title": "Legacy"},
        params=None,
    )

    class FakeClient:
        _replay_scope = TEST_REPLAY_SCOPE
        _owner_identity = TEST_IDENTITY

        def __init__(self, *, base_url: str, context_name: str | None = None) -> None:
            self.base_url = base_url
            self.context_name = context_name

        async def _ensure_pending_identity(self) -> dict[str, Any]:
            return TEST_IDENTITY

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def _request(self, *_args: object, **_kwargs: object) -> dict[str, Any]:
            raise AssertionError("unclaimed write reached the server")

    monkeypatch.setattr(pending, "SibylClient", FakeClient)

    result = CliRunner().invoke(pending.app, ["retry"])

    assert result.exit_code == 1
    assert "no verified matching owner is signed in" in result.output
    assert pending_writes.pending_write_count() == 1


def test_pending_writes_retry_replays_and_deletes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    item = _create_pending()
    calls: list[dict[str, Any]] = []

    class FakeClient:
        def __init__(self, *, base_url: str, context_name: str | None = None) -> None:
            self.base_url = base_url
            self.context_name = context_name
            self._replay_scope = TEST_REPLAY_SCOPE
            self._owner_identity = TEST_IDENTITY

        async def _ensure_pending_identity(self) -> dict[str, Any]:
            return TEST_IDENTITY

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            calls.append({"method": method, "path": path, **kwargs})
            pending_writes.delete_pending_write(str(kwargs["_pending_write_id"]))
            return {"ok": True}

    monkeypatch.setattr(pending, "SibylClient", FakeClient)

    result = CliRunner().invoke(pending.app, ["retry", item["id"][:8]])

    assert result.exit_code == 0
    assert calls[0]["method"] == "POST"
    assert calls[0]["path"] == "/memory/raw"
    assert calls[0]["_buffer_pending"] is False
    assert calls[0]["_idempotency_key"] == item["idempotency_key"]
    assert pending_writes.list_pending_writes() == []
    assert pending_writes.read_pending_metrics()["replayed"] == 1


def test_a_write_saved_without_its_receipt_names_the_command_that_clears_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)

    def saves_without_receipt(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/replay-identity":
            return httpx.Response(200, json=TEST_IDENTITY)
        return httpx.Response(
            409,
            json={
                "error": "idempotency_reconciliation_required",
                "message": "This was saved, but its receipt was not.",
            },
        )

    def connect(**_options: object) -> SibylClient:
        client = SibylClient(base_url="http://testserver/api", auth_token="synthetic")
        client._client = httpx.AsyncClient(
            base_url=client.base_url,
            transport=httpx.MockTransport(saves_without_receipt),
            headers=client._default_headers(),
        )
        return client

    monkeypatch.setattr("sibyl_cli.memory.get_client", connect)
    monkeypatch.setattr(pending, "SibylClient", connect)

    first = CliRunner().invoke(cli_app, ["reflect", "notes", "--persist", "--project", "project_1"])
    (parked,) = pending_writes.list_pending_writes()
    again = CliRunner().invoke(pending.app, ["retry", parked["id"]])

    for result in (first, again):
        output = " ".join(result.output.split())
        assert result.exit_code == 1
        assert "This was saved, but its receipt was not." in output
        assert output.count(f"sibyl pending-writes discard {parked['id']}") == 1


def test_pending_writes_retry_replays_writes_and_drops_queued_reads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    read_like = _create_pending("/search/explore")
    durable = _create_pending("/memory/raw")
    calls: list[str] = []

    class FakeClient:
        def __init__(self, *, base_url: str, context_name: str | None = None) -> None:
            self.base_url = base_url
            self.context_name = context_name
            self._replay_scope = TEST_REPLAY_SCOPE
            self._owner_identity = TEST_IDENTITY

        async def _ensure_pending_identity(self) -> dict[str, Any]:
            return TEST_IDENTITY

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            calls.append(path)
            pending_writes.delete_pending_write(str(kwargs["_pending_write_id"]))
            return {"ok": True}

    monkeypatch.setattr(pending, "SibylClient", FakeClient)

    result = CliRunner().invoke(pending.app, ["retry"])

    assert result.exit_code == 0
    assert calls == ["/memory/raw"]
    assert pending_writes.list_pending_writes() == []
    assert read_like["id"] != durable["id"]


def test_pending_writes_retry_reuses_client_per_base_url(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    _create_pending("/memory/raw")
    _create_pending("/tasks")
    instances: list[FakeClient] = []
    calls: list[str] = []

    class FakeClient:
        def __init__(self, *, base_url: str, context_name: str | None = None) -> None:
            self.base_url = base_url
            self.context_name = context_name
            self._replay_scope = TEST_REPLAY_SCOPE
            self._owner_identity = TEST_IDENTITY
            instances.append(self)

        async def _ensure_pending_identity(self) -> dict[str, Any]:
            return TEST_IDENTITY

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            calls.append(path)
            pending_writes.delete_pending_write(str(kwargs["_pending_write_id"]))
            return {"ok": True}

    monkeypatch.setattr(pending, "SibylClient", FakeClient)

    result = CliRunner().invoke(pending.app, ["retry"])

    assert result.exit_code == 0
    assert len(instances) == 1
    assert sorted(calls) == ["/memory/raw", "/tasks"]


def test_pending_writes_retry_retains_writes_after_auth_refresh_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    _create_pending("/memory/raw")
    _create_pending("/tasks")
    calls: list[str] = []

    class FakeClient:
        def __init__(self, *, base_url: str, context_name: str | None = None) -> None:
            self.base_url = base_url
            self.context_name = context_name
            self._replay_scope = TEST_REPLAY_SCOPE
            self._owner_identity = TEST_IDENTITY

        async def _ensure_pending_identity(self) -> dict[str, Any]:
            return TEST_IDENTITY

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            calls.append(path)
            raise SibylClientError(
                "refresh failed",
                status_code=429,
                detail="rate limited",
                error_code="token_refresh_failed",
            )

    monkeypatch.setattr(pending, "SibylClient", FakeClient)

    result = CliRunner().invoke(pending.app, ["retry"])

    assert result.exit_code == 1
    assert sorted(calls) == ["/memory/raw", "/tasks"]
    assert len(pending_writes.list_pending_writes()) == 2
    assert "2 unresolved; payloads remain local" in result.stdout


def test_pending_writes_retry_failure_summary_names_both_classes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    _create_pending("/memory/raw")
    _create_pending("/tasks")

    class FakeClient:
        def __init__(self, *, base_url: str, context_name: str | None = None) -> None:
            self.base_url = base_url
            self.context_name = context_name
            self._replay_scope = TEST_REPLAY_SCOPE
            self._owner_identity = TEST_IDENTITY

        async def _ensure_pending_identity(self) -> dict[str, Any]:
            return TEST_IDENTITY

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            if path == "/tasks":
                raise SibylClientError(
                    "conflict",
                    status_code=409,
                    detail="An identical idempotent request is still in progress.",
                )
            pending_writes.delete_pending_write(str(kwargs["_pending_write_id"]))
            return {"ok": True}

    monkeypatch.setattr(pending, "SibylClient", FakeClient)

    result = CliRunner().invoke(pending.app, ["retry"])

    assert result.exit_code == 1
    remaining = pending_writes.list_pending_writes()
    assert len(remaining) == 1
    assert remaining[0]["path"] == "/tasks"
    assert "1 replayed, 1 unresolved" in result.stdout
    assert "safe to flush again" not in result.stdout
    assert "payloads remain local" in result.stdout


def test_pending_writes_discard_exits_nonzero_when_an_id_matches_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A named id that matched nothing is a refusal, and the write is still queued."""
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    _create_pending()

    result = CliRunner().invoke(pending.app, ["discard", "deadbeef"])

    assert result.exit_code == 1
    assert len(pending_writes.list_pending_writes()) == 1


def test_pending_writes_discard_exits_zero_when_it_removes_what_was_named(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    item = _create_pending()

    result = CliRunner().invoke(pending.app, ["discard", str(item["id"])])

    assert result.exit_code == 0
    assert pending_writes.list_pending_writes() == []


def test_pending_writes_discard_counts_a_repeated_id_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The same id twice discards once; the second pass is not a miss."""
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    item = _create_pending()
    write_id = str(item["id"])

    result = CliRunner().invoke(pending.app, ["discard", write_id, write_id])

    assert result.exit_code == 0
    assert pending_writes.list_pending_writes() == []


def test_pending_writes_discard_reports_what_it_removed_on_a_partial_match(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    item = _create_pending()

    result = CliRunner().invoke(pending.app, ["discard", str(item["id"]), "deadbeef"])

    assert result.exit_code == 1
    assert "Discarded 1 pending write" in result.output
    assert "No pending write matched 1" in result.output


def _mock_authenticated_client(monkeypatch: pytest.MonkeyPatch, calls: list[httpx.Request]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/api/auth/replay-identity":
            return httpx.Response(200, json=TEST_IDENTITY)
        if request.url.path == "/api/auth/me":
            return httpx.Response(
                200,
                json={
                    "user": {"email": "bliss@example.test"},
                    "organization": {"slug": "silkcircuit"},
                },
            )
        return httpx.Response(200, json={"mutation_receipt": {"applied": True}})

    def factory(**kwargs: Any) -> SibylClient:
        kwargs.pop("context_name", None)
        client = SibylClient(
            base_url=kwargs.get("base_url", "http://testserver/api"), auth_token="synthetic"
        )
        client._client = httpx.AsyncClient(
            base_url=client.base_url,
            transport=httpx.MockTransport(handler),
            headers=client._default_headers(),
        )
        return client

    monkeypatch.setattr(pending, "SibylClient", factory)
    monkeypatch.setattr("sibyl_cli.config_store.resolve_context_name", lambda: None)


def test_unverified_adoption_requires_explicit_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    item = _create_pending()
    result = CliRunner().invoke(pending.app, ["adopt", "--unverified", "--yes"])
    assert result.exit_code == 1
    assert "explicit write IDs" in result.output
    assert pending_writes.read_pending_write(item["id"])["replay_scope"] == TEST_REPLAY_SCOPE


def test_explicit_unverified_adoption_preserves_key_and_replays_only_selected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    selected = _create_pending()
    untouched = _create_pending()
    calls: list[httpx.Request] = []
    _mock_authenticated_client(monkeypatch, calls)
    result = CliRunner().invoke(pending.app, ["adopt", selected["id"], "--unverified", "--yes"])
    assert result.exit_code == 0, result.stdout
    assert "Original ownership cannot be verified" in result.stdout
    mutations = [request for request in calls if request.method == "POST"]
    assert len(mutations) == 1
    assert mutations[0].headers["Idempotency-Key"] == selected["idempotency_key"]
    assert [item["id"] for item in pending_writes.list_pending_writes()] == [untouched["id"]]


def test_unverified_adoption_never_reassigns_verified_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    foreign = {**TEST_IDENTITY, "user_id": "44444444-4444-4444-4444-444444444444"}
    item = pending_writes.create_pending_write(
        method="POST",
        path="/memory/raw",
        base_url="http://testserver/api",
        json_payload={"raw_content": "keep"},
        params=None,
        replay_identity=foreign,
    )
    calls: list[httpx.Request] = []
    _mock_authenticated_client(monkeypatch, calls)
    CliRunner().invoke(pending.app, ["adopt", item["id"], "--unverified", "--yes"])
    assert not calls
    assert pending_writes.read_pending_write(item["id"])["replay_identity"] == foreign


def test_retry_reenables_attention_and_preserves_original_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    item = pending_writes.create_pending_write(
        method="POST",
        path="/memory/raw",
        base_url="http://testserver/api",
        json_payload={"raw_content": "keep"},
        params=None,
        replay_identity=TEST_IDENTITY,
    )
    pending_writes.record_pending_failure(item["id"], category="conflict", status_code=409)
    calls: list[httpx.Request] = []
    _mock_authenticated_client(monkeypatch, calls)
    result = CliRunner().invoke(pending.app, ["retry", item["id"]])
    assert result.exit_code == 0, result.stdout
    mutations = [request for request in calls if request.method == "POST"]
    assert len(mutations) == 1
    assert mutations[0].headers["Idempotency-Key"] == item["idempotency_key"]
    assert pending_writes.list_pending_writes() == []


def test_selected_retry_cannot_bypass_earlier_related_attention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    earlier = pending_writes.create_pending_write(
        method="PATCH",
        path="/tasks/123",
        base_url="http://testserver/api",
        json_payload={"name": "first"},
        params=None,
        replay_identity=TEST_IDENTITY,
    )
    later = pending_writes.create_pending_write(
        method="POST",
        path="/tasks/123/complete",
        base_url="http://testserver/api",
        json_payload={},
        params=None,
        replay_identity=TEST_IDENTITY,
    )
    pending_writes.increment_attempts(earlier["id"])
    pending_writes.record_pending_failure(earlier["id"], category="rejected", status_code=404)
    calls: list[httpx.Request] = []
    _mock_authenticated_client(monkeypatch, calls)
    result = CliRunner().invoke(pending.app, ["retry", later["id"]])
    assert result.exit_code == 1, result.stdout
    assert all(request.method == "GET" for request in calls)
    assert pending_writes.read_pending_write(later["id"])["attempts"] == 0


def test_unverified_adoption_requires_server_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    item = _create_pending()
    original = pending_writes.resolve_pending_write_path(item["id"]).read_bytes()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        if request.url.path == "/api/auth/replay-identity":
            return httpx.Response(404, json={"detail": "Not found"})
        return httpx.Response(200, json={"user": {"email": "bliss@example.test"}})

    def factory(**kwargs: Any) -> SibylClient:
        client = SibylClient(base_url="http://testserver/api", auth_token="synthetic")
        client._client = httpx.AsyncClient(
            base_url=client.base_url, transport=httpx.MockTransport(handler)
        )
        return client

    monkeypatch.setattr(pending, "SibylClient", factory)
    monkeypatch.setattr("sibyl_cli.config_store.resolve_context_name", lambda: None)
    result = CliRunner().invoke(pending.app, ["adopt", item["id"], "--unverified", "--yes"])
    assert result.exit_code == 1
    assert "Upgrade the server" in result.output
    assert pending_writes.resolve_pending_write_path(item["id"]).read_bytes() == original


LOCAL_BASE_URL = "http://localhost:3334/api"
OTHER_LOCAL_BASE_URL = "http://localhost:3364/api"


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate queue, credentials, and contexts, since list now classifies."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    return tmp_path


def _signed_in() -> None:
    from sibyl_cli import auth_store

    auth_store.set_tokens(LOCAL_BASE_URL, "stored-token", "stored-refresh")
    auth_store.cache_pending_replay_identity(LOCAL_BASE_URL, "stored-token", TEST_IDENTITY)


def _queued(
    *,
    base_url: str = LOCAL_BASE_URL,
    path: str = "/memory/raw",
    identity: dict[str, Any] | None = None,
    scope: str | None = None,
) -> dict[str, Any]:
    return pending_writes.create_pending_write(
        method="POST",
        path=path,
        base_url=base_url,
        json_payload={"title": "Queued"},
        params=None,
        replay_identity=identity,
        replay_scope=scope,
    )


def test_pending_writes_list_shows_the_class_and_the_servers_refusal(
    isolated_home: Path,
) -> None:
    _signed_in()
    rejected = _queued(identity=TEST_IDENTITY, path="/entities")
    pending_writes.increment_attempts(str(rejected["id"]))
    pending_writes.record_pending_failure(
        str(rejected["id"]),
        category="rejected",
        status_code=422,
        error_code="validation_error",
        message="name must have at most 200 characters",
    )
    _queued(base_url=OTHER_LOCAL_BASE_URL)

    result = CliRunner().invoke(pending.app, ["list"])

    assert result.exit_code == 0
    flattened = " ".join(result.stdout.split())
    assert "needs_attention" in flattened
    assert "422 validation_error" in flattened
    assert "name must have at most 200 characters" in flattened
    assert "foreign_server" in flattened
    assert "need a decision" in flattened


def test_pending_writes_list_prints_the_whole_id(isolated_home: Path) -> None:
    """A cropped ID gets completed by guesswork, and the guess buffers a bad write."""
    item = _queued(base_url=OTHER_LOCAL_BASE_URL)

    result = CliRunner().invoke(pending.app, ["list"])

    assert result.exit_code == 0
    assert str(item["id"]) in "".join(result.stdout.split())


def test_pending_writes_discard_foreign_removes_only_other_servers(
    isolated_home: Path,
) -> None:
    _signed_in()
    mine = _queued(identity=TEST_IDENTITY)
    theirs = _queued(base_url=OTHER_LOCAL_BASE_URL)

    result = CliRunner().invoke(pending.app, ["discard", "--foreign"])

    assert result.exit_code == 0
    assert [item["id"] for item in pending_writes.list_pending_writes()] == [mine["id"]]
    assert theirs["id"] != mine["id"]


def test_pending_writes_discard_rejected_removes_only_client_refusals(
    isolated_home: Path,
) -> None:
    _signed_in()
    rejected = _queued(identity=TEST_IDENTITY, path="/tasks")
    pending_writes.increment_attempts(str(rejected["id"]))
    pending_writes.record_pending_failure(
        str(rejected["id"]),
        category="rejected",
        status_code=422,
        error_code="validation_error",
        message="priority urgent is not supported",
    )
    transient = _queued(identity=TEST_IDENTITY)
    pending_writes.record_pending_failure(str(transient["id"]), category="server", status_code=503)

    result = CliRunner().invoke(pending.app, ["discard", "--rejected"])

    assert result.exit_code == 0
    assert [item["id"] for item in pending_writes.list_pending_writes()] == [transient["id"]]


def test_pending_writes_discard_refuses_two_selectors(isolated_home: Path) -> None:
    _queued(base_url=OTHER_LOCAL_BASE_URL)

    result = CliRunner().invoke(pending.app, ["discard", "--foreign", "--rejected"])

    assert result.exit_code == 1
    assert len(pending_writes.list_pending_writes()) == 1


def test_pending_writes_discard_refuses_ids_alongside_a_selector(
    isolated_home: Path,
) -> None:
    item = _queued(base_url=OTHER_LOCAL_BASE_URL)

    result = CliRunner().invoke(pending.app, ["discard", "--foreign", str(item["id"])])

    assert result.exit_code == 1
    assert len(pending_writes.list_pending_writes()) == 1


def test_pending_writes_discard_selectors_never_touch_a_healthy_queue(
    isolated_home: Path,
) -> None:
    _signed_in()
    _queued(identity=TEST_IDENTITY)

    for flag in ("--foreign", "--rejected"):
        result = CliRunner().invoke(pending.app, ["discard", flag])
        assert result.exit_code == 0
        assert "No pending writes matched" in result.stdout
    assert len(pending_writes.list_pending_writes()) == 1


def test_adopt_is_the_same_verb_and_says_what_it_will_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pending_writes.Path, "home", lambda: tmp_path)
    pending_writes.create_pending_write(
        method="POST",
        path="/memory/raw",
        base_url="http://testserver/api",
        json_payload={"title": "Legacy"},
        params=None,
    )
    pending_writes.create_pending_write(
        method="PATCH",
        path="/tasks/123",
        base_url="http://testserver/api",
        json_payload={"title": "Legacy task"},
        params=None,
    )

    class FakeClient:
        def __init__(self, *, context_name: str | None = None) -> None:
            self.base_url = "http://testserver/api"
            self._replay_scope = TEST_REPLAY_SCOPE
            self._owner_identity = TEST_IDENTITY

        async def _ensure_pending_identity(self) -> dict[str, Any]:
            return TEST_IDENTITY

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

        async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            return {
                "user": {"email": "bliss@example.test"},
                "organization": {"slug": "silkcircuit"},
            }

        async def _maybe_replay_pending_writes(self, *, ignore_backoff: bool = False) -> None:
            for queued in pending_writes.list_pending_writes():
                pending_writes.delete_pending_write(str(queued["id"]))

    monkeypatch.setattr(pending, "SibylClient", FakeClient)
    monkeypatch.setattr("sibyl_cli.config_store.resolve_context_name", lambda: "local")

    result = CliRunner().invoke(pending.app, ["adopt", "--yes"])

    assert result.exit_code == 0
    flattened = " ".join(result.stdout.split())
    assert (
        "Will replay 2 legacy writes to http://testserver/api as bliss@example.test "
        "in silkcircuit: POST /memory/raw, PATCH /tasks/123." in flattened
    )
    assert pending_writes.list_pending_writes() == []


def _write_contexts(home: Path, active: str = "local") -> None:
    """Two contexts on different ports, so foreign really means foreign."""
    (home / ".sibyl").mkdir(parents=True, exist_ok=True)
    (home / ".sibyl" / "config.toml").write_text(
        "\n".join(
            [
                f'active_context = "{active}"',
                "",
                "[contexts.local]",
                'name = "local"',
                'server_url = "http://localhost:3334"',
                "",
                "[contexts.remote]",
                'name = "remote"',
                'server_url = "http://localhost:3364"',
                "",
            ]
        ),
        encoding="utf-8",
    )


def test_the_selected_context_decides_which_writes_are_foreign(
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Triage has to agree with the client about the current server.

    Resolving the active context instead of the effective one made the write
    for the server the operator selected the one that looked foreign, and
    `discard --foreign` then deleted exactly the wrong payload.
    """
    from sibyl_cli.pending_identity import current_pending_owner

    _write_contexts(isolated_home)
    monkeypatch.setenv("SIBYL_CONTEXT", "remote")

    base_url, _scope, _identity = current_pending_owner()

    assert base_url == OTHER_LOCAL_BASE_URL


def test_discard_foreign_keeps_the_writes_for_the_selected_context(
    isolated_home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_contexts(isolated_home)
    monkeypatch.setenv("SIBYL_CONTEXT", "remote")
    for_remote = _queued(base_url=OTHER_LOCAL_BASE_URL)
    for_local = _queued(base_url=LOCAL_BASE_URL)

    result = CliRunner().invoke(pending.app, ["discard", "--foreign"])

    assert result.exit_code == 0
    assert [item["id"] for item in pending_writes.list_pending_writes()] == [for_remote["id"]]
    assert for_local["id"] != for_remote["id"]
    assert OTHER_LOCAL_BASE_URL in " ".join(result.stdout.split())


def test_discard_rejected_reaches_a_refusal_whose_owner_rotated_away(
    isolated_home: Path,
) -> None:
    """A rejected payload is a payload problem, whoever owns the entry."""
    _signed_in()
    stranger = {**TEST_IDENTITY, "user_id": "44444444-4444-4444-4444-444444444444"}
    orphaned = _queued(identity=stranger, path="/tasks")
    pending_writes.increment_attempts(str(orphaned["id"]))
    pending_writes.record_pending_failure(
        str(orphaned["id"]),
        category="rejected",
        status_code=422,
        error_code="validation_error",
        message="priority urgent is not supported",
    )
    keep = _queued(identity=stranger)

    result = CliRunner().invoke(pending.app, ["discard", "--rejected"])

    assert result.exit_code == 0
    assert [item["id"] for item in pending_writes.list_pending_writes()] == [keep["id"]]


def test_discard_rejected_leaves_another_servers_refusal_alone(
    isolated_home: Path,
) -> None:
    _signed_in()
    elsewhere = _queued(base_url=OTHER_LOCAL_BASE_URL, path="/tasks")
    pending_writes.increment_attempts(str(elsewhere["id"]))
    pending_writes.record_pending_failure(
        str(elsewhere["id"]),
        category="rejected",
        status_code=422,
        error_code="validation_error",
    )

    result = CliRunner().invoke(pending.app, ["discard", "--rejected"])

    assert result.exit_code == 0
    assert [item["id"] for item in pending_writes.list_pending_writes()] == [elsewhere["id"]]


def test_a_write_the_lineage_still_owns_is_not_labelled_ownerless(
    isolated_home: Path,
) -> None:
    """An automation token records no owner but its scope still replays."""
    from sibyl_cli.client_transport import _auth_replay_scope

    scope = _auth_replay_scope(None, "env-token")
    pending_writes.create_pending_write(
        method="POST",
        path="/memory/raw",
        base_url=LOCAL_BASE_URL,
        json_payload={"title": "Automation"},
        params=None,
        replay_scope=scope,
        ownership_reason="The credential was supplied per command.",
    )
    summary = pending._summary(
        pending_writes.list_pending_writes()[0],
        base_url=LOCAL_BASE_URL,
        replay_scope=scope,
        identity=None,
    )

    assert summary["class"] == "retrying"
    assert "supplied per command" not in pending._state_label(summary)
