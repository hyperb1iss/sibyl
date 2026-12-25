"""A write that breaks off is not a refusal: the caller keeps it and sends it again.

Runs with real auth, content and graph stores on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException, Request
from websockets.exceptions import ConnectionClosedError

import sibyl.mcp_tools.context as mcp_context
from sibyl.api import idempotency
from sibyl.api.app import create_api_app
from sibyl.api.routes import (
    artifacts as artifact_routes,
    context as context_routes,
    continuity as continuity_routes,
    entities as entity_routes,
    epics as epic_routes,
    experience as experience_routes,
    ingestion as ingestion_routes,
    memory as memory_routes,
    rag as rag_routes,
    synthesis as synthesis_routes,
    tasks as task_routes,
)
from sibyl.auth.dependencies import get_current_user
from sibyl.locks import LockAcquisitionError
from sibyl.mcp_tools.context import McpContext
from sibyl.mcp_tools.management import _manage_mcp_action
from sibyl.mcp_tools.memory import _remember_mcp_memory
from sibyl.persistence.graph_runtime import get_entity_graph_runtime
from sibyl.services import work_item_workflow
from sibyl_core.config import settings
from sibyl_core.errors import WriteRefusedError
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import graph_write_authority
from sibyl_core.services.graph_entities import EntityManager
from sibyl_core.services.graph_relationships import RelationshipManager
from sibyl_core.tools.responses import AddResponse
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
)


async def _signed_in_user(request: Request) -> object:
    return request.state.auth_context.user


@pytest.fixture
async def world(org: SimpleNamespace) -> SimpleNamespace:
    org.app.include_router(entity_routes.router, prefix="/api")
    org.app.include_router(epic_routes.router, prefix="/api")
    org.app.include_router(memory_routes.router, prefix="/api")
    org.app.include_router(task_routes.router, prefix="/api")
    org.app.dependency_overrides[get_current_user] = _signed_in_user
    org.app.exception_handlers[WriteRefusedError] = create_api_app().exception_handlers[
        WriteRefusedError
    ]
    runtime = await get_entity_graph_runtime(org.id)
    await runtime.entity_manager.create_direct(
        Entity(id=org.shared, entity_type=EntityType.PROJECT, name="Shared"),
        generate_embedding=False,
    )
    return org


async def _create(
    world: SimpleNamespace, user: str, key: str | None = None, **body: object
) -> httpx.Response:
    async with client_for(world, user) as client:
        return await client.post(
            "/api/entities",
            params={"sync": "true"},
            headers={"Idempotency-Key": key} if key else {},
            json={
                "name": "Close the pool",
                "content": "Close the pool before the loop.",
                "entity_type": "pattern",
                "defer_embeddings": True,
                "skip_conflicts": True,
                **body,
            },
        )


async def _patterns(world: SimpleNamespace) -> list[Entity]:
    runtime = await get_entity_graph_runtime(world.id)
    return await runtime.entity_manager.list_by_type(EntityType.PATTERN, limit=50)


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionClosedError(None, None),
        RuntimeError("index record already exists"),
        ValueError("duplicate frame"),
    ],
    ids=["connection", "already-exists-text", "value-error"],
)
async def test_a_create_that_breaks_off_after_the_row_is_finished_by_its_retry(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    write_edges = RelationshipManager.create_direct_bulk
    monkeypatch.setattr(RelationshipManager, "create_direct_bulk", AsyncMock(side_effect=failure))
    key = uuid4().hex
    project = {"metadata": {"project_id": world.shared}}

    broken = await _create(world, world.ada, key, **project)
    left_behind = await _patterns(world)
    monkeypatch.setattr(RelationshipManager, "create_direct_bulk", write_edges)
    retried = await _create(world, world.ada, key, **project)
    replayed = await _create(world, world.ada, key, **project)

    assert broken.status_code == 500, broken.text
    assert len(left_behind) == 1
    assert retried.status_code == 201, retried.text
    assert replayed.json() == retried.json()
    assert (
        [row.id for row in await _patterns(world)] == [left_behind[0].id] == [retried.json()["id"]]
    )
    runtime = await get_entity_graph_runtime(world.id)
    edges = await runtime.relationship_manager.get_for_entity(left_behind[0].id)
    assert world.shared in {edge.target_id for edge in edges}


async def test_a_retry_after_a_broken_create_still_projects_its_raw_memory(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with client_for(world, world.ada) as client:
        raw = await client.post(
            "/api/memory/raw",
            json={
                "raw_content": "Close the pool before the loop.",
                "title": "Close the pool",
                "memory_scope": "project",
                "scope_key": world.shared,
                "project_id": world.shared,
            },
        )
    assert raw.status_code == 200, raw.text
    remembered = {
        "metadata": {
            "project_id": world.shared,
            "memory_scope": "project",
            "scope_key": world.shared,
            "capture_mode": "remember",
            "raw_memory_id": raw.json()["id"],
        }
    }
    key = uuid4().hex
    write_edges = RelationshipManager.create_direct_bulk
    lost = AsyncMock(side_effect=ConnectionClosedError(None, None))
    monkeypatch.setattr(RelationshipManager, "create_direct_bulk", lost)

    broken = await _create(world, world.ada, key, **remembered)
    monkeypatch.setattr(RelationshipManager, "create_direct_bulk", write_edges)
    retried = await _create(world, world.ada, key, **remembered)

    assert broken.status_code == 500, broken.text
    assert retried.status_code == 201, retried.text
    assert retried.json()["metadata"]["raw_memory_id"] == raw.json()["id"]
    assert [row.id for row in await _patterns(world)] == [retried.json()["id"]]


async def test_a_refused_create_is_still_a_client_error(world: SimpleNamespace) -> None:
    epic = {"entity_type": "epic", "metadata": {"project_id": world.shared}}
    first = await _create(world, world.ada, **epic)
    taken = await _create(world, world.grace, **epic)
    homeless = await _create(world, world.ada, entity_type="task")

    assert first.status_code == 201, first.text
    assert taken.status_code == 409, taken.text
    assert taken.json()["detail"]["error"] == "constraint_violation"
    assert homeless.status_code == 400, homeless.text


@pytest.mark.parametrize("names", [[3], [None], 3], ids=["number", "null", "not-a-list"])
@pytest.mark.parametrize("field", ["technologies", "depends_on"])
async def test_names_that_are_not_text_are_a_client_error(
    world: SimpleNamespace, field: str, names: object
) -> None:
    refused = await _create(
        world,
        world.ada,
        entity_type="task",
        metadata={"project_id": world.shared, field: names},
    )

    assert refused.status_code == 400, refused.text
    assert refused.json()["detail"] == f"{field} must be a list of strings"


@pytest.mark.parametrize("org", ["embedded"], indirect=True)
async def test_text_the_embedded_engine_cannot_return_is_a_client_error(
    world: SimpleNamespace,
) -> None:
    for routes in (
        artifact_routes,
        context_routes,
        continuity_routes,
        experience_routes,
        ingestion_routes,
        rag_routes,
        synthesis_routes,
    ):
        world.app.include_router(routes.router, prefix="/api")
    await _task(world, "task_1")
    pattern = {"name": "Pool", "entity_type": "pattern", "skip_conflicts": True}
    writes = {
        "/entities?sync=true": pattern | {"content": "a\x00"},
        "/entities/bulk": {"entities": [pattern | {"content": "a\x00"}]},
        "PATCH /entities/task_1?sync=true": {"content": "a\x00"},
        "/tasks": {"title": "a\x00", "project_id": world.shared},
        "PATCH /tasks/task_1?sync=true": {"title": "a\x00"},
        "/tasks/task_1/notes": {"content": "a\x00"},
        "/tasks/task_1/complete": {"learnings": "a\x00"},
        "/memory/raw": {"title": "Pool", "raw_content": "a\x00"},
        "/memory/raw ": {"title": "Pool", "raw_content": "a", "metadata": {"a\x00": 1}},
        "/memory/inspect/raw_1/corrections": {"action": "correct", "reason": "a\x00"},
        "/memory/experience": {"content": "a\x00"},
        "/context/reflect": {"content": "a\x00", "persist": True},
        "/synthesis/draft": {"goal": "a\x00", "remember": True},
        "PATCH /epics/epic_1": {"title": "a\x00"},
        "/net/messages": {"channel": "general", "body": "a\x00"},
        "/artifacts": {"title": "Pool", "content": "a\x00"},
        "/continuity/reasons": {"reason": "a\x00"},
        "/ingestion/imports": {"source_uri": "a\x00"},
        "PATCH /rag/pages/page_1": {"content": "a\x00"},
        "/ingestion/documents": {"kind": "text", "text": "a\x00", "target_scope_key": "pool"},
    }

    answers, viewed = {}, {}
    async with client_for(world, world.ada) as client, client_for(world, world.vic) as viewer:
        for route, body in writes.items():
            method, _, url = route.strip().rpartition(" ")
            answers[route] = await client.request(method or "POST", f"/api{url}", json=body)
            viewed[route] = await viewer.request(method or "POST", f"/api{url}", json=body)
        spelled_out = await client.post(
            "/api/memory/raw", json={"title": "Pool", "raw_content": r"a \u0000 b"}
        )
        searched = await client.post("/api/memory/raw/recall", json={"query": "a\x00"})

    assert {route: answer.status_code for route, answer in answers.items()} == dict.fromkeys(
        writes, 400
    )
    assert all("NUL character" in answer.text for answer in answers.values())
    # A viewer hears that they may not write. Two routes that also answer
    # readers check who may store the result only once they run.
    assert {route for route, answer in viewed.items() if answer.status_code != 403} == {
        "/context/reflect",
        "/synthesis/draft",
    }
    # Nothing was saved that a later list could not read back.
    assert await _patterns(world) == []
    assert [task.name for task in await _stored(world, EntityType.TASK)] == ["task_1"]
    # The escape written out as text is not the character, and a search saves nothing.
    assert spelled_out.json()["raw_content"] == r"a \u0000 b"
    assert searched.status_code == 200, searched.text


@pytest.mark.parametrize(
    ("content_type", "body", "answer"),
    [
        ("text/plain", rb"not JSON \u0000", 422),
        ("application/json", rb"not JSON \u0000", 422),
        ("application/json", b"", 422),
        ("application/json", '{"title": "a\\u0000"}'.encode("utf-16"), 400),
        (
            "application/json",
            rb'{"title": "\u0000", "tags": ' + b"[" * 900 + b"]" * 900 + b"}",
            400,
        ),
    ],
    ids=["text", "not-json", "empty", "utf-16", "deep"],
)
async def test_a_body_is_read_before_it_is_searched_for_a_nul(
    world: SimpleNamespace, content_type: str, body: bytes, answer: int
) -> None:
    async with client_for(world, world.ada) as client:
        created = await client.post(
            "/api/tasks", content=body, headers={"Content-Type": content_type}
        )
        # A route that reads no body has nothing to say about one.
        deleted = await client.request("DELETE", "/api/entities/nothing_here", content=b"\\u0000")

    embedded = settings.resolved_surreal_url == "memory://"
    assert created.status_code == (answer if embedded else 422), created.text
    assert deleted.status_code == 404, deleted.text


@pytest.mark.parametrize("org", ["live"], indirect=True)
async def test_a_server_keeps_the_text_the_embedded_engine_refuses(world: SimpleNamespace) -> None:
    async with client_for(world, world.ada) as client:
        saved = await client.post(
            "/api/memory/raw", json={"title": "Pool", "raw_content": "a\x00b"}
        )
    created = await _create(world, world.ada, content="a\x00b")

    assert saved.json()["raw_content"] == "a\x00b"
    assert created.status_code == 201, created.text
    assert [row.content for row in await _patterns(world)] == ["a\x00b"]


async def test_a_lost_connection_is_not_a_missing_epic_or_a_taken_name(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(EntityManager, "get", AsyncMock(side_effect=ValueError("bad frame")))
    async with client_for(world, world.ada) as client:
        epic = await client.post("/api/epics/epic_1/start")
        monkeypatch.setattr(
            graph_write_authority, "_read_rows", AsyncMock(side_effect=ValueError("bad frame"))
        )
        row = {"name": "A", "content": "A", "entity_type": "pattern", "skip_conflicts": True}
        # The app under test has no handler for it; the server answers 500.
        with pytest.raises(ValueError, match="bad frame"):
            await client.post("/api/entities/bulk", json={"entities": [row]})

    assert epic.status_code == 500, epic.text


async def test_a_remember_that_breaks_off_runs_again_under_its_key(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = McpContext(org_id=world.id, user_id=world.ada, scopes=["mcp"])
    answers = [
        AddResponse(
            success=False,
            id=None,
            message="The write did not finish",
            timestamp=None,
            failure="unfinished",
        ),
        AddResponse(success=True, id="decision_1", message="Added", timestamp=None),
    ]
    add = AsyncMock(side_effect=answers)
    monkeypatch.setattr(mcp_context, "require_context", AsyncMock(return_value=ctx))
    monkeypatch.setattr("sibyl_core.tools.core.add", add)
    remember = {
        "title": "Use receipts",
        "content": "Agent writes need durable proof.",
        "kind": "decision",
        "domain": None,
        "project": world.shared,
        "tags": None,
        "related_to": None,
        "active_task": False,
        "idempotency_key": uuid4().hex,
    }

    broken = await _remember_mcp_memory(**remember)
    finished = await _remember_mcp_memory(**remember)
    replayed = await _remember_mcp_memory(**remember)

    assert (broken["success"], broken["message"]) == (False, "The write did not finish")
    assert (finished["success"], finished["id"]) == (True, "decision_1")
    assert finished["raw_memory_id"] == broken["raw_memory_id"]
    assert replayed["id"] == "decision_1"
    assert replayed["mutation_receipt"]["replayed"] is True
    assert add.await_count == 2
    saved = await world.content.execute_query(
        "SELECT uuid FROM raw_captures WHERE organization_id = $org;", org=str(UUID(world.id))
    )
    assert len(saved) == 1


# Where a write can break off: at its row, or at what follows once it is saved.
BREAKS = {
    "row": (EntityManager, "create_direct", ConnectionClosedError(None, None)),
    "note": (EntityManager, "create_direct_if_absent", ConnectionClosedError(None, None)),
    "edges": (RelationshipManager, "create_direct_bulk", ConnectionClosedError(None, None)),
    "edge": (RelationshipManager, "create", ConnectionClosedError(None, None)),
    "receipt": (idempotency, "complete_idempotency_record", HTTPException(status_code=503)),
}


async def _broken_then_retried(
    world: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    broken_at: str,
    method: str,
    url: str,
    body: dict[str, object],
) -> list[httpx.Response]:
    """One keyed request sent three times; the first breaks off at ``broken_at``."""
    owner, name, failure = BREAKS[broken_at]
    key = {"Idempotency-Key": uuid4().hex}
    async with client_for(world, world.ada) as client:
        with monkeypatch.context() as broken:
            broken.setattr(owner, name, AsyncMock(side_effect=failure))
            answers = [await client.request(method, url, json=body, headers=key)]
        answers += [await client.request(method, url, json=body, headers=key) for _ in range(2)]
    assert answers[0].status_code >= 500, answers[0].text
    assert answers[2].json()["mutation_receipt"]["replayed"] is True
    return answers


async def _stored(world: SimpleNamespace, kind: EntityType) -> list[Entity]:
    runtime = await get_entity_graph_runtime(world.id)
    return await runtime.entity_manager.list_by_type(kind, limit=50)


async def _targets(world: SimpleNamespace, entity_id: str) -> set[str]:
    runtime = await get_entity_graph_runtime(world.id)
    return {edge.target_id for edge in await runtime.relationship_manager.get_for_entity(entity_id)}


async def _task(world: SimpleNamespace, task_id: str, **metadata: object) -> Entity:
    """A task in the shared project, as a new task would be stored."""
    runtime = await get_entity_graph_runtime(world.id)
    await runtime.entity_manager.create_direct(
        Entity(
            id=task_id,
            entity_type=EntityType.TASK,
            name=task_id,
            metadata={"project_id": world.shared, "status": "todo", **metadata},
        ),
        generate_embedding=False,
    )
    return await runtime.entity_manager.get(task_id)


def _private_to(user: str) -> dict[str, object]:
    return {"memory_scope": "private", "principal_id": user}


@pytest.mark.parametrize("broken_at", ["row", "edges", "receipt"])
async def test_a_task_that_breaks_off_is_finished_by_its_retry(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, broken_at: str
) -> None:
    body = {"title": "Retry the payment", "project_id": world.shared}
    _, retried, replayed = await _broken_then_retried(
        world, monkeypatch, broken_at, "POST", "/api/tasks", body
    )

    assert retried.status_code == 200, retried.text
    assert [task.id for task in await _stored(world, EntityType.TASK)] == [
        retried.json()["task_id"]
    ]
    assert replayed.json()["task_id"] == retried.json()["task_id"]
    assert world.shared in await _targets(world, retried.json()["task_id"])


async def test_a_task_refused_for_its_epic_is_saved_once_the_epic_exists(
    world: SimpleNamespace,
) -> None:
    body = {"title": "Retry the payment", "project_id": world.shared, "epic_id": "epic_later"}
    key = {"Idempotency-Key": uuid4().hex}
    async with client_for(world, world.ada) as client:
        refused = await client.post("/api/tasks", json=body, headers=key)
        runtime = await get_entity_graph_runtime(world.id)
        await runtime.entity_manager.create_direct(
            Entity(
                id="epic_later",
                entity_type=EntityType.EPIC,
                name="Payments",
                metadata={"project_id": world.shared},
            ),
            generate_embedding=False,
        )
        saved = await client.post("/api/tasks", json=body, headers=key)

    assert refused.status_code == 404, refused.text
    assert saved.status_code == 200, saved.text
    assert "epic_later" in await _targets(world, saved.json()["task_id"])


async def test_a_task_deleted_before_its_retry_is_saved_again(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"title": "Retry the payment", "project_id": world.shared}
    key = {"Idempotency-Key": uuid4().hex}
    async with client_for(world, world.ada) as client:
        with monkeypatch.context() as broken:
            owner, name, failure = BREAKS["edges"]
            broken.setattr(owner, name, AsyncMock(side_effect=failure))
            await client.post("/api/tasks", json=body, headers=key)
        [task] = await _stored(world, EntityType.TASK)
        await (await get_entity_graph_runtime(world.id)).entity_manager.delete(task.id)
        saved = await client.post("/api/tasks", json=body, headers=key)

    assert saved.status_code == 200, saved.text
    assert [row.id for row in await _stored(world, EntityType.TASK)] == [task.id]


async def test_a_retry_leaves_a_task_that_was_changed_in_the_meantime(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"title": "Retry the payment", "project_id": world.shared}
    key = {"Idempotency-Key": uuid4().hex}
    async with client_for(world, world.ada) as client:
        with monkeypatch.context() as broken:
            owner, name, failure = BREAKS["edges"]
            broken.setattr(owner, name, AsyncMock(side_effect=failure))
            await client.post("/api/tasks", json=body, headers=key)
        [task] = await _stored(world, EntityType.TASK)
        renamed = await client.patch(
            f"/api/tasks/{task.id}", params={"sync": "true"}, json={"title": "Refund the payment"}
        )
        retried = await client.post("/api/tasks", json=body, headers=key)

    assert renamed.status_code == retried.status_code == 200, retried.text
    [task] = await _stored(world, EntityType.TASK)
    assert (task.name, task.revision) == ("Refund the payment", retried.json()["data"]["revision"])


@pytest.mark.parametrize("broken_at", ["note", "edge", "receipt"])
async def test_a_task_note_that_breaks_off_is_finished_by_its_retry(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, broken_at: str
) -> None:
    task_id = (await _task(world, "task_1", **_private_to(world.ada))).id
    _, retried, replayed = await _broken_then_retried(
        world,
        monkeypatch,
        broken_at,
        "POST",
        f"/api/tasks/{task_id}/notes",
        {"content": "The queue was full."},
    )

    assert retried.status_code == 200, retried.text
    [note] = await _stored(world, EntityType.NOTE)
    assert note.id == retried.json()["id"] == replayed.json()["id"]
    assert note.created_at.isoformat() == retried.json()["created_at"]
    assert _private_to(world.ada).items() <= note.metadata.items()
    assert task_id in await _targets(world, note.id)


@pytest.mark.parametrize("broken_at", ["edges", "receipt"])
async def test_a_guarded_task_update_that_breaks_off_is_finished_by_its_retry(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, broken_at: str
) -> None:
    task = await _task(world, "task_1")
    await _task(world, "task_2")
    body = {
        "priority": "high",
        "add_depends_on": ["task_2"],
        "expected_revision": task.revision,
    }
    _, retried, _ = await _broken_then_retried(
        world, monkeypatch, broken_at, "PATCH", f"/api/tasks/{task.id}", body
    )

    assert retried.status_code == 200, retried.text
    assert "task_2" in await _targets(world, task.id)
    runtime = await get_entity_graph_runtime(world.id)
    stored = await runtime.entity_manager.get(task.id)
    assert stored.metadata["priority"] == "high"
    assert stored.revision == task.revision + 1 == retried.json()["data"]["revision"]


async def test_a_guarded_completion_that_breaks_off_still_captures_its_learnings(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = await _task(world, "task_1")
    episode = AsyncMock(side_effect=[ConnectionError("queue is down"), "job_1"])
    monkeypatch.setattr("sibyl.jobs.queue.enqueue_create_learning_episode", episode)
    monkeypatch.setattr("sibyl.jobs.queue.enqueue_create_learning_procedure", AsyncMock())
    body = {"learnings": "The queue was full.", "expected_revision": task.revision}
    key = {"Idempotency-Key": uuid4().hex}

    async with client_for(world, world.ada) as client:
        url = f"/api/tasks/{task.id}/complete"
        broken = await client.post(url, json=body, headers=key)
        retried = await client.post(url, json=body, headers=key)

    assert broken.status_code == 500, broken.text
    assert retried.status_code == 200, retried.text
    assert retried.json()["data"]["status"] == "done"
    first, second = [call.args[0] for call in episode.await_args_list]
    # The claim's store drops nulls.
    assert second == {name: value for name, value in first.items() if value is not None}
    assert second["learnings"] == "The queue was full."


async def test_a_retry_with_a_stale_revision_is_still_refused(world: SimpleNamespace) -> None:
    task = await _task(world, "task_1")
    key = {"Idempotency-Key": uuid4().hex}
    body = {"priority": "high", "expected_revision": task.revision + 1}
    async with client_for(world, world.ada) as client:
        for _ in range(2):
            refused = await client.patch(f"/api/tasks/{task.id}", json=body, headers=key)
            assert refused.status_code == 409, refused.text
            assert refused.json()["detail"]["error"] == "revision_conflict"


async def test_a_saved_update_goes_on_when_its_claim_cannot_be_noted(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = await _task(world, "task_1")
    await _task(world, "task_2")
    monkeypatch.setattr(
        idempotency, "record_idempotent_progress", AsyncMock(side_effect=ConnectionError("down"))
    )
    async with client_for(world, world.ada) as client:
        saved = await client.patch(
            f"/api/tasks/{task.id}",
            json={"add_depends_on": ["task_2"], "expected_revision": task.revision},
            headers={"Idempotency-Key": uuid4().hex},
        )

    assert saved.status_code == 200, saved.text
    assert "task_2" in await _targets(world, task.id)


def _first_fails(
    failure: Exception, then: Callable[..., Awaitable[object]]
) -> Callable[..., Awaitable[object]]:
    """``then``, except that the first call raises ``failure``."""
    failures = [failure]

    async def call(*args: object, **kwargs: object) -> object:
        if failures:
            raise failures.pop()
        return await then(*args, **kwargs)

    return call


async def _managed(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, action: str, **data: object
) -> list[dict[str, object]]:
    """The answers to one keyed ``manage`` call on ``task_1``, sent three times."""
    ctx = McpContext(org_id=world.id, user_id=world.ada, scopes=["mcp"])
    monkeypatch.setattr(mcp_context, "require_context", AsyncMock(return_value=ctx))
    keyed = {"idempotency_key": uuid4().hex, **data}
    return [
        await _manage_mcp_action(action=action, entity_id="task_1", data=keyed) for _ in range(3)
    ]


async def test_a_refusal_that_passes_is_not_what_a_retried_manage_call_gets(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _task(world, "task_1")
    monkeypatch.setattr(
        work_item_workflow,
        "transition_work_item",
        _first_fails(
            LockAcquisitionError("task_1", world.id), work_item_workflow.transition_work_item
        ),
    )

    locked, started, replayed = await _managed(world, monkeypatch, "start_task")

    assert locked["success"] is False
    assert "locked by another writer" in str(locked["message"])
    assert (started["success"], started["message"]) == (True, "Task started")
    assert replayed["data"]["mutation_receipt"]["replayed"] is True


@pytest.mark.parametrize(
    ("owner", "write"),
    [(EntityManager, "create_direct_if_absent"), (RelationshipManager, "create")],
    ids=["row", "edge"],
)
async def test_a_managed_note_that_breaks_off_is_finished_by_its_retry(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, owner: type, write: str
) -> None:
    await _task(world, "task_1", **_private_to(world.ada))
    monkeypatch.setattr(
        owner, write, _first_fails(ConnectionClosedError(None, None), getattr(owner, write))
    )

    broken, added, replayed = await _managed(
        world, monkeypatch, "add_note", content="The queue was full."
    )

    assert broken["success"] is False
    assert added["success"] is True
    [note] = await _stored(world, EntityType.NOTE)
    assert note.id == added["entity_id"] == replayed["entity_id"]
    assert _private_to(world.ada).items() <= note.metadata.items()
    assert "task_1" in await _targets(world, note.id)


async def test_a_guarded_managed_completion_that_breaks_off_captures_its_learnings(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = await _task(world, "task_1")
    captured = AsyncMock(return_value="job_1")
    monkeypatch.setattr(
        "sibyl.jobs.queue.enqueue_create_learning_episode",
        _first_fails(ConnectionError("queue is down"), captured),
    )
    monkeypatch.setattr("sibyl.jobs.queue.enqueue_create_learning_procedure", captured)
    keyed = {
        "learnings": "The queue was full.",
        "expected_revision": task.revision,
        "idempotency_key": uuid4().hex,
    }

    with pytest.raises(ConnectionError):
        await _managed(world, monkeypatch, "complete_task", **keyed)
    finished = (await _managed(world, monkeypatch, "complete_task", **keyed))[0]

    assert (finished["success"], finished["data"]["status"]) == (True, "done")
    assert finished["data"]["revision"] == task.revision + 1
    # The episode and the procedure, once each.
    assert captured.await_count == 2
