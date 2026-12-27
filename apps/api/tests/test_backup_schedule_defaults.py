"""Scheduled backups cover every organization that has not turned them off.

An organization's backup settings row is written the first time an admin
loads its backup settings, so the schedule cannot be driven by those rows: an
organization nobody configured would never be backed up. The scheduler walks
the organizations in the auth store instead, uses a stored row when there is
one and the defaults otherwise, and skips an organization with no person left
whose account deletion is not pending. A bot never counts as that person.

Both stores run on the embedded engine, so the queries are the real ones.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio

from sibyl.jobs import backup as backup_jobs
from sibyl.persistence.surreal import (
    backups as surreal_backups,
    content as surreal_content,
    organization_runtime as surreal_organization_runtime,
)
from sibyl_core.backends.surreal import SurrealAuthClient, SurrealContentClient
from sibyl_core.backends.surreal.auth_schema import bootstrap_auth_schema
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema

LIVE_USER = UUID("00000000-0000-0000-0000-0000000000a1")
DELETED_USER = UUID("00000000-0000-0000-0000-0000000000d1")
# Bots each person sponsors; a bot is a member of its sponsor's organization.
LIVE_USERS_BOT = UUID("00000000-0000-0000-0000-00000000b0a1")
DELETED_USERS_BOT = UUID("00000000-0000-0000-0000-00000000b0d1")

# No backup settings row: nobody ever opened the settings page.
FRESH = UUID("00000000-0000-0000-0000-000000000f01")
# A stored row that turns backups off.
OPTED_OUT = UUID("00000000-0000-0000-0000-000000000f02")
# A stored row that keeps them on with its own retention.
CONFIGURED = UUID("00000000-0000-0000-0000-000000000f03")
# The personal organization of a user whose deletion is pending.
PURGING = UUID("00000000-0000-0000-0000-000000000f04")
# A live member alongside one pending deletion.
SHARED = UUID("00000000-0000-0000-0000-000000000f05")
# A settings row left behind by an organization the auth store no longer has.
STALE = UUID("00000000-0000-0000-0000-000000000f06")
# The person pending deletion and the bot they sponsored.
PURGING_WITH_BOT = UUID("00000000-0000-0000-0000-000000000f07")
# A live person and the bot they sponsored.
LIVE_WITH_BOT = UUID("00000000-0000-0000-0000-000000000f08")

_MEMBERS = {
    FRESH: [LIVE_USER],
    OPTED_OUT: [LIVE_USER],
    CONFIGURED: [LIVE_USER],
    PURGING: [DELETED_USER],
    SHARED: [LIVE_USER, DELETED_USER],
    PURGING_WITH_BOT: [DELETED_USER, DELETED_USERS_BOT],
    LIVE_WITH_BOT: [LIVE_USER, LIVE_USERS_BOT],
}

# (user, deleted, sponsor) for each users row; a sponsor marks a bot.
_USERS = (
    (LIVE_USER, False, None),
    (DELETED_USER, True, None),
    (LIVE_USERS_BOT, False, LIVE_USER),
    (DELETED_USERS_BOT, False, DELETED_USER),
)


@pytest_asyncio.fixture
async def auth_client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SurrealAuthClient]:
    client = SurrealAuthClient(url="memory://", namespace="backup_schedule_" + uuid4().hex)
    await client.connect()
    await bootstrap_auth_schema(client)

    @asynccontextmanager
    async def scope() -> AsyncIterator[SurrealAuthClient]:
        yield client

    monkeypatch.setattr(surreal_organization_runtime, "_auth_client_scope", scope)
    now = datetime.now(UTC)
    for user_id, deleted, sponsor_id in _USERS:
        await client.execute_query(
            "CREATE users CONTENT $record;",
            record={
                "uuid": str(user_id),
                "kind": "service" if sponsor_id else "user",
                "sponsor_user_id": str(sponsor_id) if sponsor_id else None,
                "email": None if sponsor_id else f"{user_id.hex[-4:]}@example.test",
                "deleted_at": now if deleted else None,
                "purge_after": now + timedelta(days=30) if deleted else None,
            },
        )
    for offset, (org_id, members) in enumerate(_MEMBERS.items()):
        await client.execute_query(
            "CREATE organizations CONTENT $record;",
            record={
                "uuid": str(org_id),
                "name": f"org {offset}",
                "slug": f"org-{offset}",
                "is_personal": org_id == PURGING,
                "created_at": now + timedelta(seconds=offset),
            },
        )
        for user_id in members:
            await client.execute_query(
                "CREATE organization_members CONTENT $record;",
                record={
                    "uuid": str(uuid4()),
                    "organization_id": str(org_id),
                    "user_id": str(user_id),
                    "role": "owner",
                },
            )
    try:
        yield client
    finally:
        await client.close()


@pytest_asyncio.fixture
async def content_client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SurrealContentClient]:
    await surreal_content.close_shared_surreal_content_client()
    client = SurrealContentClient(url="memory://")
    await bootstrap_content_schema(client, reset=True)

    @asynccontextmanager
    async def scope() -> AsyncIterator[SurrealContentClient]:
        yield client

    monkeypatch.setattr(surreal_backups, "surreal_content_client", scope)
    await surreal_backups.update_backup_settings(OPTED_OUT, enabled=False)
    await surreal_backups.update_backup_settings(CONFIGURED, enabled=True)
    await surreal_backups.update_backup_settings(STALE, enabled=True)
    try:
        yield client
    finally:
        await surreal_content.close_shared_surreal_content_client()
        await client.close()


async def _settings_rows(client: SurrealContentClient) -> set[str]:
    rows = await client.execute_query("SELECT VALUE organization_id FROM backup_settings;")
    return {str(row) for row in rows or []}


@pytest.mark.asyncio
async def test_organizations_pending_purge_drop_out(auth_client: SurrealAuthClient) -> None:
    del auth_client

    org_ids = await surreal_organization_runtime.list_org_ids_with_active_members()

    assert org_ids == [
        str(FRESH),
        str(OPTED_OUT),
        str(CONFIGURED),
        str(SHARED),
        str(LIVE_WITH_BOT),
    ]


@pytest.mark.asyncio
async def test_a_bot_never_makes_an_organization_eligible(
    auth_client: SurrealAuthClient,
) -> None:
    # The bot of a person pending deletion is not itself pending deletion, but
    # it cannot keep their personal organization on the backup schedule.
    del auth_client

    org_ids = await surreal_organization_runtime.list_org_ids_with_active_members()

    assert str(PURGING_WITH_BOT) not in org_ids
    assert str(LIVE_WITH_BOT) in org_ids


@pytest.mark.asyncio
async def test_missing_rows_take_the_defaults_and_stored_rows_win(
    content_client: SurrealContentClient,
) -> None:
    rows_before = await _settings_rows(content_client)

    scheduled = await surreal_backups.list_scheduled_backup_settings(
        [str(FRESH), OPTED_OUT, str(CONFIGURED)]
    )

    by_org = {settings.organization_id: settings for settings in scheduled}
    assert set(by_org) == {FRESH, CONFIGURED}
    assert by_org[FRESH].enabled is True
    # Defaulting reads; it does not write a row for the organization.
    assert await _settings_rows(content_client) == rows_before
    assert str(FRESH) not in rows_before


@pytest.mark.asyncio
async def test_the_scheduler_backs_up_an_organization_nobody_configured(
    auth_client: SurrealAuthClient,
    content_client: SurrealContentClient,
) -> None:
    del auth_client
    enqueue = AsyncMock(side_effect=lambda org_id, **_kwargs: f"job-{org_id}")

    with patch("sibyl.jobs.queue.enqueue_backup", enqueue):
        result = await backup_jobs.run_scheduled_backups({})

    queued = {call.args[0] for call in enqueue.await_args_list}
    assert queued == {str(FRESH), str(CONFIGURED), str(SHARED), str(LIVE_WITH_BOT)}
    assert result == {"success": True, "orgs_queued": 4, "orgs_skipped": 0, "errors": []}
    records = await content_client.execute_query(
        "SELECT VALUE organization_id FROM backups WHERE triggered_by = 'scheduled';"
    )
    assert {str(org_id) for org_id in records or []} == queued


def _stored_backups(root: Path) -> set[str]:
    return {path.name.removeprefix("sibyl_").removesuffix(".tar.gz") for path in root.iterdir()}


@pytest.mark.asyncio
async def test_the_cleanup_keeps_the_last_good_backup_of_whoever_is_backed_up(
    auth_client: SurrealAuthClient,
    content_client: SurrealContentClient,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    del auth_client
    monkeypatch.setattr(backup_jobs.settings, "backup_archive_url", "")
    monkeypatch.setattr(backup_jobs.settings, "backup_dir", tmp_path)
    monkeypatch.setattr(backup_jobs.settings, "backup_retention_days", 30)
    monkeypatch.setattr(backup_jobs.settings, "backup_enabled", True)
    orgs: dict[str, UUID] = {}
    for org_id in _MEMBERS:
        for name, status, age in (
            ("older", "completed", 41),
            ("good", "completed", 40),
            ("bad", "failed", 1),
        ):
            backup_id = f"backup_{org_id.hex[-4:]}_{name}"
            orgs[backup_id] = org_id
            await surreal_backups.create_backup_record(
                org_id=org_id,
                backup_id=backup_id,
                include_database_dump=True,
                include_graph=True,
                created_by_user_id=None,
                triggered_by="scheduled",
            )
            made = datetime.now(UTC) - timedelta(days=age)
            await surreal_backups.update_backup_record(backup_id, status=status, completed_at=made)
            await content_client.execute_query(
                "UPDATE backups SET created_at = $made WHERE backup_id = $id;",
                made=made,
                id=backup_id,
            )
            if status == "completed":
                archive = tmp_path / f"sibyl_{backup_id}.tar.gz"
                archive.write_bytes(b"archive")
                os.utime(archive, (made.timestamp(), made.timestamp()))

    await backup_jobs.cleanup_old_backups({})

    left = _stored_backups(tmp_path)
    assert {orgs[backup_id] for backup_id in left} == {FRESH, CONFIGURED, SHARED, LIVE_WITH_BOT}
    assert all(backup_id.endswith("_good") for backup_id in left)
    # The records of the archives that went are gone too.
    completed = await content_client.execute_query(
        "SELECT VALUE backup_id FROM backups WHERE status = 'completed';"
    )
    assert {str(backup_id) for backup_id in completed or []} == left
