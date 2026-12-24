"""Fail when a Node dependency we ship has a new high or critical advisory.

``pnpm audit`` also fails when it finds something, so its exit code cannot tell
a finding from an audit that never ran. The report can: one without an
``advisories`` map is a failed audit, never a clean one.

Stdlib only, because the job that runs it installs nothing.
"""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any

#: Run by a shell: pnpm ships its launcher without a shebang, and only a shell
#: runs such a file.
AUDIT_COMMAND = ("sh", "-c", "pnpm audit --prod --audit-level=high --json")
ATTEMPTS = 2

#: GitHub advisory ids accepted as tracked debt rather than fixed. The list may
#: only shrink: removing an entry is the last step of fixing one.
KNOWN_ADVISORIES: frozenset[str] = frozenset()


class AuditError(RuntimeError):
    """The audit did not produce a report that can be trusted."""


def parse_report(raw: str) -> dict[str, Any]:
    """Return the advisories of a finished audit, keyed by advisory id."""
    if not raw.strip():
        raise AuditError("pnpm audit printed no report")
    try:
        report = json.loads(raw)
    except json.JSONDecodeError as error:
        raise AuditError(f"pnpm audit printed something other than JSON: {error}") from error
    if not isinstance(report, dict) or not isinstance(report.get("advisories"), dict):
        raise AuditError(f"pnpm audit reported no advisories map: {raw.strip()[:300]}")
    return report["advisories"]


def run_audit() -> dict[str, Any]:
    """Audit the lockfile, asking once more when the registry did not answer."""
    for attempt in range(1, ATTEMPTS + 1):
        result = subprocess.run(  # noqa: S603
            AUDIT_COMMAND, check=False, stdout=subprocess.PIPE, text=True
        )
        try:
            return parse_report(result.stdout)
        except AuditError as error:
            failure = AuditError(f"{error} (exit code {result.returncode})")
        if attempt < ATTEMPTS:
            _say(f"::warning::{failure}; trying again")
    raise failure


def sort_findings(advisories: dict[str, Any], known: frozenset[str]) -> tuple[list[str], list[str]]:
    """Return the labels of new and of accepted high and critical advisories."""
    blocking: set[str] = set()
    waived: set[str] = set()
    for advisory in advisories.values():
        severity = str(advisory.get("severity", "")).lower()
        if severity not in {"high", "critical"}:
            continue
        ident = advisory.get("github_advisory_id") or advisory.get("id")
        label = f"{severity.upper()} {advisory.get('module_name')} {ident}"
        (waived if ident in known else blocking).add(label)
    return sorted(blocking), sorted(waived)


def _say(message: str) -> None:
    """Print one line; a workflow command ends at the first line break."""
    sys.stdout.write(" ".join(message.split()) + "\n")
    sys.stdout.flush()


def main() -> int:
    try:
        advisories = run_audit()
    except AuditError as error:
        _say(f"::error::shipped Node dependencies were not audited: {error}")
        return 1

    blocking, waived = sort_findings(advisories, KNOWN_ADVISORIES)
    for label in waived:
        _say(f"::notice::known advisory, tracked: {label}")
    for label in blocking:
        _say(f"::error::new advisory in a shipped dependency: {label}")
    if blocking:
        return 1
    _say(f"No new high or critical advisories. {len(waived)} tracked.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
