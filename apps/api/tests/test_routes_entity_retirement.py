"""Only its author or a project maintainer takes a memory out of search.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest

from sibyl_core.models.entities import Entity, EntityType
from tests.test_routes_task_notes_store import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    store,
    world as world,  # noqa: PLC0414
)

HIDING = {
    "state": {"lifecycle_state": "archived"},
    "flag": {"lifecycle_flags": ["hidden"]},
    "review": {"review_state": "redacted"},
    "exclusion": {"excluded_from_recall": True},
    "replacement": {"superseded_by_source_id": "another"},
    "duplicate": {"duplicate_of_source_id": "another"},
}


async def add_row(
    world: SimpleNamespace, author: str, kind: EntityType = EntityType.DECISION, **fields: Any
) -> str:
    return await store(
        world,
        Entity(
            id=f"{kind.value}_{uuid4().hex[:12]}",
            entity_type=kind,
            name="Quasarwombat stays",
            content="Quasarwombat stays.",
            created_by=author,
            metadata={"project_id": world.shared, "principal_id": author, **fields},
        ),
    )


async def edit(world: SimpleNamespace, user: str, row: str, metadata: dict[str, Any]) -> int:
    async with client_for(world, user) as client:
        answer = await client.patch(f"/api/entities/{row}", json={"metadata": metadata})
    return answer.status_code


async def found(world: SimpleNamespace, row: str) -> bool:
    async with client_for(world, world.owen) as client:
        answer = await client.post("/api/search", json={"query": "quasarwombat"})
    return row in {hit["id"] for hit in answer.json()["results"]}


@pytest.mark.parametrize("way", HIDING)
async def test_a_contributor_hides_only_their_own_memory(world: SimpleNamespace, way: str) -> None:
    """Ada contributes to the project that Grace maintains."""
    hers = await add_row(world, world.ada)
    theirs = await add_row(world, world.grace)

    assert await edit(world, world.ada, theirs, HIDING[way]) == 403
    assert await found(world, theirs)
    assert await edit(world, world.ada, theirs, {"seen": "twice"}) == 200

    assert await edit(world, world.ada, hers, HIDING[way]) == 200
    assert not await found(world, hers)


async def test_a_project_maintainer_hides_a_memory_of_somebody_else(
    world: SimpleNamespace,
) -> None:
    row = await add_row(world, world.ada)
    assert await edit(world, world.grace, row, {"lifecycle_state": "archived"}) == 200
    assert not await found(world, row)


async def test_a_contributor_archives_a_task_of_somebody_else(world: SimpleNamespace) -> None:
    task = await add_row(world, world.grace, EntityType.TASK, status="todo")
    assert await edit(world, world.ada, task, {"status": "archived"}) == 200
    assert await edit(world, world.ada, task, {"lifecycle_state": "archived"}) == 403
