"""Exercise project-scoped Net commands through the CLI and client boundary."""

import json
from pathlib import Path
from unittest.mock import ANY, AsyncMock

import pytest
from rich.text import Text
from typer.testing import CliRunner

from sibyl_cli import continuity
from sibyl_cli.client import SibylClient, SibylClientError
from sibyl_cli.main import app
from sibyl_cli.web_links import web_base

SOURCE = "https://example.test/change/42?a=1&b=2#review"
EVIDENCE = "https://example.test/run/27"
HEAD = {"project_id": "project_demo", "subject": "repo#42", "revision": "002"}
REASON = {"reason_id": "ci", "why": "protect main", "until": "green", "beneficiary": "team"}
BRIEF = {
    **HEAD,
    "sources": [SOURCE],
    "reasons": [{**REASON, "evidence_url": EVIDENCE, "settled_revision": "002"}],
}


def test_custom_loopback_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SIBYL_SERVER_PORT", "13434")
    monkeypatch.setenv("SIBYL_WEB_PORT", "13437")
    viewer = web_base("http://127.0.0.1:13434/api")
    assert viewer == "http://127.0.0.1:13437"
    assert continuity._link(f"{viewer}/a/123/1") == f"{viewer}/a/123/1"
    assert web_base("https://example.test:13434/api") == "https://example.test:13434"


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncMock:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SIBYL_QUIET", "1")
    client = SibylClient(base_url="https://example.test/api", auth_token="test")
    request = AsyncMock(return_value=BRIEF)
    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(continuity, "get_client", lambda: client)
    monkeypatch.setattr(continuity, "get_effective_project", lambda: "project_demo")
    monkeypatch.setattr(continuity, "resolve_project_from_cwd", lambda: "project_demo")
    return request


@pytest.mark.parametrize(("head", "state"), [("002", "settled"), ("003", "prior")])
def test_review_brief_distinguishes_previous_evidence(api: AsyncMock, head: str, state: str):
    api.return_value = {
        **BRIEF,
        "version": 9,
        "reasons": [*BRIEF["reasons"], {**REASON, "reason_id": "release"}],
    }
    result = CliRunner().invoke(app, ["net", "brief", "repo#42", "--for-revision", head, "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["head_matches"] is (head == "002")
    assert [reason["state"] for reason in data["reasons"]] == [state, "open"]
    assert data["reasons"][0]["evidence_url"] == EVIDENCE
    assert api.await_count == 1
    assert api.await_args.args[0] == "GET"


@pytest.mark.parametrize(
    ("args", "endpoint", "fields"),
    [
        (["track", "repo#42", "--source-url", SOURCE], "subjects", {"source_url": SOURCE}),
        (
            ["track", "repo#42", "--source", SOURCE, "--expected-revision", "001"],
            "subjects",
            {"source_url": SOURCE, "expected_revision": "001"},
        ),
        (
            [
                "reason",
                "repo#42",
                "ci",
                "--why",
                "protect main",
                "--until",
                "green",
                "--beneficiary",
                "team",
            ],
            "reasons",
            REASON,
        ),
        (
            ["settle", "repo#42", "ci", "--evidence-url", EVIDENCE],
            "settle",
            {"reason_id": "ci", "evidence_url": EVIDENCE},
        ),
    ],
)
def test_mutations_return_brief_without_buffering(
    api: AsyncMock, args: list[str], endpoint: str, fields: dict[str, str]
) -> None:
    result = CliRunner().invoke(
        app, ["net", *args, "--revision", "002", "--json"], catch_exceptions=False
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == BRIEF
    api.assert_awaited_once_with(
        "POST",
        f"/continuity/{endpoint}",
        json={**HEAD, **fields},
        _buffer_pending=False,
        _replay_pending=False,
        _idempotency_key=ANY,
    )
    assert api.await_args.kwargs["_idempotency_key"]


@pytest.mark.parametrize("source", [None, SOURCE])
def test_subjects_resolves_explicit_project_and_filters(api: AsyncMock, source: str | None) -> None:
    listing = {"subjects": [{**BRIEF, "project_id": "project_other"}], "next_after": None}
    api.side_effect = [{"entities": [{"name": "Demo", "id": "project_other"}]}, listing]
    args = ["net", "subjects", "-p", "Demo", "--json"]
    params = {"project_id": "project_other"}
    if source:
        args += ["--source-url", source]
        params["source_url"] = source
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == listing
    api.assert_awaited_with("GET", "/continuity/subjects", params=params, _replay_pending=False)


def test_subjects_can_continue_past_first_page(api: AsyncMock) -> None:
    api.return_value = {"subjects": [BRIEF], "next_after": "repo#42"}
    result = CliRunner().invoke(app, ["net", "subjects", "--after", "repo#41"])
    assert result.exit_code == 0, result.output
    api.assert_awaited_once_with(
        "GET",
        "/continuity/subjects",
        params={"project_id": "project_demo", "after": "repo#41"},
        _replay_pending=False,
    )
    assert "repo#42 @ 002" in result.stdout
    assert "--after repo#42" in result.stdout


def test_brief_keeps_settlements_at_their_revision_and_escapes_text(api: AsyncMock) -> None:
    prior = {
        **REASON,
        "reason_id": "tests",
        "why": "[bold]check\n\x1b[2J",
        "evidence_url": EVIDENCE,
        "settled_revision": "001",
    }
    pending = {**REASON, "reason_id": "release", "evidence_url": None, "settled_revision": None}
    api.return_value = {**BRIEF, "reasons": [*BRIEF["reasons"], prior, pending]}
    result = CliRunner().invoke(app, ["net", "brief", "repo#42"])
    assert result.exit_code == 0, result.output
    api.assert_awaited_once_with(
        "GET",
        "/continuity/brief",
        params={"project_id": "project_demo", "subject": "repo#42"},
        _replay_pending=False,
    )
    assert "repo#42 @ 002" in result.stdout
    assert SOURCE in result.stdout
    assert "settled ci: protect main" in result.stdout
    assert "until green  for team" in result.stdout
    assert "settled tests: [bold]check [2J" in result.stdout
    assert f"evidence @ 001 {EVIDENCE}" in result.stdout
    assert "open release: protect main" in result.stdout


def test_no_project_never_widens_scope(api: AsyncMock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(continuity, "get_effective_project", lambda: None)
    result = CliRunner().invoke(app, ["net", "subjects"])
    assert result.exit_code != 0
    assert "project" in result.output
    api.assert_not_awaited()


@pytest.mark.parametrize(
    "args",
    [
        ["track", "repo#42", "--source", SOURCE],
        ["reason", "repo#42", "ci", "--why", "test", "--until", "green", "--beneficiary", "team"],
        ["settle", "repo#42", "ci", "--evidence", EVIDENCE],
    ],
)
def test_unlinked_writes_require_explicit_project(
    api: AsyncMock, monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    monkeypatch.setattr(continuity, "resolve_project_from_cwd", lambda: None)
    command = ["net", *args, "-r", "002", "--json"]
    refused = CliRunner().invoke(app, command)
    assert refused.exit_code == 2, refused.output
    assert "--project" in Text.from_ansi(refused.output).plain
    api.assert_not_awaited()

    explicit = CliRunner().invoke(app, [*command, "-p", "project_other"])
    assert explicit.exit_code == 0, explicit.output
    assert api.await_args.kwargs["json"]["project_id"] == "project_other"


@pytest.mark.parametrize(
    "args",
    [
        ["track", "repo#42", "-r", "002", "--source", "http://x"],
        ["subjects", "--source", "https://user@example.test"],
        ["settle", "repo#42", "ci", "-r", "002", "--evidence", "http://x"],
    ],
)
def test_rejects_insecure_links(api: AsyncMock, args: list[str]) -> None:
    result = CliRunner().invoke(app, ["net", *args])
    assert result.exit_code != 0
    assert "HTTPS" in result.output
    api.assert_not_awaited()


def test_head_conflict_does_not_retry(api: AsyncMock) -> None:
    api.side_effect = SibylClientError("head moved", status_code=409)
    result = CliRunner().invoke(app, ["net", "track", "repo#42", "-r", "002", "--source", SOURCE])
    assert result.exit_code == 1
    assert "head moved" in result.output
    api.assert_awaited_once()


def test_wait_advances_only_its_own_cursor(api: AsyncMock) -> None:
    change = {"version": 9, "brief": {**BRIEF, "version": 9}}
    api.side_effect = [{"version": 8, "brief": None}, change]
    result = CliRunner().invoke(
        app, ["net", "wait", "repo#42", "--after", "7", "--reason", "ci", "--json"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == change
    assert api.await_count == 2
    for call, after in zip(api.await_args_list, ("7", "8"), strict=True):
        assert call.args == ("GET", "/continuity/changes")
        assert call.kwargs["_replay_pending"] is False
        assert call.kwargs["params"] == {
            "project_id": "project_demo",
            "subject": "repo#42",
            "after": after,
            "wait": 20,
            "reason_id": "ci",
        }


def test_wait_timeout_is_distinct_from_failure(api: AsyncMock) -> None:
    args = ["net", "wait", "repo#42", "--after", "7", "--timeout", "0", "--json"]
    api.return_value = {"version": 7, "brief": None}
    expired = CliRunner().invoke(app, args)
    assert expired.exit_code == 3
    assert json.loads(expired.stdout) == api.return_value
    assert api.await_args.kwargs["params"]["wait"] == 0
    api.side_effect = SibylClientError("version ahead", status_code=409)
    failed = CliRunner().invoke(app, args)
    assert failed.exit_code == 1
    assert "version ahead" in failed.output
