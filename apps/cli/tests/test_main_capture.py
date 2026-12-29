"""Tests for the root-level capture command."""

import json
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from sibyl_cli import memory_views
from sibyl_cli.client import SibylClient, SibylClientError
from sibyl_cli.command_support import parse_id_args
from sibyl_cli.main import app

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")


class _FakeClientContext:
    def __init__(self, client: MagicMock) -> None:
        self._client = client

    async def __aenter__(self) -> MagicMock:
        return self._client

    async def __aexit__(self, exc_type, exc, tb) -> None:  # type: ignore[no-untyped-def]
        return None


def _mock_capture_client(entity_id: str = "entity_123") -> MagicMock:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={"id": "raw_123", "source_id": "cli:manual"}
    )
    mock_client.create_entity = AsyncMock(return_value={"id": entity_id})
    mock_client.explore = AsyncMock(return_value={"entities": []})
    return mock_client


def _strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", text)


def test_parse_id_args_accepts_csv_and_positional_values() -> None:
    assert parse_id_args(["raw-1,raw-2", "raw-2", "raw-3"]) == [
        "raw-1",
        "raw-2",
        "raw-3",
    ]


@patch("sibyl_cli.memory_admin.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory_admin.get_client")
def test_cite_command_records_cited_memories(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.cite_memory = AsyncMock(
        return_value={
            "usage": {
                "cited_count": 2,
                "excluded_count": 0,
                "stamped_count": 2,
            }
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["cite", "decision-1,raw_memory:raw-1"])

    assert result.exit_code == 0
    assert "Recorded 2/2 cited memories" in result.stdout
    mock_client.cite_memory.assert_awaited_once_with(
        ["decision-1", "raw_memory:raw-1"],
        project_id="project_123",
        source_surface="cli_cite",
        metadata={"command": "sibyl cite", "misled": False},
        misled=False,
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory_admin.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.memory_admin.get_client")
def test_cite_command_records_misleading_feedback(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.cite_memory = AsyncMock(
        return_value={
            "usage": {
                "cited_count": 1,
                "excluded_count": 0,
                "stamped_count": 1,
            }
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(app, ["cite", "decision-1", "--misled"])

    assert result.exit_code == 0
    assert "Recorded 1/1 misleading memories" in result.stdout
    mock_client.cite_memory.assert_awaited_once_with(
        ["decision-1"],
        project_id=None,
        source_surface="cli_cite_misled",
        metadata={"command": "sibyl cite", "misled": True},
        misled=True,
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@pytest.mark.asyncio
async def test_memory_inspect_client_url_encodes_source_id() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={"id": "memory-1"})  # type: ignore[method-assign]

    data = await client.memory_inspect("source/provenance:1")

    assert data == {"id": "memory-1"}
    client._request.assert_awaited_once_with(  # type: ignore[attr-defined]
        "GET",
        "/memory/inspect/source%2Fprovenance%3A1",
    )


@pytest.mark.asyncio
async def test_memory_blame_client_url_encodes_source_id() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={"source": {"id": "memory-1"}})  # type: ignore[method-assign]

    data = await client.memory_blame("source/provenance:1")

    assert data == {"source": {"id": "memory-1"}}
    client._request.assert_awaited_once_with(  # type: ignore[attr-defined]
        "GET",
        "/memory/blame/source%2Fprovenance%3A1",
    )


@pytest.mark.asyncio
async def test_correct_memory_client_encodes_id_and_sends_revision_contract() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={"applied": True})  # type: ignore[method-assign]

    data = await client.correct_memory(
        "source/provenance:1",
        action="revise",
        reason="Clarify the canonical body",
        revised_content="Corrected body",
        expected_revision=2,
    )

    assert data == {"applied": True}
    client._request.assert_awaited_once_with(  # type: ignore[attr-defined]
        "POST",
        "/memory/inspect/source%2Fprovenance%3A1/corrections",
        json={
            "action": "revise",
            "reason": "Clarify the canonical body",
            "replacement_source_id": None,
            "duplicate_of_source_id": None,
            "revised_content": "Corrected body",
            "expected_revision": 2,
            "metadata": {"command": "sibyl correct"},
        },
    )


@pytest.mark.asyncio
async def test_source_import_status_client_url_encodes_import_id() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={"import_id": "import-1"})  # type: ignore[method-assign]

    data = await client.source_import_status("import/run:1")

    assert data == {"import_id": "import-1"}
    client._request.assert_awaited_once_with(  # type: ignore[attr-defined]
        "GET",
        "/memory/source-imports/import%2Frun%3A1",
    )


@pytest.mark.asyncio
async def test_memory_space_access_client_url_encodes_space_id() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={"allowed": True})  # type: ignore[method-assign]

    data = await client.preview_memory_space_access(
        space_id="space/with/slash",
        target_principal_type="agent",
        target_principal_id="agent:nova",
        additional_space_ids=["space-2"],
        limit=25,
    )

    assert data == {"allowed": True}
    client._request.assert_awaited_once_with(  # type: ignore[attr-defined]
        "POST",
        "/memory/spaces/space%2Fwith%2Fslash/members/preview",
        json={
            "target_principal_type": "agent",
            "target_principal_id": "agent:nova",
            "additional_space_ids": ["space-2"],
            "limit": 25,
        },
    )


@pytest.mark.asyncio
async def test_team_client_methods_url_encode_references() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={"success": True})  # type: ignore[method-assign]

    await client.add_team_member(
        team_id="team/alpha",
        user_id="00000000-0000-0000-0000-000000000001",
        role="admin",
    )
    await client.link_team_project(
        team_id="team/alpha",
        project_id="project/alpha",
        role="project_maintainer",
    )
    await client.unlink_team_project(team_id="team/alpha", project_id="project/alpha")

    client._request.assert_any_await(  # type: ignore[attr-defined]
        "POST",
        "/teams/team%2Falpha/members",
        json={
            "user_id": "00000000-0000-0000-0000-000000000001",
            "role": "admin",
        },
    )
    client._request.assert_any_await(  # type: ignore[attr-defined]
        "POST",
        "/teams/team%2Falpha/projects",
        json={"project_id": "project/alpha", "role": "project_maintainer"},
    )
    client._request.assert_any_await(  # type: ignore[attr-defined]
        "DELETE",
        "/teams/team%2Falpha/projects/project%2Falpha",
    )


@pytest.mark.asyncio
async def test_create_api_key_client_posts_scope_restrictions() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={"id": "key-1"})  # type: ignore[method-assign]

    data = await client.create_api_key(
        name="Scoped key",
        live=True,
        scopes=["mcp"],
        project_ids=["project-alpha"],
        memory_space_ids=["00000000-0000-0000-0000-000000000003"],
    )

    assert data == {"id": "key-1"}
    client._request.assert_awaited_once_with(  # type: ignore[attr-defined]
        "POST",
        "/auth/api-keys",
        json={
            "name": "Scoped key",
            "live": True,
            "scopes": ["mcp"],
            "project_ids": ["project-alpha"],
            "memory_space_ids": ["00000000-0000-0000-0000-000000000003"],
        },
    )


@pytest.mark.asyncio
async def test_memory_review_drain_client_posts_contract() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={"scanned_count": 1})  # type: ignore[method-assign]

    data = await client.drain_reflection_review(
        dry_run=False,
        limit=25,
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        project="project_123",
        related_to=["task_123"],
        confidence_threshold=0.85,
        archive_exceptions=True,
        archive_exception_reasons=["duplicate_candidate"],
    )

    assert data == {"scanned_count": 1}
    client._request.assert_awaited_once_with(  # type: ignore[attr-defined]
        "POST",
        "/memory/reflection/review/drain",
        json={
            "dry_run": False,
            "limit": 25,
            "related_to": ["task_123"],
            "archive_exceptions": True,
            "archive_exception_reasons": ["duplicate_candidate"],
            "promote_to_scope": "project",
            "promote_to_scope_key": "project_123",
            "project": "project_123",
            "confidence_threshold": 0.85,
        },
    )


@pytest.mark.asyncio
async def test_reflection_dream_client_posts_query_contract() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={"job_id": "reflection_dream:org-1"})  # type: ignore[method-assign]

    data = await client.enqueue_reflection_dream_cycle(
        dry_run=False,
        source_limit=12,
        candidate_limit=34,
    )

    assert data == {"job_id": "reflection_dream:org-1"}
    client._request.assert_awaited_once_with(  # type: ignore[attr-defined]
        "POST",
        "/jobs/reflection-dream",
        params={
            "dry_run": False,
            "source_limit": 12,
            "candidate_limit": 34,
        },
    )


@pytest.mark.asyncio
async def test_jobs_client_lists_function_filter() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={"jobs": []})  # type: ignore[method-assign]

    data = await client.list_jobs(function="run_reflection_dream_cycle", limit=7)

    assert data == {"jobs": []}
    client._request.assert_awaited_once_with(  # type: ignore[attr-defined]
        "GET",
        "/jobs",
        params={"limit": 7, "function": "run_reflection_dream_cycle"},
    )


@pytest.mark.asyncio
async def test_synthesis_plan_client_posts_contract() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={"run_id": "synthesis:1"})  # type: ignore[method-assign]

    data = await client.synthesis_plan(
        goal="Write roadmap",
        output_type="roadmap",
        seed_query="v0.9 roadmap",
        project="project-sibyl",
        required_sections=[
            {
                "title": "Current State",
                "prompt": "Describe the current state.",
                "required_source_ids": ["source-1"],
            }
        ],
    )

    assert data == {"run_id": "synthesis:1"}
    client._request.assert_awaited_once_with(  # type: ignore[attr-defined]
        "POST",
        "/synthesis/plan",
        json={
            "goal": "Write roadmap",
            "output_type": "roadmap",
            "entity_ids": [],
            "decision_ids": [],
            "task_ids": [],
            "artifact_ids": [],
            "required_sections": [
                {
                    "title": "Current State",
                    "prompt": "Describe the current state.",
                    "required_source_ids": ["source-1"],
                }
            ],
            "max_sections": 6,
            "include_neighborhoods": True,
            "seed_query": "v0.9 roadmap",
            "project": "project-sibyl",
        },
    )


@pytest.mark.asyncio
async def test_synthesis_draft_client_posts_remember_contract() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={"artifact": {"artifact_id": "artifact:1"}})  # type: ignore[method-assign]

    await client.synthesis_draft(
        goal="Write roadmap",
        output_format="json",
        remember=True,
        memory_scope="project",
        scope_key="project-sibyl",
        tags=["roadmap"],
    )

    client._request.assert_awaited_once()
    payload = client._request.await_args.kwargs["json"]  # type: ignore[attr-defined]
    assert payload["output_format"] == "json"
    assert payload["remember"] is True
    assert payload["memory_scope"] == "project"
    assert payload["scope_key"] == "project-sibyl"
    assert payload["tags"] == ["roadmap"]


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.memory.get_client")
def test_remember_command_waits_for_direct_readiness(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = _mock_capture_client("pattern_123")
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["remember", "Waitable Pattern", "Pattern body", "--kind", "pattern", "--wait-searchable"],
    )

    assert result.exit_code == 0
    mock_client.remember_raw_memory.assert_awaited_once()
    payload = mock_client.create_entity.await_args.kwargs
    assert payload["name"] == "Waitable Pattern"
    assert payload["content"] == "Pattern body"
    assert payload["entity_type"] == "pattern"
    assert payload["sync"] is True
    assert payload["metadata"]["capture_mode"] == "remember"
    assert "Remembered pattern" in result.stdout
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_uses_full_memory_pipeline_with_active_task_link(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = _mock_capture_client("decision_123")
    mock_client.explore = AsyncMock(return_value={"entities": [{"id": "task_active"}]})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["remember", "Capture active task", "Write raw and graph memory.", "--kind", "decision"],
    )

    assert result.exit_code == 0
    raw_payload = mock_client.remember_raw_memory.await_args.kwargs
    graph_payload = mock_client.create_entity.await_args.kwargs
    assert raw_payload["raw_content"] == "Write raw and graph memory."
    assert raw_payload["metadata"]["project_id"] == "project_123"
    assert raw_payload["provenance"]["related_to"] == ["task_active"]
    assert graph_payload["metadata"]["project_id"] == "project_123"
    assert graph_payload["metadata"]["raw_memory_id"] == "raw_123"
    assert graph_payload["related_to"] == ["task_active"]
    mock_client.explore.assert_awaited_once_with(
        mode="list",
        types=["task"],
        status="doing",
        project="project_123",
        limit=2,
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
@pytest.mark.parametrize(
    ("given", "piped", "answer", "shown"),
    [
        (["Thirty days."], None, (409, "constraint_violation"), False),
        (["-"], "Thirty days.\n", (409, "constraint_violation"), True),
        ([], "Thirty days.", (409, "constraint_violation"), True),
        ([], "Thirty days.", (403, "project_access_denied"), True),
        ([], "Thirty days.", (422, None), True),
        # The queue keeps these, and sends them again.
        ([], "Thirty days.", (503, None), False),
        ([], "Thirty days.", (None, None), False),
    ],
)
def test_remember_gives_refused_text_back_when_it_was_piped(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
    given: list[str],
    piped: str | None,
    answer: tuple[int | None, str | None],
    shown: bool,
) -> None:
    """Nothing was saved, and a pipe can't be read again."""
    client = _mock_capture_client()
    message, (status, code) = "This can't be saved.", answer
    client.remember_raw_memory.side_effect = SibylClientError(
        message, status_code=status, detail=message, error_code=code
    )
    mock_get_client.return_value = _FakeClientContext(client)

    result = CliRunner().invoke(app, ["remember", "Session length", *given], input=piped)

    assert result.exit_code == 1
    printed = " ".join(_strip_ansi(result.stderr).split())
    assert message in printed
    assert ("Your text, to save it again: Thirty days." in printed) is shown
    client.create_entity.assert_not_called()


@patch("sibyl_cli.memory.get_client")
def test_remember_command_rejects_symlink_content_file(
    mock_get_client: MagicMock,
    tmp_path: Path,
) -> None:
    target = tmp_path / "snippet.md"
    target.write_text("Secret-ish content", encoding="utf-8")
    link = tmp_path / "snippet-link.md"
    link.symlink_to(target)
    mock_client = MagicMock()
    mock_client.create_entity = AsyncMock(return_value={"id": "episode_123"})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["remember", "Snippet", "--content-file", str(link)])

    assert result.exit_code == 1
    assert "Refusing to read through a symlink" in result.output
    mock_client.create_entity.assert_not_called()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_records_links(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={
            "id": "raw_123",
            "source_id": "cli:manual",
            "policy_reason": "private_principal_bound",
            "mutation_receipt": {
                "operation_id": "remember-1",
                "applied": True,
                "revision": 1,
            },
        }
    )
    mock_client.create_entity = AsyncMock(return_value={"id": "decision_123", "revision": 1})
    mock_client.explore = AsyncMock(return_value={"entities": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "remember",
            "Use context packs",
            "Agents should receive grouped memory before building.",
            "--kind",
            "decision",
            "--tags",
            "agents,context",
            "--related-to",
            "plan_1,idea_2",
        ],
    )

    assert result.exit_code == 0
    mock_client.remember_raw_memory.assert_awaited_once_with(
        title="Use context packs",
        raw_content="Agents should receive grouped memory before building.",
        source_id=None,
        memory_scope=None,
        scope_key=None,
        diary=False,
        agent_id=None,
        project_id=None,
        tags=["agents", "context"],
        metadata={
            "capture_mode": "remember",
            "capture_surface": "cli",
            "remember_kind": "decision",
            "project_id": "project_123",
        },
        provenance={
            "remember_kind": "decision",
            "related_to": ["plan_1", "idea_2"],
        },
        capture_surface="cli",
        expires_in=None,
    )
    mock_client.create_entity.assert_awaited_once_with(
        name="Use context packs",
        content="Agents should receive grouped memory before building.",
        entity_type="decision",
        languages=None,
        tags=["agents", "context"],
        related_to=["plan_1", "idea_2"],
        metadata={
            "capture_mode": "remember",
            "capture_surface": "cli",
            "remember_kind": "decision",
            "project_id": "project_123",
            "memory_scope": "private",
            "raw_memory_id": "raw_123",
            "raw_source_id": "cli:manual",
            "raw_policy_reason": "private_principal_bound",
        },
        sync=False,
        skip_conflicts=False,
        retrieval_keys=None,
        scope_from_default=True,
    )
    mock_client.explore.assert_awaited_once_with(
        mode="list",
        types=["task"],
        status="doing",
        project="project_123",
        limit=2,
    )
    assert "Saved decision" in result.stdout
    assert "Revision: 1" in result.stdout
    assert "Operation: remember-1 (applied)" in result.stdout
    assert "Policy: private_principal_bound" in result.stdout
    mock_resolve_project_from_cwd.assert_called_once_with()


@pytest.mark.parametrize(
    ("waits", "status", "said", "never"),
    [
        (False, "queued", ["Queued decision", "remember-1 (queued)"], ["Saved", "applied"]),
        (True, "complete", ["Remembered decision", "remember-1 (applied)"], ["ueued"]),
    ],
    ids=["queued", "stored at once"],
)
@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.memory.get_client")
def test_remember_says_what_a_server_of_1_8_0_did_with_the_entry(
    mock_get_client: MagicMock,
    _project: MagicMock,
    waits: bool,
    status: str,
    said: list[str],
    never: list[str],
) -> None:
    """It stores the capture at once, but the entry only for a caller that waits."""
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={
            "id": "raw_123",
            "mutation_receipt": {
                "operation_id": "remember-1",
                "applied": True,
                "revision": 1,
                "affected_records": ["raw_memory:raw_123"],
            },
        }
    )
    mock_client.create_entity = AsyncMock(
        return_value={
            "id": "decision_123",
            "revision": None,
            "background_jobs": {"entity_create": {"status": status}},
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    command = ["remember", "Lanes", "They drain.", "--kind", "decision"]
    result = CliRunner().invoke(app, [*command, *(["--wait-searchable"] if waits else [])])

    assert result.exit_code == 0
    assert mock_client.create_entity.await_args.kwargs["sync"] is waits
    assert [text for text in said if text not in result.stdout] == []
    assert [text for text in never if text in result.stdout] == []


@pytest.mark.parametrize("left_out", [None, {"description": "[b] Zebrafinch", "tags": ["é"]}])
@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_shows_what_a_shared_entry_no_longer_holds(
    mock_get_client: MagicMock, _project: MagicMock, left_out: dict[str, object] | None
) -> None:
    mock_client = _mock_capture_client()
    mock_client.create_entity.return_value |= {"left_out": left_out}
    mock_get_client.return_value = _FakeClientContext(mock_client)

    command = ["remember", "Plan", "For all.", "--kind", "decision", "--scope", "project"]
    shown = CliRunner().invoke(app, command)
    as_json = CliRunner().invoke(app, [*command, "--json"])

    assert (shown.exit_code, as_json.exit_code) == (0, 0)
    assert ("Only you could read this entry" in shown.stdout) is bool(left_out)
    assert ("description: [b] Zebrafinch\n" in shown.stdout) is bool(left_out)
    assert ('tags: ["é"]\n' in shown.stdout) is bool(left_out)
    assert json.loads(as_json.stdout).get("left_out") == left_out


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_accepts_content_option(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(return_value={"id": "raw_123"})
    mock_client.create_entity = AsyncMock(return_value={"id": "episode_123"})
    mock_client.explore = AsyncMock(return_value={"entities": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["remember", "Option memory", "--content", "Option body"])

    assert result.exit_code == 0
    mock_client.remember_raw_memory.assert_awaited_once()
    assert mock_client.remember_raw_memory.await_args.kwargs["raw_content"] == "Option body"
    mock_client.create_entity.assert_awaited_once()
    assert mock_client.create_entity.await_args.kwargs["content"] == "Option body"
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_reads_content_file(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
    tmp_path: Path,
) -> None:
    content_file = tmp_path / "decision.md"
    content_file.write_text("File decision body\n", encoding="utf-8")
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(return_value={"id": "raw_123"})
    mock_client.create_entity = AsyncMock(return_value={"id": "decision_123"})
    mock_client.explore = AsyncMock(return_value={"entities": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["remember", "File memory", "--content-file", str(content_file), "--kind", "decision"],
    )

    assert result.exit_code == 0
    assert mock_client.remember_raw_memory.await_args.kwargs["raw_content"] == "File decision body"
    assert mock_client.create_entity.await_args.kwargs["content"] == "File decision body"
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_writes_project_raw_source_before_graph_entity(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    events: list[tuple[str, dict[str, object]]] = []

    async def remember_raw_memory(**kwargs: object) -> dict[str, str]:
        events.append(("raw", dict(kwargs)))
        return {"id": "raw_project_123", "source_id": "cli:manual"}

    async def create_entity(**kwargs: object) -> dict[str, str]:
        events.append(("graph", dict(kwargs)))
        return {"id": "decision_123"}

    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(side_effect=remember_raw_memory)
    mock_client.create_entity = AsyncMock(side_effect=create_entity)
    mock_client.explore = AsyncMock(return_value={"entities": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "remember",
            "Project raw source",
            "Preserve the exact source before graph summarization.",
            "--kind",
            "decision",
            "--scope",
            "project",
        ],
    )

    assert result.exit_code == 0
    assert [event_name for event_name, _ in events] == ["raw", "graph"]
    assert events[0][1]["memory_scope"] == "project"
    assert events[0][1]["scope_key"] == "project_123"
    assert events[1][1]["metadata"] == {
        "capture_mode": "remember",
        "capture_surface": "cli",
        "remember_kind": "decision",
        "project_id": "project_123",
        "memory_scope": "project",
        "scope_key": "project_123",
        "raw_memory_id": "raw_project_123",
        "raw_source_id": "cli:manual",
    }
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.memory.get_client")
def test_remember_command_reads_body_from_stdin(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={"id": "raw_123", "source_id": "cli:manual"}
    )
    mock_client.create_entity = AsyncMock(return_value={"id": "idea_123"})
    mock_client.explore = AsyncMock()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["remember", "Model any domain", "--kind", "idea"], input="Body")

    assert result.exit_code == 0
    mock_client.create_entity.assert_awaited_once_with(
        name="Model any domain",
        content="Body",
        entity_type="idea",
        languages=None,
        tags=None,
        related_to=None,
        metadata={
            "capture_mode": "remember",
            "capture_surface": "cli",
            "remember_kind": "idea",
            "memory_scope": "private",
            "raw_memory_id": "raw_123",
            "raw_source_id": "cli:manual",
        },
        sync=False,
        skip_conflicts=False,
        retrieval_keys=None,
        scope_from_default=True,
    )
    mock_client.explore.assert_not_called()
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.memory.get_client")
def test_remember_command_forwards_repeated_retrieval_keys(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    """--key is repeatable because a key can legitimately contain a comma."""

    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={"id": "raw_123", "source_id": "cli:manual"}
    )
    mock_client.create_entity = AsyncMock(return_value={"id": "note_123"})
    mock_client.explore = AsyncMock()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "remember",
            "Connection resets on startup",
            "--key",
            "ERR_CONN_RESET_0x7f31",
            "--key",
            "connection reset, by peer",
        ],
        input="The socket dropped mid-handshake.",
    )

    assert result.exit_code == 0
    awaited = mock_client.create_entity.await_args
    assert awaited is not None
    assert awaited.kwargs["retrieval_keys"] == [
        "ERR_CONN_RESET_0x7f31",
        "connection reset, by peer",
    ]
    assert mock_resolve_project_from_cwd.called


@patch("sibyl_cli.memory.resolve_project_from_cwd")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_rejects_invalid_kind_before_api(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock()
    mock_client.create_entity = AsyncMock()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["remember", "Bad type", "Nope.", "--kind", "foobar"])

    assert result.exit_code == 2
    stderr = _strip_ansi(result.stderr)
    assert "Invalid value for" in stderr
    assert "kind" in stderr
    assert "foobar" in stderr
    mock_client.remember_raw_memory.assert_not_awaited()
    mock_client.create_entity.assert_not_awaited()
    mock_resolve_project_from_cwd.assert_not_called()


@pytest.mark.parametrize(
    ("word", "stored", "notice"),
    [
        ("gotcha", "error_pattern", "--kind gotcha is stored as error_pattern"),
        ("Learning", "episode", "--kind learning is stored as episode"),
        ("learnings", "episode", "--kind learnings is stored as episode"),
        ("insight", "episode", "--kind insight is stored as episode"),
        ("discovery", "episode", "--kind discovery is stored as episode"),
        ("error-pattern", "error_pattern", None),
        ("note", "note", None),
    ],
)
@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.memory.get_client")
def test_remember_command_translates_words_that_name_one_kind(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
    word: str,
    stored: str,
    notice: str | None,
) -> None:
    mock_client = _mock_capture_client()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(app, ["remember", "Title", "Body", "--kind", word, "--json"])

    assert result.exit_code == 0
    json.loads(result.stdout)
    sent = mock_client.remember_raw_memory.await_args.kwargs
    assert sent["metadata"]["remember_kind"] == stored
    assert sent["provenance"]["remember_kind"] == stored
    stderr = _strip_ansi(result.stderr)
    assert (notice in stderr) if notice else ("is stored as" not in stderr)


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_can_store_raw_memory(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={"id": "memory_123", "policy_reason": "private_principal_bound"}
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "remember",
            "Raw Sibyl note",
            "Keep verbatim notes before reflection.",
            "--raw",
            "--source-id",
            "cli:test",
            "--tags",
            "raw,memory",
        ],
    )

    assert result.exit_code == 0
    mock_client.remember_raw_memory.assert_awaited_once_with(
        title="Raw Sibyl note",
        raw_content="Keep verbatim notes before reflection.",
        source_id="cli:test",
        memory_scope=None,
        scope_key=None,
        diary=False,
        agent_id=None,
        project_id=None,
        tags=["raw", "memory"],
        metadata={
            "capture_mode": "remember",
            "capture_surface": "cli",
            "remember_kind": "episode",
            "project_id": "project_123",
        },
        provenance={"remember_kind": "episode"},
        capture_surface="cli",
        expires_in=None,
    )
    assert "Remembered raw memory" in result.stdout
    assert "Policy: private_principal_bound" in result.stdout
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.memory.get_client")
def test_remember_command_records_capture_flags_for_raw_and_graph(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={"id": "raw_123", "source_id": "cli:manual"}
    )
    mock_client.create_entity = AsyncMock(return_value={"id": "decision_123"})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(
        app,
        [
            "remember",
            "Observed team convention",
            "The repository uses moon for every quality gate.",
            "--kind",
            "decision",
            "--pin",
            "--basis",
            "observed",
            "--propose-scope",
            "team",
        ],
    )

    assert result.exit_code == 0
    raw_metadata = mock_client.remember_raw_memory.await_args.kwargs["metadata"]
    graph_metadata = mock_client.create_entity.await_args.kwargs["metadata"]
    expected_flags = {
        "basis": "observed",
        "pinned": True,
        "suggested_memory_scope": "team",
    }
    assert expected_flags.items() <= raw_metadata.items()
    assert expected_flags.items() <= graph_metadata.items()
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.memory.get_client")
def test_remember_command_stamps_the_proposed_team(
    mock_get_client: MagicMock,
    _mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={"id": "raw_123", "source_id": "cli:manual"}
    )
    mock_client.create_entity = AsyncMock(return_value={"id": "decision_123"})
    mock_get_client.return_value = _FakeClientContext(mock_client)
    team_id = "0f8b6c52-4d2e-4a7a-9c1d-6e5b2a9f3d10"

    result = CliRunner().invoke(
        app,
        [
            "remember",
            "Review ritual",
            "Verifier passes are mandatory.",
            "--kind",
            "rule",
            "--propose-scope",
            "team",
            "--propose-scope-key",
            team_id.upper(),
        ],
    )

    assert result.exit_code == 0, result.output
    expected = {"suggested_memory_scope": "team", "suggested_scope_key": team_id}
    raw_metadata = mock_client.remember_raw_memory.await_args.kwargs["metadata"]
    graph_metadata = mock_client.create_entity.await_args.kwargs["metadata"]
    assert expected.items() <= raw_metadata.items()
    assert expected.items() <= graph_metadata.items()
    # A nomination is not a write into the team.
    assert mock_client.remember_raw_memory.await_args.kwargs["memory_scope"] != "team"


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--propose-scope-key", "not-a-team"], "is not a team UUID"),
        (
            ["--propose-scope-key", "0f8b6c52-4d2e-4a7a-9c1d-6e5b2a9f3d10"],
            "pass both",
        ),
    ],
)
@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.memory.get_client")
def test_remember_command_rejects_a_bad_proposed_team(
    mock_get_client: MagicMock,
    _mock_resolve_project_from_cwd: MagicMock,
    args: list[str],
    message: str,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock()
    mock_client.create_entity = AsyncMock()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(app, ["remember", "Bad team", "Nope.", *args])

    assert result.exit_code != 0
    output = _strip_ansi(result.output + result.stderr).replace("│", " ")
    assert message in " ".join(output.split())
    mock_client.remember_raw_memory.assert_not_awaited()
    mock_client.create_entity.assert_not_awaited()


@pytest.mark.parametrize("command", ["remember", "context"])
@pytest.mark.parametrize("scope", ["org", "organization", " ORG "])
@patch("sibyl_cli.memory.get_client")
def test_org_scope_is_refused_before_any_request(
    mock_get_client: MagicMock, command: str, scope: str
) -> None:
    args = (
        ["remember", "Org note", "Everyone should know."]
        if command == "remember"
        else [
            "context",
            "org wide",
        ]
    )

    result = CliRunner().invoke(app, [*args, "--scope", scope])

    assert result.exit_code == 2
    stderr = " ".join(_strip_ansi(result.stderr).replace("│", " ").split())
    assert "organization scope isn't enabled yet" in stderr
    assert "use project or team" in stderr
    mock_get_client.assert_not_called()


def test_scope_help_no_longer_advertises_org() -> None:
    from sibyl_cli import capture_support

    assert "org" not in capture_support.ADVERTISED_MEMORY_SCOPE_VALUES
    assert capture_support.MEMORY_SCOPE_HELP == "Memory scope: private, project, team"


@pytest.mark.parametrize(
    ("option", "value", "choices"),
    [
        ("--basis", "guessed", ("observed", "inferred", "told", "assumed")),
        ("--propose-scope", "public", ("team",)),
    ],
)
@patch("sibyl_cli.memory.resolve_project_from_cwd")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_rejects_invalid_capture_flags_before_api(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
    option: str,
    value: str,
    choices: tuple[str, ...],
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock()
    mock_client.create_entity = AsyncMock()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(
        app,
        ["remember", "Bad flag", "Nope.", option, value],
    )

    assert result.exit_code == 2
    stderr = _strip_ansi(result.stderr)
    assert "is not one of" in stderr
    assert all(choice in stderr for choice in choices)
    mock_client.remember_raw_memory.assert_not_awaited()
    mock_client.create_entity.assert_not_awaited()
    mock_resolve_project_from_cwd.assert_not_called()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_can_store_agent_diary(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(return_value={"id": "memory_123"})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "remember",
            "Nova diary",
            "Keep private implementation state.",
            "--diary",
            "--agent",
            "nova",
        ],
    )

    assert result.exit_code == 0
    mock_client.remember_raw_memory.assert_awaited_once_with(
        title="Nova diary",
        raw_content="Keep private implementation state.",
        source_id=None,
        memory_scope=None,
        scope_key=None,
        diary=True,
        agent_id="nova",
        project_id="project_123",
        tags=None,
        metadata={
            "capture_mode": "remember",
            "capture_surface": "cli",
            "remember_kind": "episode",
            "project_id": "project_123",
        },
        provenance={"remember_kind": "episode"},
        capture_surface="cli",
        expires_in=None,
    )
    assert "Remembered diary entry for nova" in result.stdout
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_diary_requires_agent(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(return_value={"id": "memory_123"})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["remember", "Diary", "state", "--diary"])

    assert result.exit_code == 1
    assert "Provide --agent" in result.output
    mock_client.remember_raw_memory.assert_not_awaited()
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_from_path")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_project_option_overrides_path_context(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={"id": "raw_123", "source_id": "cli:manual"}
    )
    mock_client.create_entity = AsyncMock(return_value={"id": "plan_123"})
    mock_client.explore = AsyncMock(return_value={"entities": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "remember",
            "Build reusable memory",
            "Scope memory to project.",
            "--project",
            "project_explicit",
        ],
    )

    assert result.exit_code == 0
    mock_client.create_entity.assert_awaited_once()
    payload = mock_client.create_entity.await_args.kwargs
    assert payload["metadata"]["project_id"] == "project_explicit"
    assert payload["metadata"]["raw_memory_id"] == "raw_123"
    mock_client.explore.assert_awaited_once_with(
        mode="list",
        types=["task"],
        status="doing",
        project="project_explicit",
        limit=2,
    )
    mock_resolve_project_from_cwd.assert_not_called()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.memory.get_client")
def test_remember_command_project_slug_resolves_to_accessible_project(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.explore = AsyncMock(
        return_value={"entities": [{"id": "project_123", "name": "Hypercolor"}]}
    )
    mock_client.remember_raw_memory = AsyncMock(
        return_value={"id": "raw_123", "source_id": "cli:manual"}
    )
    mock_client.create_entity = AsyncMock(return_value={"id": "plan_123"})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "remember",
            "Build reusable memory",
            "Scope memory to project.",
            "--project",
            "hypercolor",
            "--no-active-task",
        ],
    )

    assert result.exit_code == 0
    payload = mock_client.create_entity.await_args.kwargs
    assert payload["metadata"]["project_id"] == "project_123"
    mock_client.explore.assert_awaited_once_with(mode="list", types=["project"], limit=100)
    mock_resolve_project_from_cwd.assert_not_called()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_auto_links_single_active_project_task(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={"id": "raw_123", "source_id": "cli:manual"}
    )
    mock_client.create_entity = AsyncMock(return_value={"id": "decision_123"})
    mock_client.explore = AsyncMock(return_value={"entities": [{"id": "task_active"}]})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "remember",
            "Capture active work",
            "Memories should attach to the task agents are building.",
            "--kind",
            "decision",
        ],
    )

    assert result.exit_code == 0
    mock_client.create_entity.assert_awaited_once()
    payload = mock_client.create_entity.await_args.kwargs
    assert payload["related_to"] == ["task_active"]
    assert payload["metadata"]["raw_memory_id"] == "raw_123"
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_skips_ambiguous_active_project_tasks(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={"id": "raw_123", "source_id": "cli:manual"}
    )
    mock_client.create_entity = AsyncMock(return_value={"id": "decision_123"})
    mock_client.explore = AsyncMock(
        return_value={"entities": [{"id": "task_one"}, {"id": "task_two"}]}
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "remember",
            "Capture active work",
            "Ambiguous active tasks should not receive automatic links.",
            "--related-to",
            "plan_1",
        ],
    )

    assert result.exit_code == 0
    payload = mock_client.create_entity.await_args.kwargs
    assert payload["related_to"] == ["plan_1"]
    assert payload["metadata"]["raw_memory_id"] == "raw_123"
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_command_explicit_task_links_and_no_active_task(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={"id": "raw_123", "source_id": "cli:manual"}
    )
    mock_client.create_entity = AsyncMock(return_value={"id": "decision_123"})
    mock_client.explore = AsyncMock()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "remember",
            "Capture active work",
            "Explicit task links should not require active-task lookup.",
            "--related-to",
            "plan_1,task_1,plan_1",
            "--no-active-task",
        ],
    )

    assert result.exit_code == 0
    payload = mock_client.create_entity.await_args.kwargs
    assert payload["related_to"] == ["plan_1", "task_1"]
    assert payload["metadata"]["raw_memory_id"] == "raw_123"
    mock_client.explore.assert_not_called()
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.recall.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.recall.get_client")
def test_recall_command_outputs_markdown_context(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.context_pack = AsyncMock(
        return_value={
            "goal": "ship faster",
            "markdown": "# Sibyl Context Pack: ship faster\n\n## Decisions",
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["context", "ship faster", "--intent", "plan", "--full"])

    assert result.exit_code == 0
    assert "# Sibyl Context Pack: ship faster" in result.stdout
    mock_client.context_pack.assert_awaited_once_with(
        goal="ship faster",
        intent="plan",
        layer="recall",
        project="project_123",
        agent_id=None,
        limit=12,
        include_related=True,
        related_limit=3,
        audit=False,
        markdown_token_budget=None,
        record_exposure=True,
        replay_pending=False,
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.recall.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.recall.get_client")
def test_recall_command_accepts_review_intent(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.context_pack = AsyncMock(return_value={"goal": "audit", "sections": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["context", "audit the changes", "--intent", "review"])

    assert result.exit_code == 0
    mock_client.context_pack.assert_awaited_once()
    assert mock_client.context_pack.await_args.kwargs["intent"] == "review"
    mock_resolve_project_from_cwd.assert_called_once_with()


@pytest.mark.parametrize(
    ("typed", "sent"),
    [("implement", "build"), ("Planning", "plan"), ("investigate", "debug"), ("vibes", "general")],
)
@patch("sibyl_cli.recall.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.recall.get_client")
def test_context_command_recalls_whatever_the_intent_is_called(
    mock_get_client: MagicMock,
    _mock_resolve_project_from_cwd: MagicMock,
    typed: str,
    sent: str,
) -> None:
    mock_client = MagicMock()
    mock_client.context_pack = AsyncMock(return_value={"intent": sent, "sections": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(app, ["context", "audit the changes", "--intent", typed])

    assert result.exit_code == 0, result.output
    assert mock_client.context_pack.await_args.kwargs["intent"] == sent


@patch("sibyl_cli.recall.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.recall.get_client")
def test_recall_command_reports_project_access_denied(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.context_pack = AsyncMock(
        side_effect=SibylClientError(
            "API error: Requires viewer access to project",
            status_code=403,
            detail="Requires viewer access to project project=project_123",
        )
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["context", "ship faster"])

    assert result.exit_code == 1
    assert "Access denied" in result.output
    assert "Requires viewer access to project" in result.output
    assert "Authentication required" not in result.output
    assert "sibyl auth login" not in result.output
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.synthesis.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.synthesis.get_client")
def test_synthesis_outline_lists_section_summary(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.synthesis_plan = AsyncMock(
        return_value={
            "run_id": "synthesis:roadmap",
            "outline": {
                "title": "Write Roadmap",
                "sections": [
                    {
                        "section_id": "section-1",
                        "title": "Current State",
                        "source_ids": ["source-1"],
                        "gaps": [],
                    }
                ],
            },
            "verification": {
                "status": "pending",
                "source_count": 1,
                "gap_count": 0,
                "gaps": [],
            },
            "source_packs": [
                {
                    "section_id": "section-1",
                    "title": "Current State",
                    "source_ids": ["source-1"],
                    "sources": [],
                    "hidden_count": 1,
                    "redaction_count": 0,
                    "correction_count": 1,
                    "correction_reasons": {"mark_stale": 1},
                    "freshness": {"source-1": "2026-05-14T12:00:00Z"},
                    "unresolved_claims": [],
                }
            ],
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "synthesis",
            "draft",
            "Write roadmap",
            "--outline",
            "--type",
            "roadmap",
            "--seed",
            "v0.9 roadmap",
            "--section",
            "Current State::Describe current state::source-1",
        ],
    )

    assert result.exit_code == 0
    assert "Write Roadmap" in result.stdout
    assert "Current State" in result.stdout
    assert "corrected" in result.stdout
    assert "mark_stale" in result.stdout
    mock_client.synthesis_plan.assert_awaited_once_with(
        goal="Write roadmap",
        output_type="roadmap",
        audience=None,
        seed_query="v0.9 roadmap",
        project="project_123",
        entity_ids=[],
        decision_ids=[],
        task_ids=[],
        artifact_ids=[],
        required_sections=[
            {
                "title": "Current State",
                "prompt": "Describe current state",
                "required_source_ids": ["source-1"],
            }
        ],
        max_sections=6,
        include_neighborhoods=True,
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.synthesis.resolve_effective_context", return_value=None)
@patch("sibyl_cli.synthesis.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.synthesis.get_client")
def test_synthesis_never_reads_every_project_unasked(
    mock_get_client: MagicMock, _linked: MagicMock, _context: MagicMock
) -> None:
    """In an unlinked directory it asks which project, as `context` does."""
    client = mock_get_client.return_value
    client.synthesis_draft = AsyncMock()

    result = CliRunner().invoke(app, ["synthesis", "draft", "Goal"])

    assert result.exit_code == 1
    assert "--all" in result.output
    client.synthesis_draft.assert_not_awaited()


@patch("sibyl_cli.synthesis.get_client")
def test_synthesis_names_each_source_by_its_kind(mock_get_client: MagicMock) -> None:
    """The server only builds on an earlier draft that is named as an artifact."""
    mock_client = MagicMock()
    mock_client.synthesis_plan = AsyncMock(return_value={})
    mock_get_client.return_value = _FakeClientContext(mock_client)
    sources = "decision_1,task_2,artifact_3,artifact:abc:0123456789ab,raw_memory:6f1d,pattern_4"

    result = CliRunner().invoke(
        app, ["synthesis", "draft", "Goal", "--outline", "--all", "--from", sources]
    )

    assert result.exit_code == 0
    request = mock_client.synthesis_plan.await_args.kwargs
    assert request["decision_ids"] == ["decision_1"]
    assert request["task_ids"] == ["task_2"]
    assert request["artifact_ids"] == [
        "artifact_3",
        "artifact:abc:0123456789ab",
        "raw_memory:6f1d",
    ]
    assert request["entity_ids"] == ["pattern_4"]


@patch("sibyl_cli.synthesis.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.synthesis.get_client")
def test_synthesis_draft_command_outputs_markdown(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.synthesis_draft = AsyncMock(
        return_value={
            "artifact": {
                "markdown": "# Roadmap\n\n- Source backed [source-1]\n",
                "json_payload": {"sections": []},
            }
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["synthesis", "draft", "Write roadmap"])

    assert result.exit_code == 0
    assert "# Roadmap" in result.stdout
    mock_client.synthesis_draft.assert_awaited_once()
    assert mock_client.synthesis_draft.await_args.kwargs["project"] == "project_123"
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.synthesis.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.synthesis.get_client")
def test_synthesis_save_requests_artifact_persistence(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.synthesis_draft = AsyncMock(
        return_value={
            "artifact": {
                "artifact_id": "artifact-1",
                "title": "Roadmap",
                "remembered_memory_id": "memory:artifact",
                "remembered_source_id": "artifact:generated",
                "source_ids": ["source-1"],
            }
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "synthesis",
            "draft",
            "Write roadmap",
            "--save",
            "--scope",
            "project",
            "--tags",
            "roadmap,synthesis",
        ],
    )

    assert result.exit_code == 0
    assert "Saved as raw_memory:memory:artifact" in result.stderr
    mock_client.synthesis_draft.assert_awaited_once()
    kwargs = mock_client.synthesis_draft.await_args.kwargs
    assert kwargs["remember"] is True
    assert kwargs["memory_scope"] == "project"
    assert kwargs["tags"] == ["roadmap", "synthesis"]
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory_admin.get_client")
def test_memory_audit_command_lists_events(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.memory_audit = AsyncMock(
        return_value={
            "events": [
                {
                    "created_at": "2026-05-13T12:00:00",
                    "action": "memory.remember",
                    "memory_scope": "project",
                    "scope_key": "project_123",
                    "source_ids": ["source-1", "source-2", "source-3"],
                    "source_ids_truncated": 2,
                    "derived_ids": ["memory-1"],
                    "policy_allowed": True,
                }
            ]
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "admin",
            "memory",
            "audit",
            "--action",
            "memory.remember",
            "--source-id",
            "source-1",
            "--policy",
            "allowed",
            "--limit",
            "5",
        ],
    )

    assert result.exit_code == 0
    assert "memory.remember" in result.stdout
    assert "source" in result.stdout
    assert "+3" in result.stdout
    mock_client.memory_audit.assert_awaited_once_with(
        action="memory.remember",
        actor_user_id=None,
        source_id="source-1",
        derived_id=None,
        memory_scope=None,
        project_id=None,
        policy_allowed=True,
        limit=5,
    )


@patch("sibyl_cli.memory_admin.get_client")
def test_correct_command_applies_user_facing_action_and_prints_receipt(
    mock_get_client: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": "memory-1"}]})
    mock_client.correct_memory = AsyncMock(
        return_value={
            "allowed": True,
            "applied": True,
            "reason": "Incorrect",
            "mutation_receipt": {
                "operation_id": "correct-1",
                "applied": True,
                "revision": 2,
                "affected_records": ["raw_captures:memory-1"],
                "replayed": False,
            },
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(
        app,
        ["correct", "raw_memory:memory-1", "--action", "wrong", "--reason", "Incorrect"],
    )

    assert result.exit_code == 0
    assert "Memory corrected: wrong" in result.stdout
    assert "Revision: 2" in result.stdout
    assert "correct-1" in result.stdout
    mock_client.correct_memory.assert_awaited_once_with(
        "memory-1",
        action="mark_wrong",
        reason="Incorrect",
        replacement_source_id=None,
        duplicate_of_source_id=None,
        revised_content=None,
        expected_revision=None,
        preview=False,
    )


@patch("sibyl_cli.memory_admin.get_client")
def test_correct_command_renders_revision_and_lineage_history(
    mock_get_client: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": "memory-1"}]})
    mock_client.memory_blame = AsyncMock(
        return_value={
            "source": {
                "id": "memory-1",
                "source_id": "source-1",
                "revision": 2,
                "title": "Canonical memory",
                "memory_scope": "private",
                "review_state": "pending",
                "entity_type": "decision",
                "policy_allowed": True,
                "policy_reason": "same_scope_read_allowed",
                "content_redacted": False,
                "raw_content": "Current body",
                "correction_history": [
                    {"action": "revise", "prior_revision": 1, "reason": "Clarify"}
                ],
                "derived_records": [
                    {"id": "decision-1", "record_type": "graph_entity", "source_action": "promote"}
                ],
                "recent_audit_events": [
                    {
                        "created_at": "2026-07-09T12:00:00Z",
                        "action": "memory.correction.revise",
                        "policy_reason": "same_scope_write_allowed",
                    }
                ],
                "derived_ids": ["decision-1"],
                "audit_event_count": 1,
                "available_actions": [],
            },
            "content_revisions": [{"revision": 1, "content": "Prior body", "reason": "Clarify"}],
            "derived_from": [{"source_import_id": "import-1", "raw_memory_id": "memory-1"}],
            "supersessions": [
                {"raw_memory_id": "memory-2", "superseded_raw_memory_id": "memory-1"}
            ],
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(app, ["correct", "raw_memory:memory-1"])

    assert result.exit_code == 0
    for shown in (
        "Content revisions",
        "revision 1 → 2",
        "Corrections",
        "Imported by",
        "Superseded",
    ):
        assert shown in result.stdout
    # Every recall of a memory leaves an audit record; `admin memory audit` lists them.
    assert "Audit trail" not in result.stdout
    assert "decision-1" not in result.stdout
    mock_client.memory_blame.assert_awaited_once_with("memory-1")


@patch("sibyl_cli.memory_admin.get_client")
def test_memory_import_status_command_renders_import_receipts(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.source_import_status = AsyncMock(
        return_value={
            "import_id": "import/run:1",
            "status": "completed",
            "adapter_name": "maildir",
            "source_identity": "maildir:///archive",
            "target_memory_scope": "private",
            "target_scope_key": None,
            "privacy_class": "personal",
            "progress": {
                "imported_count": 2,
                "skipped_count": 1,
                "dedupe_count": 1,
                "error_count": 0,
                "attachment_count": 3,
                "extraction_pending_count": 1,
            },
            "raw_memory_ids": ["raw-1", "raw-2"],
            "skipped_records": [{"adapter_record_id": "msg-3", "reason": "empty_body"}],
            "errors": [],
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["admin", "memory", "import-status", "import/run:1"])

    assert result.exit_code == 0
    assert "Source import receipt" in result.stdout
    assert "import/run:1" in result.stdout
    assert "Raw memory receipts" in result.stdout
    assert "raw-1" in result.stdout
    assert "empty_body" in result.stdout
    mock_client.source_import_status.assert_awaited_once_with("import/run:1")


@patch("sibyl_cli.main.get_client")
def test_show_command_renders_explicit_raw_memory_reference(
    mock_get_client: MagicMock,
) -> None:
    content = "alpha " * 80 + "TAIL_SENTINEL"
    mock_client = MagicMock()
    mock_client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": "memory-1"}]})
    mock_client.memory_blame = AsyncMock(
        return_value={
            "source": {
                "id": "memory-1",
                "source_id": "source-1",
                "title": "Raw source",
                "content_redacted": False,
                "raw_content": content,
                "derived_ids": [],
                "audit_event_count": 0,
            }
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(app, ["show", "raw_memory:memory-1"])

    assert result.exit_code == 0
    assert "Name: Raw source" in result.stdout
    assert "TAIL_SENTINEL" in result.stdout
    assert "..." not in result.stdout
    mock_client.resolve_id_prefix.assert_awaited_once_with(
        "memory-1",
        entity_type="raw_memory",
    )
    mock_client.memory_blame.assert_awaited_once_with("memory-1")


@patch("sibyl_cli.main.get_client")
def test_show_command_falls_back_to_raw_memory_for_bare_id(
    mock_get_client: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.resolve_id_prefix = AsyncMock(
        side_effect=[
            {"matches": []},
            {"matches": [{"id": "memory-1"}]},
        ]
    )
    mock_client.memory_blame = AsyncMock(
        return_value={
            "source": {
                "id": "memory-1",
                "source_id": "source-1",
                "title": "Raw source",
                "content_redacted": False,
                "raw_content": "visible content",
                "derived_ids": [],
                "audit_event_count": 0,
            }
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(app, ["show", "memory-1"])

    assert result.exit_code == 0
    assert "Name: Raw source" in result.stdout
    assert "visible content" in result.stdout
    assert mock_client.resolve_id_prefix.await_args_list[0].kwargs == {"entity_type": None}
    assert mock_client.resolve_id_prefix.await_args_list[1].kwargs == {"entity_type": "raw_memory"}
    mock_client.get_entity.assert_not_called()
    mock_client.memory_blame.assert_awaited_once_with("memory-1")


@patch("sibyl_cli.main.get_client")
def test_show_says_why_it_prints_no_text(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": "memory-1"}]})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    for readable, says in ((True, "Redacted or deleted."), (False, "Hidden from you")):
        source = {"content_redacted": True, "visibility": {"content_visible": readable}}
        mock_client.memory_blame = AsyncMock(return_value={"source": source})

        result = CliRunner().invoke(app, ["show", "raw_memory:memory-1"])

        assert result.exit_code == 0, result.output
        assert says in result.stdout


@patch("sibyl_cli.main.get_client")
def test_show_prints_what_a_reader_acts_on_and_no_bookkeeping(mock_get_client: MagicMock) -> None:
    content = "The first words of a long decision, and then the rest of it."
    mock_client = MagicMock()
    mock_client.get_entity = AsyncMock(
        return_value={
            "id": "decision_123456789abc",
            "name": "Use one pool",
            "entity_type": "decision",
            "description": content[:30],
            "content": content,
            "tags": ["pool", "db"],
            "created_at": "2026-11-06T03:59:50Z",
            "metadata": {
                "_direct_insert": True,
                "embedding_metadata": {"model": "m"},
                "project_id": "project_1",
                "lifecycle_state": "superseded",
                "raw_source_ids": ["raw-1", "raw-2"],
            },
            "related": [
                {"id": "project_1", "name": "sibyl", "entity_type": "project"}
                | {"relationship": "BELONGS_TO", "direction": "outgoing"},
                {"id": "passage_1", "name": "Use one pool 1/2", "entity_type": "passage"}
                | {"relationship": "PART_OF", "direction": "incoming"},
                {"id": "task_1", "name": "Resize it", "entity_type": "task"}
                | {"relationship": "RELATED_TO", "direction": "incoming"},
            ],
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(app, ["show", "decision_123456789abc"])

    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        "Name: Use one pool",
        "Type: decision",
        "ID: decision_123456789abc",
        "Project: project_1",
        "State: superseded",
        "Distilled from: raw-1, raw-2",
        "Tags: pool, db",
        "Created: 2026-11-06",
        "",
        content,
        "",
        "Related:",
        "  RELATED_TO ← task: Resize it task_1",
    ]


@patch("sibyl_cli.main.get_client")
def test_show_command_renders_graph_entity(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.get_entity = AsyncMock(
        return_value={
            "id": "episode_123456789abc",
            "name": "Graph memory",
            "entity_type": "episode",
            "description": "short",
            "content": "full graph content",
            "metadata": {},
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(app, ["show", "episode_123456789abc"])

    assert result.exit_code == 0
    assert "Graph memory" in result.stdout
    assert "full graph content" in result.stdout
    mock_client.get_entity.assert_awaited_once_with("episode_123456789abc")
    mock_client.memory_inspect.assert_not_called()


@patch("sibyl_cli.memory_admin.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory_admin.get_client")
def test_memory_promote_preview_command_renders_decision(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": "candidate-1"}]})
    mock_client.preview_memory_promotion = AsyncMock(
        return_value={
            "allowed": False,
            "candidate_id": "candidate-1",
            "reason": "scope_crossing_requires_promotion",
            "review_state": "pending",
            "promote_to_scope": "project",
            "promote_to_scope_key": "project_123",
            "raw_source_ids": ["source-1"],
            "policy_reasons": ["scope_crossing_requires_promotion"],
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "admin",
            "memory",
            "promote",
            "candidate-1",
            "--scope",
            "project",
            "--related-to",
            "plan_1,task_1",
        ],
    )

    assert result.exit_code == 0
    assert "Promotion preview" in result.stdout
    assert "denied" in result.stdout
    assert "candidate-1" in result.stdout
    assert "project:project_123" in result.stdout
    mock_client.resolve_id_prefix.assert_awaited_once_with(
        "candidate-1",
        entity_type="raw_memory",
    )
    mock_client.preview_memory_promotion.assert_awaited_once_with(
        candidate_id="candidate-1",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        project="project_123",
        related_to=["plan_1", "task_1"],
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory_admin.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory_admin.get_client")
def test_memory_promote_apply_command_renders_result(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": "raw-1"}]})
    mock_client.promote_memory = AsyncMock(
        return_value={
            "success": True,
            "candidate_id": "raw-1",
            "promoted_id": "episode_123",
            "reason": "promoted",
            "review_state": "promoted",
            "memory_scope": "project",
            "scope_key": "project_123",
            "raw_source_ids": ["raw-1"],
            "policy_reasons": ["same_scope_write_allowed"],
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "admin",
            "memory",
            "promote",
            "raw-1",
            "--apply",
            "--scope",
            "project",
        ],
    )

    assert result.exit_code == 0
    assert "Promotion result" in result.stdout
    assert "episode_123" in result.stdout
    mock_client.promote_memory.assert_awaited_once_with(
        candidate_id="raw-1",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        project="project_123",
        related_to=[],
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory_review.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory_review.get_client")
def test_memory_review_drain_command_renders_summary(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.drain_reflection_review = AsyncMock(
        return_value={
            "dry_run": True,
            "limit": 2,
            "scanned_count": 2,
            "auto_promote_count": 1,
            "applied_count": 0,
            "archived_count": 0,
            "exception_count": 1,
            "skip_count": 0,
            "failed_count": 0,
            "results": [
                {
                    "candidate_id": "safe",
                    "outcome": "auto_promote",
                    "recommended_action": "promote",
                    "applied": False,
                    "archived": False,
                    "dry_run": True,
                    "reason": "auto_promote_candidate",
                    "review_state": "pending",
                    "promoted_id": None,
                },
                {
                    "candidate_id": "except",
                    "outcome": "exception",
                    "recommended_action": "route_to_review",
                    "applied": False,
                    "archived": False,
                    "dry_run": True,
                    "reason": "denied",
                    "review_state": "pending",
                    "promoted_id": None,
                },
            ],
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "admin",
            "memory",
            "review",
            "drain",
            "--limit",
            "2",
            "--scope",
            "project",
            "--archive-exceptions",
        ],
    )

    assert result.exit_code == 0
    assert "Memory review drain" in result.stdout
    assert "safe" in result.stdout
    assert "denied" in result.stdout
    mock_client.drain_reflection_review.assert_awaited_once_with(
        dry_run=True,
        limit=2,
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        project="project_123",
        related_to=[],
        confidence_threshold=None,
        archive_exceptions=True,
        archive_exception_reasons=["duplicate_candidate", "stale_candidate"],
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory_review.get_client")
def test_memory_review_dream_command_queues_dry_run(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.enqueue_reflection_dream_cycle = AsyncMock(
        return_value={
            "job_id": "reflection_dream:org-123",
            "function": "run_reflection_dream_cycle",
            "status": "queued",
            "message": "Reflection dream cycle queued",
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "admin",
            "memory",
            "review",
            "dream",
            "--source-limit",
            "3",
            "--candidate-limit",
            "5",
        ],
    )

    assert result.exit_code == 0
    assert "Reflection dream cycle" in result.stdout
    assert "dry-run" in result.stdout
    assert "reflection_dream:org-123" in result.stdout
    mock_client.enqueue_reflection_dream_cycle.assert_awaited_once_with(
        dry_run=True,
        source_limit=3,
        candidate_limit=5,
    )


@patch("sibyl_cli.memory_review.get_client")
def test_memory_review_dream_command_apply_queues_mutating_run(
    mock_get_client: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.enqueue_reflection_dream_cycle = AsyncMock(
        return_value={
            "job_id": "reflection_dream:org-123",
            "function": "run_reflection_dream_cycle",
            "status": "queued",
            "message": "Reflection dream cycle queued",
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["admin", "memory", "review", "dream", "--apply"])

    assert result.exit_code == 0
    assert "apply" in result.stdout
    mock_client.enqueue_reflection_dream_cycle.assert_awaited_once_with(
        dry_run=False,
        source_limit=20,
        candidate_limit=50,
    )


@patch("sibyl_cli.memory_review.get_client")
def test_memory_review_status_renders_runs_and_receipts(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.list_jobs = AsyncMock(
        return_value={
            "jobs": [
                {
                    "job_id": "reflection_dream:org-123",
                    "function": "run_reflection_dream_cycle",
                    "status": "complete",
                    "enqueue_time": "2026-05-15T12:00:00Z",
                    "start_time": "2026-05-15T12:00:01Z",
                    "finish_time": "2026-05-15T12:00:04Z",
                    "error": None,
                }
            ],
            "total": 1,
        }
    )
    mock_client.memory_audit = AsyncMock(
        side_effect=[
            {
                "events": [
                    {
                        "id": "audit-promote",
                        "action": "memory.reflect.dream_promote",
                        "memory_scope": "project",
                        "scope_key": "project_123",
                        "source_ids": ["candidate-1", "raw-1"],
                        "source_ids_truncated": None,
                        "derived_ids": ["entity-1"],
                        "derived_ids_truncated": None,
                        "policy_allowed": True,
                        "created_at": "2026-05-15T12:00:05Z",
                    }
                ]
            },
            {
                "events": [
                    {
                        "id": "audit-review",
                        "action": "memory.reflect.dream_review",
                        "memory_scope": "project",
                        "scope_key": "project_123",
                        "source_ids": ["candidate-2"],
                        "source_ids_truncated": None,
                        "derived_ids": [],
                        "derived_ids_truncated": None,
                        "policy_allowed": False,
                        "created_at": "2026-05-15T12:00:03Z",
                    }
                ]
            },
        ]
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["admin", "memory", "review", "status", "--limit", "2"],
    )

    assert result.exit_code == 0
    assert "Reflection Dream Runs" in result.stdout
    assert "Reflection Dream Receipts" in result.stdout
    assert "promote" in result.stdout
    assert "review" in result.stdout
    mock_client.list_jobs.assert_awaited_once_with(
        function="run_reflection_dream_cycle",
        limit=2,
    )
    assert mock_client.memory_audit.await_count == 2


@patch("sibyl_cli.memory_admin.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory_admin.get_client")
def test_memory_share_preview_command_renders_redactions(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.resolve_id_prefix = AsyncMock(
        side_effect=[
            {"matches": [{"id": "raw-1"}]},
            {"matches": [{"id": "raw-2"}]},
        ]
    )
    mock_client.preview_memory_share = AsyncMock(
        return_value={
            "allowed": False,
            "reason": "scope_not_enabled",
            "target_scope": "project",
            "target_scope_key": "project_123",
            "source_ids": ["raw-1", "raw-2"],
            "visible_source_ids": ["raw-1"],
            "denied_source_ids": ["raw-2"],
            "missing_source_ids": ["raw-2"],
            "redacted_count": 1,
            "hidden_but_relevant_count": 1,
            "policy_reasons": ["scope_not_enabled", "source_not_found"],
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "admin",
            "memory",
            "share",
            "raw-1,raw-2",
            "--scope",
            "project",
        ],
    )

    assert result.exit_code == 0
    assert "Share preview" in result.stdout
    assert "denied" in result.stdout
    assert "raw-1" in result.stdout
    assert "raw-2" in result.stdout
    assert "source_not_found" in result.stdout
    assert mock_client.resolve_id_prefix.await_args_list[0].kwargs == {"entity_type": "raw_memory"}
    assert mock_client.resolve_id_prefix.await_args_list[1].kwargs == {"entity_type": "raw_memory"}
    mock_client.preview_memory_share.assert_awaited_once_with(
        source_ids=["raw-1", "raw-2"],
        target_scope="project",
        target_scope_key="project_123",
        project_id="project_123",
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory_admin.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory_admin.get_client")
def test_memory_share_applies_with_apply(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": "raw-1"}]})
    mock_client.share_memory = AsyncMock(
        return_value={
            "applied": True,
            "reason": "shared",
            "target_scope": "project",
            "target_scope_key": "project_123",
            "source_ids": ["raw-1"],
            "visible_source_ids": ["raw-1"],
            "denied_source_ids": [],
            "promoted_ids": ["entity-1"],
            "audit_event_ids": ["audit-1"],
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "admin",
            "memory",
            "share",
            "raw-1",
            "--scope",
            "project",
            "--apply",
        ],
    )

    assert result.exit_code == 0
    assert "Share result" in result.stdout
    assert "applied" in result.stdout
    assert "entity-1" in result.stdout
    assert "audit-1" in result.stdout
    mock_client.share_memory.assert_awaited_once_with(
        source_ids=["raw-1"],
        target_scope="project",
        target_scope_key="project_123",
        project_id="project_123",
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory_admin.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory_admin.get_client")
def test_memory_share_defaults_to_preview(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.resolve_id_prefix = AsyncMock(return_value={"matches": [{"id": "raw-1"}]})
    mock_client.preview_memory_share = AsyncMock(
        return_value={
            "allowed": True,
            "reason": "same_scope",
            "target_scope": "project",
            "target_scope_key": "project_123",
            "source_ids": ["raw-1"],
            "visible_source_ids": ["raw-1"],
            "denied_source_ids": [],
            "missing_source_ids": [],
            "redacted_count": 0,
            "hidden_but_relevant_count": 0,
            "policy_reasons": ["project_access_verified"],
        }
    )
    mock_client.share_memory = AsyncMock()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["admin", "memory", "share", "raw-1", "--scope", "project"],
    )

    assert result.exit_code == 0
    assert "Share preview" in result.stdout
    mock_client.preview_memory_share.assert_awaited_once_with(
        source_ids=["raw-1"],
        target_scope="project",
        target_scope_key="project_123",
        project_id="project_123",
    )
    mock_client.share_memory.assert_not_awaited()
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory_space.get_client")
def test_memory_space_preview_agent_command_renders_access(
    mock_get_client: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.preview_memory_space_access = AsyncMock(
        return_value={
            "allowed": True,
            "reason": "access_preview_allowed",
            "target_principal_type": "agent",
            "target_principal_id": "agent:nova",
            "memory_space_ids": ["space-1", "space-2"],
            "visible_source_ids": ["raw-1"],
            "denied_source_ids": [],
            "redacted_count": 0,
            "hidden_but_relevant_count": 0,
            "policy_reasons": ["project_access_verified"],
            "metadata": {"access_state": "partial"},
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "admin",
            "memory",
            "space",
            "preview-agent",
            "agent:nova",
            "--space",
            "space-1",
            "--also-space",
            "space-2",
            "--limit",
            "25",
        ],
    )

    assert result.exit_code == 0
    assert "Access preview" in result.stdout
    assert "partial" in result.stdout
    assert "raw-1" in result.stdout
    assert "project_access_verified" in result.stdout
    mock_client.preview_memory_space_access.assert_awaited_once_with(
        space_id="space-1",
        target_principal_type="agent",
        target_principal_id="agent:nova",
        additional_space_ids=["space-2"],
        limit=25,
    )


@patch("sibyl_cli.team.get_client")
def test_team_create_command_renders_memory_scope_key(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.create_team = AsyncMock(
        return_value={
            "id": "team-1",
            "organization_id": "org-1",
            "name": "Memory Guild",
            "slug": "memory-guild",
            "memory_space_id": "space-1",
            "memory_scope_key": "team-1",
            "members": [],
            "projects": [],
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        ["team", "create", "Memory Guild", "--slug", "memory-guild"],
    )

    assert result.exit_code == 0
    assert "Memory Guild" in result.stdout
    assert "space-1" in result.stdout
    assert "Created team: memory-guild" in result.stdout
    mock_client.create_team.assert_awaited_once_with(
        name="Memory Guild",
        slug="memory-guild",
        description=None,
    )


@patch("sibyl_cli.team.get_client")
def test_team_link_project_command_calls_client(mock_get_client: MagicMock) -> None:
    mock_client = MagicMock()
    mock_client.link_team_project = AsyncMock(
        return_value={
            "id": "link-1",
            "organization_id": "org-1",
            "team_id": "team-1",
            "project_id": "project-row-1",
            "graph_project_id": "project_alpha",
            "role": "project_maintainer",
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "team",
            "link-project",
            "memory-guild",
            "project_alpha",
            "--role",
            "project_maintainer",
        ],
    )

    assert result.exit_code == 0
    assert "Linked team memory-guild to project project_alpha" in result.stdout
    mock_client.link_team_project.assert_awaited_once_with(
        team_id="memory-guild",
        project_id="project_alpha",
        role="project_maintainer",
    )


@patch("sibyl_cli.recall.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.recall.get_client")
def test_recall_command_can_request_agent_diary_context(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.context_pack = AsyncMock(return_value={"goal": "ship faster", "sections": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["context", "ship faster", "--agent", "nova"])

    assert result.exit_code == 0
    mock_client.context_pack.assert_awaited_once_with(
        goal="ship faster",
        intent="build",
        layer="recall",
        project="project_123",
        agent_id="nova",
        limit=12,
        include_related=False,
        related_limit=0,
        audit=False,
        markdown_token_budget=800,
        record_exposure=False,
        replay_pending=False,
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_reflect_command_outputs_markdown_candidates(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.reflect = AsyncMock(
        return_value={
            "source_title": "Planning",
            "source_id": "session_123",
            "persisted_count": 1,
            "total_candidates": 1,
            "candidates": [{"kind": "decision", "persisted_id": "decision_123"}],
            "markdown": "# Sibyl Reflection: Planning\n\n## Decision: Use reflect",
        }
    )
    mock_client.explore = AsyncMock(return_value={"entities": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "reflect",
            "We decided to build reflect.",
            "--title",
            "Planning",
            "--intent",
            "build",
            "--related-to",
            "project_123",
            "--persist",
        ],
    )

    assert result.exit_code == 0
    assert "# Sibyl Reflection: Planning" in result.stdout
    assert "Persisted source: session_123" in result.stdout
    assert "Persisted candidates: 1/1" in result.stdout
    assert "ID: decision_123" in result.stdout
    mock_client.reflect.assert_awaited_once_with(
        content="We decided to build reflect.",
        source_title="Planning",
        intent="build",
        project="project_123",
        related_to=["project_123"],
        persist=True,
        persist_source=True,
        persist_review=False,
        cited_ids=None,
        limit=12,
    )
    mock_client.explore.assert_awaited_once_with(
        mode="list",
        types=["task"],
        status="doing",
        project="project_123",
        limit=2,
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_reflect_command_passes_cited_ids(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.reflect = AsyncMock(
        return_value={
            "source_title": "Planning",
            "citation_usage": {"cited_count": 2, "stamped_count": 2},
            "markdown": "# Sibyl Reflection: Planning",
        }
    )
    mock_client.explore = AsyncMock()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "reflect",
            "We decided to build reflect.",
            "--cited",
            "decision-1,raw_memory:raw-1",
        ],
    )

    assert result.exit_code == 0
    assert "Citations recorded: 2/2" in result.stdout
    assert mock_client.reflect.await_args.kwargs["cited_ids"] == [
        "decision-1",
        "raw_memory:raw-1",
    ]
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_reflect_command_reads_notes_from_stdin(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.reflect = AsyncMock(
        return_value={
            "source_title": "Planning",
            "markdown": "# Sibyl Reflection: Planning\n\n## Plan: Build reflect",
        }
    )
    mock_client.explore = AsyncMock()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["reflect", "--title", "Planning"], input="Build notes\n")

    assert result.exit_code == 0
    assert "# Sibyl Reflection: Planning" in result.stdout
    mock_client.reflect.assert_awaited_once_with(
        content="Build notes",
        source_title="Planning",
        intent="general",
        project="project_123",
        related_to=None,
        persist=False,
        persist_source=True,
        persist_review=False,
        cited_ids=None,
        limit=12,
    )
    mock_client.explore.assert_not_called()
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_reflect_command_can_persist_candidates_without_source(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.reflect = AsyncMock(
        return_value={
            "source_title": "Planning",
            "source_id": None,
            "persisted_count": 1,
            "total_candidates": 1,
            "candidates": [{"kind": "claim", "persisted_id": "claim_123"}],
            "markdown": "# Sibyl Reflection: Planning\n\n## Claim: Reflect works",
        }
    )
    mock_client.explore = AsyncMock(return_value={"entities": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "reflect",
            "Reflect can write candidates only.",
            "--title",
            "Planning",
            "--persist",
            "--no-source",
        ],
    )

    assert result.exit_code == 0
    assert "Source persistence skipped (--no-source)" in result.stdout
    assert "Persisted candidates: 1/1" in result.stdout
    assert "ID: claim_123" in result.stdout
    mock_client.reflect.assert_awaited_once_with(
        content="Reflect can write candidates only.",
        source_title="Planning",
        intent="general",
        project="project_123",
        related_to=None,
        persist=True,
        persist_source=False,
        persist_review=False,
        cited_ids=None,
        limit=12,
    )
    mock_client.explore.assert_awaited_once_with(
        mode="list",
        types=["task"],
        status="doing",
        project="project_123",
        limit=2,
    )
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_reflect_command_persist_auto_links_single_active_project_task(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.reflect = AsyncMock(
        return_value={
            "source_title": "Planning",
            "source_id": "session_123",
            "persisted_count": 1,
            "total_candidates": 1,
            "candidates": [{"kind": "decision", "persisted_id": "decision_123"}],
            "markdown": "# Sibyl Reflection: Planning",
        }
    )
    mock_client.explore = AsyncMock(return_value={"entities": [{"id": "task_active"}]})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "reflect",
            "We decided to link reflection output to active task context.",
            "--title",
            "Planning",
            "--persist",
        ],
    )

    assert result.exit_code == 0
    mock_client.reflect.assert_awaited_once()
    payload = mock_client.reflect.await_args.kwargs
    assert payload["related_to"] == ["task_active"]
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_reflect_command_can_persist_review_queue(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.reflect = AsyncMock(
        return_value={
            "source_title": "Planning",
            "source_id": "raw-source-1",
            "persisted_count": 1,
            "total_candidates": 1,
            "candidates": [{"kind": "decision", "persisted_id": "raw-candidate-1"}],
            "markdown": "# Sibyl Reflection: Planning",
        }
    )
    mock_client.explore = AsyncMock(return_value={"entities": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "reflect",
            "We decided reviewed candidates should wait for promotion.",
            "--persist",
            "--review",
        ],
    )

    assert result.exit_code == 0
    assert mock_client.reflect.await_args.kwargs["persist"] is True
    assert mock_client.reflect.await_args.kwargs["persist_review"] is True
    mock_resolve_project_from_cwd.assert_called_once_with()


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_reflect_command_explicit_task_links_and_no_active_task(
    mock_get_client: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = MagicMock()
    mock_client.reflect = AsyncMock(
        return_value={
            "source_title": "Planning",
            "source_id": "session_123",
            "persisted_count": 1,
            "total_candidates": 1,
            "candidates": [{"kind": "decision", "persisted_id": "decision_123"}],
            "markdown": "# Sibyl Reflection: Planning",
        }
    )
    mock_client.explore = AsyncMock()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "reflect",
            "Explicit task links should not require active-task lookup.",
            "--title",
            "Planning",
            "--persist",
            "--related-to",
            "plan_1,task_1,plan_1",
            "--no-active-task",
        ],
    )

    assert result.exit_code == 0
    payload = mock_client.reflect.await_args.kwargs
    assert payload["related_to"] == ["plan_1", "task_1"]
    mock_client.explore.assert_not_called()
    mock_resolve_project_from_cwd.assert_called_once_with()


def test_memory_review_dream_help_omits_obsolete_archive_controls() -> None:
    result = CliRunner().invoke(app, ["admin", "memory", "review", "dream", "--help"])
    assert result.exit_code == 0
    assert "--keep-exceptions" not in result.stdout
    assert "--archive-exceptions" not in result.stdout


@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.memory.get_client")
def test_remember_expires_stores_a_time_boxed_raw_capture(
    mock_get_client: MagicMock,
    _mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = _mock_capture_client()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(
        app,
        [
            "remember",
            "Checkout outage",
            "Checkout is down; hold every deploy.",
            "--scope",
            "team",
            "--scope-key",
            "team-uuid",
            "--expires",
            "2h",
        ],
    )

    assert result.exit_code == 0, result.stdout
    payload = mock_client.remember_raw_memory.await_args.kwargs
    assert payload["expires_in"] == "2h"
    assert payload["memory_scope"] == "team"
    assert payload["scope_key"] == "team-uuid"
    mock_client.create_entity.assert_not_called()
    assert "Remembered team notice: Checkout outage" in _strip_ansi(result.stdout)


@pytest.mark.parametrize("never", ["never", "Never"])
@pytest.mark.parametrize("raw", [False, True])
@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.memory.get_client")
def test_remember_that_never_expires_is_a_normal_save(
    mock_get_client: MagicMock,
    _mock_resolve_project_from_cwd: MagicMock,
    raw: bool,
    never: str,
) -> None:
    mock_client = _mock_capture_client()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    how = ["--raw"] if raw else ["--key", "FREEZE"]
    result = CliRunner().invoke(app, ["remember", "Freeze", "Body", "--expires", never, *how])

    assert result.exit_code == 0, result.stdout
    assert mock_client.remember_raw_memory.await_args.kwargs["expires_in"] == never
    assert mock_client.create_entity.await_count == (0 if raw else 1)
    assert "time-boxed" not in _strip_ansi(result.stdout)


@pytest.mark.parametrize("end", ["2026-10-30T14:00:00Z", None])
def test_a_saved_entry_says_when_it_ends(capsys: pytest.CaptureFixture[str], end: str) -> None:
    memory_views.print_memory_capture_result(
        title="Freeze",
        kind="decision",
        data={"id": "decision_1", "metadata": {"expires_at": end}},
        wait_searchable=False,
    )

    assert (f"Expires: {end}" in _strip_ansi(capsys.readouterr().out)) is (end is not None)


@pytest.mark.parametrize(
    "extra",
    [
        ["--key", "ERR_CHECKOUT"],
        ["--related-to", "decision_1"],
        ["--wait-searchable"],
    ],
)
def test_remember_expires_refuses_graph_only_options(extra: list[str]) -> None:
    result = CliRunner().invoke(app, ["remember", "Outage", "Body", "--expires", "1h", *extra])

    assert result.exit_code == 1
    assert "--expires" in _strip_ansi(result.stdout + (result.stderr or ""))


@patch("sibyl_cli.memory.resolve_project_reference", AsyncMock(return_value="project_123"))
@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_remember_expires_in_project_scope_fills_the_linked_project_key(
    mock_get_client: MagicMock,
    _mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = _mock_capture_client()
    mock_client.remember_raw_memory = AsyncMock(
        return_value={
            "id": "raw_123",
            "source_id": "cli:manual",
            "memory_scope": "project",
            "scope_key": "project_123",
            "metadata": {"expires_at": "2026-10-30T14:00:00Z"},
        }
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(
        app,
        ["remember", "Deploy freeze", "Hold deploys.", "--scope", "project", "--expires", "2h"],
    )

    assert result.exit_code == 0, result.stdout
    payload = mock_client.remember_raw_memory.await_args.kwargs
    assert (payload["memory_scope"], payload["scope_key"]) == ("project", "project_123")
    output = _strip_ansi(result.stdout)
    assert "Remembered time-boxed notice: Deploy freeze" in output
    assert "Expires: 2026-10-30T14:00:00Z" in output


@patch("sibyl_cli.memory.resolve_project_reference", AsyncMock(return_value="project_123"))
@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_123")
@patch("sibyl_cli.memory.get_client")
def test_raw_remember_in_project_scope_fills_the_linked_project_key(
    mock_get_client: MagicMock,
    _mock_resolve_project_from_cwd: MagicMock,
) -> None:
    mock_client = _mock_capture_client()
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(
        app, ["remember", "Runbook", "Fail over.", "--raw", "--scope", "project"]
    )

    assert result.exit_code == 0, result.stdout
    payload = mock_client.remember_raw_memory.await_args.kwargs
    assert (payload["memory_scope"], payload["scope_key"]) == ("project", "project_123")


@pytest.mark.parametrize("raw", [True, False], ids=["raw", "graph"])
@pytest.mark.parametrize("scope_key", ["project_other", "Other Project"], ids=["id", "name"])
@patch("sibyl_cli.memory.resolve_project_from_cwd", return_value="project_checkout")
@patch("sibyl_cli.memory.get_client")
def test_a_project_scope_key_decides_the_project_from_any_checkout(
    mock_get_client: MagicMock,
    _mock_resolve_project_from_cwd: MagicMock,
    scope_key: str,
    raw: bool,
) -> None:
    mock_client = _mock_capture_client()
    mock_client.explore = AsyncMock(
        return_value={"entities": [{"id": "project_other", "name": "Other Project"}]}
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    result = CliRunner().invoke(
        app,
        ["remember", "Rotation", "Rotate the key.", "--scope", "project", "--scope-key", scope_key]
        + (["--raw"] if raw else ["--no-active-task"]),
    )

    assert result.exit_code == 0, result.stdout
    raw_payload = mock_client.remember_raw_memory.await_args.kwargs
    assert raw_payload["scope_key"] == "project_other"
    assert raw_payload["metadata"]["project_id"] == "project_other"
    if not raw:
        graph_metadata = mock_client.create_entity.await_args.kwargs["metadata"]
        assert graph_metadata["project_id"] == "project_other"
        assert graph_metadata["scope_key"] == "project_other"


async def test_raw_remember_client_sends_expiry_only_when_given() -> None:
    client = SibylClient(base_url="http://example.test/api", auth_token="token")
    client._request = AsyncMock(return_value={})  # type: ignore[method-assign]

    await client.remember_raw_memory(title="t", raw_content="c", expires_in="30m")
    await client.remember_raw_memory(title="t", raw_content="c")

    sent = [call.kwargs["json"] for call in client._request.await_args_list]
    assert sent[0]["expires_in"] == "30m"
    assert "expires_in" not in sent[1]
