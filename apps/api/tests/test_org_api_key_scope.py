"""Organization-level routes refuse an API key narrowed to projects or memory spaces.

A narrowed key reaches only its projects and memory spaces. Every route here
reaches past them: who belongs to the organization and with what role,
minting keys or sessions, the account's login identity, memory spaces, the
documentation every project reads, the audit log, jobs, debug queries, and
backup, restore and backfills. Each refuses a narrowed key with
the bots routes' 403 ``api_key_scope_denied``, and a session or an
unrestricted key reaches the handler exactly as before.

Each guarded route's first runtime call is stubbed to raise a sentinel, so a
request that reaches it has provably passed every guard without the test
faking each route's result. The coverage test classifies every mutating route
on these routers, so a route added later fails until someone picks its rule.
"""

from __future__ import annotations

from types import ModuleType
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from sibyl import coordination, jobs as jobs_package
from sibyl.api.routes import (
    admin,
    auth as auth_routes,
    backups,
    crawler,
    jobs,
    memory_raw,
    memory_spaces,
    org_invitations,
    org_members,
    orgs,
    rag,
    settings as settings_routes,
    users,
)
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import (
    get_auth_context,
    get_current_org_role,
    get_current_organization,
    get_current_user,
)
from sibyl.jobs import queue as job_queue
from sibyl.persistence import organization_runtime
from sibyl_core.auth import OrganizationRole
from sibyl_core.tools import admin as core_admin, core as core_tools
from tests.harness.auth import DEFAULT_ORG_ID, stub_auth_context

KEY_ID = "00000000-0000-0000-0000-00000000d004"
MEMBER_ID = UUID("00000000-0000-0000-0000-000000000333")
SPACE_ID = UUID("00000000-0000-0000-0000-00000000a5a5")
INVITATION_ID = UUID("00000000-0000-0000-0000-0000000011e1")
SLUG = "sibyl"
BACKUP_ID = "backup_alpha"

_REACHED = "runtime_reached"

_ROUTERS: tuple[APIRouter, ...] = (
    orgs.router,
    org_members.router,
    org_invitations.router,
    org_invitations.invitations_router,
    auth_routes.router,
    backups.router,
    admin.router,
    users.router,
    settings_routes.router,
    crawler.router,
    jobs.router,
    memory_raw.router,
    memory_spaces.router,
    rag.router,
)

_RESTORE_BODY = {
    "backup_data": {
        "version": "1",
        "created_at": "2026-12-02T00:00:00Z",
        "organization_id": str(DEFAULT_ORG_ID),
        "entity_count": 0,
        "relationship_count": 0,
        "entities": [],
        "relationships": [],
    }
}

type _Stub = tuple[ModuleType, str]
type _Route = tuple[str, str]

# (method, path) -> (body, the runtime call the handler reaches first).
_GUARDED: dict[_Route, tuple[object, _Stub]] = {
    ("POST", "/orgs"): ({"name": "Guild"}, (organization_runtime, "create_org")),
    ("PATCH", "/orgs/{slug}"): ({"name": "Guild"}, (organization_runtime, "update_org")),
    ("DELETE", "/orgs/{slug}"): (None, (organization_runtime, "delete_org")),
    ("POST", "/orgs/{slug}/switch"): (None, (organization_runtime, "switch_org")),
    ("POST", "/orgs/{slug}/members"): (
        {"user_id": str(MEMBER_ID), "role": OrganizationRole.ADMIN.value},
        (organization_runtime, "add_org_member"),
    ),
    ("PATCH", "/orgs/{slug}/members/{user_id}"): (
        {"role": OrganizationRole.ADMIN.value},
        (organization_runtime, "update_org_member_role"),
    ),
    ("DELETE", "/orgs/{slug}/members/{user_id}"): (
        None,
        (organization_runtime, "remove_org_member"),
    ),
    ("POST", "/orgs/{slug}/invitations"): (
        {"email": "nova@example.test", "role": OrganizationRole.ADMIN.value},
        (organization_runtime, "create_org_invitation"),
    ),
    ("DELETE", "/orgs/{slug}/invitations/{invitation_id}"): (
        None,
        (organization_runtime, "delete_org_invitation"),
    ),
    ("POST", "/invitations/{token}/accept"): (
        None,
        (organization_runtime, "accept_org_invitation"),
    ),
    ("POST", "/auth/api-keys"): ({"name": "ci"}, (auth_routes, "create_api_key_for_user")),
    ("POST", "/auth/api-keys/{api_key_id}/revoke"): (
        None,
        (auth_routes, "revoke_api_key_for_user"),
    ),
    ("PATCH", "/auth/me"): ({"name": "Nova"}, (auth_routes, "update_auth_user")),
    ("GET", "/backups/settings"): (None, (backups, "load_backup_settings")),
    ("PATCH", "/backups/settings"): ({"enabled": True}, (backups, "save_backup_settings")),
    ("POST", "/backups"): ({}, (backups, "create_backup_record")),
    ("GET", "/backups"): (None, (backups, "list_backup_records")),
    ("POST", "/backups/cleanup"): ({}, (job_queue, "enqueue_backup_cleanup")),
    ("GET", "/backups/{backup_id}"): (None, (backups, "get_backup_record")),
    ("GET", "/backups/{backup_id}/download"): (None, (backups, "get_backup_record")),
    ("DELETE", "/backups/{backup_id}"): (None, (backups, "get_backup_record")),
    ("GET", "/backups/jobs/{job_id}"): (None, (job_queue, "get_job_status")),
    ("POST", "/admin/backup"): (None, (core_admin, "create_backup")),
    ("POST", "/admin/restore"): (_RESTORE_BODY, (core_admin, "restore_backup")),
    ("POST", "/admin/backfill/task-project-relationships"): (
        {"dry_run": True},
        (core_admin, "backfill_task_project_relationships"),
    ),
    ("POST", "/admin/backfill/project-records"): (
        {"dry_run": True},
        (admin, "list_graph_projects_for_record_backfill"),
    ),
    ("GET", "/admin/audit"): (None, (admin, "list_audit_events")),
    ("GET", "/admin/audit/export"): (None, (admin, "list_audit_events")),
    ("GET", "/admin/dev-status"): (None, (core_tools, "get_health")),
    ("POST", "/admin/debug/query"): (
        {"cypher": "SELECT name FROM entity;"},
        (admin, "execute_debug_query"),
    ),
    ("POST", "/sources"): (
        {"name": "Docs", "url": "https://docs.example.test"},
        (crawler, "create_crawl_source_record"),
    ),
    ("PATCH", "/sources/{source_id}"): ({"name": "Docs"}, (crawler, "get_org_crawl_source")),
    ("DELETE", "/sources/{source_id}"): (None, (crawler, "delete_crawl_source_record")),
    ("DELETE", "/sources/documents/{document_id}"): (
        None,
        (crawler, "delete_crawled_document_record"),
    ),
    ("POST", "/sources/{source_id}/ingest"): ({}, (crawler, "get_org_crawl_source")),
    ("POST", "/sources/{source_id}/cancel"): (None, (crawler, "get_org_crawl_source")),
    ("POST", "/sources/{source_id}/sync"): (None, (crawler, "get_org_crawl_source")),
    ("POST", "/sources/link-graph"): ({}, (crawler, "_process_graph_linking")),
    ("POST", "/sources/{source_id}/link-graph"): ({}, (crawler, "_process_graph_linking")),
    ("PATCH", "/rag/pages/{document_id}"): (
        {"title": "Docs"},
        (rag, "get_crawled_document_for_org"),
    ),
    ("GET", "/jobs/health"): (None, (coordination, "get_coordination_health")),
    ("GET", "/jobs"): (None, (job_queue, "list_jobs")),
    ("POST", "/jobs/status"): ({"job_ids": ["job_alpha"]}, (jobs_package, "get_job_status")),
    ("POST", "/jobs/forgetting"): (None, (job_queue, "enqueue_priority_decay")),
    ("POST", "/jobs/reflection-dream"): (
        None,
        (job_queue, "enqueue_reflection_dream_cycle"),
    ),
    ("GET", "/jobs/{job_id}"): (None, (jobs_package, "get_job_status")),
    ("DELETE", "/jobs/{job_id}"): (None, (job_queue, "get_job_status")),
    ("GET", "/memory/audit"): (None, (memory_raw, "list_memory_audit_events")),
    ("GET", "/memory/spaces"): (None, (memory_spaces, "list_memory_spaces")),
    ("POST", "/memory/spaces"): (
        {"memory_scope": "private", "name": "Guild"},
        (memory_spaces, "create_memory_space"),
    ),
    ("GET", "/memory/spaces/{space_id}"): (None, (memory_spaces, "get_memory_space")),
    ("PATCH", "/memory/spaces/{space_id}"): (
        {"name": "Guild"},
        (memory_spaces, "update_memory_space"),
    ),
    ("POST", "/memory/spaces/{space_id}/members"): (
        {"principal_type": "user", "principal_id": str(MEMBER_ID)},
        (memory_spaces, "add_memory_space_member"),
    ),
    ("POST", "/memory/spaces/{space_id}/members/preview"): (
        {"target_principal_type": "user", "target_principal_id": str(MEMBER_ID)},
        (memory_spaces, "get_memory_space"),
    ),
}

# Mutating routes left open to a narrowed key, each with the reason.
_OPEN_MUTATIONS: dict[_Route, str] = {
    ("POST", "/auth/local/signup"): "unauthenticated sign-up; no key takes part",
    ("POST", "/auth/local/login"): "unauthenticated sign-in; no key takes part",
    ("POST", "/auth/device"): "starts a device sign-in that only a session approves",
    ("POST", "/auth/device/token"): "polls a device sign-in that only a session approves",
    ("POST", "/auth/device/verify"): "approval already refuses every API key",
    ("POST", "/auth/refresh"): "needs a refresh token, which a key never holds",
    ("POST", "/auth/logout"): "ends only the presented session",
    ("PATCH", "/users/me/profile"): "name, bio, timezone and avatar; no login identity",
    ("PATCH", "/users/me/preferences"): "display preferences only",
    ("POST", "/users/me/password"): "needs the current password, so it opens nothing new",
    ("POST", "/users/password/reset"): "unauthenticated reset keyed by an emailed token",
    ("POST", "/users/password/reset/confirm"): "unauthenticated reset keyed by an emailed token",
    ("DELETE", "/users/me/sessions"): "only ends the owner's own sessions",
    ("DELETE", "/users/me/sessions/{session_id}"): "only ends the owner's own session",
    ("DELETE", "/users/me"): "already refuses every API key",
    ("PATCH", "/settings"): "its own gate refuses a narrowed key, and is open in setup mode",
    ("DELETE", "/settings/{key}"): "its own gate refuses a narrowed key",
    ("POST", "/admin/write-test"): "doctor probe; writes and removes one node, no access",
    ("POST", "/rag/search"): "a search",
    ("POST", "/rag/code-examples"): "a search",
    ("POST", "/rag/hybrid-search"): "a search",
    ("POST", "/memory/raw"): "a memory write, held to the key's projects and spaces",
    ("POST", "/memory/raw/recall"): "a search, held to the key's projects and spaces",
    ("POST", "/memory/cite"): "marks memories used in a project the key reaches",
}

_MUTATING = frozenset({"POST", "PUT", "PATCH", "DELETE"})


def _routes() -> list[APIRoute]:
    return [route for router in _ROUTERS for route in router.routes if isinstance(route, APIRoute)]


def _carries_the_guard(route: APIRoute) -> bool:
    return any(
        getattr(dependency.call, "__qualname__", "").startswith("require_unbound_credential.")
        for dependency in route.dependant.dependencies
    )


def _url(path: str) -> str:
    return (
        path.replace("{slug}", SLUG)
        .replace("{user_id}", str(MEMBER_ID))
        .replace("{invitation_id}", str(INVITATION_ID))
        .replace("{token}", "invite-token")
        .replace("{api_key_id}", KEY_ID)
        .replace("{backup_id}", BACKUP_ID)
        .replace("{job_id}", "job_alpha")
        .replace("{space_id}", str(SPACE_ID))
        .replace("{source_id}", str(SPACE_ID))
        .replace("{document_id}", str(SPACE_ID))
    )


class _Harness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ctx: AuthContext = stub_auth_context(org_role=OrganizationRole.OWNER)
        self.stubs: dict[_Stub, AsyncMock] = {}
        for _body, (module, name) in _GUARDED.values():
            if (module, name) in self.stubs:
                continue
            stub = AsyncMock(side_effect=HTTPException(status_code=418, detail=_REACHED))
            self.stubs[(module, name)] = stub
            monkeypatch.setattr(module, name, stub)

        app = FastAPI()
        for router in _ROUTERS:
            app.include_router(router)
        app.dependency_overrides[get_auth_context] = lambda: self.ctx
        app.dependency_overrides[get_current_user] = lambda: self.ctx.user
        app.dependency_overrides[get_current_organization] = lambda: self.ctx.organization
        app.dependency_overrides[get_current_org_role] = lambda: self.ctx.org_role
        self.client = TestClient(app)

    def send(self, route: _Route) -> tuple[int, object]:
        method, path = route
        body, _stub = _GUARDED[route]
        response = self.client.request(method, _url(path), json=body)
        return response.status_code, response.json()

    def assert_untouched(self) -> None:
        for (_module, name), stub in self.stubs.items():
            assert not stub.await_count, f"{name} ran for a refused request"


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> _Harness:
    return _Harness(monkeypatch)


def _route_id(route: _Route) -> str:
    method, path = route
    return f"{method} {path}"


_GUARDED_ROUTES = list(_GUARDED)


def test_every_mutating_route_picks_a_rule() -> None:
    mutating = {
        (method, route.path)
        for route in _routes()
        for method in route.methods
        if method in _MUTATING
    }
    guarded_mutations = {route for route in _GUARDED if route[0] in _MUTATING}
    assert mutating == guarded_mutations | set(_OPEN_MUTATIONS)
    assert not guarded_mutations & set(_OPEN_MUTATIONS)


def test_exactly_the_guarded_routes_carry_the_guard() -> None:
    carrying = {
        (method, route.path)
        for route in _routes()
        if _carries_the_guard(route)
        for method in route.methods
    }
    assert carrying == set(_GUARDED)


@pytest.mark.parametrize("route", _GUARDED_ROUTES, ids=_route_id)
@pytest.mark.parametrize(
    "ctx",
    [
        pytest.param(
            stub_auth_context(
                org_role=OrganizationRole.OWNER,
                api_key_id=KEY_ID,
                api_key_project_ids=frozenset({"project_alpha"}),
            ),
            id="project-bound",
        ),
        pytest.param(
            stub_auth_context(
                org_role=OrganizationRole.OWNER,
                api_key_id=KEY_ID,
                api_key_project_ids=frozenset(),
            ),
            id="bound-to-no-projects",
        ),
        pytest.param(
            stub_auth_context(
                org_role=OrganizationRole.OWNER,
                api_key_id=KEY_ID,
                api_key_memory_space_ids=frozenset({str(SPACE_ID)}),
            ),
            id="memory-bound",
        ),
    ],
)
def test_a_narrowed_key_is_refused(harness: _Harness, route: _Route, ctx: AuthContext) -> None:
    harness.ctx = ctx

    status_code, body = harness.send(route)

    assert status_code == 403
    assert isinstance(body, dict)
    detail = body["detail"]
    assert detail["error"] == "api_key_scope_denied"
    assert detail["message"].endswith("needs a session or an unrestricted API key.")
    harness.assert_untouched()


@pytest.mark.parametrize("route", _GUARDED_ROUTES, ids=_route_id)
@pytest.mark.parametrize(
    "ctx",
    [
        pytest.param(stub_auth_context(org_role=OrganizationRole.OWNER), id="session"),
        pytest.param(
            stub_auth_context(org_role=OrganizationRole.OWNER, api_key_id=KEY_ID),
            id="unrestricted-key",
        ),
    ],
)
def test_sessions_and_unrestricted_keys_reach_the_handler(
    harness: _Harness, route: _Route, ctx: AuthContext
) -> None:
    harness.ctx = ctx

    status_code, _body = harness.send(route)

    # Reaching the stub proves the request passed every guard. Handlers wrap a
    # runtime error in a status of their own, so the status is not the proof.
    _request_body, stub = _GUARDED[route]
    harness.stubs[stub].assert_awaited_once()
    assert status_code != 403
