"""Tests for task CLI commands."""

import json
import os
import sys
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from typer.testing import CliRunner

from sibyl_cli import pending_writes, task
from sibyl_cli.client import SibylClient, SibylClientError
from sibyl_cli.main import app


def test_validate_task_id_accepts_api_uuid() -> None:
    task_id = "13364346-8475-4664-8b52-eb963af2fda7"

    assert task._validate_task_id(task_id) == task_id


@patch("sibyl_cli.task.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.task.get_client")
def test_task_list_accepts_wide_table_mode(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    title = "Audit render pipeline end-to-end without title fragmentation"
    mock_client = MagicMock()
    mock_client.explore = AsyncMock(
        return_value={
            "entities": [
                {
                    "id": "task_123456789abc",
                    "name": title,
                    "metadata": {
                        "status": "todo",
                        "priority": "high",
                        "assignees": [],
                        "project_id": "project_123",
                    },
                }
            ],
            "total": 1,
        }
    )
    mock_get_client.return_value = mock_client

    runner = CliRunner()
    result = runner.invoke(task.app, ["list", "--wide", "--status", "todo"])

    assert result.exit_code == 0
    assert title in result.stdout
    mock_client.explore.assert_awaited_once()
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.task.get_client")
def test_task_complete_with_learnings_reports_queued_capture(
    mock_get_client: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.complete_task = AsyncMock(
        return_value={
            "success": True,
            "message": "Task completed with learnings captured",
            "data": {"status": "done", "learnings": "Reusable policy lesson"},
        }
    )
    mock_get_client.return_value = mock_client

    runner = CliRunner()
    result = runner.invoke(
        task.app,
        [
            "complete",
            "task_123456789abc",
            "--hours",
            "1.5",
            "--learnings",
            "Reusable policy lesson",
        ],
    )

    assert result.exit_code == 0
    assert "Task completed: task_123456789abc" in result.stdout
    assert "Task learning capture queued" in result.stdout
    mock_client.complete_task.assert_awaited_once_with(
        "task_123456789abc",
        1.5,
        "Reusable policy lesson",
    )


@patch("sibyl_cli.task.get_client")
def test_task_complete_with_cited_ids_reports_usage(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.complete_task = AsyncMock(
        return_value={
            "success": True,
            "message": "Task completed",
            "data": {
                "citation_usage": {
                    "cited_count": 2,
                    "stamped_count": 2,
                },
                "status": "done",
            },
        }
    )
    mock_get_client.return_value = mock_client

    runner = CliRunner()
    result = runner.invoke(
        task.app,
        [
            "complete",
            "task_123456789abc",
            "--cited",
            "decision-1,raw_memory:raw-1",
        ],
    )

    assert result.exit_code == 0
    assert "Citations recorded: 2/2" in result.stdout
    mock_client.complete_task.assert_awaited_once_with(
        "task_123456789abc",
        None,
        None,
        cited_ids=["decision-1", "raw_memory:raw-1"],
    )


@patch("sibyl_cli.task.get_client")
def test_task_complete_accepts_note_alias(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.complete_task = AsyncMock(return_value={"success": True})
    mock_get_client.return_value = mock_client

    runner = CliRunner()
    result = runner.invoke(task.app, ["complete", "task_123456789abc", "--note", "Alias lesson"])

    assert result.exit_code == 0
    mock_client.complete_task.assert_awaited_once_with(
        "task_123456789abc",
        None,
        "Alias lesson",
    )


@patch("sibyl_cli.task.get_client")
def test_task_complete_reads_learnings_file(
    mock_get_client: MagicMock,
    tmp_path: Path,
) -> None:
    learnings_file = tmp_path / "learnings.md"
    learnings_file.write_text("File-based lesson\n", encoding="utf-8")
    mock_client = MagicMock()
    mock_client.complete_task = AsyncMock(return_value={"success": True})
    mock_get_client.return_value = mock_client

    runner = CliRunner()
    result = runner.invoke(
        task.app,
        [
            "complete",
            "task_123456789abc",
            "--learnings-file",
            str(learnings_file),
        ],
    )

    assert result.exit_code == 0
    assert "Task learning capture queued" in result.stdout
    mock_client.complete_task.assert_awaited_once_with(
        "task_123456789abc",
        None,
        "File-based lesson",
    )


@pytest.mark.parametrize(
    "args",
    [
        ["complete", "task_123456789abc"],
        ["create", "--title", "A task", "--project", "project_1"],
        ["update", "task_123456789abc", "--priority", "high"],
    ],
)
def test_an_optional_text_left_out_never_waits_on_an_open_stdin(
    args: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Agents and background shells run commands on a pipe nobody ever closes."""
    client = MagicMock()
    for method in ("complete_task", "create_task", "update_task"):
        setattr(client, method, AsyncMock(return_value={"success": True, "id": "task_1"}))
    monkeypatch.setattr(task, "get_client", lambda: client)
    read_end, write_end = os.pipe()
    finished: list[int] = []

    def run() -> None:
        try:
            task.app(args)
        except SystemExit as stopped:
            finished.append(stopped.code)

    with os.fdopen(read_end, encoding="utf-8") as open_stdin:
        monkeypatch.setattr(sys, "stdin", open_stdin)
        command = threading.Thread(target=run, daemon=True)
        command.start()
        command.join(10)
        still_waiting = command.is_alive()
        os.close(write_end)
        command.join(10)

    assert not still_waiting, "the command waited for a stdin that never ends"
    assert finished == [0]


@patch("sibyl_cli.task.get_client")
def test_task_complete_reads_learnings_from_stdin_when_asked(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.complete_task = AsyncMock(return_value={"success": True})
    mock_get_client.return_value = mock_client

    result = CliRunner().invoke(
        task.app, ["complete", "task_123456789abc", "--learnings", "-"], input="Piped lesson\n"
    )

    assert result.exit_code == 0
    mock_client.complete_task.assert_awaited_once_with("task_123456789abc", None, "Piped lesson")


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        (
            {"error": "conflict", "message": "The operation conflicts with the current state."},
            "The task changed since revision 3. Nothing was written.",
        ),
        (
            {
                "error": "revision_conflict",
                "message": "The memory changed.",
                "details": {"expected": "3", "actual": "5"},
            },
            "The task changed since revision 3 and is now at revision 5. Nothing was written.",
        ),
    ],
)
@pytest.mark.parametrize(
    "command", [["archive", "--yes"], ["complete"], ["update", "--title", "T"]]
)
def test_a_stale_revision_is_reported_and_never_queued(
    command: list[str], answer: dict[str, object], said: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server refused it for good, so a queued copy could only nag later commands."""

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/auth/replay-identity":
            return httpx.Response(404, json={"detail": "Not Found"})
        return httpx.Response(409, json=answer)

    client = SibylClient(base_url="http://testserver/api", auth_token="token")
    client._client = httpx.AsyncClient(
        base_url=client.base_url, transport=httpx.MockTransport(respond)
    )
    monkeypatch.setattr(task, "get_client", lambda: client)
    verb, *options = command

    result = CliRunner().invoke(
        task.app,
        [verb, "13364346-8475-4664-8b52-eb963af2fda7", *options, "--expected-revision", "3"],
    )

    assert result.exit_code == 1
    assert said in " ".join(result.output.split())
    assert pending_writes.list_pending_writes() == []


@patch("sibyl_cli.task.get_client")
def test_task_note_reads_content_file(
    mock_get_client: MagicMock,
    tmp_path: Path,
) -> None:
    content_file = tmp_path / "diag.md"
    content_file.write_text("Root cause breadcrumb\n", encoding="utf-8")
    mock_client = MagicMock()
    mock_client.create_note = AsyncMock(
        return_value={
            "success": True,
            "id": "note-1",
            "mutation_receipt": {
                "operation_id": "note-op-1",
                "applied": True,
                "revision": 1,
            },
        }
    )
    mock_get_client.return_value = mock_client

    runner = CliRunner()
    result = runner.invoke(
        task.app,
        [
            "note",
            "task_123456789abc",
            "--content-file",
            str(content_file),
            "--assistant",
            "--author",
            "Nova",
        ],
    )

    assert result.exit_code == 0
    mock_client.create_note.assert_awaited_once_with(
        "task_123456789abc",
        "Root cause breadcrumb",
        "agent",
        "Nova",
    )
    assert "Revision: 1" in result.stdout
    assert "Operation: note-op-1 (applied)" in result.stdout


@patch("sibyl_cli.task.get_client")
def test_task_note_reads_content_from_stdin(
    mock_get_client: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.create_note = AsyncMock(return_value={"success": True})
    mock_get_client.return_value = mock_client

    runner = CliRunner()
    result = runner.invoke(
        task.app,
        ["note", "task_123456789abc", "-"],
        input="Piped breadcrumb\n",
    )

    assert result.exit_code == 0
    mock_client.create_note.assert_awaited_once_with(
        "task_123456789abc",
        "Piped breadcrumb",
        "user",
        "",
    )


@patch("sibyl_cli.task.get_client")
def test_task_start_accepts_short_prefix(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.resolve_id_prefix = AsyncMock(
        return_value={"matches": [{"id": "task_123456789abc"}]}
    )
    mock_client.start_task = AsyncMock(return_value={"success": True})
    mock_get_client.return_value = mock_client

    runner = CliRunner()
    result = runner.invoke(task.app, ["start", "123456", "--json"])

    assert result.exit_code == 0
    mock_client.resolve_id_prefix.assert_awaited_once_with("123456", entity_type="task")
    mock_client.start_task.assert_awaited_once_with("task_123456789abc", None)


@patch("sibyl_cli.task.get_client")
def test_task_start_forwards_expected_revision_and_prints_receipt(
    mock_get_client: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.start_task = AsyncMock(
        return_value={
            "success": True,
            "mutation_receipt": {
                "operation_id": "start-1",
                "applied": True,
                "revision": 8,
            },
        }
    )
    mock_get_client.return_value = mock_client
    mock_client.resolve_id_prefix = AsyncMock(
        return_value={"matches": [{"id": "task_123456789abc"}]}
    )
    mock_client.get_entity = AsyncMock(
        return_value={
            "id": "task_123456789abc",
            "name": "Revision-aware task",
            "entity_type": "task",
            "metadata": {"status": "doing"},
        }
    )

    result = CliRunner().invoke(
        task.app,
        ["start", "123456", "--expected-revision", "7"],
    )

    assert result.exit_code == 0
    mock_client.start_task.assert_awaited_once_with(
        "task_123456789abc",
        None,
        expected_revision=7,
    )
    assert "Revision: 8" in result.stdout
    assert "Operation: start-1 (applied)" in result.stdout


@patch("sibyl_cli.task.get_client")
def test_task_complete_json_preserves_api_policy_metadata(
    mock_get_client: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.complete_task = AsyncMock(
        return_value={
            "success": False,
            "message": "task learning capture denied: unverified_membership",
            "data": {"policy_reason": "unverified_membership"},
        }
    )
    mock_get_client.return_value = mock_client

    runner = CliRunner()
    result = runner.invoke(
        task.app,
        [
            "complete",
            "task_123456789abc",
            "--learnings",
            "Denied lesson",
            "--json",
        ],
    )

    # A denied completion is a failure on --json too, and the payload still
    # carries the policy metadata a caller needs to act on it.
    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["data"]["policy_reason"] == "unverified_membership"


@patch("sibyl_cli.task.get_client")
def test_task_archive_stdin_json_reports_failed_ids(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.resolve_id_prefix = AsyncMock(
        side_effect=SibylClientError(
            "No task ID matches prefix: not-a-task",
            status_code=404,
            detail="No task ID matches prefix: not-a-task",
        )
    )
    mock_client.archive_task = AsyncMock(
        side_effect=[
            {"success": True},
            {"success": False, "message": "already archived"},
        ]
    )
    mock_get_client.return_value = mock_client

    runner = CliRunner()
    result = runner.invoke(
        task.app,
        ["archive", "--stdin", "--yes", "--json"],
        input="task_123456789abc\nnot-a-task\n13364346-8475-4664-8b52-eb963af2fda7\n",
    )

    assert result.exit_code == 1
    payload = json.loads(result.stdout)
    assert payload["total"] == 3
    assert payload["archived"] == 1
    assert payload["failed"] == 2
    assert payload["failed_ids"] == ["not-a-task", "13364346-8475-4664-8b52-eb963af2fda7"]
    assert [item["id"] for item in payload["results"]] == [
        "task_123456789abc",
        "not-a-task",
        "13364346-8475-4664-8b52-eb963af2fda7",
    ]
    mock_client.archive_task.assert_any_await("task_123456789abc", None)
    mock_client.archive_task.assert_any_await("13364346-8475-4664-8b52-eb963af2fda7", None)
    assert mock_client.archive_task.await_count == 2


@patch("sibyl_cli.task.get_client")
def test_task_archive_exits_non_zero_when_client_rejects_the_id(
    mock_get_client: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.archive_task = AsyncMock(
        side_effect=SibylClientError(
            "API error: not_found",
            status_code=404,
            detail="Task not found",
        )
    )
    mock_get_client.return_value = mock_client

    result = CliRunner().invoke(task.app, ["archive", "task_123456789abc"])

    assert result.exit_code == 1
    assert "Failed" in result.output


@patch("sibyl_cli.task.get_client")
def test_task_archive_bulk_exits_non_zero_when_every_id_fails(
    mock_get_client: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.archive_task = AsyncMock(
        side_effect=[
            {"success": False, "message": "already archived"},
            {"success": False, "message": "already archived"},
        ]
    )
    mock_get_client.return_value = mock_client

    result = CliRunner().invoke(
        task.app,
        ["archive", "--stdin", "--yes"],
        input="task_123456789abc\ntask_abcdef123456\n",
    )

    assert result.exit_code == 1
    assert "Failed: 2 task(s)" in result.output


@patch("sibyl_cli.task.get_client")
def test_task_archive_stdin_accepts_uuid_ids(mock_get_client: MagicMock) -> None:
    task_id = "13364346-8475-4664-8b52-eb963af2fda7"
    mock_client = MagicMock()
    mock_client.archive_task = AsyncMock(return_value={"success": True})
    mock_get_client.return_value = mock_client

    runner = CliRunner()
    result = runner.invoke(
        task.app,
        ["archive", "--stdin", "--yes", "--json"],
        input=f"{task_id}\ntask_123456789abc\n",
    )

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["archived"] == 2
    assert payload["failed_ids"] == []
    mock_client.archive_task.assert_any_await(task_id, None)
    mock_client.archive_task.assert_any_await("task_123456789abc", None)


@patch("sibyl_cli.task.resolve_project_from_cwd", return_value="project_here")
@patch("sibyl_cli.task.get_client")
def test_an_epic_prefix_lists_its_tasks_from_any_directory(
    mock_get_client: MagicMock, _project: MagicMock
) -> None:
    epic_id = "epic_123456789abc"
    listed = {"id": "t1", "metadata": {"epic_id": epic_id, "project_id": "project_elsewhere"}}
    client = mock_get_client.return_value
    client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": epic_id}]})
    client.explore = AsyncMock(return_value={"entities": [listed], "total": 1})

    result = CliRunner().invoke(task.app, ["list", "--epic", "epic_1234", "--json"])

    assert result.exit_code == 0, result.output
    assert "t1" in result.stdout
    assert client.explore.await_args.kwargs["epic"] == epic_id
    assert client.explore.await_args.kwargs["project"] is None


@patch("sibyl_cli.task.get_client")
def test_an_epic_prefix_is_resolved_before_a_write(mock_get_client: MagicMock) -> None:
    epic_id, task_id = "epic_123456789abc", "13364346-8475-4664-8b52-eb963af2fda7"
    client = mock_get_client.return_value
    client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": epic_id}]})
    client.create_task = AsyncMock(return_value={"success": True, "id": task_id})
    client.update_task = AsyncMock(return_value={"success": True, "data": {}})

    created = CliRunner().invoke(task.app, ["create", "--title", "T", "-p", "p", "-e", "epic_1234"])
    updated = CliRunner().invoke(task.app, ["update", task_id, "-e", "epic_1234"])

    assert (created.exit_code, updated.exit_code) == (0, 0), created.output + updated.output
    assert client.create_task.await_args.kwargs["epic_id"] == epic_id
    assert client.update_task.await_args.kwargs["epic_id"] == epic_id


@patch("sibyl_cli.task.get_client")
def test_short_dependency_ids_are_resolved_before_a_write(mock_get_client: MagicMock) -> None:
    """`task list` prints short IDs, and the server only knows whole ones."""
    task_id, full = "13364346-8475-4664-8b52-eb963af2fda7", "task_123456789abc"
    other = "6f1d2c3b-8475-4664-8b52-eb963af2fda7"
    client = mock_get_client.return_value
    client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": full}]})
    client.create_task = AsyncMock(return_value={"success": True, "id": task_id})
    client.update_task = AsyncMock(return_value={"success": True, "data": {}})

    created = CliRunner().invoke(
        task.app, ["create", "--title", "T", "-p", "p", "--depends-on", f"task_1234, {other}"]
    )
    updated = CliRunner().invoke(
        task.app, ["update", task_id, "--add-dep", "task_1234", "--remove-dep", other]
    )

    assert (created.exit_code, updated.exit_code) == (0, 0), created.output + updated.output
    assert client.create_task.await_args.kwargs["depends_on"] == [full, other]
    assert client.update_task.await_args.kwargs["add_depends_on"] == [full]
    assert client.update_task.await_args.kwargs["remove_depends_on"] == [other]


@patch("sibyl_cli.task.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.task.get_client")
def test_a_text_search_for_tasks_stays_inside_the_search_limit(
    mock_get_client: MagicMock, _project: MagicMock
) -> None:
    client = mock_get_client.return_value
    client.search = AsyncMock(return_value={"results": []})

    result = CliRunner().invoke(task.app, ["list", "-q", "pool", "--limit", "200", "--page", "2"])

    assert result.exit_code == 0, result.output
    asked = client.search.await_args.kwargs
    assert (asked["limit"], asked["offset"]) == (50, 50), "the second page starts after the first"


@patch("sibyl_cli.task.get_client")
def test_the_old_hours_flag_fails_instead_of_printing_help(mock_get_client: MagicMock) -> None:
    result = CliRunner().invoke(app, ["task", "complete", "task_123456789abc", "-h", "2"])

    assert result.exit_code == 2
    mock_get_client.assert_not_called()
