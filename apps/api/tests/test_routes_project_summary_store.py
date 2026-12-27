"""Whose tasks and epics a project's page names, on the real stores.

Runs on the embedded engine and, with SIBYL_LIVE_SURREAL_TESTS=1, on a live
server.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import count
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from sibyl.api.routes import session as session_routes
from sibyl.api.routes.context import _resolve_reflection_links
from sibyl.mcp_tools.context import McpContext
from sibyl.mcp_tools.policy import resolve_capture_links
from sibyl.persistence.surreal.auth_runtime.api_keys import create_api_key_for_user
from sibyl_core.auth.memory_policy import memory_scope_policy_key
from sibyl_core.models.entities import Entity, EntityType
from tests.test_routes_net import (
    client_for,
    live_namespace as live_namespace,  # noqa: PLC0414
    org as org,  # noqa: PLC0414
    token_for,
)
from tests.test_routes_task_notes_store import store, world as world  # noqa: PLC0414

READERS = ["ada", "grace", "admin", "limited key"]
# What each reader may open, by the audience in a row's title.
READABLE = {
    "ada": {"everyone", "ada", "team"},
    "grace": {"everyone", "grace", "delegation"},
    "admin": {"everyone", "team"},
    "limited key": {"everyone"},
}
MINUTES = count()


async def create(world: SimpleNamespace, table: str, **record: Any) -> str:
    record = {"uuid": str(uuid4()), **record}
    await world.auth.execute_query(f"CREATE {table} CONTENT $record;", record=record)
    return record["uuid"]


@pytest.fixture
async def page(world: SimpleNamespace) -> SimpleNamespace:
    """The shared project, which Ada, Grace and an administrator may open.

    Ada is in a team, which an administrator reads too. A delegation is for
    Grace, and Ada's limited key reads the project's memory and none of hers.
    """
    world.app.include_router(session_routes.router, prefix="/api")
    admin = await create(world, "users", email=f"admin+{world.id[:8]}@example.test", name="Admin")
    await create(
        world, "organization_members", organization_id=world.id, user_id=admin, role="admin"
    )
    team = await create(
        world, "teams", organization_id=world.id, name="Core", slug=f"core-{world.id[:8]}"
    )
    await create(world, "team_members", team_id=team, user_id=world.ada, role="member")
    delegation = str(uuid4())
    spaces = {
        scope: await create(
            world,
            "memory_spaces",
            organization_id=world.id,
            memory_scope=scope,
            scope_key=scope_key,
            created_by_user_id=world.ada,
        )
        for scope, scope_key in (("delegated", delegation), ("project", world.shared))
    }
    await create(
        world,
        "memory_space_members",
        organization_id=world.id,
        space_id=spaces["delegated"],
        principal_type="user",
        principal_id=world.grace,
        created_by_user_id=world.ada,
    )
    _, limited = await create_api_key_for_user(
        organization_id=UUID(world.id),
        user_id=UUID(world.ada),
        name="agent",
        live=False,
        scopes=["api:read"],
        memory_space_ids=[UUID(spaces["project"])],
        expires_at=None,
        request=None,
    )
    world.tokens = {
        "ada": token_for(world, world.ada),
        "grace": token_for(world, world.grace),
        "admin": token_for(world, admin),
        "limited key": limited,
    }
    world.audiences = {
        "everyone": {},
        "ada": {"memory_scope": "private", "principal_id": world.ada},
        "grace": {"memory_scope": "private", "principal_id": world.grace},
        "team": {"memory_scope": "team", "scope_key": team},
        "delegation": {"memory_scope": "delegated", "scope_key": delegation},
    }
    return world


async def add(page: SimpleNamespace, entity_type: EntityType, audience: str) -> None:
    """A critical task in progress, or an epic, titled for who may read it."""
    changed = datetime.now(UTC) + timedelta(minutes=next(MINUTES))
    await store(
        page,
        Entity(
            id=f"{entity_type.value}_{uuid4().hex[:12]}",
            entity_type=entity_type,
            name=f"for {audience}",
            created_by=page.grace if audience == "grace" else page.ada,
            created_at=changed,
            updated_at=changed,
            metadata={
                "project_id": page.shared,
                "status": "doing" if entity_type is EntityType.TASK else "in_progress",
                "priority": "critical",
                **page.audiences[audience],
            },
        ),
    )


async def answer(page: SimpleNamespace, reader: str, path: str, **params: Any) -> dict[str, Any]:
    async with client_for(page, page.ada, token=page.tokens[reader]) as client:
        response = await client.get(f"/api{path}", params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def summary(page: SimpleNamespace, reader: str) -> dict[str, Any]:
    """What the project's page answers, which has to be the same without neighbors."""
    full = await answer(page, reader, f"/entities/{page.shared}")
    short = await answer(page, reader, f"/entities/{page.shared}", related_limit=0)
    assert short["metadata"] == full["metadata"]
    return full["metadata"] | {"related": full["related"] or []}


def audiences(rows: list[dict[str, Any]]) -> list[str]:
    return sorted(row["name"].removeprefix("for ") for row in rows)


@pytest.mark.parametrize("reader", READERS)
async def test_a_project_names_only_what_its_reader_may_open(
    page: SimpleNamespace, reader: str
) -> None:
    for entity_type in (EntityType.TASK, EntityType.EPIC):
        for audience in page.audiences:
            await add(page, entity_type, audience)

    shown = await summary(page, reader)

    readable = sorted(READABLE[reader])
    named = {
        key: audiences(shown[key])
        for key in ("actionable_tasks", "critical_tasks", "epics", "related")
    }
    assert named == dict.fromkeys(named, readable)
    for entity_type in ("task", "epic"):
        listed = await answer(
            page, reader, "/entities", entity_type=entity_type, project_ids=page.shared
        )
        assert audiences(listed["entities"]) == readable
    # The numbers name nobody's work and are the same for every reader.
    assert (shown["total_tasks"], shown["status_counts"]) == (5, {"doing": 5})


@pytest.mark.parametrize(
    ("reader", "hidden"),
    [
        ("ada", "grace"),
        ("ada", "grace by key"),
        ("ada", "delegation"),
        ("grace", "team"),
        ("limited key", "ada"),
        ("limited key", "team"),
    ],
)
async def test_newer_entries_a_reader_may_not_open_leave_room_for_older_ones(
    page: SimpleNamespace, reader: str, hidden: str
) -> None:
    page.audiences["grace by key"] = {"memory_scope": "private", "scope_key": page.grace}
    for entity_type in (EntityType.TASK, EntityType.EPIC):
        for audience in ("everyone", *[hidden] * 5):
            await add(page, entity_type, audience)

    shown = await summary(page, reader)

    for key in ("actionable_tasks", "critical_tasks", "epics", "related"):
        assert audiences(shown[key]) == ["everyone"], key


@pytest.mark.parametrize("principal", [{}, {"principal_id": ""}], ids=["absent", "empty"])
async def test_a_private_entry_without_a_principal_belongs_to_its_scope_key(
    page: SimpleNamespace, principal: dict[str, str]
) -> None:
    page.audiences["owner by key"] = {
        "memory_scope": "private",
        "scope_key": page.grace,
        **principal,
    }
    for entity_type in (EntityType.TASK, EntityType.EPIC):
        for audience in ("everyone", "owner by key"):
            await add(page, entity_type, audience)

    for reader, readable in (("ada", ["everyone"]), ("grace", ["everyone", "owner by key"])):
        shown = await summary(page, reader)
        for key in ("actionable_tasks", "critical_tasks", "epics", "related"):
            assert audiences(shown[key]) == readable, (reader, key)
        listed = await answer(page, reader, "/entities", entity_type="task")
        assert audiences(listed["entities"]) == readable, reader


async def test_a_session_starts_with_the_tasks_its_key_may_open(page: SimpleNamespace) -> None:
    for audience in page.audiences:
        await add(page, EntityType.TASK, audience)

    for reader, readable in (
        ("ada", ["ada", "everyone", "team"]),
        ("limited key", ["everyone"]),
    ):
        bundle = await answer(page, reader, "/session/bundle", memory_limit=0)
        assert audiences(bundle["tasks"]) == readable, reader
        assert ("for ada" in str(bundle)) is ("ada" in readable)


@pytest.mark.parametrize("surface", ["rest", "mcp"])
async def test_a_reflection_links_the_active_task_only_when_there_is_one(
    page: SimpleNamespace, surface: str
) -> None:
    """A newer task that a key can't open must not make one of two look like the only one."""
    grants = {memory_scope_policy_key("project", page.shared)}
    lookup: dict[str, Any] = {
        "project": page.shared,
        "related_to": None,
        "task_ids": None,
        "active_task": True,
        "accessible_projects": {page.shared},
    }

    async def links() -> list[str]:
        if surface == "rest":
            found = await _resolve_reflection_links(
                org_id=page.id,
                principal_id=page.ada,
                allowed_memory_scope_keys=grants,
                **lookup,
            )
        else:
            caller = McpContext(
                org_id=page.id,
                user_id=page.ada,
                scopes=["mcp"],
                api_key_memory_scope_keys=sorted(grants),
            )
            found = await resolve_capture_links(ctx=caller, **lookup)
        return found or []

    await add(page, EntityType.TASK, "everyone")
    await add(page, EntityType.TASK, "ada")
    assert len(await links()) == 1

    await add(page, EntityType.TASK, "everyone")
    await add(page, EntityType.TASK, "ada")
    assert await links() == []
