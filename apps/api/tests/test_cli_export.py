"""Tests for export CLI pagination behavior."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from typer.testing import CliRunner

from sibyl.cli import export as export_cli
from sibyl.cli.main import app as main_cli_app
from sibyl_core.migrate.archive import GRAPH_FILENAME, build_manifest, write_archive
from sibyl_core.models.entities import EntityType


@dataclass
class _FakeEntity:
    id: str
    name: str
    entity_type: str
    description: str = ""
    metadata: dict[str, object] | None = None
    created_at: str = "2026-04-14T00:00:00+00:00"

    def __post_init__(self) -> None:
        self.metadata = self.metadata or {}

    def model_dump(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "entity_type": self.entity_type,
            "description": self.description,
            "metadata": self.metadata,
            "created_at": self.created_at,
        }


@dataclass
class _FakeRelationship:
    id: str
    source_id: str
    target_id: str
    rel_type: str = "RELATED_TO"

    def model_dump(self) -> dict[str, object]:
        return {
            "id": self.id,
            "source_id": self.source_id,
            "target_id": self.target_id,
            "rel_type": self.rel_type,
        }


runner = CliRunner()


def test_export_commands_are_registered_on_main_cli() -> None:
    result = runner.invoke(main_cli_app, ["export", "--help"])

    assert result.exit_code == 0
    assert "graph" in result.stdout
    assert "okf" in result.stdout
    assert "tasks" in result.stdout
    assert "entities" in result.stdout


def test_export_tasks_pages_all_results(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "tasks.out"
    page_one = [
        _FakeEntity("task-1", "Task 1", "task"),
        _FakeEntity("task-2", "Task 2", "task"),
    ]
    page_two = [_FakeEntity("task-3", "Task 3", "task")]
    explore = AsyncMock(
        side_effect=[
            SimpleNamespace(entities=page_one, has_more=True),
            SimpleNamespace(entities=page_two, has_more=False),
        ]
    )

    monkeypatch.setattr(export_cli, "EXPLORE_PAGE_SIZE", 2)

    with patch("sibyl_core.tools.core.explore", explore):
        result = runner.invoke(
            export_cli.app,
            ["tasks", "--format", "json", "--output", str(output)],
        )

    assert result.exit_code == 0
    exported = json.loads(output.with_suffix(".json").read_text())
    assert [item["id"] for item in exported] == ["task-1", "task-2", "task-3"]
    assert explore.await_args_list == [
        call(
            limit=2,
            offset=0,
            enforce_memory_scope=False,
            mode="list",
            types=["task"],
            project=None,
            status=None,
        ),
        call(
            limit=2,
            offset=2,
            enforce_memory_scope=False,
            mode="list",
            types=["task"],
            project=None,
            status=None,
        ),
    ]


def test_export_tasks_resumes_at_the_servers_next_offset(tmp_path: Path, monkeypatch) -> None:
    """A window the recheck shortened or emptied is still a full window.

    Advancing by what came back re-read the tail of a short window into the
    export, and an empty window with more behind it ended the walk early,
    which truncated a backup without a word.
    """
    output = tmp_path / "tasks.out"
    short_window = [_FakeEntity("task-1", "Task 1", "task")]
    filtered_window: list[_FakeEntity] = []
    last_window = [_FakeEntity("task-2", "Task 2", "task")]
    explore = AsyncMock(
        side_effect=[
            SimpleNamespace(entities=short_window, has_more=True, next_offset=2),
            SimpleNamespace(entities=filtered_window, has_more=True, next_offset=4),
            SimpleNamespace(entities=last_window, has_more=False, next_offset=None),
        ]
    )

    monkeypatch.setattr(export_cli, "EXPLORE_PAGE_SIZE", 2)

    with patch("sibyl_core.tools.core.explore", explore):
        result = runner.invoke(
            export_cli.app,
            ["tasks", "--format", "json", "--output", str(output)],
        )

    assert result.exit_code == 0
    exported = json.loads(output.with_suffix(".json").read_text())
    assert [item["id"] for item in exported] == ["task-1", "task-2"]
    assert [kwargs["offset"] for kwargs in (c.kwargs for c in explore.await_args_list)] == [
        0,
        2,
        4,
    ]


def test_export_tasks_widens_an_empty_window_on_a_legacy_server(
    tmp_path: Path, monkeypatch
) -> None:
    """Without next_offset, an empty page that still has more advances a full page."""
    output = tmp_path / "tasks.out"
    explore = AsyncMock(
        side_effect=[
            SimpleNamespace(entities=[], has_more=True),
            SimpleNamespace(entities=[_FakeEntity("task-9", "Task 9", "task")], has_more=False),
        ]
    )

    monkeypatch.setattr(export_cli, "EXPLORE_PAGE_SIZE", 2)

    with patch("sibyl_core.tools.core.explore", explore):
        result = runner.invoke(
            export_cli.app,
            ["tasks", "--format", "json", "--output", str(output)],
        )

    assert result.exit_code == 0
    exported = json.loads(output.with_suffix(".json").read_text())
    assert [item["id"] for item in exported] == ["task-9"]
    assert [c.kwargs["offset"] for c in explore.await_args_list] == [0, 2]


def test_export_entities_pages_all_results(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "entities.out"
    page_one = [
        _FakeEntity("pattern-1", "Pattern 1", "pattern"),
        _FakeEntity("pattern-2", "Pattern 2", "pattern"),
    ]
    page_two = [_FakeEntity("pattern-3", "Pattern 3", "pattern")]
    explore = AsyncMock(
        side_effect=[
            SimpleNamespace(entities=page_one, has_more=True),
            SimpleNamespace(entities=page_two, has_more=False),
        ]
    )

    monkeypatch.setattr(export_cli, "EXPLORE_PAGE_SIZE", 2)

    with patch("sibyl_core.tools.core.explore", explore):
        result = runner.invoke(
            export_cli.app,
            ["entities", "--type", "pattern", "--format", "json", "--output", str(output)],
        )

    assert result.exit_code == 0
    exported = json.loads(output.with_suffix(".json").read_text())
    assert [item["id"] for item in exported] == ["pattern-1", "pattern-2", "pattern-3"]
    assert explore.await_args_list == [
        call(limit=2, offset=0, enforce_memory_scope=False, mode="list", types=["pattern"]),
        call(limit=2, offset=2, enforce_memory_scope=False, mode="list", types=["pattern"]),
    ]


def test_export_graph_pages_entities_and_relationships(tmp_path: Path, monkeypatch) -> None:
    output = tmp_path / "graph.json"
    entity_manager = MagicMock()
    relationship_manager = MagicMock()

    pattern_page_one = [
        _FakeEntity("pattern-1", "Pattern 1", "pattern"),
        _FakeEntity("pattern-2", "Pattern 2", "pattern"),
    ]
    pattern_page_two = [_FakeEntity("pattern-3", "Pattern 3", "pattern")]
    relationship_page_one = [
        _FakeRelationship("rel-1", "pattern-1", "pattern-2"),
        _FakeRelationship("rel-2", "pattern-2", "pattern-3"),
        _FakeRelationship("rel-3", "pattern-3", "pattern-1"),
    ]
    relationship_page_two = [_FakeRelationship("rel-4", "pattern-1", "pattern-3")]

    async def list_by_type(
        entity_type: EntityType, *, limit: int, offset: int
    ) -> list[_FakeEntity]:
        assert limit == 2
        if entity_type == EntityType.PATTERN:
            if offset == 0:
                return pattern_page_one
            if offset == 2:
                return pattern_page_two
        return []

    async def list_all(*, limit: int, offset: int) -> list[_FakeRelationship]:
        assert limit == 3
        if offset == 0:
            return relationship_page_one
        if offset == 3:
            return relationship_page_two
        return []

    entity_manager.list_by_type = AsyncMock(side_effect=list_by_type)
    relationship_manager.list_all = AsyncMock(side_effect=list_all)

    monkeypatch.setattr(export_cli, "GRAPH_ENTITY_PAGE_SIZE", 2)
    monkeypatch.setattr(export_cli, "GRAPH_RELATIONSHIP_PAGE_SIZE", 3)

    runtime = SimpleNamespace(
        entity_manager=entity_manager,
        relationship_manager=relationship_manager,
    )

    with patch(
        "sibyl_core.services.graph.get_surreal_graph_runtime",
        AsyncMock(return_value=runtime),
    ):
        result = runner.invoke(
            export_cli.app,
            ["graph", "--org-id", "org-123", "--output", str(output)],
        )

    assert result.exit_code == 0
    exported = json.loads(output.read_text())
    assert exported["version"] == "2.0"
    assert exported["created_at"]
    assert exported["organization_id"] == "org-123"
    assert exported["entity_count"] == 3
    assert exported["relationship_count"] == 4
    assert exported["metadata"]["entity_count"] == 3
    assert exported["metadata"]["relationship_count"] == 4
    assert entity_manager.list_by_type.await_args_list[:2] == [
        call(EntityType.PATTERN, limit=2, offset=0),
        call(EntityType.PATTERN, limit=2, offset=2),
    ]
    assert relationship_manager.list_all.await_args_list == [
        call(limit=3, offset=0),
        call(limit=3, offset=3),
    ]


def test_export_okf_writes_archive_projection(tmp_path: Path) -> None:
    graph_payload = {
        "version": "2.0",
        "created_at": "2026-07-03T12:00:00+00:00",
        "organization_id": "org-123",
        "entity_count": 2,
        "relationship_count": 1,
        "episode_count": 0,
        "mention_count": 0,
        "entities": [
            {"id": "task-1", "entity_type": "task", "name": "Export task"},
            {"id": "project-1", "entity_type": "project", "name": "Export project"},
        ],
        "relationships": [
            {
                "id": "rel-1",
                "source_id": "task-1",
                "target_id": "project-1",
                "relationship_type": "BELONGS_TO",
            }
        ],
        "episodes": [],
        "mentions": [],
    }
    graph_bytes = json.dumps(graph_payload).encode("utf-8")
    archive = tmp_path / "sibyl.tar.gz"
    write_archive(
        archive,
        manifest=build_manifest(
            organization_id="org-123",
            source_store="surreal",
            files={GRAPH_FILENAME: graph_bytes},
        ),
        files={GRAPH_FILENAME: graph_bytes},
    )
    output = tmp_path / "okf"

    result = runner.invoke(
        export_cli.app,
        ["okf", "--archive", str(archive), "--output", str(output)],
    )

    assert result.exit_code == 0
    assert "OKF bundle exported" in result.stdout
    assert (output / "index.md").exists()
    assert (output / "entities/task-1.md").exists()
    assert "[project-1](/entities/project-1.md)" in (output / "entities/task-1.md").read_text(
        encoding="utf-8"
    )


def test_export_okf_requires_force_for_non_empty_output(tmp_path: Path) -> None:
    graph_payload = {
        "version": "2.0",
        "created_at": "2026-07-03T12:00:00+00:00",
        "organization_id": "org-123",
        "entity_count": 1,
        "relationship_count": 0,
        "episode_count": 0,
        "mention_count": 0,
        "entities": [{"id": "task-1", "entity_type": "task", "name": "Export task"}],
        "relationships": [],
        "episodes": [],
        "mentions": [],
    }
    graph_bytes = json.dumps(graph_payload).encode("utf-8")
    archive = tmp_path / "sibyl.tar.gz"
    write_archive(
        archive,
        manifest=build_manifest(
            organization_id="org-123",
            source_store="surreal",
            files={GRAPH_FILENAME: graph_bytes},
        ),
        files={GRAPH_FILENAME: graph_bytes},
    )
    output = tmp_path / "okf"
    (output / "entities").mkdir(parents=True)
    stale = output / "entities" / "stale.md"
    stale.write_text("stale", encoding="utf-8")

    failed = runner.invoke(
        export_cli.app,
        ["okf", "--archive", str(archive), "--output", str(output)],
    )

    assert failed.exit_code == 1
    assert "not empty" in failed.stdout
    assert stale.exists()

    replaced = runner.invoke(
        export_cli.app,
        ["okf", "--archive", str(archive), "--output", str(output), "--force"],
    )

    assert replaced.exit_code == 0
    assert not stale.exists()
    assert (output / "entities/task-1.md").exists()


@pytest.mark.parametrize(
    ("args", "target"),
    [
        (["graph", "--org-id", "org-123"], "sibyl_core.services.graph.get_surreal_graph_runtime"),
        (["tasks"], "sibyl.cli.export._explore_paginated"),
        (["entities", "--type", "task"], "sibyl.cli.export._explore_paginated"),
    ],
    ids=["graph", "tasks", "entities"],
)
def test_an_export_that_fails_exits_nonzero(tmp_path: Path, args: list[str], target: str) -> None:
    output = tmp_path / "export.json"
    with patch(target, AsyncMock(side_effect=RuntimeError("connection closed"))):
        result = runner.invoke(export_cli.app, [*args, "--output", str(output)])

    assert result.exit_code == 1
    assert "connection closed" in result.output
    assert list(tmp_path.iterdir()) == []
