"""Track a project's subjects, open reasons and evidence of settlement."""

from __future__ import annotations

import asyncio
import shlex
from time import monotonic
from typing import Annotated, Any, Literal
from uuid import uuid4

import httpx
import typer

from sibyl_cli.client import SibylClient, SibylClientError, get_client
from sibyl_cli.common import handle_client_error, print_json, run_async
from sibyl_cli.config_store import get_effective_project, resolve_project_from_cwd
from sibyl_cli.net import _one_line
from sibyl_cli.project_refs import resolve_project_reference
from sibyl_cli.web_links import LOCAL_HOSTS

app = typer.Typer()

Subject = Annotated[str, typer.Argument(help="Stable subject, e.g. repo#42")]
ReasonId = Annotated[str, typer.Argument(help="Stable reason ID within this subject")]
Revision = Annotated[str, typer.Option("--revision", "-r", help="Exact subject revision")]
Project = Annotated[
    str | None, typer.Option("--project", "-p", help="Project ID or name (default: linked project)")
]
JsonOption = Annotated[bool, typer.Option("--json", "-j", help="Print JSON")]


def _link(value: str | None) -> str | None:
    if value is None:
        return None
    message = "Expected an HTTPS URL without credentials"
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL as exc:
        raise typer.BadParameter(message) from exc
    local = url.scheme == "http" and url.host in LOCAL_HOSTS
    if not (url.scheme == "https" or local) or not url.host or url.userinfo:
        raise typer.BadParameter(message)
    if not value.isprintable() or any(char.isspace() for char in value):
        raise typer.BadParameter(message)
    return value


def _for_revision(brief: dict[str, Any], requested: str) -> dict[str, Any]:
    reasons = []
    for reason in brief["reasons"]:
        verified = reason.get("settled_revision")
        if not verified:
            state = "open"
        elif verified == requested and requested == brief["revision"]:
            state = "settled"
        else:
            state = "prior"
        reasons.append({**reason, "state": state})
    return {
        "subject": brief["subject"],
        "project_id": brief["project_id"],
        "revision": brief["revision"],
        "requested_revision": requested,
        "head_matches": requested == brief["revision"],
        "version": brief["version"],
        "sources": brief["sources"],
        "reasons": reasons,
    }


def _print_brief(brief: dict[str, Any]) -> None:
    revision = brief["revision"]
    print(
        f"{_one_line(brief['subject'])} @ {_one_line(revision)}  {_one_line(brief['project_id'])}"
    )
    if brief.get("head_matches") is False:
        print(
            f"  requested {_one_line(brief['requested_revision'])}: head differs, recheck evidence"
        )
    for source in brief["sources"]:
        print(f"  source {_one_line(source)}")
    for reason in brief["reasons"]:
        settled = reason.get("settled_revision")
        state = reason.get("state", "settled" if settled is not None else "open")
        print(f"  {state} {_one_line(reason['reason_id'])}: {_one_line(reason['why'])}")
        print(f"    until {_one_line(reason['until'])}  for {_one_line(reason['beneficiary'])}")
        if evidence := reason.get("evidence_url"):
            print(f"    evidence @ {_one_line(settled)} {_one_line(evidence)}")


async def _wait_for_change(
    client: SibylClient, params: dict[str, str], timeout: int
) -> dict[str, Any]:
    deadline = monotonic() + timeout
    while True:
        remaining = max(0, deadline - monotonic())
        if timeout and not remaining:
            break
        budget = asyncio.timeout(remaining if timeout else None)
        try:
            async with budget:
                change = await client._request(
                    "GET",
                    "/continuity/changes",
                    params={**params, "wait": min(20, remaining)},
                    _replay_pending=False,
                )
        except TimeoutError:
            if not budget.expired():
                raise
            break
        if timeout and monotonic() >= deadline:
            break
        if not timeout or change["brief"] is not None:
            return change
        params["after"] = str(change["version"])
    return {"version": int(params["after"]), "brief": None}


@run_async
async def _continuity(
    method: Literal["GET", "POST"],
    endpoint: str,
    project: str | None,
    json_output: bool,
    for_revision: str | None = None,
    timeout: int | None = None,
    **fields: str | None,
) -> None:
    reference = project or (
        resolve_project_from_cwd() if method == "POST" else get_effective_project()
    )
    if not reference:
        raise typer.BadParameter(
            "Pass --project or link this directory: sibyl project link <project_id>"
        )
    try:
        async with get_client() as client:
            try:
                project_id = await resolve_project_reference(
                    client, reference, replay_pending=False
                )
            except ValueError as exc:
                raise typer.BadParameter(str(exc), param_hint="--project") from exc
            payload = {key: value for key, value in fields.items() if value is not None}
            payload["project_id"] = project_id
            path = f"/continuity/{endpoint}"
            if timeout is not None:
                data = await _wait_for_change(client, payload, timeout)
            elif method == "GET":
                data = await client._request(method, path, params=payload, _replay_pending=False)
            else:
                data = await client._request(
                    method,
                    path,
                    json=payload,
                    _buffer_pending=False,
                    _replay_pending=False,
                    _idempotency_key=str(uuid4()),
                )
    except SibylClientError as exc:
        handle_client_error(exc)
        return
    if timeout is not None:
        if data["brief"] is None:
            if json_output:
                print_json(data)
            else:
                print(f"No matching change received. Resume with --after {data['version']}")
            raise typer.Exit(3)
        if json_output:
            print_json(data)
        else:
            _print_brief(data["brief"])
        return
    if for_revision is not None:
        data = _for_revision(data, for_revision)
    if json_output:
        print_json(data)
    elif "subjects" in data:
        for brief in data["subjects"]:
            _print_brief(brief)
        if after := data.get("next_after"):
            if _one_line(after) == after:
                print(f"More subjects with --after {shlex.quote(after)}")
            else:
                print("Use next_after from --json as the exact value for --after.")
    else:
        _print_brief(data)


@app.command("track")
def track(
    subject: Subject,
    revision: Revision,
    source_url: Annotated[
        str,
        typer.Option("--source-url", "--source", callback=_link, help="HTTPS link to the source"),
    ],
    expected_revision: Annotated[
        str | None, typer.Option("--expected-revision", help="Current head, required to change it")
    ] = None,
    project: Project = None,
    json_output: JsonOption = False,
) -> None:
    """Track a subject at a revision and link an HTTPS source."""
    _continuity(
        "POST",
        "subjects",
        project,
        json_output,
        subject=subject,
        revision=revision,
        source_url=source_url,
        expected_revision=expected_revision,
    )


@app.command("reason")
def reason(
    subject: Subject,
    reason_id: ReasonId,
    revision: Revision,
    why: Annotated[str, typer.Option(help="Why this matters")],
    until: Annotated[str, typer.Option(help="What would settle this reason")],
    beneficiary: Annotated[str, typer.Option(help="Who benefits")],
    project: Project = None,
    json_output: JsonOption = False,
) -> None:
    """Record a reason to keep watching a subject."""
    _continuity(
        "POST",
        "reasons",
        project,
        json_output,
        subject=subject,
        revision=revision,
        reason_id=reason_id,
        why=why,
        until=until,
        beneficiary=beneficiary,
    )


@app.command("settle")
def settle(
    subject: Subject,
    reason_id: ReasonId,
    revision: Revision,
    evidence_url: Annotated[
        str,
        typer.Option(
            "--evidence-url", "--evidence", callback=_link, help="HTTPS link that proves it"
        ),
    ],
    project: Project = None,
    json_output: JsonOption = False,
) -> None:
    """Settle one reason with evidence for the current revision."""
    _continuity(
        "POST",
        "settle",
        project,
        json_output,
        subject=subject,
        revision=revision,
        reason_id=reason_id,
        evidence_url=evidence_url,
    )


@app.command("brief")
def brief(
    subject: Subject,
    project: Project = None,
    json_output: JsonOption = False,
    for_revision: Annotated[
        str | None, typer.Option("--for-revision", help="Classify evidence against this exact head")
    ] = None,
) -> None:
    """Show a subject's current head, sources, reasons and evidence."""
    _continuity("GET", "brief", project, json_output, for_revision=for_revision, subject=subject)


@app.command("subjects")
def subjects(
    source_url: Annotated[
        str | None,
        typer.Option("--source-url", "--source", callback=_link, help="HTTPS link to the source"),
    ] = None,
    after: Annotated[str | None, typer.Option("--after", help="Continue from next_after")] = None,
    project: Project = None,
    json_output: JsonOption = False,
) -> None:
    """List tracked subjects in a project, optionally filtered by source URL."""
    _continuity("GET", "subjects", project, json_output, source_url=source_url, after=after)


@app.command("wait")
def wait(
    subject: Subject,
    after: Annotated[int, typer.Option("--after", min=0, help="Last seen subject version")],
    reason: Annotated[str | None, typer.Option("--reason", help="Wait for this settlement")] = None,
    timeout: Annotated[int, typer.Option("--timeout", min=0, help="Seconds to wait")] = 60,
    project: Project = None,
    json_output: JsonOption = False,
) -> None:
    """Wait for a newer brief. Exit 3 on timeout with the last seen version."""
    _continuity(
        "GET",
        "changes",
        project,
        json_output,
        subject=subject,
        after=str(after),
        reason_id=reason,
        timeout=timeout,
    )
