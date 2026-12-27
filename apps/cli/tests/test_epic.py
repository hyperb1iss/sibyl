"""Tests for CLI epic commands.

Tests that epic commands properly wrap status/priority/assignees in metadata
when calling the API, since EntityUpdate only supports top-level fields
(name, description, content, category, languages, tags, metadata).
"""

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from sibyl_cli import epic, project


class TestCreateSendsWhatWasAskedFor:
    """The title can be one that exists, and the server keeps what isn't sent."""

    @staticmethod
    def sent(app: Any, module: str, *arguments: str) -> dict[str, Any]:
        client = MagicMock(create_entity=AsyncMock(return_value={"id": "epic_123456789abc"}))
        with patch(f"sibyl_cli.{module}.get_client", return_value=client):
            result = CliRunner().invoke(app, ["create", *arguments])
        assert result.exit_code == 0, result.output
        return client.create_entity.await_args.kwargs

    def test_a_bare_epic_names_no_text_status_or_priority(self) -> None:
        sent = self.sent(epic.app, "epic", "--title", "Lane removal", "--project", "project_1")
        assert sent["content"] == ""
        assert sent["metadata"] == {"project_id": "project_1"}

    def test_a_chosen_priority_and_description_are_sent(self) -> None:
        options = ("--project", "project_1", "--priority", "high", "-d", "All lanes go.")
        sent = self.sent(epic.app, "epic", "--title", "Lane removal", *options)
        assert sent["content"] == "All lanes go."
        assert sent["metadata"] == {"project_id": "project_1", "priority": "high"}

    def test_a_bare_project_names_no_text(self) -> None:
        sent = self.sent(project.app, "project", "--name", "Lane removal")
        assert (sent["content"], sent["metadata"]) == ("", None)


class TestEpicUpdateMetadata:
    """Test that epic update commands wrap fields in metadata correctly."""

    @pytest.fixture
    def mock_client(self) -> MagicMock:
        """Create a mock SibylClient."""
        client = MagicMock()
        client.update_entity = AsyncMock(return_value={"id": "epic_123456789abc", "success": True})
        return client

    @patch("sibyl_cli.epic.get_client")
    def test_update_status_wrapped_in_metadata(self, mock_get_client: MagicMock) -> None:
        """Epic update --status should be wrapped in metadata."""
        mock_client = MagicMock()
        mock_client.update_entity = AsyncMock(return_value={"id": "epic_123456789abc"})
        mock_get_client.return_value = mock_client

        from typer.testing import CliRunner

        runner = CliRunner()
        runner.invoke(epic.app, ["update", "epic_123456789abc", "--status", "completed"])

        # Should have called update_entity with metadata containing status
        mock_client.update_entity.assert_called_once()
        call_kwargs = mock_client.update_entity.call_args
        assert "metadata" in call_kwargs.kwargs
        assert call_kwargs.kwargs["metadata"]["status"] == "completed"

    @patch("sibyl_cli.epic.get_client")
    def test_update_priority_wrapped_in_metadata(self, mock_get_client: MagicMock) -> None:
        """Epic update --priority should be wrapped in metadata."""
        mock_client = MagicMock()
        mock_client.update_entity = AsyncMock(return_value={"id": "epic_123456789abc"})
        mock_get_client.return_value = mock_client

        from typer.testing import CliRunner

        runner = CliRunner()
        runner.invoke(epic.app, ["update", "epic_123456789abc", "--priority", "high"])

        mock_client.update_entity.assert_called_once()
        call_kwargs = mock_client.update_entity.call_args
        assert call_kwargs.kwargs["metadata"]["priority"] == "high"

    @patch("sibyl_cli.epic.get_client")
    def test_update_title_is_top_level(self, mock_get_client: MagicMock) -> None:
        """Epic update --title should be a top-level 'name' field."""
        mock_client = MagicMock()
        mock_client.update_entity = AsyncMock(return_value={"id": "epic_123456789abc"})
        mock_get_client.return_value = mock_client

        from typer.testing import CliRunner

        runner = CliRunner()
        runner.invoke(epic.app, ["update", "epic_123456789abc", "--title", "New Title"])

        mock_client.update_entity.assert_called_once()
        call_kwargs = mock_client.update_entity.call_args
        assert call_kwargs.kwargs.get("name") == "New Title"

    @patch("sibyl_cli.epic.get_client")
    def test_update_shows_what_the_server_warns_about(self, mock_get_client: MagicMock) -> None:
        answer = {"id": "epic_123456789abc", "warnings": ["The memory keeps its title."]}
        mock_get_client.return_value.update_entity = AsyncMock(return_value=answer)

        from typer.testing import CliRunner

        result = CliRunner().invoke(epic.app, ["update", "epic_123456789abc", "--title", "New"])

        assert result.exit_code == 0
        assert "The memory keeps its title." in result.output

    @patch("sibyl_cli.epic.get_client")
    def test_update_wraps_status_in_metadata(self, mock_get_client: MagicMock) -> None:
        """Epic update should wrap status in metadata."""
        mock_client = MagicMock()
        mock_client.update_entity = AsyncMock(return_value={"id": "epic_123456789abc"})
        mock_get_client.return_value = mock_client

        from typer.testing import CliRunner

        runner = CliRunner()
        runner.invoke(epic.app, ["update", "epic_123456789abc", "--status", "in_progress"])

        mock_client.update_entity.assert_called_once()
        call_kwargs = mock_client.update_entity.call_args
        assert call_kwargs.kwargs["metadata"]["status"] == "in_progress"

    @patch("sibyl_cli.epic.get_client")
    def test_update_accepts_short_prefix(self, mock_get_client: MagicMock) -> None:
        """Epic update should resolve unambiguous short prefixes."""
        mock_client = MagicMock()
        mock_client.resolve_id_prefix = AsyncMock(
            return_value={"matches": [{"id": "epic_123456789abc"}]}
        )
        mock_client.update_entity = AsyncMock(return_value={"id": "epic_123456789abc"})
        mock_get_client.return_value = mock_client

        from typer.testing import CliRunner

        runner = CliRunner()
        result = runner.invoke(epic.app, ["update", "123456", "--status", "in_progress", "--json"])

        assert result.exit_code == 0
        mock_client.resolve_id_prefix.assert_awaited_once_with("123456", entity_type="epic")
        mock_client.update_entity.assert_awaited_once()

    @patch("sibyl_cli.epic.get_client")
    def test_update_wraps_status_and_learnings_in_metadata(
        self, mock_get_client: MagicMock
    ) -> None:
        """Epic update should wrap status and learnings in metadata."""
        mock_client = MagicMock()
        mock_client.update_entity = AsyncMock(return_value={"id": "epic_123456789abc"})
        mock_get_client.return_value = mock_client

        from typer.testing import CliRunner

        runner = CliRunner()
        runner.invoke(
            epic.app,
            [
                "update",
                "epic_123456789abc",
                "--status",
                "completed",
                "--learnings",
                "Key insight",
            ],
        )

        mock_client.update_entity.assert_called_once()
        call_kwargs = mock_client.update_entity.call_args
        assert call_kwargs.kwargs["metadata"]["status"] == "completed"
        assert call_kwargs.kwargs["metadata"]["learnings"] == "Key insight"

    @patch("sibyl_cli.epic.get_client")
    def test_an_epic_is_archived_with_its_reason(self, mock_get_client: MagicMock) -> None:
        mock_client = MagicMock()
        mock_client.update_entity = AsyncMock(return_value={"id": "epic_123456789abc"})
        mock_get_client.return_value = mock_client

        from typer.testing import CliRunner

        arguments = ["--status", "archived", "--learnings", "Replaced by SSO"]
        result = CliRunner().invoke(epic.app, ["update", "epic_123456789abc", *arguments])

        assert result.exit_code == 0
        metadata = mock_client.update_entity.await_args.kwargs["metadata"]
        assert metadata == {"status": "archived", "learnings": "Replaced by SSO"}


class TestEpicIdValidation:
    """Test epic ID validation."""

    def test_validate_epic_id_accepts_valid_id(self) -> None:
        """Valid epic IDs should pass validation."""
        result = epic._validate_epic_id("epic_123456789abc")
        assert result == "epic_123456789abc"

    def test_validate_epic_id_rejects_wrong_prefix(self) -> None:
        """IDs without epic_ prefix should be rejected."""
        from sibyl_cli.client import SibylClientError

        with pytest.raises(SibylClientError) as exc_info:
            epic._validate_epic_id("task_123456789abc")
        assert "Invalid epic ID format" in str(exc_info.value)

    def test_validate_epic_id_rejects_short_id(self) -> None:
        """Short epic IDs should be rejected."""
        from sibyl_cli.client import SibylClientError

        with pytest.raises(SibylClientError) as exc_info:
            epic._validate_epic_id("epic_123")
        assert "too short" in str(exc_info.value)
