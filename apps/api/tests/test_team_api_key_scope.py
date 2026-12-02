"""API-key project narrowing on the teams router.

A team's project link grants every member a role on that project and a share
of its memory, so the link routes follow the project members rule: a key
bound to projects changes links only for projects inside its binding, and a
key bound to memory spaces also needs the project's memory space. These drive
the real router through FastAPI so the checks run exactly as production wires
them.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from sibyl.api.routes import teams
from sibyl.auth import authorization
from sibyl.auth.api_key_common import api_key_memory_scope_key
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import (
    get_auth_context,
    get_current_org_role,
    get_current_organization,
)
from sibyl_core.auth import OrganizationRole, ProjectRole
from sibyl_core.models.memory_scope import MemoryScope
from tests.harness.auth import DEFAULT_ORG_ID, stub_auth_context

OWN = "project_alpha"
OTHER = "project_bravo"
OWN_UUID = UUID("00000000-0000-0000-0000-00000000a001")
OTHER_UUID = UUID("00000000-0000-0000-0000-00000000b002")
UNKNOWN_UUID = UUID("00000000-0000-0000-0000-00000000c003")
TEAM_ID = UUID("00000000-0000-0000-0000-00000000e005")
KEY_ID = "00000000-0000-0000-0000-00000000d004"
TEAM_REF = "memory-guild"
_NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)

_GRAPH_IDS_BY_UUID = {OWN_UUID: OWN, OTHER_UUID: OTHER}

_LINK_ACTIONS = ("link", "unlink")
_PRIVATE_ONLY = {api_key_memory_scope_key(MemoryScope.PRIVATE.value, None)}


def _narrowed_key(*, memory_scope_keys: set[str] | None = None) -> AuthContext:
    return stub_auth_context(
        org_role=OrganizationRole.ADMIN,
        api_key_id=KEY_ID,
        api_key_project_ids=frozenset({OWN}),
        api_key_memory_scope_keys=memory_scope_keys,
    )


def _project_memory_grant(graph_project_id: str) -> str:
    return api_key_memory_scope_key(MemoryScope.PROJECT.value, graph_project_id)


def _team_project_link(graph_project_id: str = OWN) -> SimpleNamespace:
    return SimpleNamespace(
        id=UUID("00000000-0000-0000-0000-00000000f006"),
        organization_id=DEFAULT_ORG_ID,
        team_id=TEAM_ID,
        project_id=OWN_UUID,
        graph_project_id=graph_project_id,
        role=ProjectRole.OWNER,
        created_at=_NOW,
        updated_at=_NOW,
    )


class _Harness:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.ctx: AuthContext = stub_auth_context(org_role=OrganizationRole.ADMIN)
        self.runtime = {
            "link": AsyncMock(return_value=_team_project_link()),
            "unlink": AsyncMock(return_value=True),
        }
        monkeypatch.setattr(teams, "runtime_link_team_project", self.runtime["link"])
        monkeypatch.setattr(teams, "runtime_unlink_team_project", self.runtime["unlink"])

        async def record_by_id(*, organization_id: UUID, project_id: UUID) -> SimpleNamespace:
            assert organization_id == DEFAULT_ORG_ID
            graph_project_id = _GRAPH_IDS_BY_UUID.get(project_id)
            if graph_project_id is None:
                raise HTTPException(status_code=404, detail="Project not found")
            return SimpleNamespace(graph_project_id=graph_project_id)

        self.record_by_id = AsyncMock(side_effect=record_by_id)
        monkeypatch.setattr(authorization, "get_project_record_by_id", self.record_by_id)

        app = FastAPI()
        app.include_router(teams.router)
        app.dependency_overrides[get_auth_context] = lambda: self.ctx
        app.dependency_overrides[get_current_organization] = lambda: self.ctx.organization
        app.dependency_overrides[get_current_org_role] = lambda: self.ctx.org_role
        self.client = TestClient(app)

    def send(self, action: str, project_id: str) -> tuple[int, object]:
        if action == "link":
            response = self.client.post(
                f"/teams/{TEAM_REF}/projects",
                json={"project_id": project_id, "role": ProjectRole.OWNER.value},
            )
        else:
            response = self.client.delete(f"/teams/{TEAM_REF}/projects/{project_id}")
        return response.status_code, response.json()

    def assert_no_runtime_call(self) -> None:
        for name, mock in self.runtime.items():
            assert not mock.await_count, f"{name} ran for a refused request"

    def assert_reached_runtime(self, action: str, project_id: str) -> None:
        runtime = self.runtime[action]
        runtime.assert_awaited_once()
        assert runtime.await_args.kwargs["team_ref"] == TEAM_REF
        assert runtime.await_args.kwargs["project_ref"] == project_id


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch) -> _Harness:
    return _Harness(monkeypatch)


@pytest.mark.parametrize("action", _LINK_ACTIONS)
@pytest.mark.parametrize(
    "project_id",
    [OTHER, str(OTHER_UUID), "project_missing", str(UNKNOWN_UUID), "not-a-project"],
)
def test_a_bound_key_is_refused_outside_its_projects(
    harness: _Harness, action: str, project_id: str
) -> None:
    harness.ctx = _narrowed_key()

    status_code, body = harness.send(action, project_id)

    assert status_code == 403
    assert body == {"detail": "project_scope_denied"}
    harness.assert_no_runtime_call()


@pytest.mark.parametrize("action", _LINK_ACTIONS)
@pytest.mark.parametrize("project_id", [OWN, str(OWN_UUID)])
def test_a_key_bound_to_no_projects_is_refused(
    harness: _Harness, action: str, project_id: str
) -> None:
    harness.ctx = stub_auth_context(
        org_role=OrganizationRole.ADMIN,
        api_key_id=KEY_ID,
        api_key_project_ids=frozenset(),
    )

    status_code, body = harness.send(action, project_id)

    assert status_code == 403
    assert body == {"detail": "project_scope_denied"}
    harness.assert_no_runtime_call()


@pytest.mark.parametrize("action", _LINK_ACTIONS)
@pytest.mark.parametrize("project_id", [OWN, str(OWN_UUID)])
def test_a_bound_key_changes_links_inside_its_binding(
    harness: _Harness, action: str, project_id: str
) -> None:
    harness.ctx = _narrowed_key()

    status_code, _body = harness.send(action, project_id)

    assert status_code == 200
    harness.assert_reached_runtime(action, project_id)


@pytest.mark.parametrize("action", _LINK_ACTIONS)
@pytest.mark.parametrize("project_id", [OTHER, str(OTHER_UUID)])
@pytest.mark.parametrize(
    "ctx",
    [
        pytest.param(stub_auth_context(org_role=OrganizationRole.ADMIN), id="session"),
        pytest.param(
            stub_auth_context(org_role=OrganizationRole.ADMIN, api_key_id=KEY_ID),
            id="unrestricted-key",
        ),
    ],
)
def test_sessions_and_unrestricted_keys_are_unchanged(
    harness: _Harness, action: str, project_id: str, ctx: AuthContext
) -> None:
    harness.ctx = ctx

    status_code, _body = harness.send(action, project_id)

    assert status_code == 200
    harness.assert_reached_runtime(action, project_id)
    harness.record_by_id.assert_not_awaited()


def test_the_org_role_gate_still_answers_first_for_a_member(harness: _Harness) -> None:
    harness.ctx = stub_auth_context(
        org_role=OrganizationRole.MEMBER,
        api_key_id=KEY_ID,
        api_key_project_ids=frozenset({OWN}),
    )

    status_code, body = harness.send("link", OWN)

    assert status_code == 403
    assert body == {"detail": "Forbidden"}
    harness.assert_no_runtime_call()


# --- Memory-space binding --------------------------------------------------


@pytest.mark.parametrize("action", _LINK_ACTIONS)
@pytest.mark.parametrize("project_id", [OWN, str(OWN_UUID)])
def test_a_link_change_needs_the_project_memory_space(
    harness: _Harness, action: str, project_id: str
) -> None:
    harness.ctx = _narrowed_key(memory_scope_keys=_PRIVATE_ONLY)

    status_code, body = harness.send(action, project_id)

    assert status_code == 403
    assert body == {"detail": "api_key_memory_space_denied"}
    harness.assert_no_runtime_call()


@pytest.mark.parametrize("action", _LINK_ACTIONS)
def test_another_projects_memory_space_does_not_count(harness: _Harness, action: str) -> None:
    harness.ctx = stub_auth_context(
        org_role=OrganizationRole.ADMIN,
        api_key_id=KEY_ID,
        api_key_memory_scope_keys={_project_memory_grant(OWN)},
    )

    status_code, body = harness.send(action, OTHER)

    assert status_code == 403
    assert body == {"detail": "api_key_memory_space_denied"}
    harness.assert_no_runtime_call()


@pytest.mark.parametrize("action", _LINK_ACTIONS)
@pytest.mark.parametrize("project_id", [OWN, str(OWN_UUID)])
def test_a_key_holding_the_project_memory_space_changes_links(
    harness: _Harness, action: str, project_id: str
) -> None:
    harness.ctx = _narrowed_key(memory_scope_keys={_project_memory_grant(OWN)})

    status_code, _body = harness.send(action, project_id)

    assert status_code == 200
    harness.assert_reached_runtime(action, project_id)


@pytest.mark.parametrize("action", _LINK_ACTIONS)
def test_project_binding_is_checked_before_the_memory_binding(
    harness: _Harness, action: str
) -> None:
    harness.ctx = _narrowed_key(memory_scope_keys={_project_memory_grant(OTHER)})

    status_code, body = harness.send(action, OTHER)

    assert status_code == 403
    assert body == {"detail": "project_scope_denied"}
    harness.assert_no_runtime_call()
