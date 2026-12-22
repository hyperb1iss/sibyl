"""Tests for the session bundle CLI surface."""

import json
from unittest.mock import AsyncMock, MagicMock, patch

from typer.testing import CliRunner

from sibyl_cli.config_store import Context
from sibyl_cli.main import app


class _FakeClientContext:
    def __init__(self, client: MagicMock) -> None:
        self._client = client

    async def __aenter__(self) -> MagicMock:
        return self._client

    async def __aexit__(self, exc_type, exc, tb) -> None:  # type: ignore[no-untyped-def]
        return None


@patch("sibyl_cli.session.get_effective_server_url", return_value="http://localhost:3334")
@patch("sibyl_cli.session.resolve_project_from_cwd", return_value="project_123")
@patch(
    "sibyl_cli.session.get_current_context", return_value=("project_123", "/home/user/dev/sibyl")
)
@patch("sibyl_cli.session.resolve_effective_context")
@patch("sibyl_cli.session.get_client")
def test_session_bundle_json_packages_context_tasks_and_memories(
    mock_get_client: MagicMock,
    mock_resolve_effective_context: MagicMock,
    mock_get_current_context: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
    mock_get_effective_server_url: MagicMock,
) -> None:
    context = MagicMock()
    context.name = "local"
    context.org_slug = "hyper"
    mock_resolve_effective_context.return_value = context

    mock_client = MagicMock()
    mock_client.get_entity = AsyncMock(
        return_value={
            "id": "project_123",
            "name": "Sibyl",
            "description": "Durable project memory",
        }
    )
    mock_client.explore = AsyncMock(
        return_value={
            "entities": [
                {
                    "id": "task_1",
                    "name": "Fix session bundle",
                    "metadata": {"status": "doing", "priority": "high"},
                },
                {
                    "id": "task_2",
                    "name": "Audit raw capture",
                    "metadata": {"status": "blocked", "priority": "critical"},
                },
            ]
        }
    )
    mock_client.search = AsyncMock(
        return_value={
            "results": [
                {
                    "id": "task_1",
                    "name": "Fix session bundle",
                    "entity_type": "task",
                    "content": "task duplicate",
                    "metadata": {},
                },
                {
                    "id": "decision_1",
                    "name": "Use context packs for wake-up",
                    "entity_type": "decision",
                    "content": "[Hooks] Keep session-start thin and call a first-class bundle command.",
                    "metadata": {},
                },
            ]
        }
    )
    mock_client.recall_raw_memory = AsyncMock(return_value={"memories": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["session", "bundle", "--json"])

    assert result.exit_code == 0

    payload = json.loads(result.stdout)
    assert payload["context"]["project_name"] == "Sibyl"
    assert payload["context"]["project_description"] == "Durable project memory"
    assert payload["query"] == "Fix session bundle | Audit raw capture"
    assert payload["remember_next"] == "Unblock Audit raw capture before you pick up new work."
    assert payload["tasks"] == [
        {
            "id": "task_1",
            "name": "Fix session bundle",
            "status": "doing",
            "priority": "high",
            "feature": None,
            "branch_name": None,
        },
        {
            "id": "task_2",
            "name": "Audit raw capture",
            "status": "blocked",
            "priority": "critical",
            "feature": None,
            "branch_name": None,
        },
    ]
    assert payload["relevant_entities"] == [
        {
            "id": "decision_1",
            "name": "Use context packs for wake-up",
            "entity_type": "decision",
            "source": None,
            "preview": "Keep session-start thin and call a first-class bundle command.",
            "document_id": None,
            "memory_scope": None,
            "scope_key": None,
        }
    ]

    mock_client.get_entity.assert_awaited_once_with(
        "project_123", include_summary=False, related_limit=0
    )
    mock_client.search.assert_awaited_once_with(
        "Fix session bundle | Audit raw capture",
        project="project_123",
        limit=5,
        include_documents=False,
        include_graph=True,
    )
    mock_get_effective_server_url.assert_called_once_with()
    mock_resolve_project_from_cwd.assert_called_once_with()
    mock_get_current_context.assert_called_once_with()


@patch("sibyl_cli.session.get_effective_server_url", return_value="http://localhost:3334")
@patch("sibyl_cli.session.resolve_project_from_cwd", return_value="project_123")
@patch(
    "sibyl_cli.session.get_current_context", return_value=("project_123", "/home/user/dev/sibyl")
)
@patch("sibyl_cli.session.resolve_effective_context")
@patch("sibyl_cli.session.get_client")
def test_session_bundle_json_blends_raw_memory(
    mock_get_client: MagicMock,
    mock_resolve_effective_context: MagicMock,
    mock_get_current_context: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
    mock_get_effective_server_url: MagicMock,
) -> None:
    context = MagicMock()
    context.name = "local"
    context.org_slug = "hyper"
    mock_resolve_effective_context.return_value = context

    mock_client = MagicMock()
    mock_client.get_entity = AsyncMock(return_value={"id": "project_123", "name": "Sibyl"})
    mock_client.explore = AsyncMock(
        return_value={
            "entities": [
                {
                    "id": "task_1",
                    "name": "Fix session bundle",
                    "metadata": {"status": "doing", "priority": "high"},
                }
            ]
        }
    )
    mock_client.search = AsyncMock(return_value={"results": []})
    mock_client.recall_raw_memory = AsyncMock(
        side_effect=[
            {
                "memories": [
                    {
                        "id": "raw_private",
                        "title": "Private wake note",
                        "raw_content": "Remember the private handoff.",
                        "source_id": "cli:manual",
                        "memory_scope": "private",
                        "scope_key": None,
                    }
                ]
            },
            {
                "memories": [
                    {
                        "id": "raw_project",
                        "title": "Project wake note",
                        "raw_content": "Remember the project handoff.",
                        "source_id": "api:manual",
                        "memory_scope": "project",
                        "scope_key": "project_123",
                    }
                ]
            },
        ]
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["session", "bundle", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert [memory["id"] for memory in payload["relevant_entities"]] == [
        "raw_memory:raw_private",
        "raw_memory:raw_project",
    ]
    assert payload["relevant_entities"][0]["entity_type"] == "raw_memory"
    assert payload["relevant_entities"][0]["memory_scope"] == "private"
    assert payload["relevant_entities"][1]["scope_key"] == "project_123"
    assert [
        call.kwargs["memory_scope"] for call in mock_client.recall_raw_memory.await_args_list
    ] == ["private", "project"]


@patch("sibyl_cli.session.get_effective_server_url", return_value="http://localhost:3334")
@patch("sibyl_cli.session.resolve_project_from_cwd", return_value="project_123")
@patch(
    "sibyl_cli.session.get_current_context", return_value=("project_123", "/home/user/dev/sibyl")
)
@patch("sibyl_cli.session.resolve_effective_context")
@patch("sibyl_cli.session.get_client")
def test_session_bundle_dedupes_same_memory_with_different_ids(
    mock_get_client: MagicMock,
    mock_resolve_effective_context: MagicMock,
    mock_get_current_context: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
    mock_get_effective_server_url: MagicMock,
) -> None:
    context = MagicMock()
    context.name = "local"
    context.org_slug = "hyper"
    mock_resolve_effective_context.return_value = context

    mock_client = MagicMock()
    mock_client.get_entity = AsyncMock(return_value={"id": "project_123", "name": "Sibyl"})
    mock_client.explore = AsyncMock(return_value={"entities": []})
    mock_client.search = AsyncMock(return_value={"results": []})
    mock_client.recall_raw_memory = AsyncMock(
        side_effect=[
            {
                "memories": [
                    {
                        "id": "raw_private",
                        "title": "HA deploy runbook",
                        "raw_content": "Deploy via GitHub, then pull on the box.",
                        "source_id": "cli:manual",
                        "memory_scope": "private",
                        "scope_key": None,
                    }
                ]
            },
            {
                "memories": [
                    {
                        "id": "raw_project",
                        "title": "HA deploy runbook",
                        "raw_content": "Deploy via GitHub, then pull on the box.",
                        "source_id": "api:manual",
                        "memory_scope": "project",
                        "scope_key": "project_123",
                    }
                ]
            },
        ]
    )
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["session", "bundle", "deploy HA", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert [memory["id"] for memory in payload["relevant_entities"]] == ["raw_memory:raw_private"]


@patch("sibyl_cli.session.get_effective_server_url", return_value="http://localhost:3334")
@patch("sibyl_cli.session.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.session.get_current_context", return_value=(None, None))
@patch("sibyl_cli.session.resolve_effective_context", return_value=None)
@patch("sibyl_cli.session.get_client")
def test_session_bundle_without_project_guides_user_to_link_one(
    mock_get_client: MagicMock,
    mock_resolve_effective_context: MagicMock,
    mock_get_current_context: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
    mock_get_effective_server_url: MagicMock,
) -> None:
    """An unlinked session start used to list other projects' tasks and memories."""
    mock_client = MagicMock()
    mock_client.explore = AsyncMock(
        return_value={
            "entities": [
                {
                    "id": "task_elsewhere",
                    "name": "Another project's task",
                    "metadata": {"status": "doing", "project_id": "project_other"},
                }
            ]
        }
    )
    mock_client.search = AsyncMock(
        return_value={
            "results": [
                {
                    "id": "memory_elsewhere",
                    "name": "Another project's memory",
                    "entity_type": "pattern",
                    "metadata": {"project_id": "project_other"},
                }
            ]
        }
    )
    mock_client.recall_raw_memory = AsyncMock(return_value={"memories": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["session", "bundle", "--json"])

    assert result.exit_code == 0

    payload = json.loads(result.stdout)
    assert payload["context"]["project_id"] is None
    assert payload["context"]["scope"] == "none"
    assert payload["query"] is None
    assert payload["tasks"] == []
    assert payload["relevant_entities"] == []
    mock_client.explore.assert_not_called()
    assert (
        payload["remember_next"]
        == "Link this directory to a project so session context stays scoped."
    )

    mock_client.get_entity.assert_not_called()
    mock_client.search.assert_not_called()
    mock_client.recall_raw_memory.assert_not_called()
    mock_get_effective_server_url.assert_called_once_with()
    mock_resolve_project_from_cwd.assert_called_once_with()
    mock_get_current_context.assert_called_once_with()


@patch("sibyl_cli.session.get_effective_server_url", return_value="http://localhost:3334")
@patch("sibyl_cli.session.resolve_project_from_cwd", return_value="project_123")
@patch(
    "sibyl_cli.session.get_current_context", return_value=("project_123", "/home/user/dev/sibyl")
)
@patch("sibyl_cli.session.resolve_effective_context")
@patch("sibyl_cli.session.get_client")
def test_session_bundle_renders_human_output(
    mock_get_client: MagicMock,
    mock_resolve_effective_context: MagicMock,
    mock_get_current_context: MagicMock,
    mock_resolve_project_from_cwd: MagicMock,
    mock_get_effective_server_url: MagicMock,
) -> None:
    context = MagicMock()
    context.name = "local"
    context.org_slug = "hyper"
    mock_resolve_effective_context.return_value = context

    mock_client = MagicMock()
    mock_client.get_entity = AsyncMock(return_value={"id": "project_123", "name": "Sibyl"})
    mock_client.explore = AsyncMock(
        return_value={
            "entities": [
                {
                    "id": "task_1",
                    "name": "Fix session bundle",
                    "metadata": {"status": "doing", "priority": "high"},
                }
            ]
        }
    )
    mock_client.search = AsyncMock(
        return_value={
            "results": [
                {
                    "id": "decision_1",
                    "name": "Session bundles stay small",
                    "entity_type": "decision",
                    "content": "Keep the bundle tight and readable.",
                    "metadata": {},
                }
            ]
        }
    )
    mock_client.recall_raw_memory = AsyncMock(return_value={"memories": []})
    mock_get_client.return_value = _FakeClientContext(mock_client)

    runner = CliRunner()
    result = runner.invoke(app, ["session", "bundle"])

    assert result.exit_code == 0
    assert "Session Bundle" in result.stdout
    assert "Fix session bundle" in result.stdout
    assert "Session bundles stay small" in result.stdout
    assert "Remember Next" in result.stdout


def test_session_bundle_remember_next_uses_remember_for_active_task() -> None:
    from sibyl_core.session_bundle import remember_next

    assert (
        remember_next(
            [{"id": "task_1", "name": "Build memory loop", "status": "doing"}],
            [],
            has_project=True,
        )
        == "Continue Build memory loop and capture anything non-obvious with `sibyl remember`."
    )


def test_session_bundle_remember_next_uses_remember_without_active_tasks() -> None:
    from sibyl_core.session_bundle import remember_next

    assert (
        remember_next([], [], has_project=True)
        == "No active tasks yet. Start one or remember the next useful learning."
    )


def _scoped_session_client() -> MagicMock:
    client = MagicMock()
    client.get_entity = AsyncMock(return_value={"name": "Default Project"})
    client.explore = AsyncMock(return_value={"entities": []})
    client.search = AsyncMock(return_value={"results": []})
    client.recall_raw_memory = AsyncMock(return_value={"memories": []})
    return client


@patch("sibyl_cli.session.get_effective_server_url", return_value="http://localhost:3334")
@patch("sibyl_cli.session.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.session.get_current_context", return_value=(None, None))
@patch(
    "sibyl_cli.session.resolve_effective_context",
    return_value=Context(
        name="local",
        server_url="http://localhost:3334",
        org_slug=None,
        default_project="project_default",
    ),
)
@patch("sibyl_cli.session.get_client")
def test_session_bundle_uses_the_context_default_like_recall_does(
    mock_get_client: MagicMock, *_mocks: MagicMock
) -> None:
    client = _scoped_session_client()
    mock_get_client.return_value = _FakeClientContext(client)

    result = CliRunner().invoke(app, ["session", "bundle", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["context"]["project_id"] == "project_default"
    assert payload["context"]["scope"] == "project"
    assert client.explore.await_args.kwargs["project"] == "project_default"


@patch("sibyl_cli.project_scope.get_default_project", return_value="project_legacy")
@patch("sibyl_cli.session.get_effective_server_url", return_value="http://localhost:3334")
@patch("sibyl_cli.session.resolve_project_from_cwd", return_value=None)
@patch("sibyl_cli.session.get_current_context", return_value=(None, None))
@patch("sibyl_cli.session.resolve_effective_context", return_value=None)
@patch("sibyl_cli.session.get_client")
def test_session_bundle_honours_the_legacy_default_project(
    mock_get_client: MagicMock, *_mocks: MagicMock
) -> None:
    client = _scoped_session_client()
    mock_get_client.return_value = _FakeClientContext(client)

    result = CliRunner().invoke(app, ["session", "bundle", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["context"]["project_id"] == "project_legacy"
    assert client.explore.await_args.kwargs["project"] == "project_legacy"
