"""Deleting an account schedules its private memories, and only then.

The account is in the auth store and the memories in the content store, so no
transaction covers both, and either half can fail alone. These cases drive both
deletions and the real purge job against real stores. They run on the embedded
engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on the server SIBYL_SURREAL_URL names.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from sibyl.jobs import privacy
from sibyl.persistence.auth_runtime import (
    delete_bot,
    list_due_deletions,
    request_user_deletion,
)
from sibyl.persistence.content_runtime import delete_private_content_of
from sibyl_core.auth import OrganizationRole
from sibyl_core.backends.surreal.records import normalize_records
from tests.test_jobs_privacy import capture, stores as stores  # noqa: PLC0414


@pytest.fixture
async def world(stores: SimpleNamespace) -> SimpleNamespace:
    """Ada, and the bot she sponsors, with a private memory each."""
    world = SimpleNamespace(
        stores=stores, organization_id=str(uuid4()), person=str(uuid4()), bot=str(uuid4())
    )
    for account, kind, role in ((world.person, "user", "owner"), (world.bot, "service", "member")):
        await stores.auth.execute_query(
            "CREATE users CONTENT $user;",
            user={
                "uuid": account,
                "name": kind,
                "email": f"{kind}@example.test",
                "kind": kind,
                "sponsor_user_id": world.person if kind == "service" else None,
            },
        )
        await stores.auth.execute_query(
            "CREATE organization_members CONTENT $member;",
            member={
                "uuid": str(uuid4()),
                "organization_id": world.organization_id,
                "user_id": account,
                "role": role,
                "handle": kind,
            },
        )
        await stores.auth.execute_query(
            "CREATE api_keys CONTENT $key;",
            key={
                "uuid": str(uuid4()),
                "organization_id": world.organization_id,
                "user_id": account,
                "name": kind,
                "key_prefix": f"sk_{kind}",
                "key_salt": "salt",
                "key_hash": "hash",
            },
        )
        await capture(world, account)
    return world


async def _delete_person(world: SimpleNamespace) -> int | None:
    deleted = await request_user_deletion(
        user_id=UUID(world.person), organization_id=UUID(world.organization_id), request=None
    )
    return deleted.private_memories_scheduled


async def _delete_bot(world: SimpleNamespace) -> object:
    ctx = SimpleNamespace(
        user=SimpleNamespace(id=UUID(world.person)),
        organization=SimpleNamespace(id=UUID(world.organization_id)),
        org_role=OrganizationRole.OWNER,
    )
    deleted = await delete_bot(ctx=ctx, bot_id=UUID(world.bot), request=None)
    return deleted["private_memories_scheduled"]


EITHER_ACCOUNT = pytest.mark.parametrize(
    ("kind", "delete"), [("person", _delete_person), ("bot", _delete_bot)]
)
type Delete = Callable[[SimpleNamespace], Awaitable[object]]


async def _state(world: SimpleNamespace, account: str) -> dict[str, object]:
    """Everything a deletion touches."""
    auth, content = world.stores.auth, world.stores.content
    rows = {}
    for client, table, column in (
        (auth, "users", "uuid"),
        (auth, "organization_members", "user_id"),
        (auth, "api_keys", "user_id"),
        (content, "raw_captures", "principal_id"),
    ):
        rows[table] = normalize_records(
            await client.execute_query(
                f"SELECT * FROM {table} WHERE {column} = $account ORDER BY uuid;",  # noqa: S608
                account=account,
            )
        )
    return rows


def _failing(execute: Callable[..., Awaitable[object]], text: str) -> Callable[..., object]:
    async def failing(query: str, **params: object) -> object:
        if text in query:
            msg = "the store refused the write"
            raise RuntimeError(msg)
        return await execute(query, **params)

    return failing


@EITHER_ACCOUNT
async def test_a_deleted_account_has_no_key_that_works(
    world: SimpleNamespace, kind: str, delete: Delete
) -> None:
    other = world.bot if kind == "person" else world.person
    others = await _state(world, other)

    await delete(world)

    [key] = (await _state(world, getattr(world, kind)))["api_keys"]
    assert key.get("revoked_at")
    assert await _state(world, other) == others


@EITHER_ACCOUNT
async def test_a_deletion_that_fails_keeps_the_private_memories(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: str, delete: Delete
) -> None:
    account = getattr(world, kind)
    before = await _state(world, account)
    with monkeypatch.context() as broken:
        auth = world.stores.auth
        broken.setattr(auth, "execute_query", _failing(auth.execute_query, "UPDATE users"))
        with pytest.raises(RuntimeError, match="refused"):
            await delete(world)

    assert await _state(world, account) == before
    assert await delete(world) == 1, "asking again deletes it"


@EITHER_ACCOUNT
async def test_the_hourly_purge_finishes_a_deletion_that_left_the_memories(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: str, delete: Delete
) -> None:
    """Nobody can ask again: the account is gone, and with it the way to sign in."""
    account = getattr(world, kind)
    content = world.stores.content
    with monkeypatch.context() as broken:
        broken.setattr(
            content, "execute_query", _failing(content.execute_query, "UPDATE raw_captures")
        )
        assert await delete(world) is None
        with pytest.raises(RuntimeError, match="1 deleted accounts"):
            await privacy.purge_due_deleted_personal_memories({})
    halfway = await _state(world, account)
    [user], [memory] = halfway["users"], halfway["raw_captures"]
    assert user["deleted_at"]
    assert memory.get("deleted_at") is None

    assert await privacy.purge_due_deleted_personal_memories({}) == {"purged": 0, "receipts": 0}

    finished = await _state(world, account)
    [user], [memory] = finished["users"], finished["raw_captures"]
    assert memory["purge_after"] == user["purge_after"] == user["deleted_at"] + timedelta(days=30)

    await privacy.purge_due_deleted_personal_memories({})
    assert await _state(world, account) == finished


@EITHER_ACCOUNT
async def test_only_a_deleted_account_is_due(
    world: SimpleNamespace, kind: str, delete: Delete
) -> None:
    """An account that is active again isn't, also with a purge date left on it."""
    account, auth = getattr(world, kind), world.stores.auth
    await delete(world)
    assert account not in await list_due_deletions()
    over = "UPDATE users SET purge_after = time::now() - 1h WHERE uuid = $account;"
    await auth.execute_query(over, account=account)
    assert account in await list_due_deletions()

    active = "UPDATE users SET deleted_at = NONE WHERE uuid = $account;"
    await auth.execute_query(active, account=account)

    assert account not in await list_due_deletions()


async def test_the_stored_answers_of_many_accounts_go_together(world: SimpleNamespace) -> None:
    """More accounts than one statement names, and a living one next to them."""
    content, here, elsewhere = world.stores.content, world.organization_id, str(uuid4())
    gone, living = [str(uuid4()) for _ in range(60)], str(uuid4())
    answers = [
        {
            "uuid": str(uuid4()),
            "organization_id": organization_id,
            "principal_id": account,
            "idempotency_key": key,
            "method": "POST",
            "path": "/memory/raw",
            "request_hash": "hash",
            "response_status_code": 200,
            "response_body": {},
        }
        for organization_id in (here, elsewhere)
        for account in (*gone, living)
        for key in ("first", "second")
    ]
    await content.execute_query("INSERT INTO api_idempotency_records $rows;", rows=answers)

    assert await delete_private_content_of(gone, organization_id=here) == 120

    left = await content.execute_query(
        "SELECT organization_id, principal_id FROM api_idempotency_records;"
    )
    kept = [(row["organization_id"], row["principal_id"]) for row in normalize_records(left)]
    assert sorted(kept) == sorted(
        [(here, living)] * 2 + [(elsewhere, account) for account in (*gone, living)] * 2
    )


async def test_the_purge_leaves_what_a_backup_brings_back(world: SimpleNamespace) -> None:
    """A restore keeps the deleted account and creates the memories it no longer finds."""
    assert await _delete_person(world) == 1
    restored = await capture(world, world.person)

    await privacy.purge_due_deleted_personal_memories({})

    memories = (await _state(world, world.person))["raw_captures"]
    [kept] = [memory for memory in memories if memory["uuid"] == restored]
    assert kept.get("deleted_at") is None
