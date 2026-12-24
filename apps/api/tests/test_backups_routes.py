from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from sibyl import backup_archives
from sibyl.api.routes import backups as backup_routes
from sibyl.config import Settings
from sibyl.coordination.broker import JobInfo, JobStatus
from sibyl.persistence.backups_common import BackupListResult, BackupSettingsRecord
from sibyl_core.backends.archive_store import ArchiveStoreUnavailable


def _org() -> SimpleNamespace:
    return SimpleNamespace(id=uuid4())


def _user() -> SimpleNamespace:
    return SimpleNamespace(id=uuid4())


def test_backup_settings_update_accepts_deprecated_include_fields() -> None:
    request = backup_routes.BackupSettingsUpdate(
        include_database_dump=True,
        include_graph=False,
    )

    assert request.include_database_dump is True
    assert request.include_graph is False


def test_create_backup_request_accepts_deprecated_include_fields() -> None:
    request = backup_routes.CreateBackupRequest(
        include_database_dump=True,
        include_graph=False,
    )

    assert request.include_database_dump is True
    assert request.include_graph is False


@pytest.mark.asyncio
async def test_get_backup_settings_uses_runtime_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = SimpleNamespace(
        enabled=True,
        include_database_dump=True,
        include_graph=False,
        last_backup_at=None,
        last_backup_id=None,
    )
    monkeypatch.setattr(
        backup_routes,
        "load_backup_settings",
        AsyncMock(return_value=settings),
    )
    monkeypatch.setattr(backup_routes.settings, "store", "legacy")
    monkeypatch.setattr(backup_routes.settings, "auth_store", "surreal")

    response = await backup_routes.get_backup_settings(org=_org())

    assert response.enabled is True
    assert response.database_dump_supported is False
    assert response.include_database_dump is False
    assert response.include_graph is True
    assert response.archive_contents == ["auth.json", "graph.json", "metadata.json"]


def _stored_settings() -> BackupSettingsRecord:
    return BackupSettingsRecord(organization_id=uuid4())


@pytest.mark.asyncio
async def test_backup_settings_report_the_servers_schedule_and_retention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        backup_routes, "load_backup_settings", AsyncMock(return_value=_stored_settings())
    )
    monkeypatch.setattr(backup_routes.settings, "backup_enabled", True)
    monkeypatch.setattr(backup_routes.settings, "backup_schedule", "15 4 * * 3")
    monkeypatch.setattr(backup_routes.settings, "backup_retention_days", 90)

    response = await backup_routes.get_backup_settings(org=_org())

    assert response.schedule == "15 4 * * 3"
    assert response.retention_days == 90


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("backup_enabled", "shared"),
    [(False, True), (True, False)],
    ids=["turned off", "no shared archive store"],
)
async def test_backup_settings_name_no_schedule_when_the_server_runs_none(
    monkeypatch: pytest.MonkeyPatch, backup_enabled: bool, shared: bool
) -> None:
    monkeypatch.setattr(
        backup_routes, "load_backup_settings", AsyncMock(return_value=_stored_settings())
    )
    monkeypatch.setattr(backup_routes.settings, "backup_enabled", backup_enabled)
    monkeypatch.setattr(backup_routes, "backup_archives_shared", lambda: shared)

    response = await backup_routes.get_backup_settings(org=_org())

    assert response.enabled is True
    assert response.schedule is None


@pytest.mark.parametrize("update", [{"retention_days": 365}, {"schedule": "0 6 * * *"}])
def test_backup_settings_update_refuses_what_only_the_server_can_change(
    update: dict[str, object],
) -> None:
    with pytest.raises(ValidationError, match="extra_forbidden"):
        backup_routes.BackupSettingsUpdate.model_validate({"enabled": True, **update})


@pytest.mark.asyncio
async def test_get_backup_settings_reads_database_dump_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        enabled=True,
        include_database_dump=False,
        include_graph=False,
        last_backup_at=None,
        last_backup_id=None,
    )
    monkeypatch.setattr(
        backup_routes,
        "load_backup_settings",
        AsyncMock(return_value=settings),
    )
    monkeypatch.setattr(backup_routes.settings, "store", "legacy")
    monkeypatch.setattr(backup_routes.settings, "auth_store", "surreal")

    response = await backup_routes.get_backup_settings(org=_org())

    assert response.include_database_dump is False
    assert response.include_graph is True
    assert response.archive_contents == ["auth.json", "graph.json", "metadata.json"]


@pytest.mark.asyncio
async def test_create_backup_uses_runtime_record_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    org = _org()
    user = _user()
    backup = SimpleNamespace(id=uuid4(), status="pending")
    queued = SimpleNamespace(id=backup.id, status="pending")

    monkeypatch.setattr(backup_routes.settings, "store", "legacy")
    monkeypatch.setattr(backup_routes.settings, "auth_store", "surreal")
    monkeypatch.setattr(backup_routes, "generate_backup_id", lambda _: "backup_fixed")
    monkeypatch.setattr(
        backup_routes,
        "create_backup_record",
        AsyncMock(return_value=backup),
    )
    monkeypatch.setattr(
        backup_routes,
        "attach_backup_job_record",
        AsyncMock(return_value=queued),
    )
    monkeypatch.setattr(
        "sibyl.jobs.queue.enqueue_backup",
        AsyncMock(return_value="job-123"),
    )

    response = await backup_routes.create_backup(
        request=backup_routes.CreateBackupRequest(
            include_database_dump=True,
            include_graph=False,
        ),
        org=org,
        user=user,
    )

    assert response.backup_id == "backup_fixed"
    assert response.job_id == "job-123"
    assert response.archive_contents == ["auth.json", "graph.json", "metadata.json"]
    backup_routes.create_backup_record.assert_awaited_once_with(
        org_id=org.id,
        backup_id="backup_fixed",
        include_database_dump=False,
        include_graph=True,
        created_by_user_id=user.id,
    )
    from sibyl.jobs import queue as jobs_queue

    jobs_queue.enqueue_backup.assert_awaited_once_with(
        str(org.id),
        include_database_dump=False,
        include_graph=True,
        backup_id="backup_fixed",
    )


_STORE_ENV = (
    "SIBYL_BACKUP_DIR",
    "SIBYL_BACKUP_ARCHIVE_URL",
    "SIBYL_COORDINATION_BACKEND",
    "SIBYL_REDIS_HOST",
    "SIBYL_REDIS_PORT",
    "SIBYL_REDIS_PASSWORD",
    "SIBYL_REDIS_JOBS_DB",
)


def _deployment(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> dict[str, AsyncMock]:
    """Settings read from these env vars, and the runtime a created backup would reach."""
    for name in _STORE_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(backup_archives, "settings", Settings(_env_file=None, store="surreal"))
    runtime = {
        "create_backup_record": AsyncMock(
            return_value=SimpleNamespace(id=uuid4(), status="pending")
        ),
        "attach_backup_job_record": AsyncMock(
            return_value=SimpleNamespace(id=uuid4(), status="pending")
        ),
    }
    for name, mock in runtime.items():
        monkeypatch.setattr(backup_routes, name, mock)
    runtime["enqueue_backup"] = AsyncMock(return_value="job-123")
    monkeypatch.setattr("sibyl.jobs.queue.enqueue_backup", runtime["enqueue_backup"])
    return runtime


async def _create(org: SimpleNamespace) -> object:
    return await backup_routes.create_backup(
        request=backup_routes.CreateBackupRequest(),
        org=org,
        user=_user(),
    )


@pytest.mark.asyncio
async def test_create_backup_refuses_redis_without_a_shared_archive_store(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _deployment(monkeypatch, {"SIBYL_COORDINATION_BACKEND": "redis"})

    with pytest.raises(HTTPException) as refused:
        await _create(_org())

    assert refused.value.status_code == 409
    detail = refused.value.detail
    assert detail["error"] == "backup_archive_store_not_shared"
    for setting in ("SIBYL_BACKUP_ARCHIVE_URL", "SIBYL_BACKUP_DIR", "backend.backupArchives"):
        assert setting in detail["remediation"]
    for name, mock in runtime.items():
        assert not mock.await_count, f"{name} ran for a refused backup"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "env",
    [
        pytest.param(
            {
                "SIBYL_COORDINATION_BACKEND": "redis",
                "SIBYL_BACKUP_ARCHIVE_URL": "s3://sibyl-backups/archives",
            },
            id="redis-s3-url",
        ),
        pytest.param(
            {"SIBYL_COORDINATION_BACKEND": "redis", "SIBYL_BACKUP_DIR": "/var/lib/sibyl-backups"},
            id="redis-shared-dir",
        ),
        pytest.param({}, id="local-default-dir"),
    ],
)
async def test_create_backup_runs_with_a_shared_store_or_one_process(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    runtime = _deployment(monkeypatch, env)

    response = await _create(_org())

    assert response.job_id == "job-123"
    runtime["create_backup_record"].assert_awaited_once()
    runtime["enqueue_backup"].assert_awaited_once()


@pytest.mark.asyncio
async def test_create_backup_disables_database_dump_in_fully_surreal_mode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    org = _org()
    user = _user()
    backup = SimpleNamespace(id=uuid4(), status="pending")
    queued = SimpleNamespace(id=backup.id, status="pending")

    monkeypatch.setattr(backup_routes.settings, "store", "surreal")
    monkeypatch.setattr(backup_routes.settings, "auth_store", "surreal")
    monkeypatch.setattr(backup_routes, "generate_backup_id", lambda _: "backup_fixed")
    monkeypatch.setattr(
        backup_routes,
        "create_backup_record",
        AsyncMock(return_value=backup),
    )
    monkeypatch.setattr(
        backup_routes,
        "attach_backup_job_record",
        AsyncMock(return_value=queued),
    )
    monkeypatch.setattr(
        "sibyl.jobs.queue.enqueue_backup",
        AsyncMock(return_value="job-123"),
    )

    response = await backup_routes.create_backup(
        request=backup_routes.CreateBackupRequest(
            include_database_dump=True,
            include_graph=False,
        ),
        org=org,
        user=user,
    )

    backup_routes.create_backup_record.assert_awaited_once_with(
        org_id=org.id,
        backup_id="backup_fixed",
        include_database_dump=False,
        include_graph=True,
        created_by_user_id=user.id,
    )
    from sibyl.jobs import queue as jobs_queue

    jobs_queue.enqueue_backup.assert_awaited_once_with(
        str(org.id),
        include_database_dump=False,
        include_graph=True,
        backup_id="backup_fixed",
    )
    assert response.archive_contents == ["auth.json", "content.json", "graph.json", "metadata.json"]


@pytest.mark.asyncio
async def test_list_backups_uses_runtime_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    backup = SimpleNamespace(
        id=uuid4(),
        backup_id="backup_a",
        status="completed",
        filename="a.tar.gz",
        size_bytes=128,
        entity_count=3,
        relationship_count=5,
        duration_seconds=1.2,
        triggered_by="manual",
        created_at=datetime.now(UTC).replace(tzinfo=None),
        started_at=None,
        completed_at=None,
        error=None,
    )
    monkeypatch.setattr(
        backup_routes,
        "list_backup_records",
        AsyncMock(return_value=BackupListResult(backups=[backup], total=1)),
    )

    response = await backup_routes.list_backups(org=_org(), limit=10, offset=0)

    assert response.total == 1
    assert response.backups[0].backup_id == "backup_a"


@pytest.mark.asyncio
@pytest.mark.parametrize("requested", [None, 14])
async def test_run_cleanup_leaves_an_unnamed_retention_to_the_server(
    monkeypatch: pytest.MonkeyPatch, requested: int | None
) -> None:
    enqueue = AsyncMock(return_value="cleanup-job")
    monkeypatch.setattr("sibyl.jobs.queue.enqueue_backup_cleanup", enqueue)
    org = _org()

    response = await backup_routes.run_cleanup(
        request=backup_routes.CleanupRequest(retention_days=requested),
        org=org,
    )

    assert response.job_id == "cleanup-job"
    # One organization's admin cleans up only that organization's archives.
    enqueue.assert_awaited_once_with(retention_days=requested, organization_id=str(org.id))


@pytest.mark.asyncio
async def test_delete_backup_uses_runtime_delete_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        backup_routes,
        "get_backup_record",
        AsyncMock(return_value=SimpleNamespace(backup_id="backup_a")),
    )
    monkeypatch.setattr(
        backup_routes,
        "delete_backup_record",
        AsyncMock(return_value=SimpleNamespace(backup_id="backup_a")),
    )
    deleted: list[str] = []
    store = SimpleNamespace(delete=deleted.append)
    monkeypatch.setattr(backup_routes, "backup_archive_store", lambda: store)

    response = await backup_routes.delete_backup("backup_a", org=_org())

    assert response == {"deleted": True, "backup_id": "backup_a"}
    assert deleted == ["sibyl_backup_a.tar.gz"]


@pytest.mark.asyncio
async def test_delete_backup_keeps_the_record_when_the_store_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        backup_routes,
        "get_backup_record",
        AsyncMock(return_value=SimpleNamespace(backup_id="backup_a")),
    )
    delete_record = AsyncMock()
    monkeypatch.setattr(backup_routes, "delete_backup_record", delete_record)

    def refuse(_name: str) -> None:
        raise ArchiveStoreUnavailable("Backup archive bucket b refused DeleteObject: AccessDenied")

    monkeypatch.setattr(
        backup_routes, "backup_archive_store", lambda: SimpleNamespace(delete=refuse)
    )

    with pytest.raises(HTTPException) as refused:
        await backup_routes.delete_backup("backup_a", org=_org())

    assert refused.value.status_code == 503
    delete_record.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("record", "opened", "status"),
    [
        (SimpleNamespace(backup_id="backup_a", status="in_progress"), None, 400),
        (SimpleNamespace(backup_id="backup_a", status="completed"), None, 404),
        (
            SimpleNamespace(backup_id="backup_a", status="completed"),
            ArchiveStoreUnavailable("Backup archive bucket b refused GetObject: SlowDown (503)"),
            503,
        ),
        # Any storage OSError is an outage answer, never a 500.
        (
            SimpleNamespace(backup_id="backup_a", status="completed"),
            PermissionError(13, "Permission denied"),
            503,
        ),
    ],
)
async def test_download_answers_missing_and_unavailable_archives(
    monkeypatch: pytest.MonkeyPatch, record, opened, status
) -> None:
    monkeypatch.setattr(backup_routes, "get_backup_record", AsyncMock(return_value=record))

    def open_archive(_name: str, _byte_range=None):
        if isinstance(opened, Exception):
            raise opened
        return opened

    monkeypatch.setattr(
        backup_routes, "backup_archive_store", lambda: SimpleNamespace(open=open_archive)
    )

    with pytest.raises(HTTPException) as answered:
        await backup_routes.download_backup("backup_a", org=_org())

    assert answered.value.status_code == status


def _backup_job(organization_id: str) -> JobInfo:
    return JobInfo(
        job_id="backup:backup_secret",
        function="run_backup",
        status=JobStatus.COMPLETE,
        args=(organization_id,),
        kwargs={"backup_id": "backup_secret"},
        result={
            "success": True,
            "backup_id": "backup_secret",
            "organization_id": organization_id,
            "archive_path": "/var/lib/sibyl/backups/backup_secret.tar.gz",
        },
    )


@pytest.mark.asyncio
async def test_backup_job_status_hides_another_orgs_job(monkeypatch: pytest.MonkeyPatch) -> None:
    reader = _org()
    owner_org_id = str(uuid4())
    monkeypatch.setattr(
        "sibyl.jobs.queue.get_job_status",
        AsyncMock(return_value=_backup_job(owner_org_id)),
    )

    with pytest.raises(HTTPException) as exc_info:
        await backup_routes.get_backup_job_status("backup:backup_secret", org=reader)

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Job not found: backup:backup_secret"


@pytest.mark.asyncio
async def test_backup_job_status_returns_own_orgs_job(monkeypatch: pytest.MonkeyPatch) -> None:
    org = _org()
    monkeypatch.setattr(
        "sibyl.jobs.queue.get_job_status",
        AsyncMock(return_value=_backup_job(str(org.id))),
    )

    response = await backup_routes.get_backup_job_status("backup:backup_secret", org=org)

    assert response["status"] == "complete"
    assert response["result"]["organization_id"] == str(org.id)


@pytest.mark.asyncio
async def test_backup_job_status_answers_unknown_and_foreign_jobs_alike(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 200 for one and a 404 for the other would confirm a foreign job exists."""
    reader = _org()

    monkeypatch.setattr(
        "sibyl.jobs.queue.get_job_status",
        AsyncMock(return_value=_backup_job(str(uuid4()))),
    )
    with pytest.raises(HTTPException) as foreign:
        await backup_routes.get_backup_job_status("backup:backup_secret", org=reader)

    unknown_job = JobInfo(
        job_id="backup:backup_secret",
        function="unknown",
        status=JobStatus.NOT_FOUND,
    )
    monkeypatch.setattr("sibyl.jobs.queue.get_job_status", AsyncMock(return_value=unknown_job))
    with pytest.raises(HTTPException) as unknown:
        await backup_routes.get_backup_job_status("backup:backup_secret", org=reader)

    assert foreign.value.status_code == unknown.value.status_code == 404
    assert foreign.value.detail == unknown.value.detail
