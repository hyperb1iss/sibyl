"""A review report can change audience without changing the linked reason."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Request

from sibyl.api import net_events
from sibyl.api.routes import artifacts, continuity
from sibyl.auth import authorization, dependencies
from sibyl.auth.context import AuthContext
from sibyl.persistence.surreal import content
from sibyl.persistence.surreal.auth_runtime import projects
from sibyl_core.auth import AuthOrganization, AuthUser, OrganizationRole
from sibyl_core.backends.surreal import SurrealContentClient, bootstrap_content_schema
from sibyl_core.services import content_client

TARGET = {"project_id": "project_1", "subject": "studio/relay#42"}
HEAD = {**TARGET, "revision": "A"}
TRACK = {**HEAD, "source_url": "https://chat.example/thread"}
REASON = {
    **HEAD,
    "reason_id": "review",
    "why": "duplicate delivery",
    "until": "verified on the current head",
    "beneficiary": "Nova",
}


@pytest.fixture
async def api(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[httpx.AsyncClient]:
    store = SurrealContentClient(url="memory://", namespace=f"review_{uuid4().hex}")

    @asynccontextmanager
    async def session() -> AsyncIterator[SurrealContentClient]:
        yield store

    author = AuthContext(
        user=AuthUser(id=uuid4()),
        organization=AuthOrganization(id=uuid4()),
        org_role=OrganizationRole.MEMBER,
    )
    identities = {
        "author": author,
        "peer": replace(author, user=AuthUser(id=uuid4())),
        "viewer": replace(author, org_role=OrganizationRole.VIEWER),
        "restricted": replace(author, api_key_id="test", api_key_project_ids=frozenset({"other"})),
        "bound": replace(author, api_key_id="key", api_key_project_ids=frozenset({"project_1"})),
        "space": replace(author, api_key_id="test", api_key_memory_space_ids=frozenset()),
    }
    app = FastAPI()

    @app.middleware("http")
    async def identity(request: Request, call_next):
        request.state.auth_context = identities[request.headers.get("actor", "author")]
        return await call_next(request)

    class Projects:
        """project_1, open to the organization, with the author as contributor."""

        async def execute_query(
            self, _query: str, *, graph_project_id: str, user_id: str, **_params: object
        ) -> dict[str, object]:
            if graph_project_id != "project_1":
                return {}
            direct = {"role": "project_contributor"} if user_id == author.user_id else None
            return {
                "project": {"graph_project_id": "project_1", "visibility": "org"},
                "direct_membership": direct,
            }

    @asynccontextmanager
    async def project_store() -> AsyncIterator[Projects]:
        yield Projects()

    monkeypatch.setattr(projects, "_auth_client_scope", project_store)
    monkeypatch.setattr(
        dependencies, "verify_access_token", Mock(return_value={"sub": author.user_id})
    )
    monkeypatch.setattr(dependencies, "validate_access_session", AsyncMock(return_value=True))
    monkeypatch.setattr(dependencies, "resolve_auth_context", AsyncMock(return_value=author))
    monkeypatch.setattr(content_client, "surreal_content_client", session)
    monkeypatch.setattr(content, "get_shared_surreal_content_client", AsyncMock(return_value=store))
    app.include_router(continuity.router, prefix="/api")
    app.include_router(artifacts.router, prefix="/api")
    try:
        await bootstrap_content_schema(store)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://test/api/continuity/",
            headers={"Authorization": "Bearer test-session"},
        ) as client:
            yield client
    finally:
        await store.close()


async def test_continuity_artifact_handoff(api: httpx.AsyncClient) -> None:
    assert (await api.get("brief", params=TARGET)).status_code == 404
    assert (await api.post("subjects", json=TRACK)).status_code == 200
    assert (await api.post("reasons", json=REASON)).status_code == 200
    release = REASON | {"reason_id": "release", "until": "deployed", "beneficiary": "ops"}
    assert (await api.post("reasons", json=release)).status_code == 200
    advanced = TRACK | {"revision": "B", "expected_revision": "A"}
    assert (await api.post("subjects", json=advanced)).json()["revision"] == "B"
    report = await api.post(
        "https://test/api/artifacts",
        json={"title": "Review B", "content": "regression passed", "visibility": "org"},
    )
    assert report.status_code == 201, report.text
    artifact = report.json()
    snapshot = f"{artifact['artifact_id']}/{artifact['revision']}"
    settlement = HEAD | {"reason_id": "review", "evidence_url": f"http://127.0.0.1/a/{snapshot}"}
    assert (await api.post("settle", json=settlement)).status_code == 409
    result = await api.post("settle", json=settlement | {"revision": "B"})
    assert result.status_code == 200, result.text
    peer = {"actor": "peer"}
    url = f"https://test/api/artifacts/{snapshot}"
    assert (await api.get(url, headers=peer)).json()["content"] == "regression passed"
    assert (await api.patch(url, json={"visibility": "private"})).status_code == 200
    assert (await api.get(url, headers=peer)).status_code == 404
    brief = await api.get("brief", params=TARGET, headers=peer)
    assert brief.json() == result.json()
    assert "regression passed" not in brief.text
    review, staging = brief.json()["reasons"]
    assert review["settled_revision"] == "B"
    assert review["evidence_url"] == settlement["evidence_url"]
    assert staging["settled_revision"] is None


async def test_continuity_scope_and_source_lookup(api: httpx.AsyncClient) -> None:
    for actor in ("peer", "viewer", "restricted", "space"):
        response = await api.post("subjects", headers={"actor": actor}, json=TRACK)
        assert response.status_code == 403
    for actor in ("restricted", "space"):
        response = await api.get("brief", headers={"actor": actor}, params=TARGET)
        assert response.status_code == 403
    assert (await api.get("subjects", params={"project_id": "other"})).status_code == 403
    for url in ("javascript:alert(1)", "https://user:pass@example.org", "http://example.org"):
        response = await api.post("subjects", json=TRACK | {"source_url": url})
        assert response.status_code == 422
    for number in (42, 43):
        response = await api.post("subjects", json=TRACK | {"subject": f"studio/relay#{number}"})
        assert response.status_code == 200
    query = {"project_id": "project_1", "source_url": TRACK["source_url"], "limit": 1}
    first = (await api.get("subjects", params=query)).json()
    assert first["next_after"] == TARGET["subject"]
    second = (await api.get("subjects", params=query | {"after": first["next_after"]})).json()
    assert second["subjects"][0]["subject"] == "studio/relay#43"
    assert second["next_after"] is None


async def test_continuity_project_alias(api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch):
    project_id = str(uuid4())
    lookup = AsyncMock(return_value=SimpleNamespace(graph_project_id="project_1"))
    monkeypatch.setattr(authorization, "get_project_record_by_id", lookup)
    payload = TRACK | {"project_id": project_id}
    created = await api.post("subjects", json=payload, headers={"actor": "bound"})
    assert created.status_code == 200
    assert created.json()["project_id"] == "project_1"
    brief = await api.get("brief", params=TARGET, headers={"actor": "bound"})
    assert brief.json() == created.json()
    denied = await api.post("subjects", json=payload, headers={"actor": "restricted"})
    assert denied.status_code == 403


async def test_wait_tracks_one_settlement_across_reconnects(api: httpx.AsyncClient) -> None:
    await api.post("subjects", json=TRACK)
    await api.post("reasons", json=REASON)
    await api.post("reasons", json=REASON | {"reason_id": "release"})
    cursor = TARGET | {"after": 3, "wait": 0, "reason_id": "review"}
    evidence = HEAD | {"evidence_url": "https://example.com/report"}
    await api.post("settle", json=evidence | {"reason_id": "release"})
    assert (await api.get("changes", params=cursor)).json() == {"version": 4, "brief": None}
    reviewed = await api.post("settle", json=evidence | {"reason_id": "review"})
    assert reviewed.json()["reasons"][0]["settled_version"] == 5
    await api.post("subjects", json=TRACK | {"revision": "B", "expected_revision": "A"})
    current = (await api.get("changes", params=cursor)).json()
    assert current["version"] == 6
    assert current["brief"]["revision"] == "B"
    assert current["brief"]["reasons"][0]["settled_revision"] == "A"
    seen = await api.get("changes", params=cursor | {"after": 5})
    assert seen.json() == {"version": 6, "brief": None}
    assert (await api.get("changes", params=cursor | {"after": 7})).status_code == 409
    assert (await api.get("changes", params=cursor | {"reason_id": "other"})).status_code == 404
    denied = await api.get("changes", params=cursor, headers={"actor": "restricted"})
    assert denied.status_code == 403


@pytest.mark.parametrize("missed", [True, False])
async def test_wait_observes_writes_after_read(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, missed: bool
) -> None:
    await api.post("subjects", json=TRACK)
    waiting = asyncio.Event()
    original = net_events.NetWaiter.wait

    async def wait(self, recheck, remaining):
        waiting.set()
        await original(self, 0.01 if missed else 10, remaining)

    monkeypatch.setattr(net_events.NetWaiter, "wait", wait)
    if missed:
        monkeypatch.setattr(continuity._changes, "notify", lambda *_args, **_kwargs: 0)
    async with asyncio.timeout(3):
        task = asyncio.create_task(api.get("changes", params=TARGET | {"after": 1}))
        await waiting.wait()
        changed = await api.post("reasons", json=REASON)
        assert (await task).json() == {"version": 2, "brief": changed.json()}
    assert continuity._changes.waiting() == 0


@pytest.mark.parametrize("event", ["cancel", "revoked", "demoted"])
async def test_wait_unregisters_on_cancellation_or_lost_access(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    await api.post("subjects", json=TRACK)
    waiting = asyncio.Event()
    resume = asyncio.Event()

    async def wait(*_args):
        waiting.set()
        await resume.wait()

    monkeypatch.setattr(net_events.NetWaiter, "wait", wait)
    async with asyncio.timeout(3):
        task = asyncio.create_task(api.get("changes", params=TARGET | {"after": 1}))
        await waiting.wait()
        assert continuity._changes.waiting() == 1
        if event == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            await api.post("reasons", json=REASON)
            if event == "revoked":
                monkeypatch.setattr(
                    dependencies, "validate_access_session", AsyncMock(return_value=False)
                )
            else:
                original = await dependencies.resolve_auth_context(claims={})
                demoted = replace(original, org_role=None)
                monkeypatch.setattr(
                    dependencies, "resolve_auth_context", AsyncMock(return_value=demoted)
                )
            resume.set()
            assert (await task).status_code == (401 if event == "revoked" else 403)
    assert continuity._changes.waiting() == 0
