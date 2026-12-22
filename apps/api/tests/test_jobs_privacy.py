"""The personal-memory purge leaves exactly one audit receipt per deletion.

Captures live in the content store and receipts in the auth store, so the
purge parks each deleted capture's receipt in a pending row written by the
deleting statement and clears it once the receipt lands. These cases drive the
real job against real stores through an audit outage and through crashes on
either side of a receipt write. They run on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on the server SIBYL_SURREAL_URL names.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from surrealdb.errors import InternalError

from sibyl.jobs import privacy
from sibyl.persistence.auth_runtime import list_memory_audit_events
from sibyl.persistence.content_runtime import (
    purge_due_deleted_raw_captures,
    soft_delete_private_raw_captures_for_user,
)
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

CREDENTIALS = {
    "username": os.environ.get("SIBYL_SURREAL_USERNAME", "root"),
    "password": os.environ.get("SIBYL_SURREAL_PASSWORD", "root"),
}


class ConnectionClosed(Exception):  # noqa: N818 - named like the websocket fault it stands in for
    """A dropped socket, which the audit writer treats as transient and skips."""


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


@pytest.fixture
async def world(stores: SimpleNamespace) -> SimpleNamespace:
    """Ada's two private captures are due for purge; Grace's window is still open."""
    world = SimpleNamespace(
        stores=stores, organization_id=str(uuid4()), ada=str(uuid4()), grace=str(uuid4())
    )
    world.due = {await capture(world, world.ada) for _ in range(2)}
    world.waiting = await capture(world, world.grace)
    world.requested = utcnow()
    world.window_closed = world.requested - timedelta(seconds=1)
    await soft_delete_private_raw_captures_for_user(
        user_id=world.ada, purge_after=world.window_closed
    )
    world.scheduled = utcnow()
    await soft_delete_private_raw_captures_for_user(
        user_id=world.grace, purge_after=utcnow() + timedelta(days=30)
    )
    return world


async def capture(world: SimpleNamespace, principal_id: str) -> str:
    capture_id = str(uuid4())
    await world.stores.content.execute_query(
        "CREATE raw_captures CONTENT $record;",
        record={
            "uuid": capture_id,
            "organization_id": world.organization_id,
            "principal_id": principal_id,
            "memory_scope": "private",
            "raw_content": "a private note",
        },
    )
    return capture_id


async def captures(world: SimpleNamespace) -> set[str]:
    rows = await world.stores.content.execute_query(
        "SELECT uuid FROM raw_captures WHERE organization_id = $organization_id;",
        organization_id=world.organization_id,
    )
    return {row["uuid"] for row in normalize_records(rows)}


async def pending(world: SimpleNamespace) -> set[str]:
    rows = await world.stores.content.execute_query("SELECT uuid FROM pending_purge_receipts;")
    return {row["uuid"] for row in normalize_records(rows)}


async def receipts(world: SimpleNamespace) -> list[dict]:
    return await list_memory_audit_events(
        organization_id=world.organization_id, action=privacy.PURGED_ACTION
    )


async def assert_one_receipt_per_purged_capture(world: SimpleNamespace) -> None:
    events = await receipts(world)
    assert sorted(source for event in events for source in event["details"]["source_ids"]) == (
        sorted(world.due)
    )
    for event in events:
        assert event["user_id"] == world.ada
        assert event["organization_id"] == world.organization_id
        details = event["details"]
        assert details["memory_scope"] == "private"
        assert details["policy_allowed"] is True
        assert details["policy_reason"] == "retention_window_elapsed"
        instants = {key: datetime.fromisoformat(value) for key, value in details["details"].items()}
        assert instants["purge_after"].replace(tzinfo=None) == world.window_closed
        deleted_at = instants["deleted_at"].replace(tzinfo=None)
        assert world.requested <= deleted_at <= world.scheduled
        assert instants["purged_at"].replace(tzinfo=None) >= world.scheduled


async def test_purge_deletes_due_captures_and_audits_each_one(world: SimpleNamespace) -> None:
    assert await privacy.purge_due_deleted_personal_memories({}) == {"purged": 2, "receipts": 2}

    assert await captures(world) == {world.waiting}
    assert await pending(world) == set()
    await assert_one_receipt_per_purged_capture(world)

    # A rerun finds nothing due and nothing pending, and writes nothing.
    assert await privacy.purge_due_deleted_personal_memories({}) == {"purged": 0, "receipts": 0}
    await assert_one_receipt_per_purged_capture(world)


async def test_an_audit_outage_fails_the_run_and_the_next_run_writes_the_receipt(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = world.stores.auth.execute_query
    outage = [ConnectionClosed("socket closed")]

    async def flaky(query: str, **params: object) -> object:
        if query.startswith("CREATE audit_logs") and outage:
            raise outage.pop()
        return await write(query, **params)

    monkeypatch.setattr(world.stores.auth, "execute_query", flaky)

    with pytest.raises(RuntimeError, match="1 personal memory purge receipts"):
        await privacy.purge_due_deleted_personal_memories({})

    # Both captures are gone; one receipt landed and the other waits.
    assert await captures(world) == {world.waiting}
    assert len(await receipts(world)) == 1
    assert len(await pending(world)) == 1

    assert await privacy.purge_due_deleted_personal_memories({}) == {"purged": 0, "receipts": 1}
    assert await pending(world) == set()
    await assert_one_receipt_per_purged_capture(world)

    assert await privacy.purge_due_deleted_personal_memories({}) == {"purged": 0, "receipts": 0}
    await assert_one_receipt_per_purged_capture(world)


@pytest.mark.parametrize("crash_after", ["delete", "receipt"])
async def test_a_crash_mid_purge_recovers_on_the_next_run_without_duplicates(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, crash_after: str
) -> None:
    """The worker dies after the delete commits, or after a receipt lands but before its clear."""
    write_receipt = privacy.log_memory_audit_event
    clear = privacy.clear_pending_purge_receipt

    async def crash(*_args: object, **_kwargs: object) -> None:
        raise asyncio.CancelledError

    if crash_after == "delete":
        monkeypatch.setattr(privacy, "log_memory_audit_event", crash)
    else:
        monkeypatch.setattr(privacy, "clear_pending_purge_receipt", crash)

    with pytest.raises(asyncio.CancelledError):
        await privacy.purge_due_deleted_personal_memories({})

    assert await captures(world) == {world.waiting}
    assert await pending(world) == world.due
    assert len(await receipts(world)) == (0 if crash_after == "delete" else 1)

    monkeypatch.setattr(privacy, "log_memory_audit_event", write_receipt)
    monkeypatch.setattr(privacy, "clear_pending_purge_receipt", clear)

    assert await privacy.purge_due_deleted_personal_memories({}) == {"purged": 0, "receipts": 2}
    assert await pending(world) == set()
    await assert_one_receipt_per_purged_capture(world)

    assert await privacy.purge_due_deleted_personal_memories({}) == {"purged": 0, "receipts": 0}
    await assert_one_receipt_per_purged_capture(world)


async def test_a_capture_purged_again_after_a_restore_gets_a_second_receipt(
    world: SimpleNamespace,
) -> None:
    """A backup brings a purged capture back; purging it again is a deletion of its own."""
    assert await privacy.purge_due_deleted_personal_memories({}) == {"purged": 2, "receipts": 2}
    restored = next(iter(world.due))
    await world.stores.content.execute_query(
        "CREATE raw_captures CONTENT $record;",
        record={
            "uuid": restored,
            "organization_id": world.organization_id,
            "principal_id": world.ada,
            "memory_scope": "private",
            "raw_content": "a private note",
            "deleted_at": world.requested,
            "purge_after": world.window_closed,
        },
    )

    assert await privacy.purge_due_deleted_personal_memories({}) == {"purged": 1, "receipts": 1}

    events = await receipts(world)
    assert sorted(source for event in events for source in event["details"]["source_ids"]) == (
        sorted([*world.due, restored])
    )
    assert len({event["uuid"] for event in events}) == 3
    assert await pending(world) == set()
    assert await privacy.purge_due_deleted_personal_memories({}) == {"purged": 0, "receipts": 0}
    assert len(await receipts(world)) == 3


async def test_a_purge_that_cannot_park_its_receipt_deletes_nothing(
    world: SimpleNamespace,
) -> None:
    """The delete and its pending receipt commit together or not at all."""
    await world.stores.content.execute_query(
        "DEFINE FIELD OVERWRITE principal_id ON pending_purge_receipts TYPE string "
        "ASSERT $value = 'nobody';"
    )

    with pytest.raises(InternalError, match="must conform"):
        await purge_due_deleted_raw_captures()

    assert await captures(world) == {*world.due, world.waiting}
    assert await pending(world) == set()
