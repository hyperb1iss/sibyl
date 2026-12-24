"""A key bound to projects reaches those projects and no others, over REST.

The key belongs to the organization's owner, who can reach every project, so
nothing but the key's binding stands between it and the other project. Real
routers run against the embedded engine with real keys.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, Request

from sibyl.api.routes import context, entities, epics, metrics, search, synthesis, tasks
from sibyl.auth.dependencies import _api_key_claims
from sibyl.persistence.surreal import content as surreal_content, organization_runtime
from sibyl.persistence.surreal.auth import SurrealAuthContextResolver
from sibyl.persistence.surreal.auth_runtime import _common as auth_common
from sibyl.persistence.surreal.auth_runtime.api_keys import (
    authenticate_api_key,
    create_api_key_for_user,
)
from sibyl_core.backends.surreal import SurrealAuthClient, SurrealContentClient
from sibyl_core.backends.surreal.auth_schema import bootstrap_auth_schema
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema
from sibyl_core.config import settings
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.services import content_client, graph_client
from sibyl_core.services.graph import SurrealGraphClient, get_surreal_graph_runtime

BOUND, OUTSIDE = "project_a1b2c3d4e5f6", "project_f6e5d4c3b2a1"
OWNER = UUID("00000000-0000-0000-0000-00000000b055")


def _row(kind: EntityType, project: str | None) -> str:
    return f"{kind.value}_{(project or 'nowhere')[-12:]}"


@pytest.fixture
async def org(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SimpleNamespace]:
    org_id = str(uuid4())
    namespace = f"key_routes_{uuid4().hex}"
    auth = SurrealAuthClient(url="memory://", namespace=namespace)
    content = SurrealContentClient(url="memory://", namespace=namespace)
    graph = SurrealGraphClient(group_id=org_id, url="memory://", namespace_prefix=f"{namespace}_")
    monkeypatch.setattr(settings, "surreal_url", "memory://")
    await bootstrap_auth_schema(auth)
    await bootstrap_content_schema(content)

    @asynccontextmanager
    async def auth_scope() -> AsyncIterator[SurrealAuthClient]:
        yield auth

    async def content_scope() -> SurrealContentClient:
        return content

    monkeypatch.setattr(auth_common, "surreal_auth_client_scope", auth_scope)
    monkeypatch.setattr(organization_runtime, "surreal_auth_client_scope", auth_scope)
    monkeypatch.setattr(content_client, "get_shared_surreal_content_client", content_scope)
    monkeypatch.setattr(surreal_content, "get_shared_surreal_content_client", content_scope)
    monkeypatch.setattr(graph_client, "_new_graph_client", lambda _group: graph)

    await _seed_auth(auth, org_id)
    await _seed_graph(org_id)
    resolver = SurrealAuthContextResolver.from_client(auth)
    app = FastAPI()

    @app.middleware("http")
    async def identity(request: Request, call_next: Callable[[Request], Any]) -> Any:
        key = await authenticate_api_key(request.headers["Authorization"].removeprefix("Bearer "))
        assert key is not None
        claims = _api_key_claims(key, scopes=list(key.scopes))
        request.state.auth_context = await resolver.resolve(claims)
        return await call_next(request)

    for module in (tasks, epics, entities, search, context, metrics, synthesis):
        app.include_router(module.router)
    try:
        yield SimpleNamespace(id=org_id, app=app)
    finally:
        graph_client._clients.pop(org_id, None)
        graph_client.mark_graph_schema_dirty(org_id)
        await graph.close()
        await content.close()
        await auth.close()


async def _seed_auth(auth: SurrealAuthClient, org_id: str) -> None:
    records: dict[str, list[dict[str, object]]] = {
        "users": [{"uuid": str(OWNER), "email": "owner@example.test", "name": "Owner"}],
        "organizations": [{"uuid": org_id, "name": "Acme", "slug": "acme"}],
        "organization_members": [
            {
                "uuid": str(uuid4()),
                "organization_id": org_id,
                "user_id": str(OWNER),
                "role": "owner",
            }
        ],
        "projects": [
            {
                "uuid": str(uuid4()),
                "organization_id": org_id,
                "name": graph_id,
                "slug": graph_id,
                "graph_project_id": graph_id,
                "visibility": "private",
            }
            for graph_id in (BOUND, OUTSIDE)
        ],
    }
    for table, rows in records.items():
        for record in rows:
            await auth.execute_query(f"CREATE {table} CONTENT $record;", record=record)


async def _seed_graph(org_id: str) -> None:
    manager = (await get_surreal_graph_runtime(org_id)).entity_manager
    for project in (BOUND, OUTSIDE):
        await manager.create_direct(
            Entity(id=project, entity_type=EntityType.PROJECT, name=project, content=project)
        )
    for project in (BOUND, OUTSIDE, None):
        for kind in (EntityType.TASK, EntityType.EPIC, EntityType.PATTERN):
            await manager.create_direct(
                Entity(
                    id=_row(kind, project),
                    entity_type=kind,
                    name=f"{kind.value} in {project}",
                    content="telescope",
                    metadata={"project_id": project, "status": "todo"} if project else {},
                )
            )


@asynccontextmanager
async def _client(org: SimpleNamespace, *projects: str) -> AsyncIterator[httpx.AsyncClient]:
    _key, secret = await create_api_key_for_user(
        organization_id=UUID(org.id),
        user_id=OWNER,
        name="agent",
        live=False,
        scopes=["api:read", "api:write"],
        project_ids=list(projects) or None,
        expires_at=None,
        request=None,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=org.app),
        base_url="http://keys.test",
        headers={"Authorization": f"Bearer {secret}"},
        timeout=30,
    ) as client:
        yield client


type Sent = tuple[str, str, dict[str, Any]]

_REQUESTS: dict[str, Callable[[str], Sent]] = {
    "read a task": lambda p: ("GET", f"/entities/{_row(EntityType.TASK, p)}", {}),
    "read a memory": lambda p: ("GET", f"/entities/{_row(EntityType.PATTERN, p)}", {}),
    "read a project": lambda p: ("GET", f"/entities/{p}", {}),
    "list one project": lambda p: ("GET", "/entities", {"params": {"project_ids": p}}),
    "update a memory": lambda p: (
        "PATCH",
        f"/entities/{_row(EntityType.PATTERN, p)}",
        {"json": {"name": "renamed"}},
    ),
    "delete a memory": lambda p: ("DELETE", f"/entities/{_row(EntityType.PATTERN, p)}", {}),
    "ask to delete": lambda p: (
        "GET",
        f"/entities/{_row(EntityType.PATTERN, p)}/deletable",
        {"params": {"expected_revision": 1}},
    ),
    "create a memory": lambda p: (
        "POST",
        "/entities",
        {
            "params": {"sync": "true"},
            "json": {
                "name": "new",
                "content": "new",
                "entity_type": "pattern",
                "metadata": {"project_id": p},
            },
        },
    ),
    "create in bulk": lambda p: (
        "POST",
        "/entities/bulk",
        {
            "json": {
                "entities": [
                    {
                        "name": "bulk",
                        "content": "bulk",
                        "entity_type": "pattern",
                        "metadata": {"project_id": p},
                        "skip_conflicts": True,
                    }
                ]
            }
        },
    ),
    "link a task": lambda p: (
        "POST",
        f"/entities/{_row(EntityType.TASK, p)}/links",
        {"json": {"expected_revision": 1, "related_to": [_row(EntityType.PATTERN, p)]}},
    ),
    "create a task": lambda p: ("POST", "/tasks", {"json": {"title": "new", "project_id": p}}),
    "start a task": lambda p: ("POST", f"/tasks/{_row(EntityType.TASK, p)}/start", {}),
    "update a task": lambda p: (
        "PATCH",
        f"/tasks/{_row(EntityType.TASK, p)}",
        {"params": {"sync": "true"}, "json": {"title": "renamed"}},
    ),
    "read task notes": lambda p: ("GET", f"/tasks/{_row(EntityType.TASK, p)}/notes", {}),
    "start an epic": lambda p: ("POST", f"/epics/{_row(EntityType.EPIC, p)}/start", {}),
    "update an epic": lambda p: (
        "PATCH",
        f"/epics/{_row(EntityType.EPIC, p)}",
        {"json": {"title": "renamed"}},
    ),
    "compile context": lambda p: (
        "POST",
        "/context/pack",
        {"json": {"goal": "telescope", "project": p, "record_exposure": False}},
    ),
    "list tasks": lambda p: (
        "POST",
        "/search/explore",
        {"json": {"mode": "list", "types": ["task"], "project": p}},
    ),
    "read metrics": lambda p: ("GET", f"/metrics/projects/{p}", {}),
    "plan a synthesis": lambda p: (
        "POST",
        "/synthesis/plan",
        {"json": {"goal": "telescope", "project": p}},
    ),
}


async def _rows(org: SimpleNamespace) -> dict[str, object]:
    manager = (await get_surreal_graph_runtime(org.id)).entity_manager
    rows: dict[str, object] = {}
    for kind in (EntityType.PROJECT, EntityType.TASK, EntityType.EPIC, EntityType.PATTERN):
        for entity in await manager.list_by_type(kind, limit=100):
            rows[entity.id] = (entity.name, entity.revision, entity.metadata.get("status"))
    return rows


@pytest.mark.asyncio
@pytest.mark.parametrize("sent", _REQUESTS.values(), ids=_REQUESTS.keys())
async def test_a_bound_key_reaches_its_project_and_not_another(
    org: SimpleNamespace, sent: Callable[[str], Sent]
) -> None:
    before = await _rows(org)
    async with _client(org, BOUND) as client:
        method, url, kwargs = sent(OUTSIDE)
        refused = await client.request(method, url, **kwargs)
        assert refused.status_code == 403, refused.text
        assert await _rows(org) == before

        method, url, kwargs = sent(BOUND)
        allowed = await client.request(method, url, **kwargs)
        assert allowed.is_success, allowed.text

    # The same request from the same person, so only the binding refused it.
    async with _client(org) as client:
        method, url, kwargs = sent(OUTSIDE)
        unbound = await client.request(method, url, **kwargs)
        assert unbound.is_success, unbound.text


@pytest.mark.asyncio
async def test_lists_leave_out_rows_of_projects_the_key_does_not_reach(
    org: SimpleNamespace,
) -> None:
    async with _client(org, BOUND) as client:
        listed = await client.get("/entities", params={"page_size": 200})
        explored = await client.post(
            "/search/explore", json={"mode": "list", "types": ["task", "epic", "project"]}
        )
        summaries = await client.get("/metrics/projects-summary")
    assert BOUND in {row["id"] for row in listed.json()["entities"]}
    assert BOUND in {row["id"] for row in explored.json()["entities"]}
    for response in (listed, explored, summaries):
        assert response.is_success, response.text
        assert OUTSIDE[-12:] not in response.text


@pytest.mark.asyncio
async def test_a_bound_key_reads_but_does_not_change_work_that_has_no_project(
    org: SimpleNamespace,
) -> None:
    note = f"/entities/{_row(EntityType.PATTERN, None)}"
    async with _client(org, BOUND) as client:
        assert (await client.get(note)).is_success
        assert (await client.patch(note, json={"name": "renamed"})).status_code == 403
        assert (await client.delete(note)).status_code == 403
    async with _client(org) as client:
        assert (await client.patch(note, json={"name": "renamed"})).is_success
