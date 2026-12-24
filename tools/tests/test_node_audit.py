"""The dependency audit passes only on a report that says there is nothing to fix."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from tools.release import node_audit
from tools.tests.conftest import REPO_ROOT

# Without a shebang, like the launcher pnpm ships.
FAKE_PNPM = """
echo "$*" >> "$CALLS"
reply="$REPLIES/$(wc -l < "$CALLS" | tr -d ' ')"
[ -f "$reply" ] || reply="$REPLIES/1"
cat "$reply"
exit "$EXIT_CODE"
"""


def _report(severity: str | None = None) -> str:
    advisories: dict[str, Any] = {}
    if severity is not None:
        advisories["1193727"] = {
            "id": 1193727,
            "module_name": "js-yaml",
            "severity": severity,
            "github_advisory_id": "GHSA-2883-xcg3-v3hh",
        }
    return json.dumps({"advisories": advisories, "metadata": {"totalDependencies": 360}})


@pytest.fixture
def audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    pnpm = tmp_path / "pnpm"
    pnpm.write_text(FAKE_PNPM, encoding="utf-8")
    pnpm.chmod(0o755)
    calls = tmp_path / "calls"
    replies = tmp_path / "replies"
    replies.mkdir()
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setenv("CALLS", str(calls))
    monkeypatch.setenv("REPLIES", str(replies))

    def run(*answers: str, exit_code: int = 0) -> tuple[int, str, int]:
        for number, answer in enumerate(answers, start=1):
            (replies / str(number)).write_text(answer, encoding="utf-8")
        monkeypatch.setenv("EXIT_CODE", str(exit_code))
        status = node_audit.main()
        return status, capsys.readouterr().out, len(calls.read_text().splitlines())

    return run


def test_a_clean_report_passes(audit) -> None:
    status, output, calls = audit(_report())

    assert (status, calls) == (0, 1)
    assert "No new high or critical advisories. 0 tracked." in output


@pytest.mark.parametrize("severity", ["high", "critical"])
def test_a_serious_advisory_fails(audit, severity: str) -> None:
    status, output, calls = audit(_report(severity), exit_code=1)

    assert (status, calls) == (1, 1)
    assert f"::error::new advisory in a shipped dependency: {severity.upper()} js-yaml" in output


def test_a_moderate_advisory_passes(audit) -> None:
    assert audit(_report("moderate"), exit_code=1)[0] == 0


def test_an_accepted_advisory_passes_and_stays_visible(
    audit, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(node_audit, "KNOWN_ADVISORIES", frozenset({"GHSA-2883-xcg3-v3hh"}))

    status, output, _ = audit(_report("high"), exit_code=1)

    assert status == 0
    assert "::notice::known advisory, tracked: HIGH js-yaml GHSA-2883-xcg3-v3hh" in output


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "\n",
        "<html>502 Bad Gateway</html>",
        '{"error": {"code": "ERR_PNPM_AUDIT_BAD_RESPONSE", "message": "responded with 503"}}',
        '{"metadata": {"totalDependencies": 360}}',
        '{"advisories": null}',
        "[]",
    ],
)
def test_an_audit_without_a_report_fails(audit, answer: str) -> None:
    status, output, calls = audit(answer, exit_code=1)

    assert (status, calls) == (1, 2)
    assert "::error::shipped Node dependencies were not audited" in output
    assert "No new high" not in output


def test_a_second_answer_replaces_a_failed_first_one(audit) -> None:
    assert audit("", _report())[::2] == (0, 2)
    assert audit("", _report("high"))[0] == 1


def test_ci_runs_the_audit_and_keeps_its_verdict() -> None:
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/ci.yml").read_text())
    steps = workflow["jobs"]["dependency-audit"]["steps"]

    assert [step["run"] for step in steps if "run" in step] == [
        "python tools/release/node_audit.py"
    ]
