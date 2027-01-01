"""Tests for the source and document commands."""

import re
from importlib import import_module
from unittest.mock import AsyncMock, MagicMock, patch

from typer.testing import CliRunner

from sibyl_cli import sources
from sibyl_cli.client import SibylClientError

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(text: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", text)


class TestSourceCommands:
    """What each command asks the server for."""

    @patch("sibyl_cli.document.get_client")
    def test_documents_list_uses_the_documents_api(self, mock_get_client: MagicMock) -> None:
        """documents list should use the document listing endpoint."""
        mock_client = MagicMock()
        mock_client.list_crawl_documents = AsyncMock(return_value={"documents": []})
        mock_get_client.return_value = mock_client

        runner = CliRunner()
        result = runner.invoke(
            sources.app,
            ["documents", "list", "--source", "src_123", "--json"],
        )

        assert result.exit_code == 0
        mock_client.list_crawl_documents.assert_called_once_with(source_id="src_123", limit=20)

    @patch("sibyl_cli.document.get_client")
    def test_documents_show_keeps_document_specific_404_message(
        self, mock_get_client: MagicMock
    ) -> None:
        """documents show should preserve its document-specific not-found wording."""
        mock_client = MagicMock()
        mock_client.get_crawl_document = AsyncMock(
            side_effect=SibylClientError(
                "Document missing",
                status_code=404,
                detail="doc_123",
            )
        )
        mock_get_client.return_value = mock_client

        runner = CliRunner()
        result = runner.invoke(sources.app, ["documents", "show", "doc_123"])

        assert result.exit_code == 1
        assert "Document not found: doc_123" in result.output

    @patch("sibyl_cli.sources.get_client")
    def test_read_treats_queued_as_success(self, mock_get_client: MagicMock) -> None:
        """read should not report queued jobs as failures."""
        mock_client = MagicMock()
        mock_client.start_crawl = AsyncMock(
            return_value={"status": "queued", "message": "Crawl job queued"}
        )
        mock_get_client.return_value = mock_client

        runner = CliRunner()
        result = runner.invoke(sources.app, ["read", "src_123"])

        assert result.exit_code == 0
        mock_client.start_crawl.assert_called_once_with(
            source_id="src_123",
            generate_embeddings=True,
        )

    @patch("sibyl_cli.sources.get_client")
    def test_status_uses_the_source_endpoints(self, mock_get_client: MagicMock) -> None:
        """status should read from the source and its status."""
        mock_client = MagicMock()
        mock_client.get_crawl_source = AsyncMock(
            return_value={
                "id": "src_123",
                "name": "Example Docs",
                "url": "https://docs.example.com",
                "crawl_status": "completed",
                "document_count": 12,
                "chunk_count": 24,
            }
        )
        mock_client.get_crawl_status = AsyncMock(
            return_value={
                "crawl_status": "completed",
                "document_count": 12,
                "chunk_count": 24,
                "current_job_id": None,
                "last_crawled_at": "2026-04-13T12:00:00",
                "last_error": None,
            }
        )
        mock_get_client.return_value = mock_client

        runner = CliRunner()
        result = runner.invoke(sources.app, ["status", "src_123", "--json"])

        assert result.exit_code == 0
        mock_client.get_crawl_source.assert_called_once_with("src_123")
        mock_client.get_crawl_status.assert_called_once_with("src_123")

    @patch("sibyl_cli.sources.get_client")
    def test_link_graph_can_create_new_entities(self, mock_get_client: MagicMock) -> None:
        """link-graph should forward the create-new flag to the API."""
        mock_client = MagicMock()
        mock_client.link_graph = AsyncMock(
            return_value={
                "status": "completed",
                "chunks_processed": 3,
                "entities_extracted": 5,
                "entities_linked": 2,
                "new_entities_created": 2,
                "chunks_remaining": 0,
            }
        )
        mock_get_client.return_value = mock_client

        runner = CliRunner()
        result = runner.invoke(
            sources.app,
            [
                "link-graph",
                "src_123",
                "--create-new",
            ],
        )

        assert result.exit_code == 0
        mock_client.link_graph.assert_called_once_with(
            source_id="src_123",
            batch_size=50,
            dry_run=False,
            create_new_entities=True,
        )
        assert "New entities created" in result.stdout


def test_main_help_lists_sources_once() -> None:
    runner = CliRunner()
    main_cli = import_module("sibyl_cli.main")

    result = runner.invoke(main_cli.app, ["--help"])
    help_text = _strip_ansi(result.stdout)

    assert result.exit_code == 0
    assert "\n  sources " in help_text
    assert "\n  crawl " not in help_text
    assert "\n  document " not in help_text
    assert "\n  source " not in help_text


def test_sources_help_shows_nested_documents_group() -> None:
    runner = CliRunner()

    result = runner.invoke(sources.app, ["--help"])

    assert result.exit_code == 0
    assert "list" in result.stdout
    assert "documents" in result.stdout
