"""What `sibyl explore` prints from the server's answer."""

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from sibyl_cli import explore


def _explore(answer: dict[str, Any], *args: str) -> str:
    client = MagicMock(explore=AsyncMock(return_value=answer))
    with patch("sibyl_cli.explore.get_client", return_value=client):
        result = CliRunner().invoke(explore.app, list(args))
    assert result.exit_code == 0, result.output
    return result.stdout


def test_related_shows_the_link_and_its_direction() -> None:
    row = {
        "id": "task_1",
        "type": "task",
        "name": "Ship it",
        "relationship": "BELONGS_TO",
        "direction": "incoming",
        "distance": 1,
    }

    out = _explore({"entities": [row]}, "related", "project_1")

    assert "BELONGS_TO" in out
    assert "incoming" in out


@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_dependencies_come_before_the_task_that_needs_them(flags: list[str]) -> None:
    # The server answers with the starting task first.
    rows = [
        {"id": task_id, "name": task_id, "metadata": {"status": "todo"}}
        for task_id in ("task_goal", "task_middle", "task_first")
    ]

    out = _explore({"entities": rows}, "dependencies", "task_goal", *flags)

    assert out.index("task_first") < out.index("task_middle") < out.index("task_goal")


def test_a_dependency_cycle_is_reported() -> None:
    answer = {
        "entities": [{"id": "task_a", "name": "a", "metadata": {"status": "todo"}}],
        "filters": {"circular_dependencies": [{"from": "task_a", "to": "task_a"}]},
    }

    assert "Circular dependencies" in _explore(answer, "dependencies", "task_a")
    assert json.loads(_explore(answer, "dependencies", "task_a", "--json"))["has_cycles"] is True
