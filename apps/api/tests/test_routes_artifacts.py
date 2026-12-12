"""Artifact routes over HTTP against an isolated embedded content store."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from hashlib import sha256
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, Request

from sibyl.auth.context import AuthContext
from sibyl.persistence.surreal import content
from sibyl.persistence.surreal.artifacts import write_artifact
from sibyl_core.auth import AuthOrganization, AuthUser, OrganizationRole
from sibyl_core.backends.surreal import SurrealContentClient, bootstrap_content_schema
from sibyl_core.services.content_client import select_many

BASE = "/api/artifacts"
TEXT = "# Plan\r\n\nCaf\u00e9 <script>alert(1)</script>\n"
BODY = {"title": "Plan", "content": TEXT}
ORG = {"visibility": "org"}
PRIVATE = {"visibility": "private"}
AUTHOR = AuthContext(
    user=AuthUser(id=uuid4()),
    organization=AuthOrganization(id=uuid4()),
    org_role=OrganizationRole.MEMBER,
)


@pytest.fixture
async def database(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SurrealContentClient]:
    store = SurrealContentClient(
        url="memory://", namespace=f"artifacts_{uuid4().hex}", username="root", password="root"
    )

    async def shared_client() -> SurrealContentClient:
        return store

    monkeypatch.setattr(content, "get_shared_surreal_content_client", shared_client)
    try:
        await bootstrap_content_schema(store)
        yield store
    finally:
        await store.close()


@pytest.fixture
async def api(database: SurrealContentClient) -> AsyncIterator[httpx.AsyncClient]:
    from sibyl.api.routes import artifacts

    member = replace(AUTHOR, user=AuthUser(id=uuid4()))
    identities = {
        "author": AUTHOR,
        "member": member,
        "owner": replace(member, org_role=OrganizationRole.OWNER),
        "viewer": replace(member, org_role=OrganizationRole.VIEWER),
        "elsewhere": replace(AUTHOR, organization=AuthOrganization(id=uuid4())),
        "restricted": replace(AUTHOR, api_key_id="key", api_key_project_ids=frozenset({"p"})),
        "space": replace(AUTHOR, api_key_id="key", api_key_memory_space_ids=frozenset()),
    }
    app = FastAPI()

    @app.middleware("http")
    async def identity(request: Request, call_next):
        request.state.auth_context = identities[request.headers.get("actor", "author")]
        return await call_next(request)

    app.include_router(artifacts.router, prefix="/api")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        yield client


async def test_shared_ledger_only_holds_a_reference(database: SurrealContentClient) -> None:
    assert AUTHOR.organization is not None
    snapshot = await write_artifact(
        organization_id=AUTHOR.organization.id,
        principal_id=AUTHOR.user.id,
        artifact_id=None,
        title="Private title",
        content=TEXT,
        visibility="private",
        idempotency_key="key",
        request_hash=sha256(TEXT.encode()).hexdigest(),
    )
    assert snapshot is not None
    rows = await select_many(database, "SELECT response_body FROM api_idempotency_records;")
    assert [row["response_body"] for row in rows] == [
        {"artifact_id": str(snapshot.artifact_id), "revision": 1, "visibility": "private"}
    ]
    assert not await select_many(database, "SELECT uuid FROM raw_captures;")


async def test_private_snapshot_preserves_utf8_and_has_no_index(api: httpx.AsyncClient) -> None:
    posted = await api.post(BASE, json=BODY)
    assert posted.status_code == 201
    snapshot = posted.json()
    artifact_id = UUID(snapshot["artifact_id"])
    assert snapshot == {
        **BODY,
        **PRIVATE,
        "artifact_id": str(artifact_id),
        "revision": 1,
        "author_id": str(AUTHOR.user.id),
        "sha256": sha256(TEXT.encode()).hexdigest(),
    }
    first = f"{BASE}/{artifact_id}/1"
    read = await api.get(first)
    assert read.json() == snapshot
    assert read.headers["content-type"] == "application/json"
    assert "no-store" in read.headers["cache-control"]
    assert "noindex" in read.headers["x-robots-tag"]
    assert (await api.get(BASE)).status_code == 405
    assert (await api.get(f"{BASE}/{artifact_id}")).status_code == 404
    assert (await api.get(f"{BASE}/{artifact_id}/2")).status_code == 404
    assert (await api.get(first, headers={"actor": "owner"})).status_code == 404


async def test_author_only_writes_and_revision_scoped_revocation(api: httpx.AsyncClient) -> None:
    original = (await api.post(BASE, json=BODY | ORG)).json()
    artifact_id = original["artifact_id"]
    first = f"{BASE}/{artifact_id}/1"
    second = f"{BASE}/{artifact_id}/2"
    append = {"title": "Later", "content": "New text", "artifact_id": artifact_id}
    for actor in ("member", "owner", "elsewhere"):
        headers = {"actor": actor}
        assert (await api.patch(first, json=PRIVATE, headers=headers)).status_code == 404
        assert (await api.post(BASE, json=append, headers=headers)).status_code == 404
    assert (await api.get(first, headers={"actor": "elsewhere"})).status_code == 404
    viewer = {"actor": "viewer"}
    assert (await api.get(first, headers=viewer)).json() == original
    assert (await api.post(BASE, json=BODY, headers=viewer)).status_code == 403
    assert (await api.patch(first, json=PRIVATE, headers=viewer)).status_code == 403
    later = (await api.post(BASE, json=append)).json()
    assert later["revision"] == 2
    assert later["visibility"] == "private"
    assert (await api.get(second, headers=viewer)).status_code == 404
    assert (await api.patch(second, json=ORG)).json() == later | ORG
    assert (await api.patch(first, json=PRIVATE)).json() == original | PRIVATE
    assert (await api.get(first, headers=viewer)).status_code == 404
    assert (await api.get(first)).json() == original | PRIVATE
    assert (await api.get(second, headers=viewer)).json() == later | ORG


async def test_retry_receipts_survive_revocation_without_resharing(api: httpx.AsyncClient) -> None:
    key = {"Idempotency-Key": "publish"}
    original = (await api.post(BASE, json=BODY, headers=key)).json()
    first = f"{BASE}/{original['artifact_id']}/1"
    shared = await api.patch(first, json=ORG, headers=key)
    assert shared.status_code == 200
    assert shared.json() == original | ORG
    assert (await api.post(BASE, json=BODY, headers=key)).json() == original
    assert (await api.get(first, headers={"actor": "member"})).json() == shared.json()
    assert (await api.patch(first, json=PRIVATE)).json() == original
    assert (await api.patch(first, json=ORG, headers=key)).json() == shared.json()
    assert (await api.get(first, headers={"actor": "member"})).status_code == 404
    assert (await api.patch(first, json=PRIVATE, headers=key)).status_code == 409
    assert (await api.post(BASE, json=BODY | ORG, headers=key)).status_code == 409
    for actor in ("member", "elsewhere"):
        other = await api.post(BASE, json=BODY, headers=key | {"actor": actor})
        assert other.status_code == 201
        assert other.json()["artifact_id"] != original["artifact_id"]
    for actor in ("restricted", "space"):
        headers = key | {"actor": actor}
        assert (await api.get(first, headers=headers)).status_code == 403
        assert (await api.post(BASE, json=BODY, headers=headers)).status_code == 403
        assert (await api.patch(first, json=ORG, headers=headers)).status_code == 403


async def test_only_one_append_wins_and_retries_keep_their_revision(api: httpx.AsyncClient) -> None:
    original = (await api.post(BASE, json=BODY)).json()
    artifact_id = original["artifact_id"]
    append = BODY | {"artifact_id": artifact_id, "expected_revision": 1}
    keys = [{"Idempotency-Key": key} for key in ("a", "b")]
    results = await asyncio.gather(*(api.post(BASE, json=append, headers=key) for key in keys))
    codes = [response.status_code for response in results]
    assert sorted(codes) == [201, 409]
    winner = codes.index(201)
    retry = await api.post(BASE, json=append, headers=keys[1 - winner])
    assert retry.status_code == 409, retry.text
    assert results[winner].json()["revision"] == 2
    assert (await api.post(BASE, json=append)).status_code == 409
    third = await api.post(BASE, json=append | {"expected_revision": 2})
    assert third.json()["revision"] == 3
    replay = await api.post(BASE, json=append, headers=keys[winner])
    assert replay.status_code == 201
    assert replay.json() == results[winner].json()
    assert (await api.get(f"{BASE}/{artifact_id}/4")).status_code == 404


async def test_visibility_is_the_only_editable_field(api: httpx.AsyncClient) -> None:
    original = (await api.post(BASE, json=BODY)).json()
    first = f"{BASE}/{original['artifact_id']}/1"
    assert (await api.patch(first, json=ORG | {"content": "changed"})).status_code == 422
    assert (await api.patch(first, json={"visibility": "public"})).status_code == 422
    assert (await api.post(BASE, json=BODY | {"expected_revision": 1})).status_code == 422
    assert (await api.post(BASE, json=BODY | {"author_id": str(uuid4())})).status_code == 422
    assert (await api.get(first)).json() == original
