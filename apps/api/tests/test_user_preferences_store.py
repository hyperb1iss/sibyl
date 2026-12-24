"""Saving preferences changes the given keys and nothing else.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from sibyl.api.routes import users as user_routes
from sibyl_core.backends.surreal.records import normalize_records
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)


@pytest.fixture
async def world(org: SimpleNamespace) -> SimpleNamespace:
    org.app.include_router(user_routes.router, prefix="/api")
    return org


async def _stored(world: SimpleNamespace) -> dict[str, object]:
    rows = normalize_records(
        await world.auth.execute_query("SELECT * FROM users WHERE uuid = $user;", user=world.ada)
    )
    return rows[0]


async def test_overlapping_saves_both_survive(world: SimpleNamespace) -> None:
    async with client_for(world, world.ada) as client:
        saves = await asyncio.gather(
            *(
                client.patch("/api/users/me/preferences", json={"preferences": {f"key_{n}": n}})
                for n in range(6)
            )
        )
        kept = await client.get("/api/users/me/preferences")

    assert [save.status_code for save in saves] == [200] * 6, saves[0].text
    assert kept.json()["preferences"] == {f"key_{n}": n for n in range(6)}


async def test_a_save_leaves_the_rest_of_the_account_alone(world: SimpleNamespace) -> None:
    async with client_for(world, world.ada) as client:
        await client.patch(
            "/api/users/me/preferences",
            json={"preferences": {"theme": "neon", "seen": {"one": "a"}}},
        )
        before = await _stored(world)
        saved = await client.patch(
            "/api/users/me/preferences",
            json={"preferences": {"theme": "dawn", "seen": {"two": "b"}}},
        )

    expected = {"theme": "dawn", "seen": {"one": "a", "two": "b"}}
    assert saved.json() == {"preferences": expected}
    after = await _stored(world)
    assert after["updated_at"] > before["updated_at"]
    changed = {"preferences", "updated_at"}
    assert {k: v for k, v in after.items() if k not in changed} == {
        k: v for k, v in before.items() if k not in changed
    }
