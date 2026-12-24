from __future__ import annotations

import json
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from sibyl_core.auth import (
    AuthContext,
    AuthMembership,
    AuthOrganization,
    AuthSession,
    AuthUser,
    GitHubUserIdentity,
    OrganizationMembershipRepository,
    OrganizationRepository,
    OrganizationRole,
    SessionRepository,
    UserRepository,
)
from sibyl_core.auth.context import MemoryPolicyContext
from sibyl_core.auth.memory_policy import (
    authorize_memory_read,
    authorize_memory_share,
    authorize_memory_write,
)


class FakeUserRepository:
    def __init__(self, user: AuthUser) -> None:
        self.user = user

    async def get_by_id(self, user_id):
        return self.user if self.user.id == user_id else None

    async def has_any_users(self) -> bool:
        return True

    async def get_by_github_id(self, github_id: int) -> AuthUser | None:
        return self.user if self.user.github_id == github_id else None

    async def get_by_email(self, email: str) -> AuthUser | None:
        return self.user if self.user.email == email else None

    async def upsert_from_github(
        self, identity: GitHubUserIdentity, *, is_admin: bool = False
    ) -> AuthUser:
        self.user.github_id = identity.github_id
        self.user.email = identity.email
        self.user.name = identity.name or identity.login
        self.user.avatar_url = identity.avatar_url
        self.user.is_admin = is_admin
        return self.user

    async def create_local_user(
        self, *, email: str, password: str, name: str, is_admin: bool = False
    ) -> AuthUser:
        del password
        return AuthUser(
            id=uuid4(),
            email=email,
            name=name,
            is_admin=is_admin,
        )

    async def authenticate_local(self, *, email: str, password: str) -> AuthUser | None:
        del password
        return self.user if self.user.email == email else None


class FakeOrganizationRepository:
    def __init__(self, organization: AuthOrganization) -> None:
        self.organization = organization

    async def get_by_id(self, org_id):
        return self.organization if self.organization.id == org_id else None

    async def get_by_slug(self, slug: str) -> AuthOrganization | None:
        return self.organization if self.organization.slug == slug else None

    async def list_all(self, limit: int = 100) -> list[AuthOrganization]:
        del limit
        return [self.organization]

    async def create(
        self,
        *,
        name: str,
        slug: str | None = None,
        is_personal: bool = False,
        settings: dict[str, object] | None = None,
    ) -> AuthOrganization:
        return AuthOrganization(
            id=uuid4(),
            name=name,
            slug=slug or name.lower(),
            is_personal=is_personal,
            settings=settings or {},
        )

    async def update(
        self,
        organization: AuthOrganization,
        *,
        name: str | None = None,
        slug: str | None = None,
        settings: dict[str, object] | None = None,
    ) -> AuthOrganization:
        if name is not None:
            organization.name = name
        if slug is not None:
            organization.slug = slug
        if settings is not None:
            organization.settings = settings
        return organization

    async def delete(self, organization: AuthOrganization) -> None:
        del organization

    async def create_personal_for_user(self, user: AuthUser) -> AuthOrganization:
        return AuthOrganization(
            id=uuid4(),
            name=user.name,
            slug=f"u-{user.id.hex}",
            is_personal=True,
        )


class FakeOrganizationMembershipRepository:
    def __init__(self, membership: AuthMembership) -> None:
        self.membership = membership

    async def get(self, membership_id):
        return self.membership if self.membership.id == membership_id else None

    async def get_for_user(self, organization_id, user_id):
        if (
            self.membership.organization_id == organization_id
            and self.membership.user_id == user_id
        ):
            return self.membership
        return None

    async def list_for_org(self, organization_id):
        return [self.membership] if self.membership.organization_id == organization_id else []

    async def add_member(
        self,
        *,
        organization_id,
        user_id,
        role: OrganizationRole = OrganizationRole.MEMBER,
    ):
        self.membership.organization_id = organization_id
        self.membership.user_id = user_id
        self.membership.role = role
        return self.membership

    async def remove_member(self, *, organization_id, user_id) -> None:
        del organization_id, user_id

    async def set_role(self, *, organization_id, user_id, role: OrganizationRole):
        if (
            self.membership.organization_id == organization_id
            and self.membership.user_id == user_id
        ):
            self.membership.role = role
        return self.membership


class FakeSessionRepository:
    def __init__(self, session: AuthSession) -> None:
        self.session = session

    @staticmethod
    def hash_token(token: str) -> str:
        return f"hashed:{token}"

    async def create_session(
        self,
        *,
        user_id,
        token: str,
        expires_at: datetime,
        organization_id=None,
        refresh_token: str | None = None,
        refresh_token_expires_at: datetime | None = None,
        device_name: str | None = None,
        device_type: str | None = None,
        browser: str | None = None,
        os: str | None = None,
        ip_address: str | None = None,
        user_agent: str | None = None,
        location: str | None = None,
    ):
        del token, refresh_token
        self.session.user_id = user_id
        self.session.organization_id = organization_id
        self.session.expires_at = expires_at
        self.session.refresh_token_expires_at = refresh_token_expires_at
        self.session.device_name = device_name
        self.session.device_type = device_type
        self.session.browser = browser
        self.session.os = os
        self.session.ip_address = ip_address
        self.session.user_agent = user_agent
        self.session.location = location
        return self.session

    async def get_session_by_token(self, token: str) -> AuthSession | None:
        del token
        return self.session

    async def get_session_by_id(self, session_id):
        return self.session if self.session.id == session_id else None

    async def get_session_by_refresh_token(self, refresh_token: str) -> AuthSession | None:
        del refresh_token
        return self.session

    async def rotate_tokens(
        self,
        session: AuthSession,
        *,
        new_access_token: str,
        new_access_expires_at: datetime,
        new_refresh_token: str,
        new_refresh_expires_at: datetime,
    ) -> AuthSession:
        del new_access_token, new_refresh_token
        session.expires_at = new_access_expires_at
        session.refresh_token_expires_at = new_refresh_expires_at
        return session

    async def list_user_sessions(self, user_id, *, include_expired: bool = False):
        del include_expired
        return [self.session] if self.session.user_id == user_id else []

    async def update_activity(self, token: str) -> bool:
        del token
        return True

    async def mark_current(self, token: str) -> bool:
        del token
        self.session.is_current = True
        return True

    async def revoke_session(self, session_id, user_id) -> bool:
        return self.session.id == session_id and self.session.user_id == user_id

    async def revoke_all_sessions(self, user_id, *, exclude_token_hash: str | None = None) -> int:
        del exclude_token_hash
        return 1 if self.session.user_id == user_id else 0

    async def cleanup_expired(self, *, older_than_days: int = 30) -> int:
        del older_than_days
        return 0


def test_auth_context_coerces_legacy_objects() -> None:
    user_id = uuid4()
    org_id = uuid4()
    created_at = datetime.now(UTC)
    verified_at = datetime.now(UTC)
    ctx = AuthContext(
        user=SimpleNamespace(
            id=user_id,
            email="nova@example.com",
            name="Nova",
            is_admin=True,
            created_at=created_at,
            email_verified_at=verified_at,
        ),
        organization=SimpleNamespace(id=org_id, name="Sibyl", slug="sibyl"),
        org_role="owner",
        scopes=["api:read", "api:write", "api:read"],
    )

    assert isinstance(ctx.user, AuthUser)
    assert isinstance(ctx.organization, AuthOrganization)
    assert ctx.org_role is OrganizationRole.OWNER
    assert ctx.user_id == str(user_id)
    assert ctx.organization_id == str(org_id)
    assert ctx.scopes == frozenset({"api:read", "api:write"})
    assert ctx.user.created_at is created_at
    assert ctx.user.email_verified_at is verified_at


def test_auth_context_builds_memory_policy_context() -> None:
    user_id = uuid4()
    org_id = uuid4()
    ctx = AuthContext(
        user=AuthUser(id=user_id, email="nova@example.com"),
        organization=AuthOrganization(id=org_id, name="Sibyl", slug="sibyl"),
        org_role=OrganizationRole.ADMIN,
    )

    policy_context = ctx.to_memory_policy_context(
        memory_space="project",
        scope_key="project_123",
        accessible_projects=["project_123"],
        accessible_teams=["team-alpha"],
        delegated_authority="agent:nova",
        agent_id="nova",
        source_surface="rest_recall",
    )

    assert policy_context.actor_user_id == str(user_id)
    assert policy_context.organization_id == str(org_id)
    assert policy_context.organization_role is OrganizationRole.ADMIN
    assert policy_context.accessible_projects == frozenset({"project_123"})
    assert policy_context.accessible_teams == frozenset({"team-alpha"})
    assert policy_context.delegated_authority == "agent:nova"
    assert policy_context.agent_id == "nova"
    assert policy_context.memory_space == "project"
    assert policy_context.scope_key == "project_123"
    assert policy_context.source_surface == "rest_recall"


def test_a_queued_job_gets_back_the_whole_policy_context() -> None:
    context = MemoryPolicyContext(
        actor_user_id="user-1",
        organization_id="org-1",
        organization_role=OrganizationRole.MEMBER,
        is_global_admin=True,
        accessible_projects=frozenset({"project-2", "project-1"}),
        accessible_teams=frozenset({"team-1"}),
        accessible_delegations=frozenset({"delegation-1"}),
        delegated_authority="sponsor-1",
        agent_id="agent-1",
        project_id="project-1",
        memory_space="project",
        scope_key="project-1",
        source_surface="source_import",
    )
    empty = MemoryPolicyContext(actor_user_id=None)
    assert all(getattr(context, f.name) != getattr(empty, f.name) for f in fields(context))

    for carried in (context, empty):
        payload = json.loads(json.dumps(carried.to_payload()))
        assert MemoryPolicyContext.from_payload(payload) == carried


def test_memory_policy_allows_verified_team_scope() -> None:
    team_scope_key = str(uuid4())
    read_decision = authorize_memory_read(
        principal_id="user-1",
        memory_scope="team",
        scope_key=team_scope_key,
        accessible_teams={team_scope_key},
    )
    write_decision = authorize_memory_write(
        principal_id="user-1",
        memory_scope="team",
        scope_key=team_scope_key,
        accessible_teams={team_scope_key},
    )
    share_decision = authorize_memory_share(
        principal_id="user-1",
        memory_scope="team",
        scope_key=team_scope_key,
        accessible_teams={team_scope_key},
    )

    assert read_decision.allowed is True
    assert read_decision.reason == "team_access_verified"
    assert write_decision.allowed is True
    assert write_decision.reason == "same_scope_write_allowed"
    assert share_decision.allowed is False
    assert share_decision.reason == "scope_crossing_requires_promotion"


def test_memory_policy_denies_unverified_team_scope() -> None:
    decision = authorize_memory_read(
        principal_id="user-1",
        memory_scope="team",
        scope_key="team-alpha",
        accessible_teams={"team-beta"},
    )

    assert decision.allowed is False
    assert decision.reason == "unverified_membership"


def test_github_identity_accepts_alias() -> None:
    identity = GitHubUserIdentity.model_validate(
        {
            "id": 42,
            "login": "hyperb1iss",
            "email": "alice@example.com",
        }
    )

    assert identity.github_id == 42
    assert identity.login == "hyperb1iss"


@pytest.mark.asyncio
async def test_auth_repositories_are_runtime_checkable_contracts() -> None:
    user = AuthUser(id=uuid4(), email="nova@example.com", name="Nova", github_id=7)
    organization = AuthOrganization(id=uuid4(), name="Sibyl", slug="sibyl")
    membership = AuthMembership(
        id=uuid4(),
        organization_id=organization.id,
        user_id=user.id,
        role=OrganizationRole.ADMIN,
    )
    session = AuthSession(
        id=uuid4(),
        user_id=user.id,
        organization_id=organization.id,
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )

    user_repo = FakeUserRepository(user)
    organization_repo = FakeOrganizationRepository(organization)
    membership_repo = FakeOrganizationMembershipRepository(membership)
    session_repo = FakeSessionRepository(session)

    assert isinstance(user_repo, UserRepository)
    assert isinstance(organization_repo, OrganizationRepository)
    assert isinstance(membership_repo, OrganizationMembershipRepository)
    assert isinstance(session_repo, SessionRepository)

    github_identity = GitHubUserIdentity(id=9, login="nova", email="nova@example.com")
    updated = await user_repo.upsert_from_github(github_identity, is_admin=True)
    listed_sessions = await session_repo.list_user_sessions(user.id)

    assert updated.github_id == 9
    assert updated.is_admin is True
    assert await organization_repo.get_by_slug("sibyl") == organization
    assert await membership_repo.get_for_user(organization.id, user.id) == membership
    assert listed_sessions == [session]
