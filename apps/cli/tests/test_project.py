"""Tests for project CLI helpers."""

from unittest.mock import AsyncMock, MagicMock, patch

from typer.testing import CliRunner

from sibyl_cli.project import app


def test_project_link_accepts_slug_reference() -> None:
    mock_client = MagicMock()
    mock_client.explore = AsyncMock(
        return_value={"entities": [{"id": "project_123", "name": "Hypercolor"}]}
    )

    with (
        patch("sibyl_cli.project.get_client", return_value=mock_client),
        patch("sibyl_cli.project.set_path_mapping") as mock_set_path_mapping,
    ):
        result = CliRunner().invoke(
            app,
            ["link", "hypercolor", "--path", "/tmp/hypercolor"],
        )

    assert result.exit_code == 0
    assert "Linked" in result.stdout
    mock_client.explore.assert_awaited_once()
    mock_set_path_mapping.assert_called_once_with(
        "/tmp/hypercolor", "project_123", context=mock_client.context_name
    )


def test_project_link_rejects_inaccessible_direct_id() -> None:
    mock_client = MagicMock()
    mock_client.explore = AsyncMock(
        return_value={"entities": [{"id": "project_123", "name": "Hypercolor"}]}
    )

    with (
        patch("sibyl_cli.project.get_client", return_value=mock_client),
        patch("sibyl_cli.project.set_path_mapping") as mock_set_path_mapping,
    ):
        result = CliRunner().invoke(
            app,
            ["link", "project_missing", "--path", "/tmp/hypercolor"],
        )

    assert result.exit_code == 1
    assert "No project matches 'project_missing'" in result.output
    mock_set_path_mapping.assert_not_called()


def test_project_link_auto_matches_current_directory() -> None:
    mock_client = MagicMock()
    mock_client.explore = AsyncMock(
        return_value={"entities": [{"id": "project_123", "name": "Hypercolor"}]}
    )

    with (
        patch("sibyl_cli.project.get_client", return_value=mock_client),
        patch("sibyl_cli.project.set_path_mapping") as mock_set_path_mapping,
    ):
        result = CliRunner().invoke(app, ["link", "--path", "/tmp/hypercolor"])

    assert result.exit_code == 0
    assert "Linked" in result.stdout
    mock_set_path_mapping.assert_called_once_with(
        "/tmp/hypercolor", "project_123", context=mock_client.context_name
    )


def test_project_link_auto_matches_repository_url_basename() -> None:
    mock_client = MagicMock()
    mock_client.explore = AsyncMock(
        return_value={
            "entities": [
                {
                    "id": "project_123",
                    "name": "Other",
                    "metadata": {"repository_url": "git@github.com:hyperb1iss/hypercolor.git"},
                }
            ]
        }
    )

    with (
        patch("sibyl_cli.project.get_client", return_value=mock_client),
        patch("sibyl_cli.project.set_path_mapping") as mock_set_path_mapping,
    ):
        result = CliRunner().invoke(app, ["link", "--path", "/tmp/hypercolor"])

    assert result.exit_code == 0
    assert "Linked" in result.stdout
    mock_set_path_mapping.assert_called_once_with(
        "/tmp/hypercolor", "project_123", context=mock_client.context_name
    )


def test_project_link_requires_explicit_id_for_ambiguous_matches() -> None:
    mock_client = MagicMock()
    mock_client.explore = AsyncMock(
        return_value={
            "entities": [
                {"id": "project_123", "name": "Hypercolor"},
                {"id": "project_456", "name": "hypercolor"},
            ]
        }
    )

    with (
        patch("sibyl_cli.project.get_client", return_value=mock_client),
        patch("sibyl_cli.project.set_path_mapping") as mock_set_path_mapping,
    ):
        result = CliRunner().invoke(app, ["link", "--path", "/tmp/hypercolor"])

    assert result.exit_code == 1
    assert "More than one project matches" in result.output
    assert "project_123, project_456" in result.output
    assert "sibyl project list" in result.output
    mock_set_path_mapping.assert_not_called()
