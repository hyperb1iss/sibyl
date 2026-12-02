"""The personal-memory purge removes due captures and leaves one receipt for each.

The integration case runs on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on the server SIBYL_SURREAL_URL names: the purge
job deletes through the real content store and writes its receipts through the
real auth store, and the receipts are read back through the memory audit API.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from sibyl.jobs import privacy
from sibyl.persistence.auth_runtime import list_memory_audit_events
from sibyl.persistence.content_runtime import soft_delete_private_raw_captures_for_user
from sibyl.persistence.surreal import content as surreal_content
from sibyl.persistence.surreal.auth_runtime import _common as auth_common
from sibyl_core.backends.surreal import (
    SurrealAuthClient,
    SurrealContentClient,
    bootstrap_auth_schema,
    bootstrap_content_schema,
)
from sibyl_core.backends.surreal.records import normalize_records, utcnow
from sibyl_core.backends.surreal.url_schemes import is_embedded_surreal_url
from sibyl_core.config import settings

PURGED = "memory.delete.personal_purged"
CREDENTIALS = {
    "username": os.environ.get("SIBYL_SURREAL_USERNAME", "root"),
    "password": os.environ.get("SIBYL_SURREAL_PASSWORD", "root"),
}


@pytest.mark.asyncio
async def test_purge_due_deleted_personal_memories_audits_purged_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    organization_id = uuid4()
    capture_id = uuid4()
    purge_due = AsyncMock(
        return_value=[
            {
                "uuid": str(capture_id),
                "principal_id": str(user_id),
                "organization_id": str(organization_id),
                "deleted_at": datetime(2026, 5, 1, 12, tzinfo=UTC),
                "purge_after": datetime(2026, 5, 31, 12, tzinfo=UTC),
            }
        ]
    )
    audit = AsyncMock()

    monkeypatch.setattr(privacy, "purge_due_deleted_raw_captures", purge_due)
    monkeypatch.setattr(privacy, "log_memory_audit_event", audit)

    result = await privacy.purge_due_deleted_personal_memories({})

    assert result == {"purged": 1}
    audit.assert_awaited_once_with(
        action=PURGED,
        user_id=str(user_id),
        organization_id=str(organization_id),
        request=None,
        memory_scope="private",
        source_ids=[str(capture_id)],
        policy_allowed=True,
        policy_reason="retention_window_elapsed",
        details={
            "deleted_at": "2026-05-01T12:00:00+00:00",
            "purge_after": "2026-05-31T12:00:00+00:00",
        },
    )


def engine_url(engine: str) -> str:
    """The embedded engine, or a live server when SIBYL_LIVE_SURREAL_TESTS=1 names one."""
    if engine == "embedded":
        return "memory://"
    if os.environ.get("SIBYL_LIVE_SURREAL_TESTS") != "1":
        pytest.skip("live SurrealDB tests are disabled")
    url = os.environ.get("SIBYL_SURREAL_URL", "")
    if not url or is_embedded_surreal_url(url):
        pytest.skip("live SurrealDB tests require SIBYL_SURREAL_URL to point at a server")
    return url


@pytest.fixture(params=["embedded", "live"])
async def stores(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[SimpleNamespace]:
    url = engine_url(request.param)
    namespace = f"verify_privacy_purge_{uuid4().hex}"
    auth = SurrealAuthClient(url=url, namespace=namespace, **CREDENTIALS)
    content = SurrealContentClient(url=url, namespace=namespace, **CREDENTIALS)
    monkeypatch.setattr(settings, "surreal_url", url)

    @asynccontextmanager
    async def auth_scope():
        yield auth

    async def content_scope():
        return content

    monkeypatch.setattr(auth_common, "surreal_auth_client_scope", auth_scope)
    monkeypatch.setattr(surreal_content, "get_shared_surreal_content_client", content_scope)
    try:
        await bootstrap_auth_schema(auth)
        await bootstrap_content_schema(content)
        yield SimpleNamespace(auth=auth, content=content)
    finally:
        if not is_embedded_surreal_url(url):
            await content.execute_query(f"REMOVE NAMESPACE IF EXISTS {namespace};")
        await content.close()
        await auth.close()


async def capture(content: SurrealContentClient, *, organization_id: str, principal_id: str) -> str:
    capture_id = str(uuid4())
    await content.execute_query(
        "CREATE raw_captures CONTENT $record;",
        record={
            "uuid": capture_id,
            "organization_id": organization_id,
            "principal_id": principal_id,
            "memory_scope": "private",
            "raw_content": "a private note",
        },
    )
    return capture_id


async def test_purge_deletes_due_captures_and_audits_each_one(stores: SimpleNamespace) -> None:
    organization_id, ada, grace = str(uuid4()), str(uuid4()), str(uuid4())
    due = {
        await capture(stores.content, organization_id=organization_id, principal_id=ada)
        for _ in range(2)
    }
    waiting = await capture(stores.content, organization_id=organization_id, principal_id=grace)
    requested = utcnow()
    window_closed = requested - timedelta(seconds=1)
    await soft_delete_private_raw_captures_for_user(user_id=ada, purge_after=window_closed)
    scheduled = utcnow()
    await soft_delete_private_raw_captures_for_user(
        user_id=grace, purge_after=utcnow() + timedelta(days=30)
    )

    assert await privacy.purge_due_deleted_personal_memories({}) == {"purged": 2}

    # Ada's captures are gone; Grace's window is still open, so hers stays.
    remaining = normalize_records(
        await stores.content.execute_query(
            "SELECT uuid FROM raw_captures WHERE organization_id = $organization_id;",
            organization_id=organization_id,
        )
    )
    assert {row["uuid"] for row in remaining} == {waiting}

    # One receipt per purged capture, readable through the memory audit API.
    events = await list_memory_audit_events(organization_id=organization_id, action=PURGED)
    assert len(events) == 2
    assert {source for event in events for source in event["details"]["source_ids"]} == due
    for event in events:
        assert event["user_id"] == ada
        assert event["organization_id"] == organization_id
        details = event["details"]
        assert len(details["source_ids"]) == 1
        assert details["memory_scope"] == "private"
        assert details["policy_allowed"] is True
        assert details["policy_reason"] == "retention_window_elapsed"
        purge_after = datetime.fromisoformat(details["details"]["purge_after"])
        deleted_at = datetime.fromisoformat(details["details"]["deleted_at"])
        assert purge_after.replace(tzinfo=None) == window_closed
        assert requested <= deleted_at.replace(tzinfo=None) <= scheduled

    # A second pass finds nothing due and writes nothing.
    assert await privacy.purge_due_deleted_personal_memories({}) == {"purged": 0}
    assert len(await list_memory_audit_events(organization_id=organization_id, action=PURGED)) == 2
