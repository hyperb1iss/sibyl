"""Publish and read individually addressed text snapshots."""

from __future__ import annotations

import sys
from enum import StrEnum
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import typer

from sibyl_cli.client import SibylClientError, get_client
from sibyl_cli.common import (
    CONTENT_FILE_MAX_SIZE,
    handle_client_error,
    print_json,
    read_content_file,
    run_async,
)
from sibyl_cli.connect import is_loopback
from sibyl_cli.net import _one_line, _strip_controls
from sibyl_cli.web_links import web_base

app = typer.Typer(help="Read an artifact revision or change who can see it.", no_args_is_help=True)


class Visibility(StrEnum):
    PRIVATE = "private"
    ORG = "org"


Revision = Annotated[int, typer.Argument(min=1, help="Snapshot revision")]
JsonOption = Annotated[bool, typer.Option("--json", "-j", help="Print JSON")]
IdempotencyKey = Annotated[
    str | None,
    typer.Option(
        "--idempotency-key",
        help="Reuse this key only to retry the same request. Defaults to a fresh key.",
    ),
]


def _write_key(key: str | None) -> str:
    if key is None:
        return str(uuid4())
    key = key.strip()
    if not key or len(key) > 255 or not key.isascii() or not key.isprintable():
        raise typer.BadParameter("--idempotency-key must be 1 to 255 printable ASCII characters.")
    return key


@run_async
async def _artifact(
    method: Literal["GET", "POST", "PATCH"],
    path: str,
    json_output: bool,
    payload: dict[str, Any] | None = None,
    idempotency_key: str | None = None,
) -> None:
    try:
        async with get_client() as client:
            scheme = urlsplit(client.base_url).scheme
            if scheme != "https" and not (scheme == "http" and is_loopback(client.base_url)):
                raise SibylClientError("Artifacts require HTTPS except on loopback addresses.")
            if method == "GET":
                data = await client._request("GET", path, _replay_pending=False)
            else:
                # Never spool private content or automatically replay a sharing decision.
                data = await client._request(
                    method,
                    path,
                    json=payload,
                    _buffer_pending=False,
                    _replay_pending=False,
                    _idempotency_key=_write_key(idempotency_key),
                )
                if idempotency_key is not None:
                    # A replay returns the original receipt even after revocation.
                    revision_path = (
                        f"/artifacts/{UUID(data['artifact_id'])}/{int(data['revision'])}"
                    )
                    try:
                        current = await client._request("GET", revision_path, _replay_pending=False)
                    except SibylClientError:
                        current = {}
                    if current.get("visibility") is None:
                        print(
                            f"Receipt visibility was {_one_line(data['visibility'])}. "
                            "Could not verify current visibility.",
                            file=sys.stderr,
                        )
                    data = {
                        **data,
                        "receipt_visibility": data["visibility"],
                        "visibility": current.get("visibility"),
                    }
            url = f"{web_base(client.base_url)}/a/{data['artifact_id']}/{data['revision']}"
    except SibylClientError as exc:
        handle_client_error(exc)
        return
    if json_output:
        print_json({**data, "web_url": url})
    elif method == "GET":
        sys.stdout.write(_strip_controls(data["content"]))
    else:
        print(f"{_one_line(data['visibility'] or 'unknown')} {_one_line(url)}")


def publish(
    title: Annotated[str, typer.Option("--title", "-t", help="Snapshot title")],
    file: Annotated[str | None, typer.Argument(help="UTF-8 file, '-' or omit for stdin")] = None,
    visibility: Annotated[
        Visibility, typer.Option("--visibility", help="private or org")
    ] = Visibility.PRIVATE,
    artifact_id: Annotated[
        UUID | None, typer.Option("--artifact-id", help="Publish a new revision of this artifact")
    ] = None,
    expected_revision: Annotated[
        int | None,
        typer.Option(
            "--expected-revision", min=1, help="Fail if the artifact has moved past this revision"
        ),
    ] = None,
    idempotency_key: IdempotencyKey = None,
    json_output: JsonOption = False,
) -> None:
    """Publish Markdown or plain text as a page with a link. Private unless shared with the org."""
    if expected_revision is not None and artifact_id is None:
        raise typer.BadParameter("--expected-revision requires --artifact-id")
    try:
        if file is None or file == "-":
            if file is None and sys.stdin.isatty():
                raise typer.BadParameter("Pass a file or pipe UTF-8 text to stdin.")
            raw = sys.stdin.buffer.read(CONTENT_FILE_MAX_SIZE + 1)
            if len(raw) > CONTENT_FILE_MAX_SIZE:
                raise typer.BadParameter(
                    f"Stdin is too large: more than {CONTENT_FILE_MAX_SIZE} bytes."
                )
            content = raw.decode("utf-8")
        else:
            content = read_content_file(file)
    except UnicodeDecodeError as exc:
        raise typer.BadParameter("Expected UTF-8 text on stdin.") from exc
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    if not content.strip() or "\x00" in content:
        raise typer.BadParameter("Provide non-empty Markdown or plain text.")
    payload: dict[str, Any] = {"title": title, "content": content, "visibility": visibility.value}
    if artifact_id is not None:
        payload["artifact_id"] = str(artifact_id)
    if expected_revision is not None:
        payload["expected_revision"] = expected_revision
    _artifact("POST", "/artifacts", json_output, payload, idempotency_key)


@app.command("view")
def view(artifact_id: UUID, revision: Revision, json_output: JsonOption = False) -> None:
    """Print the snapshot as plain text, or include metadata and its link with --json."""
    _artifact("GET", f"/artifacts/{artifact_id}/{revision}", json_output)


@app.command("visibility")
def set_visibility(
    artifact_id: UUID,
    revision: Revision,
    visibility: Visibility,
    idempotency_key: IdempotencyKey = None,
    json_output: JsonOption = False,
) -> None:
    """Change access to one revision you authored."""
    _artifact(
        "PATCH",
        f"/artifacts/{artifact_id}/{revision}",
        json_output,
        {"visibility": visibility.value},
        idempotency_key,
    )
