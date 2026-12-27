"""Scope enforcement exercised through the real HTTP request path.

Every other scope test in this suite calls route functions directly, which
skips routing, dependency resolution and response serialization — the layers
where a missing reader or an unstamped payload actually arrives. These drive a
TestClient so a request crosses all of them, substituting only the auth
dependencies and the graph client.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sibyl.api.routes.metrics import OrgTaskRollups
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import (
    get_auth_context,
    get_current_org_role,
    get_current_organization,
)
from sibyl_core.auth import AuthOrganization, AuthUser, OrganizationRole
from sibyl_core.auth.memory_policy import memory_scope_policy_key
from sibyl_core.models.entities import EntityType
from sibyl_core.models.memory_scope import MemoryScope

ORG_ID = UUID("00000000-0000-0000-0000-000000000111")
OWNER_ID = UUID("00000000-0000-0000-0000-0000000000aa")
OUTSIDER_ID = UUID("00000000-0000-0000-0000-0000000000bb")
PROJECT_ID = "project_shared"
SECRET_NAME = "Acquisition target is Initech"
SECRET_TEXT = "board voted 5-2, do not disclose"


def _org() -> AuthOrganization:
    return AuthOrganization(id=ORG_ID, name="Sibyl", slug="sibyl")


def _ctx_for(user_id: UUID) -> AuthContext:
    return AuthContext(
        user=AuthUser(id=user_id, email=f"{user_id}@example.test"),
        organization=_org(),
        org_role=OrganizationRole.MEMBER,
    )


def _wire(router: Any, user_id: UUID) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_current_organization] = _org
    app.dependency_overrides[get_auth_context] = lambda: _ctx_for(user_id)
    app.dependency_overrides[get_current_org_role] = lambda: OrganizationRole.MEMBER
    return TestClient(app, raise_server_exceptions=False)


class TestTemporalWire:
    """POST /search/temporal returns endpoint names and the fact text.

    Unfiltered it was a whole-organization content dump: the widest read
    surface found in the sweep.
    """

    @staticmethod
    def _rows() -> list[dict[str, Any]]:
        return [
            {
                "edge_id": "edge-private",
                "name": "RELATED_TO",
                "fact": SECRET_TEXT,
                "source_id": "decision_private",
                "source_name": SECRET_NAME,
                "target_id": "episode_shared",
                "target_name": "Shared episode",
                "source_attributes": {
                    "memory_scope": "private",
                    "principal_id": str(OWNER_ID),
                },
                "target_attributes": {},
                "target_project_id": PROJECT_ID,
                "created_at": None,
                "expired_at": None,
                "valid_at": None,
                "invalid_at": None,
            },
            {
                "edge_id": "edge-shared",
                "name": "RELATED_TO",
                "fact": "project linkage",
                "source_id": "episode_shared",
                "source_name": "Shared episode",
                "target_id": "episode_other",
                "target_name": "Other shared",
                "source_attributes": {},
                "source_project_id": PROJECT_ID,
                "target_attributes": {},
                "target_project_id": PROJECT_ID,
                "created_at": None,
                "expired_at": None,
                "valid_at": None,
                "invalid_at": None,
            },
            # A row whose scope only its column records, and one that names no
            # audience at all: each is one member's own.
            {
                "edge_id": "edge-column-private",
                "name": "RELATED_TO",
                "fact": SECRET_TEXT,
                "source_id": "decision_column",
                "source_name": SECRET_NAME,
                "source_attributes": {"principal_id": str(OWNER_ID)},
                "source_memory_scope": "private",
                "target_id": "note_unscoped",
                "target_name": SECRET_NAME,
                "target_attributes": {},
                "target_created_by": str(OWNER_ID),
            },
            # A project row is gated by its own id.
            {
                "edge_id": "edge-hidden-project",
                "name": "BELONGS_TO",
                "fact": SECRET_TEXT,
                "source_id": "episode_shared",
                "source_name": "Shared episode",
                "source_attributes": {},
                "source_project_id": PROJECT_ID,
                "target_id": "project_hidden",
                "target_name": SECRET_NAME,
                "target_entity_type": "project",
                "target_attributes": {},
            },
        ]

    def _request(self, user_id: UUID):
        from sibyl.api.routes.search import router

        rows = self._rows()

        class _Client:
            async def execute_query(self, _query: str, **_params: object):
                return rows

        runtime = SimpleNamespace(client=_Client())
        with (
            patch(
                "sibyl_core.tools.temporal.get_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch(
                "sibyl.api.routes.search.list_accessible_project_graph_ids",
                AsyncMock(return_value={PROJECT_ID}),
            ),
            _wire(router, user_id) as client,
        ):
            return client.post(
                "/search/temporal",
                json={"mode": "timeline", "entity_id": "episode_shared", "limit": 50},
            )

    def test_non_owner_receives_no_private_edge(self) -> None:
        response = self._request(OUTSIDER_ID)

        assert response.status_code == 200
        assert [edge["id"] for edge in response.json()["edges"]] == ["edge-shared"]
        assert SECRET_NAME not in response.text
        assert SECRET_TEXT not in response.text

    def test_owner_still_receives_their_own_edge(self) -> None:
        response = self._request(OWNER_ID)

        assert response.status_code == 200
        assert [edge["id"] for edge in response.json()["edges"]] == [
            "edge-private",
            "edge-shared",
            "edge-column-private",
        ]

    def test_endpoint_metadata_never_reaches_the_response(self) -> None:
        """The endpoint fields are projected only to answer the scope question."""
        response = self._request(OWNER_ID)

        for field in ("entity_type", "attributes", "memory_scope", "project_id", "created_by"):
            assert field not in response.text


@pytest.mark.parametrize("user_id", [OUTSIDER_ID, OWNER_ID])
def test_temporal_wire_rejects_nothing_by_accident(user_id: UUID) -> None:
    """A scope filter that 500s or 403s would look like a fix but break the route."""
    response = TestTemporalWire()._request(user_id)

    assert response.status_code == 200


class TestRagRelatedEntitiesWire:
    """GET /rag/pages/{id}/entities returns entity names and descriptions."""

    def _request(self, user_id: UUID):
        from sibyl.api.routes.rag import router

        private = SimpleNamespace(
            id="decision_private",
            name=SECRET_NAME,
            description=SECRET_TEXT,
            content=SECRET_TEXT,
            entity_type=SimpleNamespace(value="episode"),
            created_by=str(OWNER_ID),
            metadata={"memory_scope": "private", "principal_id": str(OWNER_ID)},
        )
        unscoped = SimpleNamespace(
            id="note_unscoped",
            name="Loose note",
            description="no scope and no project",
            content="no scope and no project",
            entity_type=SimpleNamespace(value="note"),
            created_by=str(OWNER_ID),
            metadata={},
        )
        entity_manager = SimpleNamespace(
            search=AsyncMock(return_value=[(private, 0.9), (unscoped, 0.8)])
        )

        with (
            patch(
                "sibyl.api.routes.rag.get_entity_graph_runtime",
                AsyncMock(return_value=SimpleNamespace(entity_manager=entity_manager)),
            ),
            patch(
                "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
                AsyncMock(return_value=set()),
            ),
            patch("sibyl.api.routes.rag.get_content_read_session") as session,
            patch(
                "sibyl.api.routes.rag.get_crawled_document_for_org",
                AsyncMock(return_value=SimpleNamespace(title="Doc title")),
            ),
            _wire(router, user_id) as client,
        ):
            session.return_value.__aenter__ = AsyncMock(return_value=object())
            session.return_value.__aexit__ = AsyncMock(return_value=False)
            return client.get("/rag/pages/00000000-0000-0000-0000-0000000000cc/entities")

    def test_non_owner_sees_no_private_entity(self) -> None:
        response = self._request(OUTSIDER_ID)

        assert response.status_code == 200
        assert response.json()["entities"] == []

    def test_owner_still_sees_their_own_entity(self) -> None:
        response = self._request(OWNER_ID)

        assert response.status_code == 200
        assert [entity["id"] for entity in response.json()["entities"]] == [
            "decision_private",
            "note_unscoped",
        ]


class TestProjectMetricsWire:
    """GET /metrics/projects/{id} summarized any project for any org member."""

    def _request(self, *, member: bool):
        from sibyl.api.routes.metrics import router
        from sibyl.auth.errors import ProjectAccessDeniedError

        acl = (
            AsyncMock(return_value=None)
            if member
            else AsyncMock(side_effect=ProjectAccessDeniedError("proj-x", "viewer", None))
        )
        service = AsyncMock()
        service.get_entity.return_value = SimpleNamespace(
            id="proj-x", name="P", entity_type=EntityType.PROJECT, metadata={}
        )

        with (
            patch("sibyl.api.routes.entity_policy.verify_entity_project_access", acl),
            patch(
                "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
                AsyncMock(return_value=set()),
            ),
            patch(
                "sibyl.api.routes.metrics.get_knowledge_read_adapter",
                AsyncMock(return_value=service),
            ),
            patch(
                "sibyl.api.routes.metrics._load_task_rollups",
                AsyncMock(return_value=OrgTaskRollups((), (), (), (), ())),
            ),
            _wire(router, OUTSIDER_ID) as client,
        ):
            return client.get("/metrics/projects/proj-x")

    def test_non_member_is_refused(self) -> None:
        assert self._request(member=False).status_code == 403

    def test_member_still_gets_metrics(self) -> None:
        assert self._request(member=True).status_code == 200


class TestRestrictedApiKeyWire:
    """A narrowed API key must not regain a memory space by another route.

    `private_scope_granted` used to default True, so any call site that did not
    pass it silently granted private access. Only native retrieval passed it.
    """

    @staticmethod
    def _rows() -> list[dict[str, Any]]:
        return [
            {
                "edge_id": "edge-private",
                "name": "RELATED_TO",
                "fact": SECRET_TEXT,
                "source_id": "decision_private",
                "source_name": SECRET_NAME,
                "target_id": "episode_shared",
                "target_name": "Shared episode",
                "source_attributes": {
                    "memory_scope": "private",
                    "principal_id": str(OWNER_ID),
                },
                "target_attributes": {},
                "target_project_id": PROJECT_ID,
                "created_at": None,
                "expired_at": None,
                "valid_at": None,
                "invalid_at": None,
            }
        ]

    def _request(self, grants: set[str] | None):
        from sibyl.api.routes.search import router

        rows = self._rows()

        class _Client:
            async def execute_query(self, _query: str, **_params: object):
                return rows

        ctx = AuthContext(
            user=AuthUser(id=OWNER_ID, email="owner@example.test"),
            organization=_org(),
            org_role=OrganizationRole.MEMBER,
            api_key_memory_scope_keys=grants,
        )
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_current_organization] = _org
        app.dependency_overrides[get_auth_context] = lambda: ctx
        app.dependency_overrides[get_current_org_role] = lambda: OrganizationRole.MEMBER

        with (
            patch(
                "sibyl_core.tools.temporal.get_graph_runtime",
                AsyncMock(return_value=SimpleNamespace(client=_Client())),
            ),
            patch(
                "sibyl.api.routes.search.list_accessible_project_graph_ids",
                AsyncMock(return_value={PROJECT_ID}),
            ),
            TestClient(app, raise_server_exceptions=False) as client,
        ):
            return client.post(
                "/search/temporal",
                json={"mode": "timeline", "entity_id": "episode_shared"},
            )

    def test_project_only_key_cannot_read_its_owners_private_rows(self) -> None:
        from sibyl_core.auth.memory_policy import memory_scope_policy_key
        from sibyl_core.models.memory_scope import MemoryScope

        response = self._request({memory_scope_policy_key(MemoryScope.PROJECT, "proj-1")})

        assert response.status_code == 200
        assert SECRET_NAME not in response.text

    def test_key_granting_private_still_reads_them(self) -> None:
        from sibyl_core.auth.memory_policy import memory_scope_policy_key
        from sibyl_core.models.memory_scope import MemoryScope

        response = self._request({memory_scope_policy_key(MemoryScope.PRIVATE, str(OWNER_ID))})

        assert response.status_code == 200
        assert SECRET_NAME in response.text

    def test_full_session_is_unaffected(self) -> None:
        response = self._request(None)

        assert response.status_code == 200
        assert SECRET_NAME in response.text


class TestInaccessibleProjectWire:
    """Work items are deliberately unstamped, so their project is the gate."""

    def _nodes(self, accessible: set[str]):
        from sibyl.api.routes import graph as graph_routes
        from sibyl_core.models.entities import EntityType

        victim = SimpleNamespace(
            id="task_victim",
            entity_type=EntityType.TASK,
            name=SECRET_NAME,
            description=SECRET_TEXT,
            metadata={"project_id": "proj-victim"},
        )
        mine = SimpleNamespace(
            id="task_mine",
            entity_type=EntityType.TASK,
            name="My task",
            description="ordinary",
            metadata={"project_id": "proj-mine"},
        )
        runtime = SimpleNamespace(
            client=object(),
            entity_manager=SimpleNamespace(list_all=AsyncMock(return_value=[victim, mine])),
            relationship_manager=object(),
        )
        adapter = SimpleNamespace(get_connection_counts=AsyncMock(return_value={}))

        def rows_open_to(_org, _ids, *, reader, **_options):
            return {entity.id: entity for entity in [victim, mine] if reader.may_open(entity)}

        def view_open_to(_org, _ids, _edges, *, reader, **_options):
            return rows_open_to(_org, _ids, reader=reader), {}

        with (
            patch(
                "sibyl.api.routes.graph.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch(
                "sibyl.api.routes.graph.available_graph_entities",
                AsyncMock(side_effect=rows_open_to),
            ),
            patch(
                "sibyl.api.routes.graph.available_graph_view",
                AsyncMock(side_effect=view_open_to),
            ),
            patch(
                "sibyl.api.routes.graph.get_graph_query_adapter",
                AsyncMock(return_value=adapter),
            ),
            patch(
                "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
                AsyncMock(return_value=accessible),
            ),
            _wire(graph_routes.router, OUTSIDER_ID) as client,
        ):
            return client.get("/graph/nodes?limit=50")

    def test_nodes_exclude_a_project_the_reader_is_not_in(self) -> None:
        response = self._nodes({"proj-mine"})

        assert response.status_code == 200
        assert "task_victim" not in response.text
        assert SECRET_NAME not in response.text
        assert "task_mine" in response.text


class TestSynthesisOverMcpGrant:
    """MCP synthesis rendered private rows for a key that never granted them.

    The public functions were widened to accept the grant and the three MCP
    adapters were never connected to it, so the plumbing existed and carried
    nothing. `None` is not neutral here: memory_policy reads it as unrestricted
    session semantics, so omitting the argument granted private scope.

    This drives the MCP adapter and asserts the rendered output, not the
    resolver's return value — the previous adapter test asserted call kwargs it
    did not include, so it passed while the hole was open.
    """

    OWNER = "00000000-0000-0000-0000-0000000000aa"

    def _pack(self):
        from sibyl_core.models.context import (
            ContextFacet,
            ContextItem,
            ContextPack,
            ContextSection,
        )

        item = ContextItem(
            id="decision_private",
            type="decision",
            name=SECRET_NAME,
            content=SECRET_TEXT,
            score=0.9,
            facet=ContextFacet.DECISIONS,
            reason="seed",
            source="graph",
            metadata={"memory_scope": "private", "principal_id": self.OWNER},
        )
        return ContextPack(
            goal="ship",
            intent="decide",
            query="ship",
            domain=None,
            project=None,
            layer="recall",
            total_items=1,
            sections=[
                ContextSection(facet=ContextFacet.DECISIONS, title="Decisions", items=[item])
            ],
        )

    async def _render(self, grants: set[str] | None) -> str:
        import json

        import sibyl.mcp_tools.context as mcp_context_module
        import sibyl.mcp_tools.synthesis as synthesis_module
        from sibyl.mcp_tools.context import McpContext
        from sibyl_core.models.entities import Entity, EntityType
        from tests.harness.source_observations import observed_graph_sources

        ctx = McpContext(
            org_id="00000000-0000-0000-0000-000000000111",
            user_id=self.OWNER,
            scopes=["mcp"],
            api_key_memory_scope_keys=grants,
        )

        async def _context(**_kwargs: Any):
            return self._pack()

        async with observed_graph_sources(
            ctx.org_id,
            [
                Entity(
                    id="decision_private",
                    entity_type=EntityType.DECISION,
                    name=SECRET_NAME,
                    content=SECRET_TEXT,
                    metadata={"memory_scope": "private", "principal_id": self.OWNER},
                )
            ],
        ):
            with (
                patch.object(mcp_context_module, "require_context", AsyncMock(return_value=ctx)),
                patch.object(
                    mcp_context_module, "resolve_project_scope", AsyncMock(return_value=set())
                ),
                patch("sibyl_core.services.synthesis.default_context_pack", _context),
            ):
                plan = await synthesis_module._synthesis_mcp_plan(goal="ship", project=None)
            return json.dumps(plan, default=str)

    @pytest.mark.asyncio
    async def test_project_only_key_renders_no_private_row(self) -> None:
        rendered = await self._render({memory_scope_policy_key(MemoryScope.PROJECT, "proj-1")})

        assert SECRET_NAME not in rendered
        assert SECRET_TEXT not in rendered

    @pytest.mark.asyncio
    async def test_key_granting_private_still_renders_it(self) -> None:
        rendered = await self._render({memory_scope_policy_key(MemoryScope.PRIVATE, self.OWNER)})

        assert SECRET_NAME in rendered

    @pytest.mark.asyncio
    async def test_full_session_still_renders_it(self) -> None:
        assert SECRET_NAME in await self._render(None)


class TestGrantContractDrift:
    """A context without the grant field must raise, not read as unrestricted.

    Every site used to read the grant as
    ``getattr(ctx, "api_key_memory_scope_keys", None)``. The field is declared
    on both context dataclasses so the fallback never fired, but ``None`` is
    not neutral downstream — the read rule treats it as an unrestricted
    session — so a rename or a new context type that omitted the field would
    have turned every one of those reads into a silent full-session read.

    Direct attribute access makes that drift loud. This asserts the effect:
    the drifted context raises rather than rendering the private row.
    """

    OWNER = "00000000-0000-0000-0000-0000000000aa"

    class _DriftedContext:
        """A context type that forgot to carry the grant."""

        org_id = "00000000-0000-0000-0000-000000000111"
        user_id = "00000000-0000-0000-0000-0000000000aa"
        scopes = ("mcp",)
        api_key_project_ids = None

        def to_memory_policy_context(self, **_kwargs: Any):
            return None

    def _pack(self):
        from sibyl_core.models.context import (
            ContextFacet,
            ContextItem,
            ContextPack,
            ContextSection,
        )

        item = ContextItem(
            id="decision_private",
            type="decision",
            name=SECRET_NAME,
            content=SECRET_TEXT,
            score=0.9,
            facet=ContextFacet.DECISIONS,
            reason="seed",
            source="graph",
            metadata={"memory_scope": "private", "principal_id": self.OWNER},
        )
        return ContextPack(
            goal="ship",
            intent="decide",
            query="ship",
            domain=None,
            project=None,
            layer="recall",
            total_items=1,
            sections=[
                ContextSection(facet=ContextFacet.DECISIONS, title="Decisions", items=[item])
            ],
        )

    @pytest.mark.asyncio
    async def test_a_context_missing_the_grant_raises(self) -> None:
        import sibyl.mcp_tools.context as mcp_context_module
        import sibyl.mcp_tools.synthesis as synthesis_module

        async def _context(**_kwargs: Any):
            return self._pack()

        with (
            patch.object(
                mcp_context_module,
                "require_context",
                AsyncMock(return_value=self._DriftedContext()),
            ),
            patch.object(
                mcp_context_module, "resolve_project_scope", AsyncMock(return_value=set())
            ),
            patch("sibyl_core.services.synthesis.default_context_pack", _context),
            pytest.raises(AttributeError, match="api_key_memory_scope_keys"),
        ):
            await synthesis_module._synthesis_mcp_plan(goal="ship", project=None)

    def test_no_site_reads_the_grant_defensively(self) -> None:
        """The fallback is what made drift silent, so none may come back."""
        import pathlib

        import sibyl

        root = pathlib.Path(sibyl.__file__).parent
        offenders = [
            f"{path.relative_to(root)}:{lineno}"
            for path in root.rglob("*.py")
            for lineno, line in enumerate(path.read_text().splitlines(), start=1)
            if "getattr(" in line and '"api_key_memory_scope_keys"' in line
        ]

        assert offenders == [], (
            "read the grant directly so a missing field raises instead of "
            f"granting private scope: {offenders}"
        )


class TestScopedTaskListWire:
    """A member's scoped task list returns current rows from their project."""

    async def _scoped_list(self, *, project: str, monkeypatch: pytest.MonkeyPatch) -> Any:
        import importlib

        from sibyl.api.routes import search as search_routes
        from sibyl_core.auth import ProjectRole
        from sibyl_core.models.entities import Entity, EntityType
        from sibyl_core.services.graph import (
            EntityManager,
            RelationshipManager,
            SurrealGraphClient,
            prepare_graph_schema,
        )
        from sibyl_core.services.graph_runtime import GraphRuntime

        client = SurrealGraphClient(group_id=str(ORG_ID), url="memory://")
        await prepare_graph_schema(client)
        runtime = GraphRuntime(
            client,
            EntityManager(client, group_id=str(ORG_ID)),
            RelationshipManager(client, group_id=str(ORG_ID)),
        )
        try:
            for entity in (
                Entity(
                    id="task_mine",
                    entity_type=EntityType.TASK,
                    name="My task",
                    description="ordinary",
                    metadata={"project_id": "proj-mine"},
                ),
                Entity(
                    id="task_victim",
                    entity_type=EntityType.TASK,
                    name=SECRET_NAME,
                    description=SECRET_TEXT,
                    metadata={"project_id": "proj-victim"},
                ),
            ):
                await runtime.entity_manager.create_direct(entity, generate_embedding=False)
            monkeypatch.setattr(
                search_routes,
                "verify_entity_project_access",
                AsyncMock(return_value=ProjectRole.VIEWER),
            )
            monkeypatch.setattr(
                importlib.import_module("sibyl_core.tools.explore"),
                "get_graph_runtime",
                AsyncMock(return_value=runtime),
            )
            app = FastAPI()
            app.include_router(search_routes.router)
            app.dependency_overrides[get_current_organization] = _org
            app.dependency_overrides[get_auth_context] = lambda: _ctx_for(OWNER_ID)
            app.dependency_overrides[get_current_org_role] = lambda: OrganizationRole.MEMBER
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://fixture"
            ) as http:
                return await http.post(
                    "/search/explore",
                    json={"mode": "list", "types": ["task"], "project": project},
                )
        finally:
            await client.close()

    @pytest.mark.asyncio
    async def test_member_sees_their_project_tasks_in_a_scoped_list(self, monkeypatch) -> None:
        response = await self._scoped_list(project="proj-mine", monkeypatch=monkeypatch)

        assert response.status_code == 200
        assert "task_mine" in response.text

    @pytest.mark.asyncio
    async def test_scoped_list_still_drops_rows_from_an_unrequested_project(
        self, monkeypatch
    ) -> None:
        response = await self._scoped_list(project="proj-mine", monkeypatch=monkeypatch)

        assert response.status_code == 200
        assert "task_victim" not in response.text
        assert SECRET_NAME not in response.text
