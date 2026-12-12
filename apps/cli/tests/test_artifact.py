"""Offline CLI contracts for publishing and sharing a single artifact revision."""

import json
from io import BytesIO, TextIOWrapper
from pathlib import Path
from unittest.mock import ANY, AsyncMock
from uuid import UUID

import httpx
import pytest
import typer
from typer.testing import CliRunner

from sibyl_cli import artifact
from sibyl_cli.client import SibylClient, SibylClientError
from sibyl_cli.common import DEFAULT_CONTENT_FILE_MAX_SIZE
from sibyl_cli.main import app

ID = "251a1472-db42-4779-9751-574eb196c8eb"
CONTENT = "# Notes\n\ncaf\u00e9  \n"
SNAPSHOT = {
    "artifact_id": ID,
    "revision": 1,
    "title": "Notes",
    "visibility": "private",
    "content": CONTENT,
    "sha256": "a" * 64,
    "author_id": "author",
}


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AsyncMock:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SIBYL_QUIET", "1")
    client = SibylClient(base_url="https://example.test/sub/api", auth_token="test")
    request = AsyncMock(return_value=SNAPSHOT)
    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(artifact, "get_client", lambda: client)
    return request


@pytest.mark.parametrize("args", [[], ["-"]])
def test_publish_stdin_defaults_to_private(api: AsyncMock, args: list[str]) -> None:
    result = CliRunner().invoke(app, ["publish", *args, "--title", "Notes"], input=CONTENT)
    assert result.exit_code == 0, result.output
    api.assert_awaited_once_with(
        "POST",
        "/artifacts",
        json={"title": "Notes", "content": CONTENT, "visibility": "private"},
        _buffer_pending=False,
        _replay_pending=False,
        _idempotency_key=ANY,
    )
    assert result.stdout == f"private https://example.test/sub/a/{ID}/1\n"


def test_publish_stdin_accepts_exact_byte_limit(api: AsyncMock) -> None:
    content = "\u00e9" * (DEFAULT_CONTENT_FILE_MAX_SIZE // 2)
    result = CliRunner().invoke(app, ["publish", "-t", "Notes"], input=content)
    assert result.exit_code == 0, result.output
    assert api.await_args.kwargs["json"]["content"] == content


def test_publish_stops_reading_oversized_stdin_before_decode(
    api: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    stream = BytesIO(b"a" * DEFAULT_CONTENT_FILE_MAX_SIZE + b"\xfftail")
    monkeypatch.setattr("sys.stdin", TextIOWrapper(stream))
    with pytest.raises(typer.BadParameter, match="too large"):
        artifact.publish(title="Notes", file="-")
    assert stream.tell() == DEFAULT_CONTENT_FILE_MAX_SIZE + 1
    api.assert_not_awaited()


def test_publish_utf8_across_file_prefix_boundary(api: AsyncMock, tmp_path: Path) -> None:
    file = tmp_path / "notes.md"
    content = "a" * 8191 + "\u00e9"
    file.write_bytes(content.encode())
    result = CliRunner().invoke(app, ["publish", str(file), "-t", "Notes"])
    assert result.exit_code == 0, result.output
    assert api.await_args.kwargs["json"]["content"] == content


def test_publish_file_revision_returns_full_local_link(api: AsyncMock, tmp_path: Path) -> None:
    file = tmp_path / "notes.md"
    file.write_bytes(CONTENT.encode())
    artifact.get_client().base_url = "http://localhost:3334/api"
    api.return_value = {**SNAPSHOT, "revision": 3, "visibility": "org"}
    result = CliRunner().invoke(
        app,
        [
            "publish",
            str(file),
            "-t",
            "Notes",
            "--artifact-id",
            ID,
            "--expected-revision",
            "2",
            "--visibility",
            "org",
            "--json",
        ],
    )
    assert result.exit_code == 0, result.output
    api.assert_awaited_once_with(
        "POST",
        "/artifacts",
        json={
            "title": "Notes",
            "content": CONTENT,
            "visibility": "org",
            "artifact_id": ID,
            "expected_revision": 2,
        },
        _buffer_pending=False,
        _replay_pending=False,
        _idempotency_key=ANY,
    )
    assert json.loads(result.stdout) == {
        **api.return_value,
        "web_url": f"http://localhost:3337/a/{ID}/3",
    }


def test_view_literal_text_only(api: AsyncMock) -> None:
    api.return_value = {**SNAPSHOT, "content": "[bold]<script>hello</script>\x1b[2J\n"}
    result = CliRunner().invoke(app, ["artifact", "view", ID, "1"])
    assert result.exit_code == 0, result.output
    api.assert_awaited_once_with("GET", f"/artifacts/{ID}/1", _replay_pending=False)
    assert result.stdout == "[bold]<script>hello</script>[2J\n"


def test_visibility_changes_only_one_revision(api: AsyncMock) -> None:
    api.return_value = {**SNAPSHOT, "visibility": "org"}
    result = CliRunner().invoke(app, ["artifact", "visibility", ID, "1", "org", "-j"])
    assert result.exit_code == 0, result.output
    api.assert_awaited_once_with(
        "PATCH",
        f"/artifacts/{ID}/1",
        json={"visibility": "org"},
        _buffer_pending=False,
        _replay_pending=False,
        _idempotency_key=ANY,
    )
    assert json.loads(result.stdout) == {
        **api.return_value,
        "web_url": f"https://example.test/sub/a/{ID}/1",
    }


def test_visibility_surfaces_author_denial(api: AsyncMock) -> None:
    api.side_effect = SibylClientError("author only", status_code=403)
    result = CliRunner().invoke(app, ["artifact", "visibility", ID, "1", "private"])
    assert result.exit_code == 1
    assert "author only" in result.output
    api.assert_awaited_once()


@pytest.mark.parametrize(
    "args",
    [
        ["publish", "-t", "Notes", "--visibility", "org"],
        ["artifact", "visibility", ID, "1", "org"],
    ],
)
@pytest.mark.parametrize("json_output", [False, True])
def test_failed_refresh_preserves_receipt(
    api: AsyncMock, args: list[str], json_output: bool
) -> None:
    receipt = {**SNAPSHOT, "visibility": "org"}
    api.side_effect = [receipt, SibylClientError("connection interrupted")]
    command = [*args, "--idempotency-key", "retry"]
    if json_output:
        command.append("--json")
    result = CliRunner().invoke(app, command, input=CONTENT)
    assert result.exit_code == 0, result.output
    api.assert_awaited_with("GET", f"/artifacts/{ID}/1", _replay_pending=False)
    assert "current visibility" in result.stderr
    url = f"https://example.test/sub/a/{ID}/1"
    if json_output:
        assert json.loads(result.stdout) == {
            **receipt,
            "receipt_visibility": "org",
            "visibility": None,
            "web_url": url,
        }
    else:
        assert result.stdout == f"unknown {url}\n"
        assert "org" in result.stderr


def test_retries_reuse_receipts_after_revocation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SIBYL_QUIET", "1")
    replay = AsyncMock()
    monkeypatch.setattr(SibylClient, "_maybe_replay_pending_writes", replay)
    receipts: dict[tuple[str, str, str], tuple[bytes, dict[str, object]]] = {}
    current = SNAPSHOT

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal current
        if request.method == "GET":
            assert request.url.path == f"/api/artifacts/{ID}/1"
            return httpx.Response(200, json=current)
        key = (request.method, request.url.path, request.headers["Idempotency-Key"])
        if key not in receipts:
            current = {**SNAPSHOT, "visibility": json.loads(request.content)["visibility"]}
            receipts[key] = (request.content, current)
        body, receipt = receipts[key]
        assert request.content == body
        return httpx.Response(200, json=receipt)

    def client() -> SibylClient:
        api = SibylClient(base_url="https://example.test/api", auth_token="test")
        api._client = httpx.AsyncClient(
            base_url=api.base_url, transport=httpx.MockTransport(respond)
        )
        return api

    monkeypatch.setattr(artifact, "get_client", client)

    def invoke(*args: str) -> dict[str, object]:
        result = CliRunner().invoke(app, [*args, "--json"], input=CONTENT)
        assert result.exit_code == 0, result.output
        return json.loads(result.stdout)

    publish = ["publish", "-t", "Notes", "--idempotency-key", "publish-1"]
    visibility = ["artifact", "visibility", ID, "1"]
    share = [*visibility, "org", "--idempotency-key", "share-1"]
    original = invoke(*publish)
    shared = invoke(*share)
    assert shared["visibility"] == "org"
    assert invoke(*visibility, "private", "--idempotency-key", "revoke-1") == original
    assert invoke(*publish) == original
    assert invoke(*share) == {**shared, "visibility": "private", "receipt_visibility": "org"}
    assert list(receipts) == [
        ("POST", "/api/artifacts", "publish-1"),
        ("PATCH", f"/api/artifacts/{ID}/1", "share-1"),
        ("PATCH", f"/api/artifacts/{ID}/1", "revoke-1"),
    ]
    assert current["visibility"] == "private"
    replay.assert_not_awaited()


@pytest.mark.parametrize(
    "args", [["publish", "-t", "Notes"], ["artifact", "visibility", ID, "1", "org"]]
)
def test_default_keys_are_fresh(api: AsyncMock, args: list[str]) -> None:
    for _ in range(2):
        result = CliRunner().invoke(app, args, input=CONTENT)
        assert result.exit_code == 0, result.output
    keys = {UUID(call.kwargs["_idempotency_key"]) for call in api.await_args_list}
    assert len(keys) == 2


@pytest.mark.parametrize(
    "args",
    [
        ["publish", "-t", "Notes"],
        ["artifact", "visibility", ID, "1", "org"],
        ["artifact", "view", ID, "1"],
    ],
)
def test_remote_http_sends_nothing(api: AsyncMock, args: list[str]) -> None:
    artifact.get_client().base_url = "http://localhost.example.test:3334/api"
    result = CliRunner().invoke(app, args, input=CONTENT)
    api.assert_not_awaited()
    assert result.exit_code == 1
    assert "HTTPS" in result.output
    assert CONTENT not in result.output


@pytest.mark.parametrize("host", ["127.0.0.2", "[::1]"])
def test_loopback_http_allows_publish(api: AsyncMock, host: str) -> None:
    artifact.get_client().base_url = f"http://{host}:3334/api"
    result = CliRunner().invoke(app, ["publish", "-t", "Notes"], input=CONTENT)
    assert result.exit_code == 0, result.output
    api.assert_awaited_once()


@pytest.mark.parametrize(
    ("args", "content"),
    [
        (["publish", "-t", "Notes"], b"  "),
        (["publish", "-t", "Notes"], b"\xff"),
        (["publish", "-t", "Notes"], b"binary\x00"),
        (["publish", "-t", "Notes", "--expected-revision", "2"], b"text"),
        (["publish", "-t", "Notes", "--idempotency-key", "  "], b"text"),
        (["publish", "-t", "Notes", "--idempotency-key", "bad\nkey"], b"text"),
        (["artifact", "visibility", ID, "1", "org", "--idempotency-key", "a" * 256], None),
        (["artifact", "view", "../another", "1"], None),
        (["artifact", "visibility", ID, "1", "public"], None),
    ],
)
def test_invalid_input_sends_nothing(
    api: AsyncMock, args: list[str], content: bytes | None
) -> None:
    result = CliRunner().invoke(app, args, input=content)
    assert result.exit_code == 2, result.output
    api.assert_not_awaited()
