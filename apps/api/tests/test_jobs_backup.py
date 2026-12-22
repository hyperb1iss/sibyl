from __future__ import annotations

import json
import os
import tarfile
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from sibyl.jobs import backup as backup_jobs
from tests.archive_capture_fakes import PayloadCapture, content_capture


@dataclass
class _GraphBackupPayload:
    entities: list[dict[str, str]]
    relationships: list[dict[str, str]]


@pytest.mark.asyncio
async def test_backup_file_helpers_offload_blocking_io(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    calls: list[str] = []

    async def fake_to_thread(func, /, *args, **kwargs):
        calls.append(func.__name__)
        return func(*args, **kwargs)

    monkeypatch.setattr(backup_jobs.asyncio, "to_thread", fake_to_thread)

    metadata_file = tmp_path / "metadata.json"
    await backup_jobs._write_json_file_async(metadata_file, {"ok": True})
    await backup_jobs._sha256_file_async(metadata_file)
    archive_path = tmp_path / "sibyl_backup_test.tar.gz"
    await backup_jobs._create_backup_archive_async(
        archive_path,
        [(metadata_file, "metadata.json", True)],
    )

    assert calls == [
        "_write_json_file",
        "_sha256_file",
        "_create_backup_archive",
    ]
    assert archive_path.exists()


def test_create_backup_archive_requires_metadata(tmp_path) -> None:
    with pytest.raises(FileNotFoundError):
        backup_jobs._create_backup_archive(
            tmp_path / "sibyl_backup_test.tar.gz",
            [(tmp_path / "metadata.json", "metadata.json", True)],
        )


def _publish(root, backup_id: str, data: bytes, *, age_days: float) -> None:
    root.mkdir(parents=True, exist_ok=True)
    archive = root / f"sibyl_{backup_id}.tar.gz"
    archive.write_bytes(data)
    stamp = (datetime.now(UTC) - timedelta(days=age_days)).timestamp()
    os.utime(archive, (stamp, stamp))


@pytest.mark.asyncio
async def test_scheduled_cleanup_sweeps_old_archives_and_forgets_their_records(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    calls: list[str] = []

    async def fake_to_thread(func, /, *args, **kwargs):
        calls.append(func.__name__)
        return func(*args, **kwargs)

    monkeypatch.setattr(backup_jobs.asyncio, "to_thread", fake_to_thread)
    monkeypatch.setattr(backup_jobs.settings, "backup_archive_url", "")
    monkeypatch.setattr(backup_jobs.settings, "backup_dir", tmp_path)
    monkeypatch.setattr(backup_jobs.settings, "backup_retention_days", 1)
    _publish(tmp_path, "backup_old", b"old", age_days=30)
    _publish(tmp_path, "backup_new", b"new archive", age_days=0)
    # A killed job's staging holds plaintext export JSON; a running one's is fresh.
    dead = tmp_path / ".staging-dead"
    dead.mkdir()
    (dead / "content.json").write_text("{}")
    stamp = (datetime.now(UTC) - timedelta(days=2)).timestamp()
    os.utime(dead / "content.json", (stamp, stamp))
    os.utime(dead, (stamp, stamp))
    (tmp_path / ".staging-running").mkdir()
    forget = AsyncMock()
    monkeypatch.setattr(backup_jobs, "forget_backup_record", forget)

    result = await backup_jobs.cleanup_old_backups({})

    # Listing, deleting and sweeping run on the thread pool, never on the loop.
    assert calls == ["archives", "delete", "sweep_stale"]
    assert result["deleted"] == 1
    assert result["freed_bytes"] == 3
    assert result["staging_removed"] == 1
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        ".staging-running",
        "sibyl_backup_new.tar.gz",
    ]
    forget.assert_awaited_once_with("backup_old")


def _record(org_id, backup_id: str, *, status: str = "completed", age_days: float, size=10):
    created = (datetime.now(UTC) - timedelta(days=age_days)).replace(tzinfo=None)
    return SimpleNamespace(
        organization_id=org_id,
        backup_id=backup_id,
        status=status,
        size_bytes=size,
        created_at=created,
        completed_at=created if status == "completed" else None,
    )


@pytest.mark.asyncio
async def test_org_cleanup_removes_only_that_orgs_expired_archives(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    from sibyl.persistence.backups_common import BackupListResult

    org_id = uuid4()
    monkeypatch.setattr(backup_jobs.settings, "backup_archive_url", "")
    monkeypatch.setattr(backup_jobs.settings, "backup_dir", tmp_path)
    for backup_id in ("backup_mine_old", "backup_mine_new", "backup_theirs_old"):
        _publish(tmp_path, backup_id, b"archive", age_days=30)
    records = [
        _record(org_id, "backup_mine_old", age_days=30, size=7),
        _record(org_id, "backup_mine_new", age_days=1),
        _record(org_id, "backup_mine_failed", status="failed", age_days=30),
    ]

    async def list_records(organization_id, *, limit, offset):
        assert organization_id == org_id
        return BackupListResult(backups=records[offset : offset + limit], total=len(records))

    delete_record = AsyncMock()
    forget = AsyncMock()
    monkeypatch.setattr(backup_jobs, "list_backup_records", list_records)
    monkeypatch.setattr(backup_jobs, "delete_backup_record", delete_record)
    monkeypatch.setattr(backup_jobs, "forget_backup_record", forget)

    result = await backup_jobs.cleanup_old_backups({}, str(org_id), retention_days=7)

    assert result["deleted"] == 1
    assert result["freed_bytes"] == 7
    delete_record.assert_awaited_once_with(org_id, "backup_mine_old")
    forget.assert_not_awaited()
    # Another organization's archive, however old, is not this cleanup's to remove.
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "sibyl_backup_mine_new.tar.gz",
        "sibyl_backup_theirs_old.tar.gz",
    ]


@pytest.mark.asyncio
async def test_update_backup_db_uses_runtime_helper() -> None:
    backup = SimpleNamespace(status="completed")

    with patch(
        "sibyl.jobs.backup.update_backup_record",
        AsyncMock(return_value=backup),
    ) as update_record:
        await backup_jobs._update_backup_db(
            "backup_123",
            status="completed",
            filename="sibyl_backup_123.tar.gz",
            size_bytes=128,
        )

    update_record.assert_awaited_once_with(
        "backup_123",
        status="completed",
        filename="sibyl_backup_123.tar.gz",
        file_path=None,
        size_bytes=128,
        entity_count=None,
        relationship_count=None,
        started_at=None,
        completed_at=None,
        duration_seconds=None,
        error=None,
    )


@pytest.mark.asyncio
async def test_run_scheduled_backups_uses_runtime_helpers() -> None:
    org_id = uuid4()
    settings = SimpleNamespace(
        organization_id=org_id,
        include_database_dump=True,
        include_graph=False,
    )
    backup = SimpleNamespace(id=uuid4())

    with (
        patch(
            "sibyl.jobs.backup.list_org_ids_with_active_members",
            AsyncMock(return_value=[str(org_id)]),
        ),
        patch(
            "sibyl.jobs.backup.list_scheduled_backup_settings",
            AsyncMock(return_value=[settings]),
        ) as list_settings,
        patch(
            "sibyl.jobs.backup.create_backup_record",
            AsyncMock(return_value=backup),
        ) as create_record,
        patch(
            "sibyl.jobs.backup.attach_backup_job",
            AsyncMock(),
        ) as attach_job,
        patch(
            "sibyl.jobs.queue.enqueue_backup",
            AsyncMock(return_value="job-123"),
        ) as enqueue_backup,
    ):
        result = await backup_jobs.run_scheduled_backups({})

    assert result == {
        "success": True,
        "orgs_queued": 1,
        "orgs_skipped": 0,
        "errors": [],
    }
    list_settings.assert_awaited_once_with([str(org_id)])
    create_record.assert_awaited_once()
    enqueue_backup.assert_awaited_once()
    attach_job.assert_awaited_once_with(backup.id, "job-123")


@pytest.mark.asyncio
async def test_run_scheduled_backups_disables_postgres_in_fully_surreal_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org_id = uuid4()
    settings = SimpleNamespace(
        organization_id=org_id,
        include_database_dump=True,
        include_graph=False,
    )
    backup = SimpleNamespace(id=uuid4())

    monkeypatch.setattr(backup_jobs.settings, "store", "surreal")
    monkeypatch.setattr(backup_jobs.settings, "auth_store", "surreal")

    with (
        patch(
            "sibyl.jobs.backup.list_org_ids_with_active_members",
            AsyncMock(return_value=[str(org_id)]),
        ),
        patch(
            "sibyl.jobs.backup.list_scheduled_backup_settings",
            AsyncMock(return_value=[settings]),
        ),
        patch(
            "sibyl.jobs.backup.create_backup_record",
            AsyncMock(return_value=backup),
        ) as create_record,
        patch(
            "sibyl.jobs.backup.attach_backup_job",
            AsyncMock(),
        ),
        patch(
            "sibyl.jobs.queue.enqueue_backup",
            AsyncMock(return_value="job-123"),
        ) as enqueue_backup,
    ):
        await backup_jobs.run_scheduled_backups({})

    create_record.assert_awaited_once_with(
        org_id=org_id,
        backup_id=create_record.await_args.kwargs["backup_id"],
        include_database_dump=False,
        include_graph=True,
        created_by_user_id=None,
        triggered_by="scheduled",
    )
    enqueue_backup.assert_awaited_once_with(
        str(org_id),
        include_database_dump=False,
        include_graph=True,
        backup_id=enqueue_backup.await_args.kwargs["backup_id"],
    )


@pytest.mark.asyncio
async def test_run_scheduled_backups_removes_orphan_record_when_queue_fails() -> None:
    org_id = uuid4()
    settings = SimpleNamespace(
        organization_id=org_id,
        include_database_dump=True,
        include_graph=True,
    )
    backup = SimpleNamespace(id=uuid4())

    with (
        patch(
            "sibyl.jobs.backup.list_org_ids_with_active_members",
            AsyncMock(return_value=[str(org_id)]),
        ),
        patch(
            "sibyl.jobs.backup.list_scheduled_backup_settings",
            AsyncMock(return_value=[settings]),
        ),
        patch(
            "sibyl.jobs.backup.create_backup_record",
            AsyncMock(return_value=backup),
        ),
        patch(
            "sibyl.jobs.queue.enqueue_backup",
            AsyncMock(side_effect=RuntimeError("queue down")),
        ),
        patch(
            "sibyl.jobs.backup.delete_backup_record",
            AsyncMock(),
        ) as delete_record,
    ):
        result = await backup_jobs.run_scheduled_backups({})

    assert result["success"] is True
    assert result["orgs_queued"] == 0
    assert result["orgs_skipped"] == 1
    assert result["errors"] == [{"organization_id": str(org_id), "error": "queue down"}]
    delete_record.assert_awaited_once()


@pytest.mark.asyncio
async def test_run_backup_in_fully_surreal_mode_includes_org_runtime_snapshots(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    org_id = str(uuid4())
    graph_capture = PayloadCapture(
        asdict(
            _GraphBackupPayload(
                entities=[{"uuid": "entity-1"}],
                relationships=[{"uuid": "rel-1"}],
            )
        ),
        entity_count=1,
        relationship_count=1,
    )
    content = content_capture({"version": "1.0", "tables": {"crawl_sources": []}})

    monkeypatch.setattr(backup_jobs.settings, "store", "surreal")
    monkeypatch.setattr(backup_jobs.settings, "auth_store", "surreal")
    monkeypatch.setattr(backup_jobs.settings, "backup_archive_url", "")
    monkeypatch.setattr(backup_jobs.settings, "backup_dir", tmp_path)
    monkeypatch.setattr(backup_jobs, "find_backup_record", AsyncMock(return_value=None))
    monkeypatch.setattr(
        backup_jobs,
        "list_backup_records",
        AsyncMock(return_value=SimpleNamespace(backups=[], total=0)),
    )

    with (
        patch(
            "sibyl.jobs.backup.export_auth_archive_payload",
            AsyncMock(return_value={"version": "1.0", "tables": {"users": []}}),
        ) as export_auth,
        patch(
            "sibyl.jobs.backup.capture_content_archive",
            AsyncMock(return_value=content),
        ) as capture_content,
        patch(
            "sibyl.jobs.backup._update_backup_db",
            AsyncMock(),
        ) as update_backup_db,
        patch(
            "sibyl.jobs.backup._safe_broadcast",
            AsyncMock(),
        ) as broadcast,
        patch(
            "sibyl_core.tools.admin.capture_graph_backup",
            AsyncMock(return_value=graph_capture),
        ) as capture_graph,
    ):
        result = await backup_jobs.run_backup(
            {},
            org_id,
            include_database_dump=True,
            include_graph=True,
            backup_id="backup_fixed",
        )

    assert result["success"] is True
    assert result["backup_id"] == "backup_fixed"
    assert result["database_dump_size_bytes"] == 0
    assert "pg_size_bytes" not in result
    assert result["job_id"] == "backup:backup_fixed"
    export_auth.assert_awaited_once_with(organization_id=org_id)
    assert capture_content.await_args.kwargs["organization_id"] == org_id
    assert capture_graph.await_args.kwargs["organization_id"] == org_id
    assert content.closed
    assert graph_capture.closed
    assert update_backup_db.await_count == 2
    broadcast.assert_any_await(
        backup_jobs.WSEvent.BACKUP_STARTED,
        {
            "backup_id": "backup_fixed",
            "organization_id": org_id,
            "job_id": "backup:backup_fixed",
        },
        org_id=org_id,
    )
    assert broadcast.await_args_list[-1].args[0] == backup_jobs.WSEvent.BACKUP_COMPLETE
    assert broadcast.await_args_list[-1].args[1]["job_id"] == "backup:backup_fixed"

    archive_path = tmp_path / "sibyl_backup_fixed.tar.gz"
    assert archive_path.exists()

    with tarfile.open(archive_path, "r:gz") as archive:
        names = set(archive.getnames())
        metadata = json.load(archive.extractfile("metadata.json"))

    assert {"metadata.json", "auth.json", "content.json", "graph.json"} <= names
    assert "postgres.sql" not in names
    assert metadata["database_dump_tables"] == 0
    assert "pg_entities" not in metadata
