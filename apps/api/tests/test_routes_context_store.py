"""Context, reflect and synthesis against the real stores.

Runs with real auth, content and graph stores on the embedded engine and, with
SIBYL_LIVE_SURREAL_TESTS=1, on a live server.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from sibyl.api.routes import (
    context as context_routes,
    entities as entity_routes,
    memory as memory_routes,
    memory_raw as raw_routes,
    synthesis as synthesis_routes,
)
from sibyl.persistence import content_runtime
from sibyl.persistence.graph_runtime import get_entity_graph_runtime
from sibyl_core.backends.surreal.records import normalize_records
from sibyl_core.models.entities import Entity, EntityType, Relationship, RelationshipType
from sibyl_core.observability import telemetry_registry
from sibyl_core.services import synthesis as synthesis_service
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    stored_captures,
)

NOTES = "We decided to keep SameSite=Lax. We learned that the callback drops the state."


@pytest.fixture
async def world(org: SimpleNamespace) -> SimpleNamespace:
    org.app.include_router(context_routes.router, prefix="/api")
    org.app.include_router(synthesis_routes.router, prefix="/api")
    runtime = await get_entity_graph_runtime(org.id)
    await runtime.entity_manager.create_direct(
        Entity(id=org.shared, entity_type=EntityType.PROJECT, name="Shared"),
        generate_embedding=False,
    )
    await runtime.entity_manager.create_direct(
        Entity(
            id="decision_cookie",
            entity_type=EntityType.DECISION,
            name="Keep SameSite=Lax on the session cookie",
            content="Keep SameSite=Lax on the session cookie, or the login redirect drops it.",
            metadata={"project_id": org.shared},
        ),
        generate_embedding=False,
    )
    return org


async def _saved_memories(world: SimpleNamespace) -> list[str]:
    rows = normalize_records(
        await world.content.execute_query(
            "SELECT uuid FROM raw_captures WHERE organization_id = $org ORDER BY uuid;",
            org=world.id,
        )
    )
    return [row["uuid"] for row in rows]


def _without_nulls(value: object) -> object:
    """The stored receipt leaves out null values inside free-form objects."""
    if isinstance(value, dict):
        return {key: _without_nulls(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_without_nulls(item) for item in value]
    return value


@pytest.mark.parametrize("person", ["owen", "ada"])
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/context/pack", {"goal": "session cookie"}),
        ("/api/context/reflect", {"content": NOTES}),
        ("/api/context/reflect", {"content": NOTES, "persist": True}),
        ("/api/synthesis/plan", {"goal": "session cookie"}),
        ("/api/synthesis/draft", {"goal": "session cookie"}),
        (
            "/api/synthesis/draft",
            {"goal": "session cookie", "remember": True, "memory_scope": "project"},
        ),
    ],
)
async def test_a_project_that_is_gone_is_not_an_empty_one(
    world: SimpleNamespace, person: str, path: str, body: dict[str, object]
) -> None:
    async with client_for(world, getattr(world, person)) as client:
        gone = await client.post(path, json=body | {"project": "project_deleted"})

    assert gone.status_code == 404, gone.text
    assert "project_deleted" in gone.text
    assert await _saved_memories(world) == []


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/context/reflect", {"content": NOTES, "persist": True}),
        ("/api/synthesis/draft", {"goal": "session cookie", "remember": True}),
        # An import asks not to run twice, and reads what is there instead.
        ("/api/memory/raw?replay_interrupted=false", {"title": "Cookie", "raw_content": NOTES}),
        (
            "/api/entities?replay_interrupted=false&sync=true",
            {"name": "Cookie", "content": NOTES, "entity_type": "decision"},
        ),
    ],
)
async def test_a_write_that_must_not_run_twice_asks_for_a_look_first(
    world: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    body: dict[str, object],
) -> None:
    """`sibyl` sends a 5xx again by itself, and parks this answer for a person."""
    world.app.include_router(memory_routes.router, prefix="/api")
    world.app.include_router(entity_routes.router, prefix="/api")
    monkeypatch.setattr(
        content_runtime,
        "complete_api_idempotency_record",
        AsyncMock(side_effect=ConnectionError("store went away")),
    )
    async with client_for(world, world.ada) as client:
        saved = await client.post(path, json=body, headers={"Idempotency-Key": "key-1"})

    assert saved.status_code == 409, saved.text
    assert saved.json()["detail"]["error"] == "idempotency_reconciliation_required"
    assert "Look for it" in saved.json()["detail"]["message"]


@pytest.mark.parametrize(
    ("module", "step"),
    [
        (raw_routes, "publish_raw_capture_changed"),
        (content_runtime, "complete_api_idempotency_record"),
    ],
)
async def test_an_interrupted_memory_is_there_once_after_a_retry(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, module: object, step: str
) -> None:
    """`sibyl` sends a 5xx again by itself, and the second run finds the first one's text."""
    world.app.include_router(memory_routes.router, prefix="/api")
    body = {"title": "Cookie", "raw_content": NOTES}
    headers = {"Idempotency-Key": "key-1"}
    async with client_for(world, world.ada) as client:
        with monkeypatch.context() as interrupted:
            interrupted.setattr(module, step, AsyncMock(side_effect=ConnectionError))
            first = await client.post("/api/memory/raw", json=body, headers=headers)
        assert first.status_code in {500, 503}, first.text
        # Somebody corrects it before the retry.
        await world.content.execute_query(
            "UPDATE raw_captures SET title = 'Session cookie' WHERE organization_id = $org;",
            org=world.id,
        )

        saved = await client.post("/api/memory/raw", json=body, headers=headers)
        again = await client.post("/api/memory/raw", json=body, headers=headers)

    assert saved.status_code == 200, saved.text
    assert await _saved_memories(world) == [saved.json()["id"]]
    assert saved.json()["title"] == "Session cookie"
    assert again.json()["id"] == saved.json()["id"]


async def test_a_retry_does_not_say_what_was_taken_back_since(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.app.include_router(memory_routes.router, prefix="/api")
    body = {"title": "Quasarwombat", "raw_content": "Quasarwombat drops packets."}
    headers = {"Idempotency-Key": "key-1"}
    async with client_for(world, world.ada) as client:
        with monkeypatch.context() as interrupted:
            away = AsyncMock(side_effect=ConnectionError)
            interrupted.setattr(content_runtime, "complete_api_idempotency_record", away)
            await client.post("/api/memory/raw", json=body, headers=headers)
        (memory,) = await _saved_memories(world)
        redacted = await client.post(
            f"/api/memory/inspect/{memory}/corrections", json={"action": "redact", "reason": "no"}
        )
        assert redacted.json()["applied"] is True

        saved = await client.post("/api/memory/raw", json=body, headers=headers)

    assert saved.status_code == 200, saved.text
    assert saved.json()["id"] == memory
    assert "uasarwombat" not in saved.text
    receipts = await world.content.execute_query(
        "SELECT VALUE response_body FROM api_idempotency_records WHERE organization_id = $org;",
        org=world.id,
    )
    assert memory in str(receipts)
    assert "uasarwombat" not in str(receipts)


@pytest.mark.parametrize("mode", ["quick", "remember"])
async def test_an_interrupted_capture_is_archived_once(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    """The entry goes by its title, and the capture beside it by the key.

    What somebody corrected before the retry stays corrected.
    """
    world.app.include_router(memory_routes.router, prefix="/api")
    world.app.include_router(entity_routes.router, prefix="/api")
    body = {
        "name": "Cookie",
        "content": NOTES,
        "entity_type": "decision",
        "metadata": {"capture_mode": mode, "project_id": world.shared},
    }
    headers = {"Idempotency-Key": "key-1"}
    async with client_for(world, world.ada) as client:
        with monkeypatch.context() as interrupted:
            away = AsyncMock(side_effect=ConnectionError)
            interrupted.setattr(content_runtime, "complete_api_idempotency_record", away)
            first = await client.post("/api/entities?sync=true", json=body, headers=headers)
        assert first.status_code == 503, first.text
        captures = await _saved_memories(world)
        assert len(captures) == 1
        corrected = await client.post(
            f"/api/memory/inspect/{captures[0]}/corrections",
            json={"action": "redact", "reason": "It names a customer."},
        )
        assert corrected.json()["applied"] is True, corrected.text
        before = await stored_captures(world)

        saved = await client.post("/api/entities?sync=true", json=body, headers=headers)

    assert saved.status_code == 201, saved.text
    assert await stored_captures(world) == before


async def test_a_refusal_is_not_counted_as_a_server_failure(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = telemetry_registry()
    registry.reset()
    async with client_for(world, world.ada) as client:
        refused = await client.post(
            "/api/context/pack", json={"goal": "session cookie", "project": "project_deleted"}
        )
        after_refusal = registry.snapshot()["summaries"]["memory"]
        monkeypatch.setattr(
            "sibyl_core.tools.context.compile_context",
            AsyncMock(side_effect=ConnectionError("store went away")),
        )
        failed = await client.post(
            "/api/context/pack", json={"goal": "session cookie", "project": world.shared}
        )
        after_failure = registry.snapshot()["summaries"]["memory"]

    assert (refused.status_code, failed.status_code) == (404, 500)
    assert (after_refusal["count"], after_refusal["errors"]) == (1, 0)
    assert (after_failure["count"], after_failure["errors"]) == (2, 1)


async def test_a_live_project_still_answers(world: SimpleNamespace) -> None:
    async with client_for(world, world.ada) as client:
        pack = await client.post(
            "/api/context/pack", json={"goal": "session cookie", "project": world.shared}
        )
        proposals = await client.post(
            "/api/context/reflect", json={"content": NOTES, "project": world.shared}
        )

    assert pack.status_code == 200, pack.text
    assert pack.json()["total_items"] == 1
    assert proposals.status_code == 200, proposals.text


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/context/reflect", {"content": NOTES, "persist": True, "persist_review": True}),
        ("/api/synthesis/draft", {"goal": "session cookie", "remember": True}),
    ],
)
async def test_a_retried_save_is_not_saved_twice(
    world: SimpleNamespace, path: str, body: dict[str, object]
) -> None:
    body = body | {"project": world.shared}
    headers = {"Idempotency-Key": "retry-1"}
    async with client_for(world, world.ada) as client:
        first = await client.post(path, json=body, headers=headers)
        saved = await _saved_memories(world)
        again = await client.post(path, json=body, headers=headers)
        other = await client.post(path, json=body | {"domain": "auth"}, headers=headers)

    assert first.status_code == 200, first.text
    assert saved
    assert again.status_code == 200, again.text
    assert _without_nulls(again.json()) == _without_nulls(first.json())
    assert other.status_code == 409, other.text
    assert await _saved_memories(world) == saved


@pytest.mark.parametrize(
    "asked",
    [
        {"goal": "Session cookie", "entity_ids": ["decision_cookie"]},
        {"goal": "Quasarwombat", "include_neighborhoods": False},
    ],
    ids=["neighbors", "search"],
)
async def test_a_plan_finds_what_only_its_reader_can_read(
    world: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, asked: dict[str, Any]
) -> None:
    """The plan reads as the person who asks for it, and not as nobody."""
    runtime = await get_entity_graph_runtime(world.id)
    for name, writer, metadata in [
        ("mine", world.ada, {}),
        ("private", world.ada, {"memory_scope": "private", "principal_id": world.ada}),
        ("crawled", None, {"memory_scope": "organization"}),
        ("somebody_elses", world.owen, {}),
    ]:
        await runtime.entity_manager.create_direct(
            Entity(
                id=f"decision_{name}",
                entity_type=EntityType.DECISION,
                name=f"Quasarwombat {name}",
                content="Quasarwombat drops packets.",
                created_by=writer,
                metadata=metadata,
            ),
            generate_embedding=False,
        )
        await runtime.relationship_manager.create(
            Relationship(
                id=f"rel_{name}",
                source_id="decision_cookie",
                target_id=f"decision_{name}",
                relationship_type=RelationshipType.RELATED_TO,
            )
        )
    found: set[str] = set()
    plan_synthesis = synthesis_service.plan_synthesis

    async def watched(*args: Any, **kwargs: Any) -> Any:
        run = await plan_synthesis(*args, **kwargs)
        found.update(source.id for pack in run.source_packs for source in pack.sources)
        return run

    monkeypatch.setattr(synthesis_service, "plan_synthesis", watched)
    async with client_for(world, world.ada) as client:
        planned = await client.post("/api/synthesis/plan", json=asked)

    assert planned.status_code == 200, planned.text
    assert found - {"decision_cookie"} == {"decision_mine", "decision_private", "decision_crawled"}
