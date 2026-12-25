"""`sibyl migrate to-team` must name its target org and never trust a ledger across orgs.

A real migration replayed a project into the caller's personal org because
the team context's login acted there, and the ledger, keyed only by context
and project, would then have skipped those memories when replaying into the
right org.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from typer.testing import CliRunner

from sibyl_cli import migrate
from sibyl_cli.client import SibylClientError
from sibyl_cli.main import app
from sibyl_cli.migrate_graph import SourceEntity
from sibyl_core.services.memory_expiry import capture_expiry_stamp

SOURCE_ORG = "5f0e0b8a-1c2d-4e3f-9a8b-7c6d5e4f3a2b"
PROJECT = "project_v2"
PERSONAL = {"id": "org-personal", "slug": "u-alice", "name": "Alice", "is_personal": True}
TEAM = {"id": "org-team", "slug": "acme", "name": "Acme", "is_personal": False}
ROWS = [
    {
        "uuid": f"src-{n}",
        "title": f"Memory {n}",
        "raw_content": f"content {n}",
        "memory_scope": "project",
        "scope_key": PROJECT,
        "tags": [],
        "metadata": {},
        "provenance": {},
        "source_id": None,
        "capture_surface": "cli",
        "created_at": "2026-09-01T00:00:00Z",
    }
    for n in range(3)
]


@pytest.fixture
def ledger_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "migrations"
    monkeypatch.setattr(migrate, "_LEDGER_DIR", directory)

    def _source_sql(*, statement: str, **_kwargs: Any) -> list[Any]:
        return [ROWS if "START 0" in statement else []]

    monkeypatch.setattr(migrate, "_source_sql", _source_sql)
    # The graph pass has its own tests; these cover the raw replay and the
    # org and ledger guards around it.
    monkeypatch.setattr(migrate, "_read_source_graph", lambda **_kwargs: ([], []))
    return directory


def _target(monkeypatch: pytest.MonkeyPatch, current: dict[str, Any]) -> MagicMock:
    client = MagicMock()

    async def _get(path: str) -> dict[str, Any]:
        if path == "/auth/replay-identity":
            return {
                "capabilities": ["migration_replay_policy_v1", "migration_graph_writes_v1"],
                "server_instance_id": "server-a",
                "user_id": "alice",
                "organization_id": current["id"],
            }
        return {"organization": {k: current[k] for k in ("id", "slug", "name")}}

    client.get = AsyncMock(side_effect=_get)
    client.list_orgs = AsyncMock(return_value={"orgs": [PERSONAL, TEAM]})
    client.get_entity = AsyncMock(return_value={"id": PROJECT, "name": "V2"})
    client.remember_raw_memory = AsyncMock(
        side_effect=[{"id": f"target-{n}"} for n in range(len(ROWS))]
    )
    client.memory_blame = AsyncMock(
        return_value={
            "source": {
                "id": "found",
                "principal_id": "alice",
                "organization_id": current["id"],
                "scope_key": PROJECT,
            }
        }
    )
    monkeypatch.setattr(migrate, "get_client", lambda *_a, **_k: client)
    return client


def _run(*extra: str) -> Any:
    return CliRunner().invoke(
        app,
        [
            "migrate",
            "to-team",
            "--target-context",
            "team",
            "--project",
            PROJECT,
            "--source-org",
            SOURCE_ORG,
            *extra,
        ],
    )


def _legacy_ledger(directory: Path, receipts: dict[str, str]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    route = {"source_org": SOURCE_ORG, "target_context": "team", "target_project_id": PROJECT}
    path = directory / f"{SOURCE_ORG}--team--{PROJECT}.json"
    path.write_text(json.dumps({"route": route, "receipts": receipts}), encoding="utf-8")
    return path


@pytest.mark.parametrize("extra", [(), ("--undo",)])
@pytest.mark.parametrize(
    ("refusal", "said"),
    [
        (SibylClientError("Not authenticated", status_code=401), "Authentication required"),
        (SibylClientError("Cannot connect to https://team.example.com"), "Cannot connect"),
    ],
)
def test_a_target_that_cannot_answer_is_reported_without_a_traceback(
    ledger_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    refusal: SibylClientError,
    said: str,
    extra: tuple[str, ...],
) -> None:
    client = _target(monkeypatch, TEAM)
    client.get = AsyncMock(side_effect=refusal)

    result = _run(*extra)

    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert said in result.output
    # Two servers take part, so the answer names the one that failed.
    assert "in the context team" in result.output


def test_a_personal_target_org_is_refused(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _target(monkeypatch, PERSONAL)

    result = _run()

    assert result.exit_code == 1
    assert "signed in to your personal org" in result.output
    assert "org switch <team-slug>" in result.output
    client.remember_raw_memory.assert_not_awaited()


def test_a_personal_target_is_refused_even_for_a_dry_run(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _target(monkeypatch, PERSONAL)

    result = _run("--dry-run")

    assert result.exit_code == 1
    assert "signed in to your personal org" in result.output


def test_allow_personal_org_is_an_explicit_override(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _target(monkeypatch, PERSONAL)

    result = _run("--allow-personal-org")

    assert result.exit_code == 0, result.stdout
    assert client.remember_raw_memory.await_count == len(ROWS)


def test_the_ledger_is_keyed_by_the_target_org(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _target(monkeypatch, TEAM)

    result = _run()

    assert result.exit_code == 0, result.stdout
    assert "Target org: Acme (acme)" in result.stdout
    ledger = next(path for path in ledger_dir.glob("*.json") if len(path.stem) == 64)
    data = json.loads(ledger.read_text(encoding="utf-8"))
    assert data["route"]["target_org_id"] == TEAM["id"]
    assert sorted(data["receipts"]) == [row["uuid"] for row in ROWS]


def test_receipts_for_another_org_do_not_suppress_this_org(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _target(monkeypatch, PERSONAL)
    assert _run("--allow-personal-org").exit_code == 0
    client = _target(monkeypatch, TEAM)

    result = _run()

    assert result.exit_code == 0, result.stdout
    assert client.remember_raw_memory.await_count == len(ROWS)


def test_names_with_square_brackets_print_as_written(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _target(monkeypatch, {**TEAM, "name": "Acme [/preview]"})
    client.get_entity = AsyncMock(return_value={"id": PROJECT, "name": "[bold]V2"})
    client.remember_raw_memory = AsyncMock(
        side_effect=SibylClientError("Refused: see [/docs]", status_code=422)
    )

    result = _run()

    assert result.exit_code == 1
    assert "Target org: Acme [/preview] (acme)" in result.output
    assert "Target project: [bold]V2" in result.output
    assert "Refused: see [/docs]" in result.output


def test_a_reason_with_square_brackets_does_not_break_the_exit(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _target(monkeypatch, TEAM)
    client.get = AsyncMock(side_effect=RuntimeError("cannot read [/preview]"))

    result = _run()

    assert result.exit_code == 1
    assert "✗ cannot read [/preview]" in result.output


def test_a_ledger_that_names_no_writer_is_not_read(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger_dir.mkdir(parents=True)
    route = {"source_org": SOURCE_ORG, "target_context": "team", "target_project_id": PROJECT}
    unread = ledger_dir / f"{SOURCE_ORG}--team--{PROJECT}.json"
    unread.write_text(
        json.dumps({"route": route, "receipts": {row["uuid"]: "x" for row in ROWS}}),
        encoding="utf-8",
    )
    before = unread.read_bytes()
    client = _target(monkeypatch, TEAM)

    result = _run()

    assert result.exit_code == 0, result.stdout
    assert client.remember_raw_memory.await_count == len(ROWS)
    client.memory_blame.assert_not_awaited()
    assert unread.read_bytes() == before


ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def shared_source(ledger_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A source server two people used, each with a private record in the project."""

    def private(uuid: str, owner: str) -> SourceEntity:
        return SourceEntity(
            uuid=uuid,
            entity_type="decision",
            name=uuid,
            memory_scope="private",
            attributes={"principal_id": owner},
        )

    monkeypatch.setattr(
        migrate,
        "_read_source_graph",
        lambda **_: ([private("mine", ALICE), private("bobs", BOB)], []),
    )
    monkeypatch.setattr(
        migrate, "_source_users", lambda **_: {ALICE: "alice@example.com", BOB: "bob@example.com"}
    )
    return ledger_dir


@pytest.mark.parametrize("extra", [(), ("--dry-run",), ("--share-private",)])
def test_a_source_with_several_authors_moves_nothing_until_told_who_you_are(
    shared_source: Path, monkeypatch: pytest.MonkeyPatch, extra: tuple[str, ...]
) -> None:
    client = _target(monkeypatch, TEAM)

    result = _run(*extra)

    assert result.exit_code == 1
    assert "Pass --source-user" in result.output
    assert "alice@example.com, bob@example.com" in result.output
    client.remember_raw_memory.assert_not_awaited()
    client._request.assert_not_called()


def test_sharing_private_records_shares_only_your_own(
    shared_source: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _target(monkeypatch, TEAM)
    client._request = AsyncMock(return_value={"id": "target-mine", "revision": 1})

    result = _run("--share-private", "--source-user", "alice@example.com")

    assert result.exit_code == 0, result.output
    sent = [
        call.kwargs["json"]
        for call in client._request.await_args_list
        if call.args[:2] == ("POST", "/entities")
    ]
    assert [(body["name"], body["metadata"]["memory_scope"]) for body in sent] == [
        ("mine", "project")
    ]
    assert "1 private row(s) stay here" in " ".join(result.output.split())


async def test_bound_routes_separate_actor_server_and_source() -> None:
    client = MagicMock()
    identity = {
        "capabilities": ["migration_replay_policy_v1", "migration_graph_writes_v1"],
        "server_instance_id": "server-a",
        "user_id": "alice",
        "organization_id": "team",
    }
    client.get = AsyncMock(side_effect=lambda _: dict(identity))
    base = {
        "source_org": "source",
        "target_context": "team",
        "target_org_id": "team",
        "target_project_id": "project_target",
    }
    original = await migrate._bind_route(
        client, base, source_url="ws://localhost:8000/rpc", source_project="project_a"
    )
    routes = [original]
    for key, value in (("server_instance_id", "server-b"), ("user_id", "bob")):
        previous = identity[key]
        identity[key] = value
        routes.append(
            await migrate._bind_route(
                client, base, source_url="ws://localhost:8000/rpc", source_project="project_a"
            )
        )
        identity[key] = previous
    routes.append(
        await migrate._bind_route(
            client, base, source_url="ws://localhost:8001/rpc", source_project="project_a"
        )
    )
    routes.append(
        await migrate._bind_route(
            client, base, source_url="ws://localhost:8000/rpc", source_project="project_b"
        )
    )
    assert len({migrate._ledger_path(route) for route in routes}) == 5
    identity["organization_id"] = "other"
    with pytest.raises(RuntimeError, match="write identity"):
        await migrate._bind_route(
            client, base, source_url="ws://localhost:8000/rpc", source_project="project_a"
        )


def test_raw_retry_reuses_operation_key_after_lost_acknowledgment(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _target(monkeypatch, TEAM)
    client.remember_raw_memory.side_effect = [
        SibylClientError("response lost", status_code=503),
        {"id": "target-1"},
        {"id": "target-2"},
        {"id": "target-0"},
    ]
    assert _run().exit_code == 1
    assert _run().exit_code == 0
    calls = client.remember_raw_memory.await_args_list
    assert calls[0].kwargs["_idempotency_key"] == calls[3].kwargs["_idempotency_key"]
    assert len({call.kwargs["_idempotency_key"] for call in calls}) == 3


def test_a_copy_of_the_metadata_inside_it_goes_along_as_provenance(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The team's server refuses one, and it names the project of the source."""
    copy = {"project_id": "source"}
    rows = [{**ROWS[0], "metadata": {"kept": 1, "metadata": copy}}]
    monkeypatch.setattr(migrate, "_fetch_source_page", lambda *, start, **_: rows[start:])
    client = _target(monkeypatch, TEAM)

    assert _run().exit_code == 0

    [sent] = client.remember_raw_memory.await_args_list
    assert sent.kwargs["metadata"] == {"kept": 1}
    assert sent.kwargs["provenance"]["migration"]["origin_inner_metadata"] == copy


@pytest.mark.parametrize("answer", [200, 422, 503])
def test_a_saved_write_is_built_again_only_after_the_server_refused_it(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch, answer: int
) -> None:
    """An earlier version saved the copy inside the metadata along with the rest.

    A server that stored that write already has a receipt for exactly this body.
    """
    copy = {"project_id": "source"}
    rows = [{**ROWS[0], "metadata": {"kept": 1, "metadata": copy}}]
    monkeypatch.setattr(migrate, "_fetch_source_page", lambda *, start, **_: rows[start:])
    client = _target(monkeypatch, TEAM)
    client.remember_raw_memory.side_effect = [
        SibylClientError("response lost", status_code=503),
        *([SibylClientError("not stored", status_code=answer)] if answer != 200 else []),
        {"id": "target-1"},
    ]
    assert _run().exit_code == 1

    [intents_file] = [path for path in ledger_dir.rglob("*") if "intents" in path.name]
    saved = json.loads(intents_file.read_text(encoding="utf-8"))
    [intent] = saved["intents"].values()
    intent["key"] = "saved-key"
    intent["request"]["title"] = "As it was sent"
    intent["request"]["metadata"]["metadata"] = copy
    del intent["request"]["provenance"]["migration"]["origin_inner_metadata"]
    intents_file.write_text(json.dumps(saved), encoding="utf-8")

    assert _run().exit_code == (answer == 503)
    first, *again = [call.kwargs for call in client.remember_raw_memory.await_args_list[1:]]
    assert first == {**intent["request"], "_idempotency_key": "saved-key"}
    provenance = intent["request"]["provenance"]
    migration = {**provenance["migration"], "origin_inner_metadata": copy}
    built = {**first, "metadata": {"kept": 1}, "provenance": {**provenance, "migration": migration}}
    assert again == ([built] if answer == 422 else [])
    left = json.loads(intents_file.read_text(encoding="utf-8"))["intents"]
    assert left == (saved["intents"] if answer == 503 else {})


def test_a_time_boxed_memory_keeps_its_end_and_an_ended_one_stays_behind(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    ends = capture_expiry_stamp(now + timedelta(hours=2))
    rows = [
        {**ROWS[0], "metadata": {"expires_at": ends}},
        {**ROWS[1], "metadata": {"expires_at": capture_expiry_stamp(now - timedelta(hours=2))}},
        # The server refuses an end less than a minute away.
        {**ROWS[2], "metadata": {"expires_at": capture_expiry_stamp(now + timedelta(seconds=5))}},
        {**ROWS[2], "uuid": "src-lasting"},
    ]
    monkeypatch.setattr(migrate, "_fetch_source_page", lambda *, start, **_: rows[start:])
    client = _target(monkeypatch, TEAM)

    result = _run()

    assert result.exit_code == 0, result.output
    sent = {
        call.kwargs["title"]: call.kwargs.get("expires_at")
        for call in client.remember_raw_memory.await_args_list
    }
    assert sent == {"Memory 0": ends, "Memory 2": None}
    assert "Migrated 2 raw memories" in result.output
    assert "Left 2 raw memories" in result.output


async def test_raw_client_sends_an_expiry_as_its_own_field() -> None:
    from sibyl_cli.client_memory import ClientMemoryMixin

    class Client(ClientMemoryMixin):
        _request = AsyncMock(return_value={"id": "raw"})

    await Client().remember_raw_memory(
        title="title", raw_content="body", expires_at="2099-01-01T00:00:00Z"
    )
    assert Client._request.await_args.kwargs["json"]["expires_at"] == "2099-01-01T00:00:00Z"


async def test_raw_client_forwards_migration_key_without_replacing_it() -> None:
    from sibyl_cli.client_memory import ClientMemoryMixin

    class Client(ClientMemoryMixin):
        _request = AsyncMock(return_value={"id": "raw"})

    client = Client()
    await client.remember_raw_memory(title="title", raw_content="body", _idempotency_key="stable")
    assert client._request.await_args.kwargs["_idempotency_key"] == "stable"
    assert client._request.await_args.kwargs["_buffer_pending"] is False


@pytest.mark.parametrize(
    "change",
    [
        {"review_state": "redacted"},
        {"deleted_at": "2026-01-01T00:00:00Z"},
        {"metadata": {"lifecycle_state": "archived"}},
        {"metadata": {"lifecycle_flags": ["hidden"]}},
        {"capture_surface": "reflection_candidate", "review_state": "pending"},
    ],
)
def test_raw_source_exclusions_are_not_reactivated(change: dict[str, Any]) -> None:
    assert migrate._raw_migratable(ROWS[0])
    assert not migrate._raw_migratable({**ROWS[0], **change})


def test_raw_dry_run_validates_content_before_claiming_it_can_migrate(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _target(monkeypatch, TEAM)
    monkeypatch.setattr(
        migrate,
        "_fetch_source_page",
        lambda **_: [{**ROWS[0], "raw_content": ""}] if _["start"] == 0 else [],
    )
    result = _run("--dry-run")
    assert result.exit_code == 1
    assert "empty content" in result.output
    client.remember_raw_memory.assert_not_awaited()


def test_retry_ledger_payloads_are_private_and_leave_no_temporary_files(tmp_path: Path) -> None:
    path = tmp_path / "migrations" / "ledger.json"
    migrate._save_migration_ledger(path, {"private": "body"})
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text()) == {"private": "body"}
    assert list(path.parent.iterdir()) == [path]


def test_old_server_is_refused_before_migration_writes(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _target(monkeypatch, TEAM)
    client.get = AsyncMock(
        return_value={
            "organization": TEAM,
            "organization_id": TEAM["id"],
            "server_instance_id": "old",
            "user_id": "alice",
        }
    )
    result = _run()
    assert result.exit_code == 1
    assert "upgrade the target server" in result.output
    client.remember_raw_memory.assert_not_awaited()
    assert not ledger_dir.exists()


@pytest.mark.parametrize("graph", [False, True])
def test_replay_only_server_allows_raw_but_refuses_graph_before_writes(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch, graph: bool
) -> None:
    client = _target(monkeypatch, TEAM)
    original_get = client.get.side_effect

    async def replay_only_identity(path: str) -> dict[str, Any]:
        result = await original_get(path)
        if path == "/auth/replay-identity":
            result["capabilities"] = ["migration_replay_policy_v1"]
        return result

    client.get.side_effect = replay_only_identity
    result = _run("--graph" if graph else "--no-graph")
    if graph:
        assert result.exit_code == 1
        assert "upgrade the target server before migrating graph data" in result.output
        client.remember_raw_memory.assert_not_awaited()
        client.post.assert_not_called()
        assert not ledger_dir.exists()
    else:
        assert result.exit_code == 0, result.output
        assert client.remember_raw_memory.await_count == len(ROWS)


class _Captures:
    """Raw captures on a team server; corrections address them by bare id and revision."""

    def __init__(self, revisions: dict[str, int]) -> None:
        self.revisions = dict(revisions)
        self.sent: list[tuple[str, bool]] = []
        self.partial: set[str] = set()

    @property
    def ids(self) -> set[str]:
        return set(self.revisions)

    async def correct_memory(
        self,
        source_id: str,
        *,
        action: str,
        reason: str,
        expected_revision: int | None = None,
        preview: bool = False,
    ) -> dict[str, Any]:
        assert action == "delete"
        self.sent.append((source_id, preview))
        if source_id not in self.revisions:
            raise SibylClientError("API error: not_found: memory_source_not_found", status_code=404)
        if expected_revision != self.revisions[source_id]:
            raise SibylClientError("API error: revision_conflict", status_code=409)
        if not preview:
            del self.revisions[source_id]
        impact = {"partially_applied": True} if source_id in self.partial else {}
        return {"allowed": True, "applied": not preview, "recall_impact": impact}


async def _raw_undo(
    target: _Captures,
    ledger: dict[str, str],
    revisions: dict[str, int],
    path: Path,
    *,
    dry_run: bool = False,
) -> list[str]:
    return await migrate._undo_raw(
        target,
        ledger_file=path,
        route={"r": "1"},
        ledger=ledger,
        revisions=revisions,
        dry_run=dry_run,
    )


async def test_raw_undo_deletes_each_replayed_capture_by_its_bare_id(tmp_path: Path) -> None:
    target = _Captures({"cap-1": 1, "cap-2": 1})
    ledger = {"src-1": "cap-1", "src-2": "cap-2"}
    path = tmp_path / "raw.json"

    failures = await _raw_undo(target, ledger, {"src-1": 1, "src-2": 1}, path)

    assert failures == [] and target.ids == set() and ledger == {}
    assert {source_id for source_id, _ in target.sent} == {"cap-1", "cap-2"}
    assert json.loads(path.read_text())["receipts"] == {}


async def test_raw_undo_says_when_entries_of_a_deleted_capture_may_remain(tmp_path: Path) -> None:
    target = _Captures({"cap-1": 1, "cap-2": 1})
    target.partial = {"cap-2"}
    ledger = {"src-1": "cap-1", "src-2": "cap-2"}

    failures = await _raw_undo(target, ledger, {"src-1": 1, "src-2": 1}, tmp_path / "raw.json")

    assert target.ids == set() and ledger == {}
    [failure] = failures
    assert "raw src-2" in failure and "may still be readable" in failure


async def test_raw_undo_dry_run_previews_without_deleting(tmp_path: Path) -> None:
    target = _Captures({"cap-1": 1, "cap-2": 1})
    ledger = {"src-1": "cap-1", "src-2": "cap-2"}
    path = tmp_path / "raw.json"

    failures = await _raw_undo(target, ledger, {"src-1": 1, "src-2": 1}, path, dry_run=True)

    assert failures == [] and target.ids == {"cap-1", "cap-2"}
    assert ledger == {"src-1": "cap-1", "src-2": "cap-2"}
    assert all(preview for _, preview in target.sent) and not path.exists()


async def test_raw_undo_reports_captures_already_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(migrate, "warn", warnings.append)
    target = _Captures({"cap-1": 1})
    ledger = {"src-1": "cap-1", "src-2": "cap-2"}

    failures = await _raw_undo(target, ledger, {"src-1": 1, "src-2": 1}, tmp_path / "raw.json")

    assert failures == [] and target.ids == set() and ledger == {}
    assert warnings == ["1 raw memories in the ledger were already gone from the team server"]


async def test_raw_undo_keeps_captures_it_did_not_create_or_that_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    warnings: list[str] = []
    monkeypatch.setattr(migrate, "warn", warnings.append)
    # cap-edited was corrected after the migration; cap-adopted landed on an
    # existing capture; cap-unrecorded came from a run that kept no revisions.
    target = _Captures({"cap-edited": 2, "cap-adopted": 3, "cap-unrecorded": 1, "cap-fresh": 1})
    ledger = {
        "src-edited": "cap-edited",
        "src-adopted": "cap-adopted",
        "src-unrecorded": "cap-unrecorded",
        "src-fresh": "cap-fresh",
    }
    revisions = {"src-edited": 1, "src-adopted": 3, "src-fresh": 1}

    failures = await _raw_undo(target, ledger, revisions, tmp_path / "raw.json")

    assert failures == []
    assert target.ids == {"cap-edited", "cap-adopted", "cap-unrecorded"}
    assert set(ledger) == {"src-edited", "src-adopted", "src-unrecorded"}
    assert warnings[0] == "Kept 3 raw memories:"


async def test_undo_refuses_a_server_without_guarded_deletes() -> None:
    client = MagicMock()
    identity = {
        "capabilities": ["migration_replay_policy_v1", "migration_graph_writes_v1"],
        "server_instance_id": "server-a",
        "user_id": "alice",
        "organization_id": "team",
    }
    client.get = AsyncMock(side_effect=lambda _: dict(identity))
    base = {
        "source_org": "source",
        "target_context": "team",
        "target_org_id": "team",
        "target_project_id": "project_target",
    }
    bind = {"source_url": "ws://localhost:8000/rpc", "source_project": "project_a"}

    with pytest.raises(RuntimeError, match="before undoing a migration"):
        await migrate._bind_route(client, base, require_undo=True, **bind)

    identity["capabilities"].append("migration_guarded_delete_v1")
    # The undo binds the same route the migration wrote its ledgers under.
    assert await migrate._bind_route(
        client, base, require_undo=True, **bind
    ) == await migrate._bind_route(client, base, **bind)


def _local_env(monkeypatch: pytest.MonkeyPatch, folder: str = "local") -> list[tuple[str, str]]:
    deployment = Path.home() / ".sibyl" / folder
    deployment.mkdir(parents=True)
    (deployment / ".env").write_text(
        "# SurrealDB\nSIBYL_SURREAL_USERNAME=root\nSIBYL_SURREAL_PASSWORD=generated-pw\n"
    )
    tried: list[tuple[str, str]] = []
    monkeypatch.setattr(migrate.httpx, "post", MagicMock(side_effect=AssertionError("no probe")))
    return tried


def _server_accepting(monkeypatch: pytest.MonkeyPatch, tried: list, accepted: tuple) -> None:
    def post(url: str, *, auth: tuple[str, str], **_kwargs: Any) -> Any:
        assert url == "http://localhost:8000/sql"
        tried.append(auth)
        if auth != accepted:
            return MagicMock(status_code=401)
        response = MagicMock(status_code=200)
        response.json.return_value = [{"status": "OK", "result": True}]
        return response

    monkeypatch.setattr(migrate.httpx, "post", post)


@pytest.mark.parametrize("folder", ["docker", "local"])
def test_a_server_on_this_machine_is_read_with_its_generated_login(
    monkeypatch: pytest.MonkeyPatch, folder: str
) -> None:
    tried = _local_env(monkeypatch, folder)
    _server_accepting(monkeypatch, tried, ("root", "generated-pw"))

    resolved = migrate._resolve_source_credentials("ws://localhost:8000/rpc", None, None)

    assert resolved == ("root", "generated-pw") and tried == [("root", "generated-pw")]


def test_a_dev_server_beside_an_old_local_install_still_takes_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tried = _local_env(monkeypatch)
    _server_accepting(monkeypatch, tried, ("root", "root"))

    resolved = migrate._resolve_source_credentials("ws://localhost:8000/rpc", None, None)

    assert resolved == ("root", "root")
    assert tried == [("root", "generated-pw"), ("root", "root")]


@pytest.mark.parametrize(
    ("url", "user", "password"),
    [
        ("ws://localhost:8000/rpc", "admin", None),
        ("ws://localhost:8000/rpc", None, "secret"),
        ("ws://admin:secret@localhost:8000/rpc", None, None),
        ("wss://db.example.com/rpc", None, None),
        # Another loopback port can be a tunnel to some other machine.
        ("ws://localhost:9000/rpc", None, None),
        ("ws://127.0.0.1:8601/rpc", None, None),
    ],
)
def test_given_or_remote_sources_never_receive_the_local_login(
    monkeypatch: pytest.MonkeyPatch, url: str, user: Any, password: Any
) -> None:
    _local_env(monkeypatch)

    assert migrate._resolve_source_credentials(url, user, password) == (user, password)


def test_without_a_local_install_the_defaults_stand(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(migrate.httpx, "post", MagicMock(side_effect=AssertionError("no probe")))

    assert migrate._resolve_source_credentials("ws://localhost:8000/rpc", None, None) == (
        None,
        None,
    )


def test_an_undo_moves_the_route_to_fresh_operation_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(migrate, "_LEDGER_DIR", tmp_path)
    route = {
        "source_org": "s",
        "target_org_id": "t",
        "target_user_id": "u",
        "target_project_id": "p",
    }
    other = {**route, "target_project_id": "q"}
    before = migrate._key_namespace(route)
    # A route that was never undone keeps the keys earlier runs used.
    assert before == migrate._route_fingerprint(route)

    migrate._advance_epoch(route)
    after = migrate._key_namespace(route)
    migrate._advance_epoch(route)

    assert after != before
    assert migrate._key_namespace(route) not in {before, after}
    assert migrate._key_namespace(other) == migrate._route_fingerprint(other)


def test_a_server_that_answers_without_running_the_probe_is_not_a_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _local_env(monkeypatch)
    response = MagicMock(status_code=200)
    response.json.return_value = [{"status": "ERR", "result": "IAM error"}]
    monkeypatch.setattr(migrate.httpx, "post", MagicMock(return_value=response))

    assert migrate._resolve_source_credentials("ws://localhost:8000/rpc", None, None) == (
        None,
        None,
    )


async def test_raw_undo_first_resolves_a_write_whose_answer_was_lost(tmp_path: Path) -> None:
    target = _Captures({"cap-1": 1})
    sent: list[str] = []

    async def remember_raw_memory(*, _idempotency_key: str, **request: Any) -> dict[str, Any]:
        sent.append(_idempotency_key)
        target.revisions["cap-lost"] = 1  # the original write had landed
        return {"id": "cap-lost", "revision": 1}

    target.remember_raw_memory = remember_raw_memory  # type: ignore[attr-defined]
    ledger = {"src-1": "cap-1"}
    intents = {"src-lost": {"key": "original-key", "request": {"title": "t", "raw_content": "c"}}}

    failures = await migrate._undo_raw(
        target,
        ledger_file=tmp_path / "raw.json",
        route={"r": "1"},
        ledger=ledger,
        revisions={"src-1": 1},
        dry_run=False,
        intents=intents,
    )

    assert failures == [] and sent == ["original-key"]
    assert target.ids == set() and ledger == {} and intents == {}


@pytest.mark.parametrize("landed", [True, False])
async def test_raw_undo_asks_again_when_a_server_refuses_the_body_of_a_saved_write(
    tmp_path: Path, landed: bool
) -> None:
    """The refusal is about the copy in the metadata, not about whether it landed."""
    target = _Captures({})

    async def remember_raw_memory(*, _idempotency_key: str, **request: Any) -> dict[str, Any]:
        if "metadata" in request["metadata"]:
            raise SibylClientError("no copy", status_code=422)
        if landed:
            raise SibylClientError("the key was used for another body", status_code=409)
        target.revisions["cap-late"] = 1
        return {"id": "cap-late", "revision": 1}

    target.remember_raw_memory = remember_raw_memory  # type: ignore[attr-defined]
    request = {"title": "t", "raw_content": "c", "metadata": {"metadata": {"project_id": "p"}}}
    intents = {"src-lost": {"key": "original-key", "request": request}}
    failures = await migrate._undo_raw(
        target,
        ledger_file=tmp_path / "raw.json",
        route={"r": "1"},
        ledger={},
        revisions={},
        dry_run=False,
        intents=intents,
    )

    assert ["could not confirm" in failure for failure in failures] == [True] * landed
    assert (target.ids, len(intents)) == (set(), landed)


async def test_an_interrupted_raw_undo_leaves_an_accurate_ledger(tmp_path: Path) -> None:
    target = _Captures({"cap-1": 1, "cap-2": 1, "cap-3": 1})
    original = target.correct_memory
    applied = 0

    async def correct_memory(source_id: str, **kwargs: Any) -> dict[str, Any]:
        nonlocal applied
        if not kwargs.get("preview"):
            applied += 1
            if applied == 2:
                raise RuntimeError("connection dropped")
        return await original(source_id, **kwargs)

    target.correct_memory = correct_memory  # type: ignore[method-assign]
    path = tmp_path / "raw.json"
    ledger = {"src-1": "cap-1", "src-2": "cap-2", "src-3": "cap-3"}

    with pytest.raises(RuntimeError):
        await migrate._undo_raw(
            target,
            ledger_file=path,
            route={"r": "1"},
            ledger=ledger,
            revisions={"src-1": 1, "src-2": 1, "src-3": 1},
            dry_run=False,
        )

    # What a later migration would trust: the deleted capture is no longer listed.
    assert target.ids == {"cap-2", "cap-3"}
    assert set(json.loads(path.read_text())["receipts"]) == {"src-2", "src-3"}


def test_a_raw_write_retried_after_an_undo_keeps_its_original_key(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _target(monkeypatch, TEAM)
    keys: list[tuple[str, str]] = []
    lost = {"done": False}

    async def remember_raw_memory(*, _idempotency_key: str, **request: Any) -> dict[str, Any]:
        origin = request["provenance"]["migration"]["origin_raw_id"]
        keys.append((origin, _idempotency_key))
        if origin == "src-0" and not lost["done"]:
            lost["done"] = True
            raise RuntimeError("lost acknowledgement")
        return {"id": f"target-{origin}", "revision": 1}

    client.remember_raw_memory = AsyncMock(side_effect=remember_raw_memory)
    first = _run("--no-graph")
    assert first.exit_code != 0
    raw_ledger = next(p for p in ledger_dir.iterdir() if p.name.count(".") == 1)
    migrate._advance_epoch(json.loads(raw_ledger.read_text())["route"])

    second = _run("--no-graph")

    assert second.exit_code == 0, second.stdout
    sent = [key for origin, key in keys if origin == "src-0"]
    assert len(sent) == 2 and sent[0] == sent[1]


def test_a_refused_undo_leaves_the_raw_memories_too(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _target(monkeypatch, TEAM)
    identity_get = client.get.side_effect

    async def get(path: str) -> dict[str, Any]:
        answer = await identity_get(path)
        if path == "/auth/replay-identity":
            answer["capabilities"] = [*answer["capabilities"], "migration_guarded_delete_v1"]
        return answer

    client.get = AsyncMock(side_effect=get)

    async def refused_graph(*_args: Any, **_kwargs: Any) -> list[str]:
        return [migrate._UNDO_REFUSED]

    raw_undo = AsyncMock(return_value=[])
    monkeypatch.setattr(migrate, "_undo_graph", refused_graph)
    monkeypatch.setattr(migrate, "_undo_raw", raw_undo)

    result = _run("--undo")

    assert result.exit_code == 1
    raw_undo.assert_not_awaited()


@pytest.mark.parametrize(
    ("status", "dropped"),
    [
        (422, True),
        (400, True),
        (404, False),
        (425, False),
        (503, False),
        (408, False),
        (429, False),
    ],
)
async def test_a_raw_write_the_server_refused_is_not_retried_forever(
    tmp_path: Path, status: int, dropped: bool
) -> None:
    target = _Captures({})

    async def remember_raw_memory(**_kwargs: Any) -> dict[str, Any]:
        raise SibylClientError("API error", status_code=status)

    target.remember_raw_memory = remember_raw_memory  # type: ignore[attr-defined]
    intents = {"src-x": {"key": "k", "request": {"title": "t", "raw_content": "c"}}}

    failures = await migrate._undo_raw(
        target,
        ledger_file=tmp_path / "raw.json",
        route={"r": "1"},
        ledger={},
        revisions={},
        dry_run=False,
        intents=intents,
    )

    assert (intents == {}) is dropped
    assert (failures == []) is dropped


def test_a_refused_undo_stops_before_moving_the_routes_keys(
    ledger_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _target(monkeypatch, TEAM)
    identity_get = client.get.side_effect

    async def get(path: str) -> dict[str, Any]:
        answer = await identity_get(path)
        if path == "/auth/replay-identity":
            answer["capabilities"] = [*answer["capabilities"], "migration_guarded_delete_v1"]
        return answer

    client.get = AsyncMock(side_effect=get)
    client._request = AsyncMock(side_effect=SibylClientError("forbidden", status_code=403))
    graph_undo = AsyncMock(return_value=[])
    monkeypatch.setattr(migrate, "_undo_graph", graph_undo)

    result = _run("--undo")

    assert result.exit_code == 1
    assert "maintainer" in result.output
    graph_undo.assert_not_awaited()
    assert not list(ledger_dir.glob("*.epoch.json"))


async def test_a_target_project_is_found_by_name_on_any_page() -> None:
    pages = [
        {"entities": [{"id": "project_1", "name": "One"}], "next_offset": 100},
        {"entities": [{"id": "project_2", "name": "Two"}]},
    ]
    client = AsyncMock()
    client.explore = AsyncMock(side_effect=pages)

    assert await migrate._resolve_target_project(client, "two") == pages[1]["entities"][0]
