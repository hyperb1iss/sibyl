"""Notes on a task against the real stores.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi import Request

from sibyl.api.routes import (
    entities as entity_routes,
    entity_mutations,
    search as search_routes,
    tasks as task_routes,
)
from sibyl.auth.dependencies import get_current_user
from sibyl_core.auth import AuthUser
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.tasks import AuthorType, Note
from sibyl_core.projection import PassageRetirement, project_entity_passages
from sibyl_core.services.graph import EntityManager, get_surreal_graph_runtime
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)

LONG_NOTE = "\n\n".join(
    f"## Finding {number}\n\n" + f"Quasarwombat drops packet {number} when the queue is full. " * 12
    for number in range(12)
)


async def _signed_in_user(request: Request) -> AuthUser:
    # The tokens here have no session row, which this dependency would look up.
    return request.state.auth_context.user


@pytest.fixture
async def world(org: SimpleNamespace) -> SimpleNamespace:
    """Grace maintains the shared project; Ada contributes to it."""
    for routes in (entity_routes, task_routes, search_routes):
        org.app.include_router(routes.router, prefix="/api")
    org.app.dependency_overrides[get_current_user] = _signed_in_user
    await org.auth.execute_query(
        "UPDATE project_members SET role = 'project_maintainer' WHERE user_id = $user "
        "AND project_id IN (SELECT VALUE uuid FROM projects WHERE graph_project_id = $project);",
        user=org.grace,
        project=org.shared,
    )
    org.graph = await get_surreal_graph_runtime(org.id)
    for project in (org.shared, org.other):
        await store(org, Entity(id=project, entity_type=EntityType.PROJECT, name=project))
    return org


async def store(world: SimpleNamespace, entity: Entity) -> str:
    await world.graph.entity_manager.create_direct(entity, generate_embedding=False)
    return entity.id


async def create_work_item(world: SimpleNamespace, entity_type: EntityType) -> str:
    return await store(
        world,
        Entity(
            id=f"{entity_type.value}_{uuid4().hex[:12]}",
            entity_type=entity_type,
            name="Fix the packet loss",
            metadata={"project_id": world.shared},
        ),
    )


async def add_note(world: SimpleNamespace, task_id: str, content: str) -> str:
    async with client_for(world, world.ada) as client:
        answer = await client.post(f"/api/tasks/{task_id}/notes", json={"content": content})
    assert answer.status_code == 200, answer.text
    return answer.json()["id"]


async def stored_ids(world: SimpleNamespace) -> set[str]:
    rows = await world.graph.client.execute_query("SELECT uuid FROM entity;")
    return {str(row["uuid"]) for row in rows}


async def test_a_task_moves_without_the_notes_that_others_read(world: SimpleNamespace) -> None:
    """Grace takes a task of theirs to a project that Ada isn't in."""
    task_id = await create_work_item(world, EntityType.TASK)
    shared = await add_note(world, task_id, "Quasarwombat was agreed on with everybody.")
    async with client_for(world, world.ada) as client:
        answer = await client.post(
            "/api/entities?sync=true",
            json={
                "name": "What Ada thinks",
                "content": "Quasarwombat is a mistake.",
                "entity_type": "note",
                "metadata": {"task_id": task_id, "memory_scope": "private"},
            },
        )
        assert answer.status_code == 201, answer.text
    hers = answer.json()["id"]

    async def reads(user: str) -> tuple[set[str], set[str], set[str]]:
        """The notes a user opens by ID, finds, and sees listed."""
        async with client_for(world, user) as client:
            opened = [await client.get(f"/api/entities/{note}") for note in (shared, hers)]
            found = await client.post("/api/search", json={"query": "quasarwombat"})
            listed = await client.get("/api/entities", params={"entity_type": "note"})
        return (
            {answer.json()["id"] for answer in opened if answer.status_code == 200},
            {row["id"] for row in found.json()["results"]} & {shared, hers},
            {row["id"] for row in listed.json()["entities"]},
        )

    assert await reads(world.ada) == ({shared, hers},) * 3
    assert await reads(world.grace) == ({shared},) * 3

    async with client_for(world, world.grace) as client:
        moved = await client.patch(
            f"/api/entities/{task_id}", json={"metadata": {"project_id": world.secret}}
        )
        assert moved.status_code == 200, moved.text

    assert await reads(world.ada) == ({hers},) * 3
    assert await reads(world.grace) == ({shared},) * 3


async def test_editing_a_note_leaves_it_where_its_task_went_meanwhile(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = world.graph.entity_manager
    task_id = await create_work_item(world, EntityType.TASK)
    note_id = await add_note(world, task_id, "The queue is full.")
    update = EntityManager.update

    async def moving_first(self: EntityManager, entity_id: str, *args: Any, **more: Any) -> Any:
        if entity_id == note_id:
            await update(self, task_id, {"metadata": {"project_id": world.other}})
        return await update(self, entity_id, *args, **more)

    monkeypatch.setattr(EntityManager, "update", moving_first)
    async with client_for(world, world.ada) as client:
        edited = await client.patch(
            f"/api/entities/{note_id}",
            json={"content": "The queue was full.", "metadata": {"seen": "twice"}},
        )
    assert edited.status_code == 200, edited.text

    note = await manager.get(note_id)
    assert (note.content, note.metadata["seen"]) == ("The queue was full.", "twice")
    assert note.metadata["project_id"] == world.other


@pytest.mark.parametrize("entity_type", [EntityType.TASK, EntityType.EPIC])
async def test_notes_go_with_the_task_they_are_on(
    world: SimpleNamespace, entity_type: EntityType
) -> None:
    kept_task = await create_work_item(world, EntityType.TASK)
    kept_note = await add_note(world, kept_task, "The other task's note.")
    before = await stored_ids(world)
    task_id = await create_work_item(world, entity_type)
    note_id = await add_note(world, task_id, LONG_NOTE)
    projected = await project_entity_passages(
        entity_manager=world.graph.entity_manager,
        relationship_manager=world.graph.relationship_manager,
        source=await world.graph.entity_manager.get(note_id),
        group_id=world.id,
        generate_embeddings=False,
    )
    assert projected.passages > 1

    async with client_for(world, world.grace) as client:
        found = await client.post("/api/search", json={"query": "quasarwombat"})
        assert {row["id"] for row in found.json()["results"]} - before, found.text
        deleted = await client.delete(f"/api/entities/{task_id}")
        assert deleted.status_code == 204, deleted.text

        assert (await client.get(f"/api/entities/{note_id}")).status_code == 404
        gone = await client.post("/api/search", json={"query": "quasarwombat"})
        # With vectors, the other task's note can still be the nearest one.
        assert {row["id"] for row in gone.json()["results"]} <= before

    assert await stored_ids(world) == before
    assert kept_note in before


async def test_only_a_long_note_is_searched_for_passages(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The search costs a round trip per note, and most notes are a line or two."""
    task_id = await create_work_item(world, EntityType.TASK)
    short = [await add_note(world, task_id, f"Tried queue size {size}.") for size in (8, 16, 32)]
    long = await add_note(world, task_id, LONG_NOTE)
    searched: list[str] = []
    retire = entity_mutations.retire_entity_passages

    async def recording(*, source_id: str, **kwargs: Any) -> PassageRetirement:
        searched.append(source_id)
        return await retire(source_id=source_id, **kwargs)

    monkeypatch.setattr(entity_mutations, "retire_entity_passages", recording)

    async with client_for(world, world.grace) as client:
        assert (await client.delete(f"/api/entities/{task_id}")).status_code == 204

    assert searched == [long, task_id]
    assert not {task_id, long, *short} & await stored_ids(world)


async def test_a_note_the_caller_may_not_delete_stays(world: SimpleNamespace) -> None:
    """A maintainer of the task's project has no say over these two."""
    task_id = await create_work_item(world, EntityType.TASK)
    kept = {
        await store(
            world,
            Note(
                id=f"note_{uuid4()}",
                name="Kept",
                content="Kept",
                task_id=task_id,
                author_type=AuthorType.USER,
                author_name="Ada",
                metadata=metadata,
            ),
        )
        for metadata in (
            {"memory_scope": "private", "principal_id": world.ada},
            {"project_id": world.other},
        )
    }
    note_id = await add_note(world, task_id, "Goes with the task.")
    revision = (await world.graph.entity_manager.get(task_id)).revision
    ask = f"/api/entities/{task_id}/deletable?expected_revision={revision}"

    async with client_for(world, world.ada) as client:
        assert (await client.get(ask)).status_code == 403
        assert (await client.delete(f"/api/entities/{task_id}")).status_code == 403
    assert {task_id, note_id} | kept <= await stored_ids(world)

    async with client_for(world, world.grace) as client:
        # The note links to the task, so a delete that spares linked rows refuses.
        asked = (await client.get(ask)).json()
        assert (asked["error"], asked["notes"]) == ("entity_shared", 1)
        assert (await client.delete(f"/api/entities/{task_id}")).status_code == 204
    left = await stored_ids(world)
    assert kept <= left
    assert not {task_id, note_id} & left
