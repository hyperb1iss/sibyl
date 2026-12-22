"""A fleet read is one complete, project-scoped report."""

import json
from pathlib import Path
from unittest.mock import AsyncMock, call

import pytest
from typer.testing import CliRunner

from sibyl_cli import fleet
from sibyl_cli.client import SibylClient, SibylClientError
from sibyl_cli.main import app

SOURCE = "https://example.test/thread?t=1&b=2#latest"
REVIEW = {
    "reason_id": "review",
    "beneficiary": "Nova",
    "created_by": "reporter",
    "why": "Check delivery",
    "until": "Integration test passes",
    "settled_revision": None,
    "evidence_url": None,
}
STAGING = {**REVIEW, "beneficiary": "Release", "reason_id": "staging"}
PRIOR = {
    **REVIEW,
    "settled_revision": "first",
    "evidence_url": "https://example.test/run/5",
    "settled_by": "verifier",
}
BRIEF = {
    "project_id": "project_demo",
    "subject": "org/app#10",
    "revision": "second",
    "sources": [SOURCE],
    "reasons": [PRIOR, STAGING],
}
SECOND = {**BRIEF, "subject": "org/app#11", "reasons": [REVIEW, STAGING]}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncMock:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SIBYL_QUIET", "1")
    client = SibylClient(base_url="https://example.test/api", auth_token="test")
    request = AsyncMock(
        side_effect=[
            {"subjects": [BRIEF], "next_after": BRIEF["subject"]},
            {"subjects": [SECOND], "next_after": None},
        ]
    )
    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(fleet, "get_client", lambda: client)
    monkeypatch.setattr(fleet, "get_effective_project", lambda: "project_demo")
    return request


def test_fleet_reads_every_page_without_replaying_writes(api: AsyncMock) -> None:
    result = CliRunner().invoke(app, ["net", "fleet", "--source", SOURCE, "--json"])
    assert result.exit_code == 0, result.output
    params = {"project_id": "project_demo", "source_url": SOURCE}
    assert api.await_args_list == [
        call("GET", "/continuity/subjects", params=params, _replay_pending=False),
        call(
            "GET",
            "/continuity/subjects",
            params={**params, "after": BRIEF["subject"]},
            _replay_pending=False,
        ),
    ]
    data = json.loads(result.stdout)
    assert (data["subject_count"], data["open_count"], data["multiple_count"]) == (2, 3, 1)
    nova, release = data["by_beneficiary"]
    assert (nova["beneficiary"], nova["open_count"]) == ("Nova", 1)
    assert (release["beneficiary"], release["open_count"]) == ("Release", 2)
    row = release["obligations"][0]
    assert row["reason"] == STAGING
    assert data["subjects"][row["subject"]] == {"subject_evidence": [PRIOR], "sources": [SOURCE]}
    assert row["open_on_subject"] == 1


def test_fleet_counts_all_open_on_subject_before_filtering(api: AsyncMock) -> None:
    args = ["--multiple", "--beneficiary", "Release", "-q", "INTEGRATION"]
    result = CliRunner().invoke(app, ["net", "fleet", *args, "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert (data["subject_count"], data["open_count"], data["multiple_count"]) == (1, 1, 1)
    (group,) = data["by_beneficiary"]
    assert group["beneficiary"] == "Release"
    assert group["obligations"][0]["open_on_subject"] == 2
    assert group["obligations"][0]["subject"] == "org/app#11"
    assert list(data["subjects"]) == ["org/app#11"]


@pytest.mark.parametrize("output", [[], ["--json"]])
def test_fleet_emits_subject_links_once_across_beneficiaries(
    api: AsyncMock, output: list[str]
) -> None:
    other = {**REVIEW, "reason_id": "delivery"}
    api.side_effect = [{"subjects": [{**BRIEF, "reasons": [PRIOR, other, STAGING]}]}]
    result = CliRunner().invoke(app, ["net", "fleet", *output])
    assert result.exit_code == 0, result.output
    assert result.stdout.count(SOURCE) == 1
    assert result.stdout.count(PRIOR["evidence_url"]) == 1
    assert "delivery" in result.stdout
    assert "staging" in result.stdout


def test_fleet_shows_recorder_and_prior_evidence_separately(api: AsyncMock) -> None:
    result = CliRunner().invoke(app, ["net", "fleet", "-q", "#10"])
    assert result.exit_code == 0, result.output
    assert "For Release" in result.stdout
    assert "recorded by reporter" in result.stdout
    assert "Worker assignments are unknown" in result.stdout
    assert "evidence for review @ first https://example.test/run/5" in result.stdout
    assert "org/app#11" not in result.stdout


def test_fleet_handles_arbitrary_labels_and_excludes_settled_only(api: AsyncMock) -> None:
    api.side_effect = [
        {
            "subjects": [
                {**BRIEF, "reasons": [PRIOR]},
                {**SECOND, "reasons": [{**REVIEW, "beneficiary": "embedding"}]},
            ]
        }
    ]
    result = CliRunner().invoke(app, ["net", "fleet", "-p", "project_demo", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["subject_count"] == 1
    assert data["by_beneficiary"][0]["beneficiary"] == "embedding"


@pytest.mark.parametrize("failure", [SibylClientError("forbidden", status_code=403), "cycle"])
def test_fleet_never_emits_a_partial_report(api: AsyncMock, failure: object) -> None:
    first = {"subjects": [BRIEF], "next_after": BRIEF["subject"]}
    api.side_effect = [first, first if failure == "cycle" else failure]
    result = CliRunner().invoke(app, ["net", "fleet", "--json"])
    assert result.exit_code == 1
    assert api.await_count == 2
    assert "org/app#10" not in result.output
    assert "open_count" not in result.output


def test_fleet_requires_project(api: AsyncMock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fleet, "get_effective_project", lambda: None)
    result = CliRunner().invoke(app, ["net", "fleet", "--json"])
    assert result.exit_code != 0
    assert "project" in result.output
    api.assert_not_awaited()
