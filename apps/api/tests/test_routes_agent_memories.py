"""One read tells an importer everything the caller already stored.

The route runs over HTTP against the embedded engine, on captures written and
corrected by the services the import itself goes through.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from sibyl.api.routes import memory_auth, memory_sources
from sibyl.auth.api_key_common import api_key_memory_scope_key
from sibyl.auth.dependencies import (
    get_auth_context,
    get_current_org_role,
    get_current_organization,
)
from sibyl.persistence.surreal import content as capture_store
from sibyl_core.auth import OrganizationRole
from sibyl_core.backends.surreal import SurrealContentClient
from sibyl_core.backends.surreal.content_schema import bootstrap_content_schema
from sibyl_core.services import content_client, memory_correction, memory_lifecycle
from sibyl_core.services.surreal_content import (
    RawMemory,
    get_raw_memory,
    raw_memory_recallable,
    remember_raw_memory,
    save_raw_memory,
)

ME = str(uuid4())
SOMEONE = str(uuid4())
ORG = str(uuid4())
PROJECT = "project_a"


@pytest.fixture
async def server(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SimpleNamespace]:
    content = SurrealContentClient(url="memory://", namespace=f"agent_memories_{uuid4().hex}")
    await bootstrap_content_schema(content)
    monkeypatch.setattr(
        content_client, "get_shared_surreal_content_client", AsyncMock(return_value=content)
    )
    monkeypatch.setattr(
        capture_store, "get_shared_surreal_content_client", AsyncMock(return_value=content)
    )
    monkeypatch.setattr(
        memory_lifecycle, "get_surreal_graph_runtime", AsyncMock(side_effect=RuntimeError("off"))
    )
    audit = AsyncMock()
    monkeypatch.setattr(memory_auth, "log_memory_audit_event", audit)
    projects = AsyncMock(return_value={PROJECT})
    monkeypatch.setattr(memory_auth, "list_accessible_project_graph_ids", projects)
    monkeypatch.setattr(
        memory_auth, "list_accessible_team_scope_keys", AsyncMock(return_value=set())
    )
    ctx = SimpleNamespace(
        user_id=ME,
        organization_id=ORG,
        org_role=OrganizationRole.VIEWER,
        api_key_memory_scope_keys=None,
    )
    app = FastAPI()
    app.include_router(memory_sources.router)
    app.dependency_overrides[get_auth_context] = lambda: ctx
    app.dependency_overrides[get_current_org_role] = lambda: ctx.org_role
    app.dependency_overrides[get_current_organization] = lambda: SimpleNamespace(id=ORG)

    @asynccontextmanager
    async def http():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client

    async def listing() -> dict:
        async with http() as client:
            response = await client.get("/memory/agent-memories")
        assert response.status_code == 200, response.text
        return response.json()

    try:
        yield SimpleNamespace(
            listing=listing, http=http, ctx=ctx, audit=audit, projects=projects, content=content
        )
    finally:
        await content.close()


async def store(name: str, text: str = "a fact", **overrides: object) -> RawMemory:
    values: dict = {
        "organization_id": ORG,
        "principal_id": ME,
        "source_id": f"agent-memory:owner:claude-code:{name}:unlinked",
        "raw_content": text,
        "title": f"Title of {name}",
        "memory_scope": "private",
        "metadata": {
            "agent_memory": {"agent": "claude-code", "file": f"projects/{name}.md"},
        },
        "embedding_provider": None,
        **overrides,
    }
    return await remember_raw_memory(**values)


async def correct(memory: RawMemory, action: str, **values: object) -> None:
    result = await memory_correction.apply_memory_correction(
        organization_id=ORG, source_id=memory.id, principal_id=ME, action=action, **values
    )
    assert result.applied, result.preview


def copies(listing: dict) -> dict[str, dict]:
    return {copy["source_id"].split(":")[3]: copy for copy in listing["copies"]}


async def test_a_copy_is_described_without_its_text(server) -> None:
    memory = await store(
        "note",
        "\n  the whole secret text \n",
        memory_scope="project",
        scope_key=PROJECT,
        metadata={
            "project_id": PROJECT,
            "agent_memory": {"agent": "codex", "file": "memories/a.md", "thread_id": "t-1"},
        },
        accessible_projects={PROJECT},
    )

    listing = await server.listing()

    assert listing == {
        "user_id": ME,
        "organization_id": ORG,
        "copies": [
            {
                "id": memory.id,
                "source_id": memory.source_id,
                "revision": 1,
                "memory_scope": "project",
                "scope_key": PROJECT,
                "project_id": PROJECT,
                "retired": None,
                "content_hash": hashlib.sha256(b"the whole secret text").hexdigest(),
                "superseded_by": None,
                "agent_memory": {"agent": "codex", "file": "memories/a.md", "thread_id": "t-1"},
            }
        ],
    }


async def test_other_people_other_organizations_and_other_sources_never_appear(server) -> None:
    await store("mine")
    await store("theirs", principal_id=SOMEONE)
    # Even an ID that names this caller, and even in a scope the caller reads.
    await store("mine", principal_id=SOMEONE, memory_scope="organization")
    await store("elsewhere", organization_id=str(uuid4()))
    await store("manual", source_id="cli:manual")
    await store("near-miss", source_id="agent-memoirs:owner:claude-code:x:unlinked")

    listing = await server.listing()

    assert [copy["source_id"] for copy in listing["copies"]] == [
        "agent-memory:owner:claude-code:mine:unlinked"
    ]


async def archive(memory: RawMemory) -> None:
    """Archive a capture the way reviewing it does."""
    assert await capture_store.update_raw_capture_review_state(
        None, organization_id=UUID(ORG), capture_id=UUID(memory.id), review_state="archived"
    )


async def test_a_copy_says_what_keeps_it_out_of_recall(server) -> None:
    kept = await store("kept", "v1")
    await correct(kept, "revise", revised_content="v2")
    for name, action in (
        ("hidden", "hide"),
        ("sensitive", "mark_sensitive"),
        ("redacted", "redact"),
        ("deleted", "delete"),
        ("contested", "mark_wrong"),
        ("stale", "mark_stale"),
    ):
        await correct(await store(name), action)
    await correct(await store("twin"), "mark_duplicate", duplicate_of_source_id=kept.id)
    old = await store("old")
    await correct(old, "supersede", replacement_source_id=kept.source_id)
    back = await store("back")
    await correct(back, "supersede", replacement_source_id=kept.id)
    await correct(back, "restore")
    # The revision leaves a snapshot that still calls the copy active.
    archived = await store("archived", "v1")
    await correct(archived, "revise", revised_content="v2")
    await archive(archived)
    for name, retire in (("old-hidden", "hide"), ("old-archived", None)):
        copy = await store(name)
        await correct(copy, "supersede", replacement_source_id=kept.id)
        await (correct(copy, retire) if retire else archive(copy))

    listed = copies(await server.listing())

    assert {name: (copy["retired"], copy["superseded_by"]) for name, copy in listed.items()} == {
        "kept": (None, None),
        "hidden": ("hidden", None),
        "sensitive": ("sensitive", None),
        "redacted": ("redacted", None),
        "deleted": ("deleted", None),
        "contested": ("contested", None),
        "stale": ("contested", None),
        "twin": ("contested", None),
        "old": ("superseded", kept.id),
        "back": (None, None),
        "archived": ("archived", None),
        # Someone took these out of recall after another copy replaced them.
        "old-hidden": ("hidden", None),
        "old-archived": ("archived", kept.id),
    }
    assert listed["kept"]["revision"] == 2
    assert listed["kept"]["content_hash"] == hashlib.sha256(b"v2").hexdigest()
    withheld = {name for name, copy in listed.items() if copy["content_hash"] is None}
    assert withheld == {"redacted", "deleted"}
    assert {name for name, copy in listed.items() if copy["agent_memory"]["file"] is None} == (
        withheld
    )


async def test_the_listing_agrees_with_recall_about_every_copy(server) -> None:
    live, archived, blocked = [await store(name) for name in ("live", "archived", "blocked")]
    await archive(archived)
    # What a corrected source leaves on the memories derived from it.
    blockers = {"correction_blockers": {"source": {"revision": 1, "blocking": True}}}
    await save_raw_memory(replace(blocked, metadata={**blocked.metadata, **blockers}))

    listed = {copy["id"] for copy in (await server.listing())["copies"] if copy["retired"] is None}

    recalled = set()
    for memory in (live, archived, blocked):
        stored = await get_raw_memory(organization_id=ORG, memory_id=memory.id)
        assert stored is not None
        if raw_memory_recallable(stored):
            recalled.add(stored.id)
    assert listed == recalled == {live.id}


async def test_a_replacement_outside_the_listing_is_not_named(server) -> None:
    note = await store("note", source_id="cli:manual")
    old = await store("old")
    await correct(old, "supersede", replacement_source_id=note.id)

    [copy] = (await server.listing())["copies"]

    assert copy["retired"] == "superseded"
    assert copy["superseded_by"] is None


async def test_copies_this_credential_cannot_read_say_nothing_about_their_text(server) -> None:
    shared = {"memory_scope": "project", "accessible_projects": {"project_a", "project_b"}}
    origin = {"agent": "codex", "file": "memories/a.md", "thread_id": "t-1"}
    await store("private")
    for project in ("project_a", "project_b"):
        await store(
            project,
            scope_key=project,
            metadata={"project_id": project, "agent_memory": origin},
            **shared,
        )

    def withheld(listing: dict) -> set[str]:
        return {name for name, copy in copies(listing).items() if copy["content_hash"] is None}

    # Membership in the second project was lost.
    listing = await server.listing()
    assert withheld(listing) == {"project_b"}
    # The session still identifies the file, so the import does not store it twice.
    assert copies(listing)["project_b"]["agent_memory"] == {
        "agent": "codex",
        "file": None,
        "thread_id": "t-1",
    }

    server.ctx.api_key_memory_scope_keys = {api_key_memory_scope_key("project", "project_a")}
    assert withheld(await server.listing()) == {"private", "project_b"}


async def test_one_call_writes_one_audit_row(server) -> None:
    for index in range(5):
        await store(f"note-{index}")

    await server.listing()

    server.audit.assert_awaited_once()
    row = server.audit.await_args.kwargs
    assert row["action"] == "memory.agent_memories"
    assert row["details"]["result_count"] == 5
    server.projects.assert_awaited_once()


async def test_a_caller_without_a_user_or_a_read_role_is_refused(server) -> None:
    server.ctx.user_id = None
    async with server.http() as client:
        assert (await client.get("/memory/agent-memories")).status_code == 401
        server.ctx.user_id = ME
        server.ctx.org_role = None
        assert (await client.get("/memory/agent-memories")).status_code == 403
    server.audit.assert_not_awaited()
