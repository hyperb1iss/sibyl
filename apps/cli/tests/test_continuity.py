"""Exercise project-scoped Net commands through the CLI and client boundary."""

import asyncio
import json
import shlex
from pathlib import Path
from unittest.mock import ANY, AsyncMock

import httpx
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


def test_brief_resolves_project_after_empty_window(api: AsyncMock) -> None:
    api.side_effect = [
        {"entities": [], "next_offset": 100},
        {"entities": [{"name": "Target", "id": "project_demo"}], "next_offset": None},
        BRIEF,
    ]
    result = CliRunner().invoke(app, ["net", "brief", "repo#42", "-p", "Target", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == BRIEF
    first, second, brief = api.await_args_list
    assert first.kwargs["json"]["offset"] == 0
    assert second.kwargs["json"]["offset"] == 100
    assert all(call.kwargs["_replay_pending"] is False for call in api.await_args_list)
    assert brief.kwargs["params"]["project_id"] == "project_demo"


def test_brief_rejects_ambiguous_name_across_pages(api: AsyncMock) -> None:
    api.side_effect = [
        {"entities": [{"name": "Target", "id": "project_one"}], "next_offset": 100},
        {"entities": [{"name": "Target", "id": "project_two"}]},
    ]
    result = CliRunner().invoke(app, ["net", "brief", "repo#42", "-p", "Target"])
    assert result.exit_code == 2, result.output
    assert "Ambiguous project reference" in Text.from_ansi(result.output).plain
    assert all(call.args == ("POST", "/search/explore") for call in api.await_args_list)


@pytest.mark.parametrize("cursor", ["repo#42", "Release train", "Team's $(date)"])
def test_subjects_can_continue_past_first_page(api: AsyncMock, cursor: str) -> None:
    api.return_value = {"subjects": [BRIEF], "next_after": cursor}
    result = CliRunner().invoke(app, ["net", "subjects", "--after", "repo#41"])
    assert result.exit_code == 0, result.output
    api.assert_awaited_once_with(
        "GET",
        "/continuity/subjects",
        params={"project_id": "project_demo", "after": "repo#41"},
        _replay_pending=False,
    )
    assert "repo#42 @ 002" in result.stdout
    hint = result.stdout.splitlines()[-1].removeprefix("More subjects with ")
    assert shlex.split(hint) == ["--after", cursor]
    assert hint == f"--after {shlex.quote(cursor)}"


def test_subjects_points_to_json_for_lossy_cursor(api: AsyncMock) -> None:
    api.return_value = {"subjects": [], "next_after": "Release\ntrain\x1b"}
    result = CliRunner().invoke(app, ["net", "subjects"])
    assert result.exit_code == 0, result.output
    assert "next_after" in result.stdout
    assert "--json" in result.stdout
    assert "Release" not in result.stdout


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


def test_wait_cancels_stalled_retry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SIBYL_QUIET", "1")
    client = SibylClient(base_url="https://example.test/api", auth_token="test")
    monkeypatch.setattr(continuity, "get_client", lambda: client)
    refresh = AsyncMock(return_value=(True, None))
    monkeypatch.setattr(client, "_refresh_token", refresh)
    cancelled = False

    async def request(**kwargs):
        nonlocal cancelled
        if send.await_count == 1:
            return httpx.Response(401)
        try:
            await asyncio.sleep(2)
        except asyncio.CancelledError:
            cancelled = True
            raise
        return httpx.Response(200, json={"version": 9, "brief": BRIEF})

    send = AsyncMock(side_effect=request)
    monkeypatch.setattr(httpx.AsyncClient, "request", send)
    args = ["net", "wait", "repo#42", "--after", "7", "--timeout", "1", "--json"]
    result = CliRunner().invoke(app, [*args, "-p", "project_demo"])
    assert result.exit_code == 3, result.output
    refresh.assert_awaited_once()
    assert send.await_count == 2
    assert cancelled
    assert json.loads(result.stdout) == {"version": 7, "brief": None}


def test_wait_discards_late_brief(api: AsyncMock, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0.0
    monkeypatch.setattr(continuity, "monotonic", lambda: now)

    async def poll(*args, **kwargs):
        nonlocal now
        if kwargs["params"]["after"] == "7":
            now = 0.75
            return {"version": 8, "brief": None}
        now = 1.1
        return {"version": 9, "brief": BRIEF}

    api.side_effect = poll
    args = ["net", "wait", "repo#42", "--after", "7", "--timeout", "1", "--json"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 3, result.output
    assert json.loads(result.stdout) == {"version": 8, "brief": None}
    assert api.await_args.kwargs["params"]["wait"] == 0.25


def test_wait_timeout_is_distinct_from_failure(api: AsyncMock) -> None:
    args = ["net", "wait", "repo#42", "--after", "7", "--timeout", "0", "--json"]
    api.return_value = {"version": 7, "brief": None}
    expired = CliRunner().invoke(app, args)
    assert expired.exit_code == 3
    assert json.loads(expired.stdout) == api.return_value
    assert api.await_args.kwargs["params"]["wait"] == 0
    api.assert_awaited_once()
    api.side_effect = SibylClientError("version ahead", status_code=409)
    failed = CliRunner().invoke(app, args)
    assert failed.exit_code == 1
    assert "version ahead" in failed.output
