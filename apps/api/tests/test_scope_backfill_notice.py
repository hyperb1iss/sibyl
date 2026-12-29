"""An operator hears about rows that name no reader, and nothing runs for them."""

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from sibyl.api.routes.admin import restore_backup_endpoint
from sibyl.cli import db as db_cli, migrate as migrate_cli
from sibyl.persistence.row_captures import StoredRowCaptures
from sibyl.persistence.row_owners import RowOwners
from sibyl.runtime_services import RuntimeServices
from sibyl.services import scope_backfill_notice as notice_module
from sibyl_core.migrate.scope_backfill import backfill_entity_scope_in_org
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import surreal_content
from sibyl_core.services.graph import EntityManager, SurrealGraphClient, prepare_graph_schema
from sibyl_core.tools.admin import RestoreResult

ORG = "org-notice"
FORMER = str(uuid4())
COMMAND = f"sibyld migrate scope-backfill --org-id {ORG}"


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch):
    # A name of its own, because a closed in-memory graph leaves its schema
    # recorded as ready for the next one that takes the name.
    client = SurrealGraphClient(group_id=f"org-{uuid4().hex}", url="memory://")
    await prepare_graph_schema(client)

    @asynccontextmanager
    async def background(_organization_id: str):
        yield client

    monkeypatch.setattr(notice_module, "background_graph_client", background)
    monkeypatch.setattr(
        notice_module,
        "resolve_row_owners",
        AsyncMock(
            return_value=RowOwners(
                slug="storefront", members=frozenset({"ada"}), bots=frozenset(), owners=("ada",)
            )
        ),
    )
    monkeypatch.setattr(notice_module, "list_org_ids", AsyncMock(return_value=[client.group_id]))
    monkeypatch.setattr(surreal_content, "get_raw_memory", AsyncMock(return_value=None))
    monkeypatch.setattr(surreal_content, "list_archived_copy_writers", AsyncMock(return_value={}))
    yield client
    await client.close()


async def _seed(client: SurrealGraphClient) -> None:
    manager = EntityManager(client, group_id=client.group_id)
    for entity_id, kind, writer, metadata in (
        ("written", EntityType.EPISODE, "ada", {}),
        ("by_nobody", EntityType.PATTERN, None, {}),
        ("work_of_somebody_gone", EntityType.TASK, FORMER, {}),
        # Each of these is read by somebody already, or by nobody for a reason
        # the command cannot settle.
        ("theirs", EntityType.EPISODE, None, {"memory_scope": "private", "principal_id": FORMER}),
        ("project", EntityType.PROJECT, None, {}),
        ("own_task", EntityType.TASK, "ada", {}),
        ("in_project", EntityType.EPISODE, None, {"project_id": "project"}),
        ("scoped", EntityType.EPISODE, None, {"memory_scope": "private", "principal_id": "ada"}),
        ("lost", EntityType.EPISODE, None, {"memory_scope": "private"}),
        ("captured", EntityType.EPISODE, None, {"raw_memory_id": "raw_memory:lost"}),
    ):
        await manager.create_direct(
            Entity(
                id=entity_id,
                entity_type=kind,
                name="Quarterly numbers",
                content="Quarterly numbers",
                created_by=writer,
                metadata=metadata,
            )
        )


async def test_the_server_counts_at_startup_and_changes_nothing(
    client: SurrealGraphClient,
) -> None:
    await _seed(client)
    before = await client.execute_query("SELECT * FROM entity ORDER BY uuid;")
    services = RuntimeServices(log=MagicMock())

    with capture_logs() as logs:
        services._start_scope_backfill_notice()
        assert services._scope_backfill_notice is not None
        await services._scope_backfill_notice

    (said,) = [entry for entry in logs if entry["log_level"] == "warning"]
    assert said["event"].startswith("3 stored memories name no reader.")
    assert said["event"].endswith(f"scope-backfill --org-id {client.group_id}")
    assert "Quarterly" not in said["event"]
    assert await client.execute_query("SELECT * FROM entity ORDER BY uuid;") == before


async def test_the_notice_ends_once_the_command_has_run(client: SurrealGraphClient) -> None:
    await _seed(client)
    await backfill_entity_scope_in_org(
        client,
        group_id=client.group_id,
        captures=StoredRowCaptures(client.group_id),
        members={"ada"},
        bots=(),
        owner="ada",
        dry_run=False,
    )

    assert await notice_module.scope_backfill_notice(client.group_id) is None


async def test_shutdown_does_not_wait_for_a_slow_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notice_module, "list_org_ids", AsyncMock(side_effect=asyncio.Event().wait))
    services = RuntimeServices(log=MagicMock())
    services._start_scope_backfill_notice()
    await asyncio.sleep(0)

    await asyncio.wait_for(services._stop_scope_backfill_notice(), timeout=1)


async def test_a_count_that_fails_does_not_fail_a_restore(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        notice_module, "resolve_row_owners", AsyncMock(side_effect=OSError("unreachable"))
    )
    warnings: list[str] = []
    monkeypatch.setattr(db_cli, "warn", warnings.append)

    await db_cli.warn_of_waiting_rows(ORG)
    with capture_logs() as logs:
        await notice_module.log_scope_backfill_notice(ORG)

    assert warnings == ["Memories that name no reader could not be counted: unreachable"]
    assert [entry["error"] for entry in logs] == ["unreachable"]


_RESTORED = RestoreResult(
    success=True,
    errors=[],
    quarantined=[],
    integrity_conflicts=[],
    entities_restored=2,
    relationships_restored=0,
    entities_skipped=0,
    relationships_skipped=0,
    duration_seconds=0.1,
)


@pytest.fixture
def restored(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A restore that brought waiting rows back, and what each path then said."""
    said: list[str] = []
    monkeypatch.setattr("sibyl_core.tools.admin.restore_backup", AsyncMock(return_value=_RESTORED))
    monkeypatch.setattr("sibyl.cli.db._prepare_graph_runtime_async", AsyncMock())
    monkeypatch.setattr("sibyl.cli.db._coerce_graph_backup_data", MagicMock())
    monkeypatch.setattr(
        notice_module, "scope_backfill_notice", AsyncMock(return_value=f"2 waiting: {COMMAND}")
    )
    monkeypatch.setattr(db_cli, "warn", said.append)
    monkeypatch.setattr(
        notice_module.log, "warning", lambda event, **_kwargs: said.append(event), raising=False
    )
    return said


def test_an_archive_import_ends_with_the_notice(restored: list[str]) -> None:
    assert migrate_cli._restore_graph_payload({}, ORG, clean=False) is True
    assert restored == [f"2 waiting: {COMMAND}"]


async def test_a_restore_over_the_api_logs_the_notice(restored: list[str]) -> None:
    await restore_backup_endpoint(MagicMock(), org=MagicMock(id=ORG))

    assert restored == [f"2 waiting: {COMMAND}"]
