"""Read open obligations across a project's tracked subjects."""

from __future__ import annotations

from typing import Annotated, Any

import typer

from sibyl_cli.client import SibylClientError, get_client
from sibyl_cli.common import handle_client_error, print_json, run_async
from sibyl_cli.config_store import get_effective_project
from sibyl_cli.continuity import JsonOption, _link
from sibyl_cli.net import _one_line


async def _subjects(project_id: str, source: str | None) -> list[dict[str, Any]]:
    params = {"project_id": project_id}
    if source:
        params["source_url"] = source
    subjects = []
    seen: set[str] = set()
    async with get_client() as client:
        while True:
            page = await client._request(
                "GET", "/continuity/subjects", params=params, _replay_pending=False
            )
            subjects.extend(page["subjects"])
            if not (after := page.get("next_after")):
                return subjects
            if after in seen:
                raise SibylClientError("Continuity returned a repeated page cursor.")
            seen.add(after)
            params = {**params, "after": after}


def _report(
    project_id: str,
    subjects: list[dict[str, Any]],
    beneficiary: str | None,
    query: str,
    multiple: bool,
) -> dict[str, Any]:
    groups: dict[str, list[dict[str, Any]]] = {}
    references: dict[str, dict[str, Any]] = {}
    multi = 0
    needle = query.strip().lower()
    for brief in subjects:
        reasons = brief["reasons"]
        pending = [reason for reason in reasons if not reason.get("settled_revision")]
        if not pending or (multiple and len(pending) < 2):
            continue
        found = False
        for reason in pending:
            who = reason["beneficiary"]
            if beneficiary and beneficiary != who:
                continue
            fields = (
                brief["subject"],
                brief["revision"],
                who,
                reason["reason_id"],
                reason["why"],
                reason["until"],
            )
            if needle and not any(needle in field.lower() for field in fields):
                continue
            found = True
            groups.setdefault(who, []).append(
                {
                    "subject": brief["subject"],
                    "revision": brief["revision"],
                    "open_on_subject": len(pending),
                    "reason": reason,
                }
            )
        if found:
            references[brief["subject"]] = {
                "sources": brief["sources"],
                "subject_evidence": [
                    reason
                    for reason in reasons
                    if reason.get("settled_revision") and reason.get("evidence_url")
                ],
            }
            multi += int(len(pending) > 1)
    return {
        "project_id": project_id,
        "subject_count": len(references),
        "multiple_count": multi,
        "open_count": sum(map(len, groups.values())),
        "subjects": references,
        "by_beneficiary": [
            {"beneficiary": who, "open_count": len(rows), "obligations": rows}
            for who, rows in sorted(groups.items())
        ],
    }


def _print_report(report: dict[str, Any]) -> None:
    print(
        f"{_one_line(report['project_id'])}  {report['open_count']} open  "
        f"{report['subject_count']} subjects  {report['multiple_count']} with multiple open"
    )
    print("Grouped by beneficiary. Worker assignments are unknown.")
    for group in report["by_beneficiary"]:
        print(f"\nFor {_one_line(group['beneficiary'])}  {group['open_count']} open")
        for row in group["obligations"]:
            reason = row["reason"]
            print(
                f"  {_one_line(row['subject'])} @ {_one_line(row['revision'])}  "
                f"{row['open_on_subject']} open on subject"
            )
            print(f"    {_one_line(reason['reason_id'])}: {_one_line(reason['why'])}")
            print(f"    until {_one_line(reason['until'])}")
            if actor := reason.get("created_by"):
                print(f"    recorded by {_one_line(actor)}")
    for subject, refs in report["subjects"].items():
        if not refs["sources"] and not refs["subject_evidence"]:
            continue
        print(f"\nSources and evidence for {_one_line(subject)}")
        for url in refs["sources"]:
            print(f"  source {_one_line(url)}")
        for item in refs["subject_evidence"]:
            print(
                f"  evidence for {_one_line(item['reason_id'])} "
                f"@ {_one_line(item['settled_revision'])} {_one_line(item['evidence_url'])}"
            )


@run_async
async def fleet(
    project: Annotated[
        str | None, typer.Option("--project", "-p", help="Project ID (default: linked project)")
    ] = None,
    beneficiary: Annotated[str | None, typer.Option(help="Exact beneficiary label")] = None,
    query: Annotated[
        str, typer.Option("--query", "-q", help="Search subject, revision, beneficiary or reason")
    ] = "",
    multiple: Annotated[bool, typer.Option(help="Subjects with multiple open reasons")] = False,
    source: Annotated[
        str | None,
        typer.Option("--source-url", "--source", callback=_link, help="HTTPS link to the source"),
    ] = None,
    json_output: JsonOption = False,
) -> None:
    """List what still needs attention in a project, grouped by who is waiting."""
    project_id = project or get_effective_project()
    if not project_id:
        raise typer.BadParameter(
            "Pass --project or link this directory: sibyl project link <project_id>"
        )
    try:
        subjects = await _subjects(project_id, source)
    except SibylClientError as exc:
        handle_client_error(exc)
        return
    report = _report(project_id, subjects, beneficiary, query, multiple)
    if json_output:
        print_json(report)
    else:
        _print_report(report)
