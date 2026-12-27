"""Who reaches a project's rows over REST: people, and keys bound to projects.

Real routers run against the embedded engine, with persisted members and
grants and real API keys. The bound key belongs to the organization's owner,
who can reach every project, so nothing but the key's binding stands between it
and the other project.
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

from sibyl.api.routes import (
    context,
    entities,
    epics,
    metrics,
    project_members,
    project_settings,
    search,
    synthesis,
    tasks,
)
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
OPEN_TO_ALL = "project_0123456789ab"
OWNER = UUID("00000000-0000-0000-0000-00000000b055")
INSIDER = UUID("00000000-0000-0000-0000-0000000015de")
TEAMMATE = UUID("00000000-0000-0000-0000-000000007ea3")
OUTSIDER = UUID("00000000-0000-0000-0000-000000000005")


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

    for module in (
        tasks,
        epics,
        entities,
        search,
        context,
        metrics,
        synthesis,
        project_members,
        project_settings,
    ):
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
    project_records = {name: str(uuid4()) for name in (BOUND, OUTSIDE, OPEN_TO_ALL)}
    team_id = str(uuid4())
    people = {OWNER: "owner", INSIDER: "insider", TEAMMATE: "teammate", OUTSIDER: "outsider"}
    records: dict[str, list[dict[str, object]]] = {
        "users": [
            {"uuid": str(user), "email": f"{name}@example.test", "name": name}
            for user, name in people.items()
        ],
        "organizations": [{"uuid": org_id, "name": "Acme", "slug": "acme"}],
        "organization_members": [
            {
                "organization_id": org_id,
                "user_id": str(user),
                "role": "owner" if user == OWNER else "member",
            }
            for user in people
        ],
        "projects": [
            {
                "uuid": record_id,
                "organization_id": org_id,
                "name": graph_id,
                "slug": graph_id,
                "graph_project_id": graph_id,
                "owner_user_id": str(OWNER),
                "visibility": "org" if graph_id == OPEN_TO_ALL else "private",
            }
            for graph_id, record_id in project_records.items()
        ],
        "project_members": [
            {
                "organization_id": org_id,
                "project_id": project_records[OUTSIDE],
                "user_id": str(INSIDER),
                "role": "project_contributor",
            }
        ],
        "teams": [{"uuid": team_id, "organization_id": org_id, "name": "Ops", "slug": "ops"}],
        "team_members": [{"team_id": team_id, "user_id": str(TEAMMATE), "role": "member"}],
        "team_projects": [
            {
                "organization_id": org_id,
                "team_id": team_id,
                "project_id": project_records[OUTSIDE],
                "role": "project_viewer",
            }
        ],
    }
    for table, rows in records.items():
        for record in rows:
            await auth.execute_query(
                f"CREATE {table} CONTENT $record;", record={"uuid": str(uuid4()), **record}
            )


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
                    created_by=str(OWNER),
                    metadata={"project_id": project, "status": "todo"} if project else {},
                )
            )


@asynccontextmanager
async def _client(
    org: SimpleNamespace, *projects: str, user: UUID = OWNER
) -> AsyncIterator[httpx.AsyncClient]:
    _key, secret = await create_api_key_for_user(
        organization_id=UUID(org.id),
        user_id=user,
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
async def test_a_bound_key_gets_one_answer_for_every_other_project(org: SimpleNamespace) -> None:
    """The metrics of a project that isn't there are refused like those of one that is."""
    async with _client(org, BOUND) as client:
        there = await client.get(f"/metrics/projects/{OUTSIDE}")
        not_there = await client.get("/metrics/projects/project_000000000000")

    assert (there.status_code, there.json()) == (not_there.status_code, not_there.json())
    assert there.status_code == 403

    # Without a binding, a wrong ID is still told apart from a closed project.
    async with _client(org) as client:
        assert (await client.get("/metrics/projects/project_000000000000")).status_code == 404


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


@pytest.mark.asyncio
async def test_a_task_note_reaches_the_people_its_task_does(org: SimpleNamespace) -> None:
    async with _client(org, user=INSIDER) as client:
        written = await client.post(
            f"/tasks/{_row(EntityType.TASK, OUTSIDE)}/notes",
            json={"content": "wombat rollout is blocked on legal"},
        )
        assert written.is_success, written.text
        note_id = written.json()["id"]

    async def reach(user: UUID) -> tuple[int, bool, bool]:
        async with _client(org, user=user) as client:
            read = await client.get(f"/entities/{note_id}")
            found = await client.post("/search", json={"query": "wombat rollout"})
            packed = await client.post(
                "/context/pack", json={"goal": "wombat rollout", "record_exposure": False}
            )
        assert found.is_success, found.text
        assert packed.is_success, packed.text
        return read.status_code, note_id in found.text, note_id in packed.text

    assert await reach(INSIDER) == (200, True, True)
    assert await reach(OUTSIDER) == (403, False, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("page", ["members", "settings"])
async def test_a_private_project_is_open_to_its_people_and_absent_to_others(
    org: SimpleNamespace, page: str
) -> None:
    async def read(user: UUID, project: str) -> tuple[int, Any]:
        async with _client(org, user=user) as client:
            response = await client.get(f"/projects/{project}/{page}")
        return response.status_code, response.json()

    for user in (OWNER, INSIDER, TEAMMATE):
        assert (await read(user, OUTSIDE))[0] == 200, user
    assert (await read(OUTSIDER, OPEN_TO_ALL))[0] == 200

    refused = await read(OUTSIDER, OUTSIDE)
    missing = await read(OUTSIDER, "project_ffffffffffff")
    assert refused[0] == missing[0] == 404
    assert refused[1]["detail"].replace(OUTSIDE, "") == missing[1]["detail"].replace(
        "project_ffffffffffff", ""
    )
