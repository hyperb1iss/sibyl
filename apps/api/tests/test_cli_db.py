"""Tests for database CLI graph restore compatibility."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from sibyl.cli import db as db_cli, migrate as migrate_cli
from sibyl_core.pytest_stores import ask
from sibyl_core.tools.admin import BackupData, RestoreResult

runner = CliRunner()


def test_legacy_fix_embeddings_command_is_not_registered() -> None:
    command_names = {command.name for command in db_cli.app.registered_commands}

    assert "fix-embeddings" not in command_names


def test_first_count_handles_dict_and_tuple_rows() -> None:
    assert db_cli._first_count([{"count": 3}]) == 3
    assert db_cli._first_count([{"deleted": 2}]) == 2
    assert db_cli._first_count([(4,)]) == 4
    assert db_cli._first_count([]) == 0


def test_clear_requires_org_id() -> None:
    result = runner.invoke(db_cli.app, ["clear", "--yes"])

    assert result.exit_code == 1
    assert "--org-id is required for graph operations" in result.output


def test_clear_uses_graph_tables() -> None:
    client = SimpleNamespace(execute_query=AsyncMock(return_value=[]))

    with (
        patch(
            "sibyl_core.services.graph.get_surreal_graph_client",
            AsyncMock(return_value=client),
        ),
        patch("sibyl_core.services.graph.prepare_graph_schema", AsyncMock()),
    ):
        result = runner.invoke(db_cli.app, ["clear", "--yes", "--org-id", "org-123"])

    assert result.exit_code == 0
    assert client.execute_query.await_count >= 1
    assert all(
        call.kwargs["group_id"] == "org-123" for call in client.execute_query.await_args_list
    )


def test_clear_says_before_it_asks_that_an_api_backup_is_no_way_back() -> None:
    result = runner.invoke(db_cli.app, ["clear", "--org-id", "org-123"], input="n\n")

    said = " ".join(result.output.split())
    assert said.index("An API backup can't bring it back") < said.index("Are you absolutely sure?")
    assert "Cancelled" in said


def test_reembed_requires_org_id_and_a_known_plane() -> None:
    missing = runner.invoke(db_cli.app, ["reembed", "--yes"])
    unknown = runner.invoke(db_cli.app, ["reembed", "--yes", "--org-id", "org", "--plane", "x"])

    assert missing.exit_code == 1
    assert "--org-id is required" in missing.output
    assert unknown.exit_code == 1
    assert "--plane must be graph, documents, or all" in unknown.output


@pytest.fixture
def planes(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """``reembed`` against two organizations whose stores are stubs."""
    from contextlib import asynccontextmanager

    from sibyl_core.services.embedding_sweep import EmbeddingSchemaPendingError, OwedVectors

    @asynccontextmanager
    async def content_session():
        yield "content"

    # Stores whose upgrade has not run, and graphs that a real run upgraded.
    stubs = SimpleNamespace(calls=[], pending=set(), upgraded=[])

    async def graph_client(org_id):
        return SimpleNamespace(group_id=org_id)

    async def upgrade_graph(client):
        stubs.upgraded.append(client.group_id)
        stubs.pending.discard(client.group_id)

    async def require_graph_schema(client):
        if client.group_id in stubs.pending:
            raise EmbeddingSchemaPendingError(client.group_id)

    def stub(target: str, name: str, rows: OwedVectors) -> None:
        async def call(store, **options):
            organization = store if isinstance(store, str) else store.group_id
            if options.get("client") in stubs.pending:
                raise EmbeddingSchemaPendingError("content")
            stubs.calls.append((name, organization, options.get("dry_run")))
            return rows

        monkeypatch.setattr(f"sibyl_core.services.{target}", call)

    graph, documents = "graph_embedding_sweep", "document_embedding_sweep"
    every, chunks = OwedVectors(owed=52_000, withheld=300), OwedVectors(owed=15)
    stub(f"{graph}.count_graph_embeddings_for_reembed", "count graph", every)
    stub(f"{graph}.mark_graph_embeddings_for_reembed", "mark graph", every)
    stub(f"{documents}.count_document_chunk_embeddings_for_reembed", "count chunks", chunks)
    stub(f"{documents}.mark_document_chunk_embeddings_for_reembed", "mark chunks", chunks)
    missing = OwedVectors(owed=5_000, withheld=198)
    stub(f"{graph}.repair_missing_graph_embeddings", "repair graph", missing)
    stub(
        f"{documents}.repair_missing_document_chunk_embeddings",
        "repair chunks",
        OwedVectors(owed=12),
    )
    monkeypatch.setattr("sibyl_core.services.graph.get_surreal_graph_client", graph_client)
    monkeypatch.setattr("sibyl_core.services.graph.prepare_graph_schema", upgrade_graph)
    monkeypatch.setattr(
        f"sibyl_core.services.{graph}.require_graph_sweep_schema", require_graph_schema
    )
    monkeypatch.setattr("sibyl.core_runtime_ports.install_core_runtime_ports", lambda: None)
    monkeypatch.setattr(
        "sibyl.persistence.organization_runtime.list_org_ids",
        AsyncMock(return_value=["org-a", "org-b"]),
    )
    monkeypatch.setattr("sibyl.persistence.surreal.content.surreal_content_client", content_session)
    return stubs


def test_reembed_dry_run_counts_every_organization_and_changes_nothing(planes) -> None:
    result = runner.invoke(db_cli.app, ["reembed", "--dry-run"])

    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert "org-a: graph 52,000 rows would be re-embedded" in output
    assert "org-a: graph 300 more are not shown to readers and get no new vector until" in output
    assert "org-b: documents 15 rows would be re-embedded" in output
    assert "graph 104,000, documents 30; nothing changed" in output
    assert planes.calls == [
        (command, organization, None)
        for organization in ("org-a", "org-b")
        for command in ("count graph", "count chunks")
    ]


def test_reembed_marks_both_planes_for_the_sweep(planes) -> None:
    result = runner.invoke(db_cli.app, ["reembed", "--yes", "--org-id", "org-b"])

    assert result.exit_code == 0, result.output
    assert planes.calls == [("mark graph", "org-b", None), ("mark chunks", "org-b", None)]
    assert "Queued: graph 52,000, documents 15." in " ".join(result.output.split())


def test_reembed_missing_dry_run_counts_only_missing_vectors(planes) -> None:
    result = runner.invoke(db_cli.app, ["reembed", "--missing", "--dry-run"])

    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert "org-a: graph 5,000 rows without a vector would get one" in output
    assert "org-a: graph 198 more are not shown to readers" in output
    assert "org-b: documents 12 rows without a vector would get one" in output
    assert "sibyl sources read --no-embed` stored without a vector are included" in output
    assert "graph 10,000, documents 24; nothing changed" in output
    assert planes.calls == [
        (command, organization, True)
        for organization in ("org-a", "org-b")
        for command in ("repair graph", "repair chunks")
    ]


@pytest.mark.parametrize("missing", [["--missing"], []], ids=["missing", "every vector"])
def test_a_reembed_dry_run_goes_on_past_a_store_that_awaits_its_upgrade(planes, missing) -> None:
    planes.pending = {"org-a"}
    result = runner.invoke(db_cli.app, ["reembed", "--dry-run", *missing])

    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert "org-a: graph not counted, because its schema upgrade has not run yet" in output
    assert "Dry run over 2 organization(s), 1 not counted in full: graph" in output
    assert [organization for _, organization, _ in planes.calls] == ["org-a", "org-b", "org-b"]
    assert planes.upgraded == []

    # The organizations share the store of their chunks.
    planes.pending, planes.calls = {"content"}, []
    result = runner.invoke(db_cli.app, ["reembed", "--dry-run", *missing])

    assert result.exit_code == 0, result.output
    output = " ".join(result.output.split())
    assert "org-a: documents not counted" in output
    assert "org-b: documents not counted" in output
    assert [organization for _, organization, _ in planes.calls] == ["org-a", "org-b"]


@pytest.mark.parametrize("missing", [["--missing"], []], ids=["missing", "every vector"])
def test_a_real_reembed_upgrades_the_graph_and_stops_at_a_pending_store(planes, missing) -> None:
    planes.pending = {"org-a", "content"}
    result = runner.invoke(db_cli.app, ["reembed", "--yes", "--org-id", "org-a", *missing])

    assert result.exit_code == 1
    assert "Re-embed failed" in result.output
    assert "Queued" not in result.output
    assert planes.upgraded == ["org-a"]
    assert len(planes.calls) == 1


def test_reembed_missing_queues_one_plane_and_says_what_it_will_do(planes) -> None:
    command = ["reembed", "--missing", "--org-id", "org-a", "--plane", "graph"]

    declined = runner.invoke(db_cli.app, command, input="n\n")
    assert declined.exit_code == 1
    asked = " ".join(declined.output.split())
    assert "Make the missing graph vectors of organization org-a?" in asked
    assert "keeps every stored vector" in asked
    assert "Replace" not in asked
    assert planes.calls == []

    accepted = runner.invoke(db_cli.app, command, input="y\n")
    assert accepted.exit_code == 0, accepted.output
    assert "Queued: graph 5,000." in accepted.output
    assert planes.calls == [("repair graph", "org-a", False)]


def test_reembed_warns_what_replacing_every_vector_does_to_search(planes) -> None:
    result = runner.invoke(db_cli.app, ["reembed", "--org-id", "org-a"], input="n\n")

    assert result.exit_code == 1
    asked = " ".join(result.output.split())
    assert "Replace every graph and document vector of organization org-a?" in asked
    assert "search by meaning misses each row until its new vector is made" in asked
    assert planes.calls == []


def test_stats_requires_org_id() -> None:
    result = runner.invoke(db_cli.app, ["stats"])

    assert result.exit_code == 1
    assert "--org-id is required for graph operations" in result.output


def test_inventory_requires_org_id() -> None:
    result = runner.invoke(db_cli.app, ["inventory"])

    assert result.exit_code == 1
    assert "--org-id is required for inventory" in result.output


def test_plan_probes_requires_org_id() -> None:
    result = runner.invoke(db_cli.app, ["plan-probes"])

    assert result.exit_code == 1
    assert "--org-id is required for plan probes" in result.output


def test_inventory_collects_schema_tables_orphans_and_vectors() -> None:
    class FakeInventoryClient:
        def __init__(self, *, plane: str) -> None:
            self.plane = plane
            self.close = AsyncMock()
            self.execute_query = AsyncMock(side_effect=self._execute_query)

        async def _execute_query(self, query: str, **params: object) -> object:
            assert params.get("org_id", "org-123") == "org-123"
            if query == "INFO FOR DB;":
                return [{"tables": {f"{self.plane}_table": "DEFINE TABLE"}}]
            if query.startswith("INFO FOR TABLE"):
                table = query.removeprefix("INFO FOR TABLE ").removesuffix(";")
                return [{"indexes": {f"idx_{table}_uuid": f"DEFINE INDEX idx_{table}_uuid"}}]
            if "FROM schema_version" in query:
                return [{"name": self.plane, "version": 1, "embedding_dimension": None}]
            if "count()" in query:
                return [{"count": 2}]
            return []

    auth_client = FakeInventoryClient(plane="auth")
    content_client = FakeInventoryClient(plane="content")
    graph_client = FakeInventoryClient(plane="graph")

    with (
        patch("sibyl.persistence.surreal.auth.build_surreal_auth_client", return_value=auth_client),
        patch(
            "sibyl.persistence.surreal.content.build_surreal_content_client",
            return_value=content_client,
        ),
        patch(
            "sibyl_core.services.graph.get_surreal_graph_client",
            AsyncMock(return_value=graph_client),
        ),
    ):
        result = runner.invoke(db_cli.app, ["inventory", "--org-id", "org-123", "--json"])

    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["org_id"] == "org-123"
    assert payload["auth"]["schema_versions"][0]["name"] == "auth"
    assert payload["content"]["tables"][0]["count"] == 2
    assert payload["graph"]["tables"][0]["indexes"][0]["name"].startswith("idx_")
    assert payload["orphans"]["content"][0]["name"] == "crawled_documents_missing_source"
    assert {vector["plane"] for vector in payload["vectors"]} == {"content", "graph"}
    auth_client.close.assert_awaited_once()
    content_client.close.assert_awaited_once()
    graph_client.close.assert_awaited_once()


def test_plan_probes_runs_graph_and_content_explain_queries() -> None:
    class FakePlanClient:
        def __init__(self) -> None:
            self.close = AsyncMock()
            self.execute_query = AsyncMock(side_effect=self._execute_query)

        async def _execute_query(self, query: str, **_params: object) -> object:
            if "fact_embedding" in query:
                index = "idx_relates_fact_embedding"
            elif "document_chunks" in query and "content @0@" in query:
                index = "idx_document_chunks_content_ft"
            elif "document_chunks" in query:
                index = "idx_document_chunks_embedding"
            else:
                index = "idx_entity_embedding"
            return [{"operation": "Iterate Index", "detail": {"plan": {"index": index}}}]

    content_client = FakePlanClient()
    graph_client = FakePlanClient()

    with (
        patch(
            "sibyl.persistence.surreal.content.build_surreal_content_client",
            return_value=content_client,
        ),
        patch(
            "sibyl_core.services.graph.get_surreal_graph_client",
            AsyncMock(return_value=graph_client),
        ),
    ):
        result = runner.invoke(
            db_cli.app,
            [
                "plan-probes",
                "--org-id",
                "org-123",
                "--source-id",
                "source-123",
                "--project-id",
                "project-123",
                "--graph-embedding-dim",
                "4",
                "--content-embedding-dim",
                "4",
                "--json",
            ],
        )

    assert result.exit_code == 0
    payload = json.loads(result.output)
    assert payload["org_id"] == "org-123"
    assert len(payload["probes"]) == 5
    assert {probe["plane"] for probe in payload["probes"]} == {"graph", "content"}
    assert all(probe["analysis"]["uses_expected_index"] for probe in payload["probes"])
    assert content_client.execute_query.await_count == 2
    assert graph_client.execute_query.await_count == 3
    content_client.close.assert_awaited_once()
    graph_client.close.assert_awaited_once()


def test_restore_accepts_graph_export_payload(tmp_path: Path) -> None:
    graph_file = tmp_path / "graph-export.json"
    graph_file.write_text(
        json.dumps(
            {
                "metadata": {
                    "exported_at": "2026-04-19T10:00:00+00:00",
                    "entity_count": 2,
                    "relationship_count": 1,
                },
                "entities": [{"id": "entity-1"}, {"id": "entity-2"}],
                "relationships": [{"id": "rel-1"}],
            }
        ),
        encoding="utf-8",
    )

    restore_backup = AsyncMock(
        return_value=RestoreResult(
            success=True,
            quarantined=[],
            integrity_conflicts=[],
            entities_restored=2,
            relationships_restored=1,
            entities_skipped=0,
            relationships_skipped=0,
            duration_seconds=0.1,
            errors=[],
        )
    )

    with (
        patch("sibyl.cli.db._prepare_graph_runtime_async", AsyncMock()),
        patch("sibyl_core.tools.admin.restore_backup", restore_backup),
    ):
        result = runner.invoke(
            db_cli.app,
            ["restore", str(graph_file), "--org-id", "org-123", "--yes"],
        )

    assert result.exit_code == 0
    backup_data = restore_backup.await_args.args[0]
    assert backup_data.version == "2.0"
    assert backup_data.created_at == "2026-04-19T10:00:00+00:00"
    assert backup_data.organization_id == "org-123"
    assert backup_data.entity_count == 2
    assert backup_data.relationship_count == 1
    assert len(backup_data.entities) == 2
    assert len(backup_data.relationships) == 1
    assert restore_backup.await_args.kwargs == {
        "organization_id": "org-123",
        "skip_existing": True,
    }


@pytest.mark.parametrize("command", ["restore", "import"])
@pytest.mark.parametrize(("deleted", "episodes"), [(2, 0), (1, 0), (2, 1)])
def test_a_restore_that_brings_nothing_back_says_so(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    command: str,
    deleted: int,
    episodes: int,
) -> None:
    backup = {"entities": [{"id": "one"}, {"id": "two"}]}
    graph_file = tmp_path / "graph-export.json"
    graph_file.write_text(json.dumps(backup))
    answer = RestoreResult(
        success=True,
        quarantined=[],
        integrity_conflicts=[{"reason": "retained_tombstone"}] * deleted,
        entities_restored=2 - deleted,
        relationships_restored=0,
        entities_skipped=deleted,
        relationships_skipped=3,
        mentions_skipped=1,
        episodes_restored=episodes,
        duration_seconds=0.1,
        errors=[],
    )

    with (
        patch("sibyl.cli.db._prepare_graph_runtime_async", AsyncMock()),
        patch("sibyl_core.tools.admin.restore_backup", AsyncMock(return_value=answer)),
    ):
        if command == "restore":
            result = runner.invoke(
                db_cli.app, ["restore", str(graph_file), "--org-id", "org-123", "--yes"]
            )
            assert result.exit_code == 0
            output, done = result.output, "Restore complete!"
        else:
            assert migrate_cli._restore_graph_payload(backup, "org-123", clean=False)
            output, done = capsys.readouterr().out, "Graph writes applied"

    said = " ".join(output.split())
    nothing = deleted == 2 and not episodes
    assert f"deleted on this server, and stay deleted: {deleted}" in said
    assert ("Nothing of the graph was restored." in said) is nothing
    assert (done in said) is not nothing
    assert f"Skipped: {deleted} entities, 3 relationships, 0 episodes, 1 mentions" in said
    assert "a link with an end that isn't there" in said


def test_restore_prefers_top_level_backup_metadata(tmp_path: Path) -> None:
    graph_file = tmp_path / "graph-backup.json"
    graph_file.write_text(
        json.dumps(
            {
                "version": "3.0",
                "created_at": "2026-04-19T11:00:00+00:00",
                "organization_id": "org-backup",
                "entity_count": 7,
                "relationship_count": 5,
                "metadata": {
                    "exported_at": "stale",
                    "entity_count": 1,
                    "relationship_count": 1,
                },
                "entities": [{"id": "entity-1"}],
                "relationships": [{"id": "rel-1"}],
            }
        ),
        encoding="utf-8",
    )

    restore_backup = AsyncMock(
        return_value=RestoreResult(
            success=True,
            quarantined=[],
            integrity_conflicts=[],
            entities_restored=1,
            relationships_restored=1,
            entities_skipped=0,
            relationships_skipped=0,
            duration_seconds=0.1,
            errors=[],
        )
    )

    with (
        patch("sibyl.cli.db._prepare_graph_runtime_async", AsyncMock()),
        patch("sibyl_core.tools.admin.restore_backup", restore_backup),
    ):
        result = runner.invoke(
            db_cli.app,
            ["restore", str(graph_file), "--org-id", "org-override", "--yes"],
        )

    assert result.exit_code == 0
    backup_data = restore_backup.await_args.args[0]
    assert backup_data.version == "3.0"
    assert backup_data.created_at == "2026-04-19T11:00:00+00:00"
    assert backup_data.organization_id == "org-backup"
    assert backup_data.entity_count == 7
    assert backup_data.relationship_count == 5


def test_restore_prepares_graph_runtime_before_restore(tmp_path: Path) -> None:
    graph_file = tmp_path / "graph-export.json"
    graph_file.write_text(
        json.dumps(
            {
                "entities": [{"id": "entity-1"}],
                "relationships": [],
            }
        ),
        encoding="utf-8",
    )

    restore_backup = AsyncMock(
        return_value=RestoreResult(
            success=True,
            quarantined=[],
            integrity_conflicts=[],
            entities_restored=1,
            relationships_restored=0,
            entities_skipped=0,
            relationships_skipped=0,
            duration_seconds=0.1,
            errors=[],
        )
    )

    prepare = AsyncMock()

    with (
        patch(
            "sibyl.cli.db._prepare_graph_runtime",
            side_effect=AssertionError("sync helper should not be used"),
        ),
        patch("sibyl.cli.db._prepare_graph_runtime_async", prepare),
        patch("sibyl_core.tools.admin.restore_backup", restore_backup),
    ):
        result = runner.invoke(
            db_cli.app,
            ["restore", str(graph_file), "--org-id", "org-123", "--yes"],
        )

    assert result.exit_code == 0
    prepare.assert_awaited_once_with("org-123", clean=False)


def _restore_exit_code(tmp_path: Path, restore_backup: AsyncMock) -> int:
    graph_file = tmp_path / "graph-export.json"
    graph_file.write_text(
        json.dumps({"entities": [{"id": "entity-1"}], "relationships": []}),
        encoding="utf-8",
    )
    with (
        patch("sibyl.cli.db._prepare_graph_runtime_async", AsyncMock()),
        patch("sibyl_core.tools.admin.restore_backup", restore_backup),
    ):
        result = runner.invoke(
            db_cli.app,
            ["restore", str(graph_file), "--org-id", "org-123", "--yes"],
        )
    return result.exit_code


def test_restore_exits_nonzero_when_the_restore_reports_failure(tmp_path: Path) -> None:
    restore_backup = AsyncMock(
        return_value=RestoreResult(
            success=False,
            quarantined=[],
            integrity_conflicts=[],
            entities_restored=0,
            relationships_restored=0,
            entities_skipped=0,
            relationships_skipped=0,
            duration_seconds=0.1,
            errors=["relates_to restore refused partway"],
        )
    )

    assert _restore_exit_code(tmp_path, restore_backup) == 1


def test_restore_exits_nonzero_when_the_restore_raises(tmp_path: Path) -> None:
    restore_backup = AsyncMock(side_effect=RuntimeError("connection closed"))

    assert _restore_exit_code(tmp_path, restore_backup) == 1


def test_prepare_graph_runtime_bootstraps_native_schema_and_clears_rows() -> None:
    client = SimpleNamespace(execute_query=AsyncMock(return_value=[]))
    bootstrap_schema = AsyncMock()

    with (
        patch(
            "sibyl_core.services.graph.get_surreal_graph_client",
            AsyncMock(return_value=client),
        ),
        patch("sibyl_core.backends.surreal.schema.bootstrap_schema", bootstrap_schema),
    ):
        db_cli._prepare_graph_runtime("org-123", clean=True)

    bootstrap_schema.assert_awaited_once_with(client, reset=True)
    assert client.execute_query.await_count >= 1
    assert all(
        call.kwargs["group_id"] == "org-123" for call in client.execute_query.await_args_list
    )


_DATABASE_COMMANDS = {
    "clear": ("sibyl.cli.db._get_graph_client", ["--yes"]),
    "stats": ("sibyl.cli.db._get_graph_client", []),
    "inventory": ("sibyl.cli.db.collect_database_inventory", []),
    "plan-probes": ("sibyl.cli.db.collect_query_plan_probe_report", []),
}
_BACKFILLS = {
    "backfill-task-relationships": "backfill_task_project_relationships",
    "backfill-project-ids": "backfill_project_id_from_relationships",
    "backfill-denormalized-fields": "backfill_denormalized_fields",
    "backfill-episode-relationships": "backfill_episode_task_relationships",
}


def _invoke_failing(command: str, target: str, args: list[str]):
    with patch(target, AsyncMock(side_effect=RuntimeError("connection closed"))):
        return runner.invoke(db_cli.app, [command, "--org-id", "org-123", *args])


@pytest.mark.parametrize("command", _DATABASE_COMMANDS)
def test_a_command_that_cannot_reach_the_database_exits_nonzero(command: str) -> None:
    result = _invoke_failing(command, *_DATABASE_COMMANDS[command])

    assert "connection closed" in result.output
    assert result.exit_code == 1


@pytest.mark.parametrize("command", _BACKFILLS)
def test_a_backfill_that_raises_exits_nonzero(command: str) -> None:
    result = _invoke_failing(command, f"sibyl_core.tools.admin.{_BACKFILLS[command]}", [])

    assert "connection closed" in result.output
    assert result.exit_code == 1


@pytest.mark.parametrize("success", [True, False])
@pytest.mark.parametrize("command", _BACKFILLS)
def test_a_backfill_exits_with_what_it_reported(command: str, success: bool) -> None:
    # The backfills catch their own errors, so a dead database arrives here as
    # an unsuccessful result and not as an exception.
    outcome = MagicMock(
        success=success, duration_seconds=0.1, errors=[] if success else ["connection closed"]
    )
    with patch(f"sibyl_core.tools.admin.{_BACKFILLS[command]}", AsyncMock(return_value=outcome)):
        result = runner.invoke(db_cli.app, [command, "--org-id", "org-123"])

    assert ("connection closed" in result.output) is not success
    assert result.exit_code == (0 if success else 1)


def _run_backup(output: Path, **result: object):
    outcome = SimpleNamespace(
        **{
            "success": True,
            "backup_data": BackupData(
                version="3.0",
                created_at="2026-12-23T00:00:00+00:00",
                organization_id="org-123",
                entity_count=0,
                relationship_count=0,
                entities=[],
                relationships=[],
            ),
            "entity_count": 0,
            "relationship_count": 0,
            "duration_seconds": 0.1,
            "message": "Backup created",
            **result,
        }
    )
    with patch("sibyl_core.tools.admin.create_backup", AsyncMock(return_value=outcome)):
        return runner.invoke(db_cli.app, ["backup", "--org-id", "org-123", "--output", str(output)])


def test_backup_writes_the_file_it_reports(tmp_path: Path) -> None:
    output = tmp_path / "backup.json"

    result = _run_backup(output)

    assert result.exit_code == 0, result.output
    assert json.loads(output.read_text())["organization_id"] == "org-123"


def test_backup_exits_nonzero_when_the_capture_fails(tmp_path: Path) -> None:
    output = tmp_path / "backup.json"

    result = _run_backup(
        output, success=False, backup_data=None, message="Backup failed: connection closed"
    )

    assert result.exit_code == 1
    assert "Backup failed: connection closed" in result.output
    assert not output.exists()


def test_backup_exits_nonzero_when_the_file_cannot_be_written(tmp_path: Path) -> None:
    result = _run_backup(tmp_path / "missing" / "backup.json")

    assert result.exit_code == 1
    assert "could not write" in " ".join(result.output.split())


class _StubSchemaClient:
    """Minimal Surreal stand-in for the schema-init introspection queries."""

    def __init__(
        self,
        *,
        version: int | None,
        tables: dict[str, str] | None = None,
        indexes: dict[str, dict[str, str]] | None = None,
        version_read_error: str = "",
    ) -> None:
        self.version = version
        self.tables = tables or {}
        self.indexes = indexes or {}
        self.version_read_error = version_read_error
        self.statements: list[str] = []

    async def execute_query(self, statement: str, **_params: object) -> object:
        self.statements.append(statement)
        stripped = statement.strip()
        if stripped.startswith("SELECT version FROM (IF record::exists(schema_version:"):
            if self.version_read_error:
                raise RuntimeError(self.version_read_error)
            return [] if self.version is None else [{"version": self.version}]
        if stripped == "INFO FOR DB;":
            return [{"tables": self.tables}]
        if stripped.startswith("INFO FOR TABLE "):
            table = stripped.removeprefix("INFO FOR TABLE ").rstrip(";").strip()
            return [{"indexes": self.indexes.get(table, {})}]
        if stripped.startswith("DEFINE INDEX"):
            raise RuntimeError("Database index already contains 'dirty'")
        return None

    async def close(self) -> None:
        return None


def _run_db_init(
    auth_client: object,
    content_client: object,
    *,
    args: list[str] | None = None,
    auth_bootstrap: object | None = None,
    content_bootstrap: object | None = None,
):
    from sibyl_core.backends.surreal.schema_invariants import SchemaInvariantPlan

    empty_plan = SchemaInvariantPlan()
    with (
        patch("sibyl.persistence.surreal.auth.build_surreal_auth_client", lambda: auth_client),
        patch(
            "sibyl.persistence.surreal.content.build_surreal_content_client",
            lambda: content_client,
        ),
        patch("sibyl_core.backends.surreal.bootstrap_auth_schema", auth_bootstrap or AsyncMock()),
        patch(
            "sibyl_core.backends.surreal.bootstrap_content_schema",
            content_bootstrap or AsyncMock(),
        ),
        patch(
            "sibyl_core.backends.surreal.auth_schema.auth_schema_invariant_plan",
            lambda: empty_plan,
        ),
        patch(
            "sibyl_core.backends.surreal.content_schema.content_schema_invariant_plan",
            lambda **_kwargs: empty_plan,
        ),
        patch("sibyl.config.settings.store", "surreal"),
    ):
        return runner.invoke(db_cli.app, ["init", *(args or [])])


def test_db_init_reports_a_version_read_failure_instead_of_assuming_zero() -> None:
    """A store that cannot be read must not look like a fresh one that migrated cleanly."""
    from sibyl_core.backends.surreal.auth_schema import AUTH_SCHEMA_CURRENT_VERSION
    from sibyl_core.backends.surreal.content_schema import CONTENT_SCHEMA_CURRENT_VERSION

    result = _run_db_init(
        _StubSchemaClient(version=AUTH_SCHEMA_CURRENT_VERSION, version_read_error="socket closed"),
        _StubSchemaClient(version=CONTENT_SCHEMA_CURRENT_VERSION),
    )

    assert result.exit_code == 1
    assert "schema state could not be read" in result.output
    assert "socket closed" in result.output


def test_db_init_fails_when_migrations_stop_short_of_the_target() -> None:
    from sibyl_core.backends.surreal.auth_schema import AUTH_SCHEMA_CURRENT_VERSION
    from sibyl_core.backends.surreal.content_schema import CONTENT_SCHEMA_CURRENT_VERSION

    result = _run_db_init(
        _StubSchemaClient(version=AUTH_SCHEMA_CURRENT_VERSION),
        _StubSchemaClient(version=CONTENT_SCHEMA_CURRENT_VERSION - 1),
    )

    assert result.exit_code == 1
    assert f"expected v{CONTENT_SCHEMA_CURRENT_VERSION}" in result.output


def test_db_init_reads_a_fresh_store_through_the_record_existence_check() -> None:
    """A store never bootstrapped has no schema_version table yet.

    SurrealDB 4 fails a plain read of an undefined table, so init must ask
    through the existence-checked record query, see v0, and then bootstrap.
    """
    from sibyl_core.backends.surreal.auth_schema import AUTH_SCHEMA_CURRENT_VERSION
    from sibyl_core.backends.surreal.content_schema import CONTENT_SCHEMA_CURRENT_VERSION

    auth = _StubSchemaClient(version=None)
    content = _StubSchemaClient(version=None)

    def bootstrapped(client: _StubSchemaClient, version: int) -> AsyncMock:
        async def bootstrap(_client: object) -> None:
            client.version = version

        return AsyncMock(side_effect=bootstrap)

    result = _run_db_init(
        auth,
        content,
        args=["--json"],
        auth_bootstrap=bootstrapped(auth, AUTH_SCHEMA_CURRENT_VERSION),
        content_bootstrap=bootstrapped(content, CONTENT_SCHEMA_CURRENT_VERSION),
    )

    assert result.exit_code == 0, result.output
    planes = json.loads(result.output)["planes"]
    assert [plane["version_before"] for plane in planes] == [0, 0]
    assert [plane["version_after"] for plane in planes] == [
        AUTH_SCHEMA_CURRENT_VERSION,
        CONTENT_SCHEMA_CURRENT_VERSION,
    ]
    for client in (auth, content):
        reads = [s for s in client.statements if "schema_version" in s]
        assert reads
        assert all("record::exists(schema_version:" in s for s in reads)


def test_db_init_json_stays_parseable_when_the_bootstrap_logs() -> None:
    import structlog

    from sibyl_core.backends.surreal.auth_schema import AUTH_SCHEMA_CURRENT_VERSION
    from sibyl_core.backends.surreal.content_schema import CONTENT_SCHEMA_CURRENT_VERSION
    from sibyl_core.logging import configure_logging

    async def noisy_bootstrap(_client: object) -> None:
        structlog.get_logger().warning("surreal_schema_unique_index_skipped")

    previous = structlog.get_config()
    configure_logging(service_name="api", level="INFO")
    try:
        result = _run_db_init(
            _StubSchemaClient(version=AUTH_SCHEMA_CURRENT_VERSION),
            _StubSchemaClient(version=CONTENT_SCHEMA_CURRENT_VERSION),
            args=["--json"],
            auth_bootstrap=noisy_bootstrap,
        )
    finally:
        structlog.configure(**previous)

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["ok"] is True
    assert "surreal_schema_unique_index_skipped" in result.stderr


def test_db_init_succeeds_when_both_planes_reach_their_target() -> None:
    from sibyl_core.backends.surreal.auth_schema import AUTH_SCHEMA_CURRENT_VERSION
    from sibyl_core.backends.surreal.content_schema import CONTENT_SCHEMA_CURRENT_VERSION

    result = _run_db_init(
        _StubSchemaClient(version=AUTH_SCHEMA_CURRENT_VERSION),
        _StubSchemaClient(version=CONTENT_SCHEMA_CURRENT_VERSION),
    )

    assert result.exit_code == 0
    assert "Schema up to date" in result.output


def test_db_init_fails_when_a_required_unique_index_is_missing() -> None:
    """Reaching the target version is not enough if a skipped index left dedupe unenforced."""
    from sibyl_core.backends.surreal.auth_schema import AUTH_SCHEMA_CURRENT_VERSION
    from sibyl_core.backends.surreal.content_schema import CONTENT_SCHEMA_CURRENT_VERSION
    from sibyl_core.backends.surreal.schema_invariants import (
        SchemaInvariantPlan,
        UniqueIndexRequirement,
    )

    plan = SchemaInvariantPlan(
        schemafull_tables=("memory_usage_events",),
        unique_indexes=(
            UniqueIndexRequirement(
                name="idx_memory_usage_events_uuid",
                table="memory_usage_events",
                fields=("uuid",),
                statement=(
                    "DEFINE INDEX IF NOT EXISTS idx_memory_usage_events_uuid "
                    "ON memory_usage_events FIELDS uuid UNIQUE;"
                ),
            ),
        ),
    )
    content_client = _StubSchemaClient(
        version=CONTENT_SCHEMA_CURRENT_VERSION,
        tables={"memory_usage_events": "DEFINE TABLE memory_usage_events TYPE ANY SCHEMAFULL"},
        indexes={"memory_usage_events": {}},
    )

    with (
        patch(
            "sibyl.persistence.surreal.auth.build_surreal_auth_client",
            lambda: _StubSchemaClient(version=AUTH_SCHEMA_CURRENT_VERSION),
        ),
        patch(
            "sibyl.persistence.surreal.content.build_surreal_content_client",
            lambda: content_client,
        ),
        patch("sibyl_core.backends.surreal.bootstrap_auth_schema", AsyncMock()),
        patch("sibyl_core.backends.surreal.bootstrap_content_schema", AsyncMock()),
        patch(
            "sibyl_core.backends.surreal.auth_schema.auth_schema_invariant_plan",
            SchemaInvariantPlan,
        ),
        patch(
            "sibyl_core.backends.surreal.content_schema.content_schema_invariant_plan",
            lambda **_kwargs: plan,
        ),
        patch("sibyl.config.settings.store", "surreal"),
    ):
        result = runner.invoke(db_cli.app, ["init"])

    assert result.exit_code == 1
    assert "unmet" in result.output
    assert "idx_memory_usage_events_uuid" in result.output
    assert "sibyld db duplicates" in result.output


class _EmbeddedClient:
    """Adapter that gives the CLI its client shape over an embedded SurrealDB."""

    def __init__(self, connection: object) -> None:
        self._connection = connection

    async def execute_query(self, statement: str, **params: object) -> object:
        return await ask(self._connection, statement, params or None)

    async def close(self) -> None:
        return None


def _usage_event(uuid: str, item_id: str) -> str:
    return f"""
    CREATE memory_usage_events CONTENT {{
        uuid: '{uuid}',
        organization_id: 'org-a',
        session_key: 's',
        message_key: 'm',
        source_surface: 'recall',
        item_kind: 'raw_capture',
        item_id: '{item_id}',
        signal_type: 'exposure',
        metadata: {{}},
        event_at: d'2026-07-11T00:00:00Z',
        created_at: d'2026-07-11T00:00:00Z'
    }};
    """


async def _seeded_usage_store():
    from surrealdb import AsyncSurreal

    connection = AsyncSurreal("memory://")
    await connection.use("cli_duplicates", "content")
    for item_id in ("item-0", "item-1", "item-2"):
        await ask(connection, _usage_event("dup", item_id))
    await ask(connection, _usage_event("solo", "item-3"))
    return connection


def _run_duplicates(connection: object, args: list[str]):
    from sibyl_core.backends.surreal.content_schema import content_schema_invariant_plan
    from sibyl_core.backends.surreal.schema_invariants import SchemaInvariantPlan

    plan = content_schema_invariant_plan()
    usage_only = SchemaInvariantPlan(
        unique_indexes=tuple(
            item for item in plan.unique_indexes if item.table == "memory_usage_events"
        ),
    )
    client = _EmbeddedClient(connection)
    with (
        patch(
            "sibyl.persistence.surreal.auth.build_surreal_auth_client",
            lambda: _StubSchemaClient(version=0),
        ),
        patch("sibyl.persistence.surreal.content.build_surreal_content_client", lambda: client),
        patch(
            "sibyl_core.backends.surreal.auth_schema.auth_schema_invariant_plan",
            SchemaInvariantPlan,
        ),
        patch(
            "sibyl_core.backends.surreal.content_schema.content_schema_invariant_plan",
            lambda **_kwargs: usage_only,
        ),
        patch("sibyl.config.settings.store", "surreal"),
    ):
        return runner.invoke(db_cli.app, ["duplicates", *args])


def test_duplicates_inventories_rows_blocking_a_missing_unique_index() -> None:
    import asyncio

    connection = asyncio.run(_seeded_usage_store())
    try:
        result = _run_duplicates(connection, ["--json"])
    finally:
        asyncio.run(connection.close())

    payload = json.loads(result.output)

    assert result.exit_code == 0
    assert payload["excess_rows"] == 2
    assert payload["collapsed"] == 0
    uuid_groups = [item for item in payload["groups"] if item["index"].endswith("_uuid")]
    assert uuid_groups[0]["copies"] == 3
    assert uuid_groups[0]["key"] == ["dup"]


def test_duplicates_collapse_keeps_one_row_per_group() -> None:
    import asyncio

    connection = asyncio.run(_seeded_usage_store())
    try:
        result = _run_duplicates(connection, ["--collapse", "--yes", "--json"])
        remaining = asyncio.run(
            ask(connection, "SELECT uuid FROM memory_usage_events ORDER BY uuid;")
        )
    finally:
        asyncio.run(connection.close())

    assert result.exit_code == 0
    assert json.loads(result.output)["collapsed"] == 2
    assert [row["uuid"] for row in remaining] == ["dup", "solo"]


async def _seeded_users_store():
    """Users whose optional github_id is absent, plus one genuinely duplicated pair."""
    from surrealdb import AsyncSurreal

    connection = AsyncSurreal("memory://")
    await connection.use("cli_users", "auth")
    for uuid, email, github_id in (
        ("u1", "a@example.com", None),
        ("u2", "b@example.com", None),
        ("u3", "c@example.com", 7),
        ("u4", "d@example.com", 7),
    ):
        github = "" if github_id is None else f", github_id: {github_id}"
        await ask(
            connection, f"CREATE users CONTENT {{ uuid: '{uuid}', email: '{email}'{github} }};"
        )
    return connection


def _run_auth_duplicates(connection: object, args: list[str]):
    from sibyl_core.backends.surreal.auth_schema import auth_schema_invariant_plan
    from sibyl_core.backends.surreal.schema_invariants import SchemaInvariantPlan

    plan = auth_schema_invariant_plan()
    users_only = SchemaInvariantPlan(
        unique_indexes=tuple(item for item in plan.unique_indexes if item.table == "users"),
    )
    client = _EmbeddedClient(connection)
    with (
        patch("sibyl.persistence.surreal.auth.build_surreal_auth_client", lambda: client),
        patch(
            "sibyl_core.backends.surreal.auth_schema.auth_schema_invariant_plan",
            lambda: users_only,
        ),
        patch("sibyl.persistence.surreal.content.build_surreal_content_client", lambda: client),
        patch(
            "sibyl_core.backends.surreal.content_schema.content_schema_invariant_plan",
            SchemaInvariantPlan,
        ),
    ):
        return runner.invoke(db_cli.app, ["duplicates", *args])


def test_duplicates_never_groups_rows_whose_unique_key_component_is_missing() -> None:
    """SurrealDB lets many rows share a UNIQUE index key that has a missing component.

    `github_id` is `option<int>`, so every user who never linked GitHub is a legitimately
    distinct row. Bucketing them together would make --collapse delete real accounts.
    """
    import asyncio

    connection = asyncio.run(_seeded_users_store())
    try:
        result = _run_auth_duplicates(connection, ["--json"])
    finally:
        asyncio.run(connection.close())

    payload = json.loads(result.output)
    github_groups = [item for item in payload["groups"] if item["index"].endswith("github_id")]

    assert result.exit_code == 0
    assert payload["excess_rows"] == 1
    assert [item["key"] for item in github_groups] == [["7"]]


def test_duplicates_collapse_spares_rows_with_a_missing_unique_key_component() -> None:
    import asyncio

    connection = asyncio.run(_seeded_users_store())
    try:
        result = _run_auth_duplicates(connection, ["--collapse", "--yes", "--json"])
        remaining = asyncio.run(ask(connection, "SELECT uuid FROM users ORDER BY uuid;"))
    finally:
        asyncio.run(connection.close())

    survivors = [row["uuid"] for row in remaining]

    assert result.exit_code == 0
    assert json.loads(result.output)["collapsed"] == 1
    # Both github-less users survive; the duplicated pair keeps whichever record id
    # sorts first, which is not tied to the uuid.
    assert {"u1", "u2"}.issubset(survivors)
    assert len([uuid for uuid in survivors if uuid in {"u3", "u4"}]) == 1
    assert len(survivors) == 3


class _StubDuplicateClient:
    """Serves one table with three colliding rows but deletes fewer than it is asked to."""

    def __init__(self) -> None:
        self.deleted_batches: list[int] = []

    async def execute_query(self, statement: str, **params: object) -> object:
        stripped = statement.strip()
        if stripped == "INFO FOR DB;":
            return [{"tables": {"widgets": "DEFINE TABLE widgets TYPE ANY SCHEMAFULL"}}]
        if stripped.startswith("INFO FOR TABLE "):
            return [{"indexes": {}}]
        if stripped.startswith("SELECT id AS duplicate_record_id"):
            return [
                {"duplicate_record_id": f"widgets:{suffix}", "uuid": "same"}
                for suffix in ("a", "b", "c")
            ]
        if stripped.startswith("DELETE"):
            ids = params.get("ids")
            self.deleted_batches.append(len(ids) if isinstance(ids, list) else 0)
            # Only one of the two requested rows was still present.
            return [{"id": "widgets:b", "uuid": "same"}]
        return None

    async def close(self) -> None:
        return None


def test_duplicates_collapse_counts_rows_actually_removed_not_ids_requested() -> None:
    """A bare DELETE returns nothing, so the count has to come from the query result."""
    from sibyl_core.backends.surreal.schema_invariants import (
        SchemaInvariantPlan,
        UniqueIndexRequirement,
    )

    client = _StubDuplicateClient()
    plan = SchemaInvariantPlan(
        unique_indexes=(
            UniqueIndexRequirement(
                name="idx_widgets_uuid",
                table="widgets",
                fields=("uuid",),
                statement="DEFINE INDEX idx_widgets_uuid ON widgets FIELDS uuid UNIQUE;",
            ),
        ),
    )
    with (
        patch("sibyl.persistence.surreal.auth.build_surreal_auth_client", lambda: client),
        patch(
            "sibyl_core.backends.surreal.auth_schema.auth_schema_invariant_plan",
            lambda: plan,
        ),
        patch("sibyl.persistence.surreal.content.build_surreal_content_client", lambda: client),
        patch(
            "sibyl_core.backends.surreal.content_schema.content_schema_invariant_plan",
            SchemaInvariantPlan,
        ),
    ):
        result = runner.invoke(db_cli.app, ["duplicates", "--collapse", "--yes", "--json"])

    payload = json.loads(result.output)

    assert result.exit_code == 0
    assert client.deleted_batches == [2]
    assert payload["excess_rows"] == 2
    assert payload["collapsed"] == 1
