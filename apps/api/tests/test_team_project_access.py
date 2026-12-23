"""A team's link to a project, stored in the real auth schema.

It is how an owner lets members work on a project that somebody else created.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from sibyl.auth.authorization import ProjectAuthorizationError
from sibyl.persistence.surreal.auth_runtime import projects
from sibyl_core.auth import OrganizationRole, ProjectRole
from sibyl_core.backends.surreal import SurrealAuthClient
from sibyl_core.backends.surreal.auth_schema import bootstrap_auth_schema

ORG, OWNER, MEMBER = uuid4(), uuid4(), uuid4()
PROJECT = "project_a1b2c3d4e5f6"


@pytest.fixture(autouse=True)
async def auth_store(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    # CI runs this file twice: embedded, and on a server, which is the stricter one.
    on_a_server = os.environ.get("SIBYL_LIVE_SURREAL_TESTS") == "1"
    client = SurrealAuthClient(
        url=os.environ["SIBYL_SURREAL_URL"] if on_a_server else "memory://",
        username=os.environ.get("SIBYL_SURREAL_USERNAME", "") if on_a_server else "",
        password=os.environ.get("SIBYL_SURREAL_PASSWORD", "") if on_a_server else "",
        namespace="team_links_" + uuid4().hex,
    )
    await client.connect()
    await bootstrap_auth_schema(client)

    @asynccontextmanager
    async def scope() -> AsyncIterator[SurrealAuthClient]:
        yield client

    monkeypatch.setattr(projects, "_auth_client_scope", scope)
    try:
        await projects.create_project_record(
            organization_id=ORG, owner_user_id=OWNER, graph_project_id=PROJECT, name="Storefront"
        )
        await projects.create_team_record(
            organization_id=ORG, created_by_user_id=OWNER, name="Platform"
        )
        await projects.add_team_member_record(
            organization_id=ORG, team_ref="platform", user_id=MEMBER
        )
        yield
    finally:
        await client.execute_query(f"REMOVE NAMESPACE IF EXISTS {client.namespace};")
        await client.close()


async def _link(role: ProjectRole = ProjectRole.CONTRIBUTOR) -> SimpleNamespace:
    return await projects.link_team_project_record(
        organization_id=ORG, team_ref="platform", project_ref=PROJECT, role=role
    )


async def _role_of(user_id: UUID, required: ProjectRole) -> ProjectRole | None:
    ctx = SimpleNamespace(
        organization=SimpleNamespace(id=ORG),
        user=SimpleNamespace(id=user_id, kind=None),
        org_role=OrganizationRole.MEMBER,
        api_key_project_ids=None,
    )
    try:
        return await projects.verify_entity_project_access(
            ctx=ctx, entity_project_id=PROJECT, required_role=required
        )
    except ProjectAuthorizationError:
        return None


@pytest.mark.asyncio
async def test_a_member_can_write_to_a_project_once_their_team_is_linked() -> None:
    assert await _role_of(MEMBER, ProjectRole.VIEWER) == ProjectRole.VIEWER
    assert await _role_of(MEMBER, ProjectRole.CONTRIBUTOR) is None

    link = await _link()

    assert link.graph_project_id == PROJECT
    assert await _role_of(MEMBER, ProjectRole.CONTRIBUTOR) == ProjectRole.CONTRIBUTOR
    assert await _role_of(uuid4(), ProjectRole.CONTRIBUTOR) is None


@pytest.mark.asyncio
async def test_linking_again_changes_the_role_and_unlinking_takes_it_away() -> None:
    await _link()
    await _link(ProjectRole.MAINTAINER)

    team = await projects.get_team_record(organization_id=ORG, team_ref="platform")
    assert [(link.graph_project_id, link.role) for link in team.projects] == [
        (PROJECT, ProjectRole.MAINTAINER)
    ]

    assert await projects.unlink_team_project_record(
        organization_id=ORG, team_ref="platform", project_ref=PROJECT
    )
    assert await _role_of(MEMBER, ProjectRole.CONTRIBUTOR) is None
