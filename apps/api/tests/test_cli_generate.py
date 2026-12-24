"""Tests for synthetic data generation CLI commands."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from sibyl.cli import generate as generate_cli

runner = CliRunner()


def test_clean_requires_org_id() -> None:
    result = runner.invoke(generate_cli.app, ["clean", "--yes"])

    assert result.exit_code == 1
    assert "--org-id is required for graph operations" in result.output


def test_an_unknown_scenario_exits_nonzero() -> None:
    result = runner.invoke(generate_cli.app, ["scenario", "no-such-scenario"])

    assert result.exit_code == 1
    assert "Unknown scenario" in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["realistic", "--no-llm", "--projects", "1", "--tasks", "1"],
        ["stress", "--entities", "10", "--relationships", "10"],
        ["clean", "--yes"],
    ],
    ids=["realistic", "stress", "clean"],
)
def test_a_generator_that_cannot_reach_the_database_exits_nonzero(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    refused = AsyncMock(side_effect=RuntimeError("connection closed"))
    for name in ("get_surreal_graph_runtime", "get_surreal_graph_client"):
        monkeypatch.setattr(f"sibyl_core.services.graph.{name}", refused)

    # Both generators ask before they store what they made.
    result = runner.invoke(generate_cli.app, [*args, "--org-id", "org-123"], input="y\n")

    assert "connection closed" in result.output
    assert result.exit_code == 1


def test_count_result_rows_prefers_count_fields() -> None:
    rows = [{"count": 2}, {"count": 3}, {"uuid": "entity-1"}]

    assert generate_cli._count_result_rows(rows) == 5


def test_count_result_rows_falls_back_to_row_count() -> None:
    rows = [{"uuid": "entity-1"}, {"uuid": "entity-2"}]

    assert generate_cli._count_result_rows(rows) == 2


@pytest.mark.asyncio
async def test_generated_graph_uses_supported_direct_bulk_capabilities() -> None:
    entity_manager = AsyncMock()
    relationship_manager = AsyncMock()
    entity_manager.create_direct_bulk.return_value = ["entity-1", "entity-2"]
    relationship_manager.create_direct_bulk.return_value = ["relationship-1"]

    counts = await generate_cli._store_generated_graph(
        entity_manager,
        relationship_manager,
        ["entity-one", "entity-two"],
        ["relationship-one"],
        write_batch_size=100,
    )

    assert counts == (2, 1)
    entity_manager.create_direct_bulk.assert_awaited_once_with(
        ["entity-one", "entity-two"],
        write_batch_size=100,
    )
    relationship_manager.create_direct_bulk.assert_awaited_once_with(
        ["relationship-one"],
        write_batch_size=100,
    )
