"""SIBYL_BACKUP_SCHEDULE means what cron says it means, on both schedulers."""

import asyncio
import signal
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from sibyl import backup_archives
from sibyl.config import Settings
from sibyl.coordination._local.scheduler import LocalScheduler
from sibyl.jobs import worker as worker_module

BACKUP = "run_scheduled_backups"
CLEANUP = "cleanup_old_backups"
TIME_LIMIT_SECONDS = 20
# A Wednesday, at a time when no schedule below still owes a cleanup.
START = datetime(2026, 12, 23, 1, 10, tzinfo=UTC)

# What each schedule runs next, read off a calendar.
RUNS = {
    "0 2 * * *": ["2026-12-23 02:00", "2026-12-24 02:00", "2026-12-25 02:00"],
    "0 */6 * * *": [
        "2026-12-23 06:00",
        "2026-12-23 12:00",
        "2026-12-23 18:00",
        "2026-12-24 00:00",
    ],
    "30 1,13 * * *": ["2026-12-23 01:30", "2026-12-23 13:30", "2026-12-24 01:30"],
    "0 2-11/3 * * *": [
        "2026-12-23 02:00",
        "2026-12-23 05:00",
        "2026-12-23 08:00",
        "2026-12-23 11:00",
        "2026-12-24 02:00",
    ],
    "0 23 * * *": ["2026-12-23 23:00", "2026-12-24 23:00"],
    # Weekdays: 0 and 7 are both Sunday.
    "0 2 * * 0": ["2026-12-27 02:00", "2027-01-03 02:00"],
    "0 2 * * 7": ["2026-12-27 02:00", "2027-01-03 02:00"],
    "0 2 * * SUN": ["2026-12-27 02:00", "2027-01-03 02:00"],
    "0 23 * * 0": ["2026-12-27 23:00", "2027-01-03 23:00"],
    "15 4 * * 3": ["2026-12-23 04:15", "2026-12-30 04:15"],
    "0 2 * * 1-5": [
        "2026-12-23 02:00",
        "2026-12-24 02:00",
        "2026-12-25 02:00",
        "2026-12-28 02:00",
    ],
    "0 2 * * fri-7": ["2026-12-25 02:00", "2026-12-26 02:00", "2026-12-27 02:00"],
    # Days and months.
    "0 23 31 * *": ["2026-12-31 23:00", "2027-01-31 23:00"],
    "0 2 1 jan,Feb *": ["2027-01-01 02:00", "2027-02-01 02:00"],
    # A day of month and a weekday: either is enough, and 1 February, a
    # Monday, still runs once.
    "0 2 1 * 1": [
        "2026-12-28 02:00",
        "2027-01-01 02:00",
        "2027-01-04 02:00",
        "2027-01-11 02:00",
        "2027-01-18 02:00",
        "2027-01-25 02:00",
        "2027-02-01 02:00",
        "2027-02-08 02:00",
    ],
    # 31 February never comes, but the Mondays do.
    "0 2 31 2 1": ["2027-02-01 02:00", "2027-02-08 02:00"],
    # A field that starts with * narrows the other instead: odd days that
    # are Mondays.
    "0 2 */2 * 1": ["2027-01-11 02:00", "2027-01-25 02:00"],
}

REFUSED = {
    "99 2 * * *": "minute 99 is outside 0 to 59",
    "0 24 * * *": "hour 24 is outside 0 to 23",
    "0 2 0 * *": "day of month 0 is outside 1 to 31",
    "0 2 * 13 *": "month 13 is outside 1 to 12",
    "0 2 * * 8": "weekday 8 is outside 0 to 7",
    "0 2 * * 1-8": "weekday 1-8 is outside 0 to 7",
    "0 2 * * someday": "weekday 'someday' is not a value from 0 to 7",
    "0 mon * * *": "hour 'mon' is not a value from 0 to 23",
    "0 -2 * * *": "hour '-2' is not a value from 0 to 23",
    "0 1,,3 * * *": "hour '' is not a value from 0 to 23",
    "0 22-4 * * *": "hour 22-4 ends before it starts",
    "0 */0 * * *": "hour */0 needs a step of 1 or more",
    "0 */ * * *": "hour */ needs a step of 1 or more",
    "0 2/6 * * *": "hour 2/6 needs * or a range before its step",
    "0 2 31 2 *": "day of month 31 never comes in month 2",
    "0 2 31 4,jun *": "day of month 31 never comes in month 4,jun",
    "0 2 30 2 */2": "day of month 30 never comes in month 2",
    "0 2 * *": "needs five fields (minute, hour, day of month, month, weekday), not 4",
    "@daily": "needs five fields (minute, hour, day of month, month, weekday), not 1",
    "": "needs five fields (minute, hour, day of month, month, weekday), not 0",
}


@pytest.fixture(autouse=True)
def time_limit() -> Iterator[None]:
    """Fail a test whose schedule never comes, which arq looks for in a loop without end.

    The loop never yields, so only a signal gets in. pytest's failure is no
    Exception, and the alarm repeats, so no handler on the way can swallow it.
    """

    def expire(_signal: int, _frame: object) -> None:
        pytest.fail(f"no answer after {TIME_LIMIT_SECONDS} seconds")

    previous = signal.signal(signal.SIGALRM, expire)
    signal.setitimer(signal.ITIMER_REAL, TIME_LIMIT_SECONDS, 1)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _schedule(monkeypatch: pytest.MonkeyPatch, expression: str) -> None:
    monkeypatch.setenv("SIBYL_BACKUP_SCHEDULE", expression)
    for name in ("SIBYL_COORDINATION_BACKEND", "SIBYL_REDIS_HOST", "SIBYL_BACKUP_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(_env_file=None, store="surreal", coordination_backend="local")
    monkeypatch.setattr(worker_module, "settings", settings)
    monkeypatch.setattr(backup_archives, "settings", settings)


def _runs(expression: str) -> dict[str, list[datetime]]:
    """When the backup and its cleanup, an hour after each one, are due."""
    backups = [datetime.fromisoformat(run).replace(tzinfo=UTC) for run in RUNS[expression]]
    return {BACKUP: backups, CLEANUP: [run + timedelta(hours=1) for run in backups]}


@pytest.mark.parametrize("expression", RUNS)
def test_arq_runs_the_schedule_as_cron_reads_it(
    monkeypatch: pytest.MonkeyPatch, expression: str
) -> None:
    _schedule(monkeypatch, expression)
    jobs = worker_module.build_cron_jobs()

    for name, expected in _runs(expression).items():
        # arq names each run after its job and time, so two jobs with the
        # same name and time are one run.
        due: set[datetime] = set()
        for job in jobs:
            if job.name != f"cron:{name}":
                continue
            job.calculate_next(START)
            while job.next_run <= expected[-1] + timedelta(minutes=1):
                due.add(job.next_run)
                job.calculate_next(job.next_run)
        assert [run.replace(microsecond=0) for run in sorted(due)] == expected


@pytest.mark.parametrize("expression", RUNS)
async def test_the_local_scheduler_runs_the_schedule_as_cron_reads_it(
    monkeypatch: pytest.MonkeyPatch, expression: str
) -> None:
    _schedule(monkeypatch, expression)
    expected = _runs(expression)
    fired: dict[str, list[datetime]] = {BACKUP: [], CLEANUP: []}

    async def record(spec: worker_module.ScheduleSpec, minute: datetime) -> str:
        fired[spec.name].append(minute)
        return spec.name

    specs = [spec for spec in worker_module.get_schedule_specs() if spec.name in fired]
    assert specs, "no backups are scheduled"
    scheduler = LocalScheduler(schedule_specs=specs, enqueue_scheduled_job=record)
    minute = START
    while minute <= expected[CLEANUP][-1]:
        await scheduler._fire_due_jobs(minute)
        await asyncio.sleep(0)
        minute += timedelta(minutes=1)

    until = expected[BACKUP][-1]
    assert [run for run in fired[BACKUP] if run <= until] == expected[BACKUP]
    assert fired[CLEANUP] == expected[CLEANUP]


@pytest.mark.parametrize("expression", REFUSED)
def test_a_schedule_no_backup_would_run_on_stops_the_server(
    monkeypatch: pytest.MonkeyPatch, expression: str
) -> None:
    with pytest.raises(ValidationError) as refusal:
        _schedule(monkeypatch, expression)

    assert f"SIBYL_BACKUP_SCHEDULE {expression!r}: {REFUSED[expression]}" in str(refusal.value)


@pytest.mark.parametrize("expression", ["", *REFUSED])
def test_a_schedule_is_ignored_while_backups_are_off(
    monkeypatch: pytest.MonkeyPatch, expression: str
) -> None:
    monkeypatch.setenv("SIBYL_BACKUP_SCHEDULE", expression)
    monkeypatch.setenv("SIBYL_BACKUP_ENABLED", "false")
    settings = Settings(_env_file=None, store="surreal", coordination_backend="local")
    monkeypatch.setattr(worker_module, "settings", settings)

    assert not {BACKUP, CLEANUP} & {spec.name for spec in worker_module.get_schedule_specs()}
