from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sibyl import backup_archives
from sibyl.config import Settings
from sibyl.coordination._local import scheduler as local_scheduler
from sibyl.coordination._local.scheduler import LocalScheduler
from sibyl.jobs import worker as worker_module
from sibyl.jobs.worker import ScheduleSpec

_BACKUP_SPECS = {"run_scheduled_backups", "cleanup_old_backups"}
_BACKUP_ENV = (
    "SIBYL_BACKUP_DIR",
    "SIBYL_BACKUP_ARCHIVE_URL",
    "SIBYL_BACKUP_ENABLED",
    "SIBYL_COORDINATION_BACKEND",
    "SIBYL_REDIS_HOST",
    "SIBYL_REDIS_PORT",
    "SIBYL_REDIS_PASSWORD",
    "SIBYL_REDIS_JOBS_DB",
)


def test_get_schedule_specs_does_not_log_registered_jobs(monkeypatch) -> None:
    info = MagicMock()
    monkeypatch.setattr(worker_module.log, "info", info)

    worker_module.get_schedule_specs()

    assert all(call.args[:1] != ("cron_job_registered",) for call in info.call_args_list)


def test_privacy_purge_job_runs_hourly_and_is_registered() -> None:
    specs = {spec.name: spec for spec in worker_module.get_schedule_specs()}

    # Hourly, so a receipt a failed audit write left pending is retried long
    # before the nightly backup exports the stores.
    spec = specs["purge_due_deleted_personal_memories"]
    assert (spec.minute, spec.hour, spec.schedule_label) == (15, None, "15 * * * *")
    assert worker_module.purge_due_deleted_personal_memories in (
        worker_module.WorkerSettings.functions
    )


def test_capture_expiry_sweep_runs_every_minute_and_is_registered() -> None:
    specs = {spec.name: spec for spec in worker_module.get_schedule_specs()}

    spec = specs["expire_time_boxed_captures"]
    assert (spec.minute, spec.hour, spec.schedule_label) == (None, None, "* * * * *")
    assert worker_module.expire_time_boxed_captures in worker_module.WorkerSettings.functions


def test_raw_capture_changefeed_poll_is_scheduled_and_registered() -> None:
    spec_names = {spec.name for spec in worker_module.get_schedule_specs()}

    assert "poll_all_raw_capture_changefeeds" in spec_names
    assert worker_module.poll_raw_capture_changefeed in worker_module.WorkerSettings.functions
    assert worker_module.poll_all_raw_capture_changefeeds in (
        worker_module.WorkerSettings.functions
    )


def _backup_specs_under(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str], **overrides: object
) -> tuple[set[str], MagicMock]:
    """Backup schedule specs and warnings for settings read as a process would."""
    for name in _BACKUP_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    process_settings = Settings(_env_file=None, store="surreal", **overrides)
    monkeypatch.setattr(worker_module, "settings", process_settings)
    monkeypatch.setattr(backup_archives, "settings", process_settings)
    warning = MagicMock()
    monkeypatch.setattr(worker_module.log, "warning", warning)
    names = {spec.name for spec in worker_module.get_schedule_specs()}
    return names & _BACKUP_SPECS, warning


def test_redis_without_a_shared_archive_store_schedules_no_backups(monkeypatch) -> None:
    backup_specs, warning = _backup_specs_under(
        monkeypatch, {"SIBYL_COORDINATION_BACKEND": "redis"}
    )

    assert backup_specs == set()
    warning.assert_called_once()
    event, kwargs = warning.call_args.args[0], warning.call_args.kwargs
    assert event == "scheduled_backups_off_without_shared_archive_store"
    for setting in ("SIBYL_BACKUP_ARCHIVE_URL", "SIBYL_BACKUP_DIR", "backend.backupArchives"):
        assert setting in kwargs["message"]


@pytest.mark.parametrize(
    "env",
    [
        pytest.param({"SIBYL_BACKUP_ARCHIVE_URL": "s3://sibyl-backups/archives"}, id="s3-url"),
        # The chart's form for an archives claim or the receipts claim.
        pytest.param({"SIBYL_BACKUP_DIR": "/var/lib/sibyl-backups"}, id="explicit-dir"),
        # Explicit even when it names the default location.
        pytest.param(
            {"SIBYL_BACKUP_DIR": str(Path.home() / ".sibyl" / "backups")}, id="explicit-default"
        ),
    ],
)
def test_redis_with_a_configured_archive_store_schedules_backups(
    monkeypatch, env: dict[str, str]
) -> None:
    backup_specs, warning = _backup_specs_under(
        monkeypatch, {"SIBYL_COORDINATION_BACKEND": "redis", **env}
    )

    assert backup_specs == _BACKUP_SPECS
    warning.assert_not_called()


def test_redis_inferred_from_redis_settings_counts_as_multi_process(monkeypatch) -> None:
    backup_specs, _warning = _backup_specs_under(monkeypatch, {"SIBYL_REDIS_HOST": "valkey"})

    assert backup_specs == set()


def test_a_single_process_schedules_backups_in_the_default_dir(monkeypatch) -> None:
    backup_specs, warning = _backup_specs_under(monkeypatch, {})

    assert worker_module.settings.resolved_coordination_backend == "local"
    assert "backup_dir" not in worker_module.settings.model_fields_set
    assert backup_specs == _BACKUP_SPECS
    warning.assert_not_called()


def test_backups_turned_off_stay_off_without_a_warning(monkeypatch) -> None:
    backup_specs, warning = _backup_specs_under(
        monkeypatch, {"SIBYL_COORDINATION_BACKEND": "redis", "SIBYL_BACKUP_ENABLED": "false"}
    )

    assert backup_specs == set()
    warning.assert_not_called()


@pytest.mark.asyncio
async def test_local_scheduler_logs_registered_jobs_on_startup(monkeypatch) -> None:
    log_schedule_specs = MagicMock()
    monkeypatch.setattr(local_scheduler, "log_schedule_specs", log_schedule_specs)

    async def scheduled_job(ctx: dict[str, str]) -> None:
        del ctx

    schedule_specs = [
        ScheduleSpec(
            name="every_minute",
            function=scheduled_job,
            schedule_label="* * * * *",
        )
    ]
    scheduler = LocalScheduler(schedule_specs=schedule_specs)

    await scheduler.startup()
    await scheduler.shutdown()

    log_schedule_specs.assert_called_once_with(schedule_specs)


@pytest.mark.asyncio
async def test_local_scheduler_fires_matching_jobs_once_per_minute() -> None:
    now = {"value": datetime(2026, 4, 21, 12, 0, tzinfo=UTC)}
    fired = asyncio.Event()
    calls: list[datetime] = []

    async def scheduled_job(ctx: dict[str, str]) -> None:
        del ctx

    async def enqueue_scheduled_job(spec: ScheduleSpec, current_minute: datetime) -> str:
        calls.append(current_minute)
        fired.set()
        return f"scheduled:{spec.name}"

    scheduler = LocalScheduler(
        schedule_specs=[
            ScheduleSpec(
                name="every_minute",
                function=scheduled_job,
                schedule_label="* * * * *",
            )
        ],
        now=lambda: now["value"],
        tick_seconds=0.01,
        enqueue_scheduled_job=enqueue_scheduled_job,
    )

    await scheduler.startup()
    await asyncio.wait_for(fired.wait(), timeout=1)
    await asyncio.sleep(0.05)

    assert len(calls) == 1

    fired.clear()
    now["value"] = now["value"] + timedelta(minutes=1)
    await asyncio.wait_for(fired.wait(), timeout=1)
    assert len(calls) == 2

    await scheduler.shutdown()


@pytest.mark.asyncio
async def test_local_scheduler_skips_duplicate_slot_while_job_is_still_running() -> None:
    now = {"value": datetime(2026, 4, 21, 12, 0, tzinfo=UTC)}
    started = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def scheduled_job(ctx: dict[str, str]) -> None:
        del ctx

    async def enqueue_scheduled_job(spec: ScheduleSpec, _current_minute: datetime) -> str:
        nonlocal calls
        calls += 1
        started.set()
        await release.wait()
        return f"scheduled:{spec.name}"

    scheduler = LocalScheduler(
        schedule_specs=[
            ScheduleSpec(
                name="every_minute",
                function=scheduled_job,
                schedule_label="* * * * *",
            )
        ],
        now=lambda: now["value"],
        tick_seconds=0.01,
        enqueue_scheduled_job=enqueue_scheduled_job,
    )

    await scheduler.startup()
    await asyncio.wait_for(started.wait(), timeout=1)

    now["value"] = now["value"] + timedelta(minutes=1)
    await asyncio.sleep(0.05)
    assert calls == 1

    release.set()
    await scheduler.shutdown()
