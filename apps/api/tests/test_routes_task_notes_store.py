"""Notes on a task against the real stores.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import Request

from sibyl.api.routes import (
    entities as entity_routes,
    epics as epic_routes,
    search as search_routes,
    tasks as task_routes,
)
from sibyl.auth.dependencies import get_current_user
from sibyl.persistence import row_owners
from sibyl_core.auth import AuthUser
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.tasks import AuthorType, Note
from sibyl_core.projection import possible_passage_ids, project_entity_passages
from sibyl_core.services import (
    document_search,
    graph_entity_store,
    graph_relationships,
    graph_task_notes,
    graph_write_authority,
)
from sibyl_core.services.graph import EntityManager, get_surreal_graph_runtime
from sibyl_core.tools import manage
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
async def world(org: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Grace maintains the shared project; Ada contributes to it."""
    # With a key set, every search for similar rows would call the provider.
    monkeypatch.setattr(document_search, "_embed_query", AsyncMock(side_effect=TimeoutError))

    @asynccontextmanager
    async def auth_scope() -> AsyncIterator[Any]:
        yield org.auth

    monkeypatch.setattr(row_owners, "surreal_auth_client_scope", auth_scope)
    for routes in (entity_routes, task_routes, epic_routes, search_routes):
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


async def cut_into_passages(world: SimpleNamespace, note_id: str) -> None:
    projected = await project_entity_passages(
        entity_manager=world.graph.entity_manager,
        relationship_manager=world.graph.relationship_manager,
        source=await world.graph.entity_manager.get(note_id),
        group_id=world.id,
        generate_embeddings=False,
    )
    assert projected.passages > 1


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


@pytest.mark.parametrize("entity_type", [EntityType.TASK, EntityType.NOTE])
async def test_what_leaves_every_project_always_has_a_reader(
    world: SimpleNamespace, entity_type: EntityType
) -> None:
    """The writer's own from then on, or the mover's when no member would read it.

    Ozzy belongs to another organization, and Bea's account is deleted.
    """
    bea = str(uuid4())
    await world.auth.execute_query(
        "CREATE users CONTENT { uuid: $bea, name: 'Bea', email: $bea, deleted_at: time::now() };"
        "CREATE organization_members CONTENT "
        "{ uuid: $row, organization_id: $org, user_id: $bea, role: 'member', handle: 'bea' };",
        bea=bea,
        row=str(uuid4()),
        org=world.id,
    )

    async def readers_after_leaving(writer: str | None, **metadata: str) -> set[str]:
        row_id = await store(
            world,
            Entity(
                id=f"{entity_type.value}_{uuid4().hex[:12]}",
                entity_type=entity_type,
                name="Quasarwombat",
                created_by=writer,
                metadata={"project_id": world.shared, **metadata},
            ),
        )
        async with client_for(world, world.owen) as client:
            left = await client.patch(
                f"/api/entities/{row_id}", json={"metadata": {"project_id": None}}
            )
        assert left.status_code == 200, left.text
        readers = set()
        for user in (world.owen, world.ada, world.grace):
            async with client_for(world, user) as client:
                if (await client.get(f"/api/entities/{row_id}")).status_code == 200:
                    readers.add(user)
        return readers

    assert await readers_after_leaving(world.ada) == {world.ada}
    for nobody in (None, "a-program", bea, world.ozzy):
        assert await readers_after_leaving(nobody) == {world.owen}, nobody
    # The read rule asks who wrote a row like this, and that isn't this field.
    assert await readers_after_leaving(None, principal_id=world.ada) == {world.owen}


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


async def test_an_edit_from_one_to_true_is_stored(world: SimpleNamespace) -> None:
    """Python takes the two for equal, and an edit sends only what changed."""
    task_id = await create_work_item(world, EntityType.TASK)
    async with client_for(world, world.ada) as client:
        for kept in (1, True, 0, False, {"on": 1}, {"on": True}):
            edited = await client.patch(
                f"/api/entities/{task_id}", json={"metadata": {"pinned": kept}}
            )
            assert edited.status_code == 200, edited.text
            stored = (await world.graph.entity_manager.get(task_id)).metadata["pinned"]
            assert repr(stored) == repr(kept)


@pytest.mark.parametrize("entity_type", [EntityType.TASK, EntityType.EPIC])
async def test_notes_go_with_the_task_they_are_on(
    world: SimpleNamespace, entity_type: EntityType
) -> None:
    kept_task = await create_work_item(world, EntityType.TASK)
    kept_note = await add_note(world, kept_task, "The other task's note.")
    before = await stored_ids(world)
    task_id = await create_work_item(world, entity_type)
    note_id = await add_note(world, task_id, LONG_NOTE)
    await cut_into_passages(world, note_id)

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


async def leftovers(world: SimpleNamespace, before: set[str]) -> set[str]:
    return await stored_ids(world) - before


@pytest.mark.parametrize("entity_type", [EntityType.TASK, EntityType.EPIC])
async def test_what_is_added_while_a_task_is_deleted_goes_too(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, entity_type: EntityType
) -> None:
    """The delete has looked at the notes by now, and the task is still there."""
    before = await stored_ids(world)
    task_id = await create_work_item(world, entity_type)
    long = await add_note(world, task_id, LONG_NOTE)
    delete_many = EntityManager.delete_many

    async def adding_first(self: EntityManager, ids: list[str], **more: Any) -> set[str]:
        if task_id in ids:
            monkeypatch.setattr(EntityManager, "delete_many", delete_many)
            await add_note(world, task_id, "One more thing.")
            await cut_into_passages(world, long)
        return await delete_many(self, ids, **more)

    monkeypatch.setattr(EntityManager, "delete_many", adding_first)
    async with client_for(world, world.grace) as client:
        assert (await client.delete(f"/api/entities/{task_id}")).status_code == 204

    assert not await leftovers(world, before)


@pytest.fixture
async def doomed(world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[str]:
    """A task that Grace deletes when somebody else is about to store a note on it."""
    before = await stored_ids(world)
    task_id = await create_work_item(world, EntityType.TASK)
    insert = graph_task_notes.insert_where_they_belong

    async def after_the_delete(*args: Any) -> object:
        for module in (graph_entity_store, graph_write_authority):
            monkeypatch.setattr(module, "insert_where_they_belong", insert)
        async with client_for(world, world.grace) as client:
            assert (await client.delete(f"/api/entities/{task_id}")).status_code == 204
        return await insert(*args)

    for module in (graph_entity_store, graph_write_authority):
        monkeypatch.setattr(module, "insert_where_they_belong", after_the_delete)
    yield task_id
    assert await stored_ids(world) == before


@pytest.mark.parametrize("route", ["notes", "entities", "bulk"])
async def test_a_note_for_a_task_deleted_meanwhile_is_refused(
    world: SimpleNamespace, doomed: str, route: str
) -> None:
    note = {
        "name": "Too late",
        "content": LONG_NOTE,
        "entity_type": "note",
        "skip_conflicts": True,
        "metadata": {"task_id": doomed},
    }
    path, body = {
        "notes": (f"/api/tasks/{doomed}/notes", {"content": LONG_NOTE}),
        "entities": ("/api/entities?sync=true", note),
        "bulk": ("/api/entities/bulk", {"entities": [note]}),
    }[route]
    async with client_for(world, world.ada) as client:
        answer = await client.post(path, json=body)
        missing = await client.post(path, json=body)

    assert (answer.status_code, answer.json()) == (404, {"detail": f"Task not found: {doomed}"})
    assert (missing.status_code, missing.json()) == (answer.status_code, answer.json())


async def test_a_note_whose_task_goes_before_the_link_is_refused(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The link looks its ends up first, and the task can go between that and the write."""
    before = await stored_ids(world)
    task_id = await create_work_item(world, EntityType.TASK)
    look_up = graph_relationships._record_id

    async def then_deleted(client: Any, uuid: str) -> object | None:
        record = await look_up(client, uuid)
        if uuid == task_id:
            async with client_for(world, world.grace) as deleting:
                deleted = await deleting.delete(f"/api/entities/{task_id}")
            assert deleted.status_code == 204, deleted.text
        return record

    monkeypatch.setattr(graph_relationships, "_record_id", then_deleted)
    async with client_for(world, world.ada) as client:
        answer = await client.post(f"/api/tasks/{task_id}/notes", json={"content": "Too late"})

    assert answer.status_code == 404, answer.text
    assert await stored_ids(world) == before


async def test_the_add_note_action_finds_its_task_deleted(
    world: SimpleNamespace, doomed: str
) -> None:
    managers = (world.graph.entity_manager, world.graph.relationship_manager)
    answer = await manage._add_note(*managers, doomed, {"content": "Too late"}, created_by=None)
    assert (answer.success, answer.message) == (False, f"Task not found: {doomed}")


async def test_a_note_never_outlives_its_task_or_stays_where_it_was(
    world: SimpleNamespace,
) -> None:
    """On a live server the writes overlap, and one of the two has to give way."""

    async def write(task_id: str, number: int) -> int:
        """Every other note is long enough for passages."""
        path, body = f"/api/tasks/{task_id}/notes", {"content": f"Thought {number}"}
        if number % 2:
            path = "/api/entities?sync=true"
            body = {
                "name": f"Thought {number} on {task_id}",
                "content": LONG_NOTE,
                "entity_type": "note",
                "metadata": {"task_id": task_id},
            }
        async with client_for(world, world.ada) as client:
            answer = await client.post(path, json=body)
        return answer.status_code

    async with client_for(world, world.grace) as client:
        for _ in range(4):
            before = await stored_ids(world)
            task_id = await create_work_item(world, EntityType.TASK)
            deleted, *written = await asyncio.gather(
                client.delete(f"/api/entities/{task_id}"), *(write(task_id, n) for n in range(6))
            )
            assert deleted.status_code == 204, deleted.text
            assert set(written) <= {200, 201, 404}
            assert not await leftovers(world, before)

        for _ in range(4):
            before = await stored_ids(world)
            task_id = await create_work_item(world, EntityType.TASK)
            moved, *written = await asyncio.gather(
                client.patch(
                    f"/api/entities/{task_id}", json={"metadata": {"project_id": world.other}}
                ),
                *(write(task_id, n) for n in range(6)),
            )
            assert [moved.status_code, *written] == [200, 200, 201, 200, 201, 200, 201]
            rows = [
                await world.graph.entity_manager.get(row)
                for row in await leftovers(world, before | {task_id})
            ]
            assert {row.entity_type for row in rows} == {EntityType.NOTE, EntityType.PASSAGE}
            assert {row.metadata["project_id"] for row in rows} == {world.other}


async def test_only_a_long_note_is_searched_for_passages(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A memory can have 64 of them, and most notes are a line or two."""
    task_id = await create_work_item(world, EntityType.TASK)
    short = [await add_note(world, task_id, f"Tried queue size {size}.") for size in (8, 16, 32)]
    long = await add_note(world, task_id, LONG_NOTE)
    named: set[str] = set()
    delete_many = EntityManager.delete_many

    async def recording(self: EntityManager, ids: list[str], **more: Any) -> set[str]:
        named.update(ids)
        return await delete_many(self, ids, **more)

    monkeypatch.setattr(EntityManager, "delete_many", recording)

    async with client_for(world, world.grace) as client:
        assert (await client.delete(f"/api/entities/{task_id}")).status_code == 204

    searched = {row for row in (task_id, long, *short) if possible_passage_ids(row)[0] in named}
    assert searched == {long, task_id}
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
            {},
        )
    }
    for kept_id in kept:
        # Older servers stored a note in another project than its task's.
        if not (await world.graph.entity_manager.get(kept_id)).metadata.get("memory_scope"):
            await world.graph.entity_manager.update(kept_id, {"project_id": world.other})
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
