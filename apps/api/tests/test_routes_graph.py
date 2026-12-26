from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, patch
from uuid import UUID

import pytest
from fastapi import HTTPException

from sibyl.api.routes import graph as graph_routes
from sibyl.api.schemas import SubgraphRequest
from sibyl.auth.context import AuthContext
from sibyl_core.models.entities import EntityType, Relationship, RelationshipType
from tests.harness.auth import stub_auth_context


def _org() -> SimpleNamespace:
    return SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"), slug="example")


def _ctx() -> AuthContext:
    return stub_auth_context()


# The reader every route below answers, and the writer of its unscoped rows.
READER = str(_ctx().user.id)


def _accessible_projects(*project_ids: str):
    return patch(
        "sibyl.api.routes.graph.list_accessible_project_graph_ids",
        AsyncMock(return_value=set(project_ids)),
    )


@pytest.fixture(autouse=True)
def stored_graph_rows(monkeypatch):
    """Keep route scope controls on their stored-row doubles.

    Protected ancestry and source replacement run against the native runtime
    in the graph availability and community source-retirement controls.
    """

    async def available(org, ids, *, source_visible=None, **_read_options):
        runtime = await graph_routes.get_entity_graph_runtime(org)
        manager = runtime.entity_manager
        if hasattr(manager, "get_many"):
            rows = await manager.get_many(ids)
        elif hasattr(manager, "get"):
            rows = [await manager.get(identity) for identity in ids]
        else:
            rows = manager.list_all.return_value
        return {row.id: row for row in rows if row is not None and row.id in ids}

    monkeypatch.setattr(graph_routes, "available_graph_entities", available)

    async def current_entities(runtime, org, ids, **reader):
        from functools import partial

        visible = partial(graph_routes._graph_entity_visible, **reader)
        current = await available(org, ids, source_visible=visible)
        return {identifier: row for identifier, row in current.items() if visible(row)}

    monkeypatch.setattr(graph_routes, "_current_entities", current_entities)

    async def current_relationships(runtime, org, rows):
        return rows

    original_current_relationships = graph_routes._current_relationships
    monkeypatch.setattr(graph_routes, "_current_relationships", current_relationships)

    async def current_view(runtime, org, ids, relationships, **reader):
        current = await current_entities(runtime, org, ids, **reader)
        return current, relationships

    monkeypatch.setattr(graph_routes, "_current_view", current_view)
    return original_current_relationships


class TestGraphRoutes:
    @pytest.mark.asyncio
    async def test_get_all_edges_filters_unavailable_relationships(
        self, monkeypatch, stored_graph_rows
    ) -> None:
        relationships = [
            Relationship(
                id=identity,
                source_id="task-1",
                target_id="project-1",
                relationship_type=RelationshipType.BELONGS_TO,
            )
            for identity in ("current", "unavailable")
        ]
        runtime = SimpleNamespace(
            client=object(),
            relationship_manager=SimpleNamespace(list_all=AsyncMock(return_value=relationships)),
            entity_manager=SimpleNamespace(
                get_many=AsyncMock(
                    return_value=[
                        SimpleNamespace(id="task-1", created_by=READER, metadata={}),
                        SimpleNamespace(id="project-1", created_by=READER, metadata={}),
                    ]
                )
            ),
        )
        available = AsyncMock(return_value={"current": relationships[0]})
        monkeypatch.setattr(graph_routes, "_current_relationships", stored_graph_rows)
        monkeypatch.setattr(graph_routes, "available_graph_relationships", available)
        monkeypatch.setattr(
            graph_routes, "get_entity_graph_runtime", AsyncMock(return_value=runtime)
        )
        with _accessible_projects():
            edges = await graph_routes.get_all_edges(
                org=_org(), ctx=_ctx(), relationship_types=None, limit=25, offset=0
            )

        assert [edge.id for edge in edges] == ["current"]
        available.assert_awaited_once_with(str(_org().id), ["current", "unavailable"], runtime=ANY)

    @pytest.mark.asyncio
    async def test_debug_graph_uses_entity_graph_runtime(self) -> None:
        runtime = SimpleNamespace(
            entity_manager=SimpleNamespace(
                list_all=AsyncMock(
                    return_value=[
                        SimpleNamespace(id="task-1", created_by=READER),
                        SimpleNamespace(id="project-1", created_by=READER),
                    ]
                )
            ),
            relationship_manager=SimpleNamespace(
                list_all=AsyncMock(
                    return_value=[
                        Relationship(
                            id="to-project-1",
                            source_id="task-1",
                            target_id="project-1",
                            relationship_type=RelationshipType.BELONGS_TO,
                        ),
                        Relationship(
                            id="to-missing",
                            source_id="task-1",
                            target_id="missing",
                            relationship_type=RelationshipType.BELONGS_TO,
                        ),
                    ]
                )
            ),
        )

        with (
            patch(
                "sibyl.api.routes.graph.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            _accessible_projects(),
        ):
            result = await graph_routes.debug_graph(org=_org(), ctx=_ctx())

        assert result["node_count"] == 2
        assert result["edge_count"] == 1
        assert result["matching_edges"] == 1
        runtime.entity_manager.list_all.assert_awaited_once_with(
            limit=1000,
            offset=0,
            include_archived=True,
        )
        runtime.relationship_manager.list_all.assert_awaited_once_with(limit=1000)

    @pytest.mark.asyncio
    async def test_get_all_nodes_uses_entity_graph_runtime(self) -> None:
        runtime = SimpleNamespace(
            entity_manager=SimpleNamespace(
                list_all=AsyncMock(
                    return_value=[
                        SimpleNamespace(
                            id="task-1",
                            entity_type=EntityType.TASK,
                            created_by=READER,
                            name="Task One",
                            description="Center node",
                        )
                    ]
                )
            ),
        )
        adapter = SimpleNamespace(get_connection_counts=AsyncMock(return_value={"task-1": 2}))

        with (
            patch(
                "sibyl.api.routes.graph.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch(
                "sibyl.api.routes.graph.get_graph_query_adapter",
                AsyncMock(return_value=adapter),
            ),
            _accessible_projects(),
        ):
            nodes = await graph_routes.get_all_nodes(
                org=_org(),
                ctx=_ctx(),
                types=[EntityType.TASK],
                limit=25,
                offset=0,
            )

        assert len(nodes) == 1
        assert nodes[0].id == "task-1"
        assert nodes[0].metadata["connections"] == 2
        runtime.entity_manager.list_all.assert_awaited_once_with(
            limit=200,
            offset=0,
            include_archived=True,
        )
        adapter.get_connection_counts.assert_awaited_once_with(["task-1"], entity_visible=ANY)

    @pytest.mark.asyncio
    async def test_get_all_edges_uses_entity_graph_runtime(self) -> None:
        runtime = SimpleNamespace(
            relationship_manager=SimpleNamespace(
                list_all=AsyncMock(
                    return_value=[
                        Relationship(
                            id="rel-1",
                            source_id="task-1",
                            target_id="project-1",
                            relationship_type=RelationshipType.BELONGS_TO,
                        )
                    ]
                )
            ),
            entity_manager=SimpleNamespace(
                get_many=AsyncMock(
                    return_value=[
                        SimpleNamespace(id="task-1", created_by=READER, metadata={}),
                        SimpleNamespace(id="project-1", created_by=READER, metadata={}),
                    ]
                )
            ),
        )

        with (
            patch(
                "sibyl.api.routes.graph.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            _accessible_projects(),
        ):
            edges = await graph_routes.get_all_edges(
                org=_org(),
                ctx=_ctx(),
                relationship_types=[RelationshipType.BELONGS_TO],
                limit=25,
                offset=5,
            )

        assert len(edges) == 1
        assert edges[0].source == "task-1"
        assert edges[0].target == "project-1"
        runtime.relationship_manager.list_all.assert_awaited_once_with(
            relationship_types=[RelationshipType.BELONGS_TO],
            limit=25,
            offset=5,
        )

    @pytest.mark.asyncio
    async def test_get_subgraph_uses_entity_graph_runtime(self) -> None:
        center = SimpleNamespace(
            id="task-1",
            entity_type=EntityType.TASK,
            created_by=READER,
            name="Task One",
            description="Center node",
        )
        related = SimpleNamespace(
            id="project-1",
            entity_type=EntityType.PROJECT,
            name="Project One",
            description="Related node",
        )
        relationship = Relationship(
            id="rel-1",
            source_id="task-1",
            target_id="project-1",
            relationship_type=RelationshipType.BELONGS_TO,
        )
        entities = {"task-1": center, "project-1": related}
        neighbours = {"task-1": [(related, relationship)], "project-1": [(center, relationship)]}
        runtime = SimpleNamespace(
            entity_manager=SimpleNamespace(
                get=AsyncMock(side_effect=lambda entity_id: entities[entity_id]),
            ),
            relationship_manager=SimpleNamespace(
                get_related_entities_batch=AsyncMock(
                    side_effect=lambda ids, **_: {seed: neighbours[seed] for seed in ids}
                ),
            ),
        )

        with (
            patch(
                "sibyl.api.routes.graph.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            _accessible_projects("project-1"),
        ):
            result = await graph_routes.get_subgraph(
                SubgraphRequest(entity_id="task-1", depth=1, max_nodes=10),
                org=_org(),
                ctx=_ctx(),
            )

        assert result.node_count == 2
        assert result.edge_count == 1
        assert {node.id for node in result.nodes} == {"task-1", "project-1"}
        # One neighbour read per frontier, never one per visited node.
        batch = runtime.relationship_manager.get_related_entities_batch
        assert batch.await_count == 2
        assert batch.await_args_list[0].args == (["task-1"],)
        assert batch.await_args_list[1].args == (["project-1"],)
        assert all(
            call.kwargs == {"relationship_types": None, "limit_per_entity": 50}
            for call in batch.await_args_list
        )

    @pytest.mark.asyncio
    async def test_get_full_graph_uses_entity_graph_runtime(self) -> None:
        runtime = SimpleNamespace(
            entity_manager=SimpleNamespace(
                list_all=AsyncMock(
                    return_value=[
                        SimpleNamespace(
                            id="task-1",
                            entity_type=EntityType.TASK,
                            created_by=READER,
                            name="Task One",
                        ),
                        SimpleNamespace(
                            id="project-1",
                            entity_type=EntityType.PROJECT,
                            name="Project One",
                        ),
                    ]
                )
            ),
        )
        adapter = SimpleNamespace(
            list_relationships_for_entities=AsyncMock(
                return_value=[
                    Relationship(
                        id="rel-1",
                        source_id="task-1",
                        target_id="project-1",
                        relationship_type=RelationshipType.BELONGS_TO,
                    )
                ]
            )
        )

        with (
            patch(
                "sibyl.api.routes.graph.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch(
                "sibyl.api.routes.graph.get_graph_query_adapter",
                AsyncMock(return_value=adapter),
            ),
            _accessible_projects("project-1"),
        ):
            result = await graph_routes.get_full_graph(
                org=_org(),
                ctx=_ctx(),
                types=[EntityType.TASK, EntityType.PROJECT],
                max_nodes=50,
                max_edges=75,
            )

        assert result.node_count == 2
        assert result.edge_count == 1
        runtime.entity_manager.list_all.assert_awaited_once_with(
            limit=200,
            offset=0,
            include_archived=True,
        )
        adapter.list_relationships_for_entities.assert_awaited_once_with(
            {"task-1", "project-1"},
            limit=75,
            offset=0,
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("live_count", [0, 1, 2])
    async def test_full_graph_fills_budget_after_current_and_scope_filters(
        self, monkeypatch, stored_graph_rows, live_count
    ) -> None:
        def relationship(identity, **metadata):
            return Relationship(
                id=identity,
                source_id="task-1",
                target_id="project-1",
                relationship_type=RelationshipType.BELONGS_TO,
                metadata=metadata,
            )

        stale = relationship("stale")
        hidden = relationship("hidden", project_id="hidden-project")
        first = relationship("first")
        second = relationship("second")
        runtime = SimpleNamespace(
            client=object(),
            relationship_manager=object(),
            entity_manager=SimpleNamespace(
                list_all=AsyncMock(
                    return_value=[
                        SimpleNamespace(
                            id="task-1", entity_type=EntityType.TASK, name="Task", created_by=READER
                        ),
                        SimpleNamespace(
                            id="project-1", entity_type=EntityType.PROJECT, name="Project"
                        ),
                    ]
                )
            ),
        )
        live = [first, second][:live_count]
        adapter = SimpleNamespace(
            list_relationships_for_entities=AsyncMock(side_effect=[[stale, hidden], live])
        )
        current = AsyncMock(
            side_effect=[
                {"hidden": hidden},
                {row.id: row for row in live},
                {row.id: row for row in live},
            ]
        )
        monkeypatch.setattr(graph_routes, "_current_relationships", stored_graph_rows)
        monkeypatch.setattr(graph_routes, "available_graph_relationships", current)
        monkeypatch.setattr(
            graph_routes, "get_entity_graph_runtime", AsyncMock(return_value=runtime)
        )
        monkeypatch.setattr(
            graph_routes, "get_graph_query_adapter", AsyncMock(return_value=adapter)
        )
        with _accessible_projects("project-1"):
            result = await graph_routes.get_full_graph(
                org=_org(), ctx=_ctx(), types=None, max_nodes=50, max_edges=2
            )
        assert [edge.id for edge in result.edges] == [row.id for row in live]
        assert adapter.list_relationships_for_entities.await_count == 2
        assert [
            call.kwargs.get("offset", 0)
            for call in adapter.list_relationships_for_entities.await_args_list
        ] == [0, 2]
        assert current.await_count == (3 if live_count else 1)
        if live_count:
            assert current.await_args.args[1] == [row.id for row in live]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("route", [graph_routes.get_graph_map, graph_routes.get_graph_stats])
    async def test_whole_graph_work_stops_when_the_client_disconnects(
        self, monkeypatch: pytest.MonkeyPatch, route
    ) -> None:
        runtime = SimpleNamespace(client=object())
        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def abandoned_graph(*args, **kwargs):
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            raise AssertionError("graph work should have been cancelled")

        request = SimpleNamespace(is_disconnected=AsyncMock(return_value=True))
        ctx = _ctx()
        members = {"user": ctx.user} if route is graph_routes.get_graph_map else {}
        monkeypatch.setattr(graph_routes, "_DISCONNECT_POLL_SECONDS", 0.01)
        with (
            patch(
                "sibyl.api.routes.graph.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch(
                "sibyl.api.routes.graph.organization_runtime.list_org_members",
                AsyncMock(return_value=[]),
            ),
            patch(
                "sibyl_core.services.graph_community_snapshot._get_visible_graph_snapshot",
                abandoned_graph,
            ),
            _accessible_projects(),
            pytest.raises(HTTPException) as excinfo,
        ):
            await route(org=_org(), ctx=ctx, request=request, **members)

        assert excinfo.value.status_code == 499
        assert started.is_set()
        assert cancelled.is_set()

    @pytest.mark.asyncio
    async def test_nodes_hide_a_co_members_private_memory(self) -> None:
        """A visualization node carries the entity's label and metadata bag.

        Graph endpoints took no reader identity at all, so every private
        memory in the organization reached the picture as a readable title.
        """
        private = SimpleNamespace(
            id="decision_private",
            entity_type=EntityType.EPISODE,
            name="Private decision",
            description="secret rationale",
            metadata={"memory_scope": "private", "principal_id": "victim"},
        )
        shared = SimpleNamespace(
            id="episode_shared",
            entity_type=EntityType.EPISODE,
            name="Shared episode",
            description="org visible",
            created_by=READER,
            metadata={},
        )
        runtime = SimpleNamespace(
            entity_manager=SimpleNamespace(
                list_all=AsyncMock(return_value=[private, shared]),
            ),
        )
        adapter = SimpleNamespace(get_connection_counts=AsyncMock(return_value={}))

        with (
            patch(
                "sibyl.api.routes.graph.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch(
                "sibyl.api.routes.graph.get_graph_query_adapter",
                AsyncMock(return_value=adapter),
            ),
            _accessible_projects(),
        ):
            nodes = await graph_routes.get_all_nodes(
                org=_org(),
                ctx=_ctx(),
                types=None,
                limit=50,
                offset=0,
            )

        assert [node.id for node in nodes] == ["episode_shared"]

    @pytest.mark.asyncio
    async def test_edges_drop_an_edge_naming_a_private_endpoint(self) -> None:
        """An edge names both endpoints, so it discloses that a hidden row exists.

        Entity ids are a deterministic hash of title and category, which makes
        a disclosed id a confirmation oracle for a guessed title.
        """
        private = SimpleNamespace(
            id="decision_private",
            metadata={"memory_scope": "private", "principal_id": "victim"},
        )
        shared = SimpleNamespace(id="episode_shared", created_by=READER, metadata={})
        runtime = SimpleNamespace(
            relationship_manager=SimpleNamespace(
                list_all=AsyncMock(
                    return_value=[
                        Relationship(
                            id="rel-1",
                            source_id="decision_private",
                            target_id="episode_shared",
                            relationship_type=RelationshipType.RELATED_TO,
                        ),
                        Relationship(
                            id="rel-2",
                            source_id="episode_shared",
                            target_id="episode_shared",
                            relationship_type=RelationshipType.RELATED_TO,
                        ),
                    ]
                )
            ),
            entity_manager=SimpleNamespace(
                get_many=AsyncMock(return_value=[private, shared]),
            ),
        )

        with (
            patch(
                "sibyl.api.routes.graph.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            _accessible_projects(),
        ):
            edges = await graph_routes.get_all_edges(
                org=_org(),
                ctx=_ctx(),
                relationship_types=None,
                limit=100,
                offset=0,
            )

        assert [edge.id for edge in edges] == ["rel-2"]
        assert "decision_private" not in str(edges)

    @pytest.mark.asyncio
    async def test_subgraph_refuses_a_co_members_private_center(self) -> None:
        private = SimpleNamespace(
            id="decision_private",
            entity_type=EntityType.EPISODE,
            name="Private decision",
            description="secret rationale",
            metadata={"memory_scope": "private", "principal_id": "victim"},
        )
        runtime = SimpleNamespace(
            entity_manager=SimpleNamespace(get=AsyncMock(return_value=private)),
            relationship_manager=SimpleNamespace(
                get_related_entities_batch=AsyncMock(return_value={})
            ),
        )

        with (
            patch(
                "sibyl.api.routes.graph.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            _accessible_projects(),
            pytest.raises(HTTPException) as excinfo,
        ):
            await graph_routes.get_subgraph(
                SubgraphRequest(entity_id="decision_private", depth=1, max_nodes=10),
                org=_org(),
                ctx=_ctx(),
            )

        assert excinfo.value.status_code == 404

    @pytest.mark.asyncio
    async def test_subgraph_drops_edges_naming_a_private_neighbour(self) -> None:
        """An edge to a hidden node still discloses that the row exists."""
        center = SimpleNamespace(
            id="task-1",
            entity_type=EntityType.TASK,
            name="Center",
            description="Center node",
            created_by=READER,
            metadata={},
        )
        private = SimpleNamespace(
            id="decision_private",
            entity_type=EntityType.EPISODE,
            name="Private decision",
            description="secret rationale",
            metadata={"memory_scope": "private", "principal_id": "victim"},
        )
        relationship = Relationship(
            id="rel-1",
            source_id="task-1",
            target_id="decision_private",
            relationship_type=RelationshipType.RELATED_TO,
        )
        entities = {"task-1": center, "decision_private": private}
        runtime = SimpleNamespace(
            entity_manager=SimpleNamespace(
                get=AsyncMock(side_effect=lambda entity_id: entities[entity_id]),
            ),
            relationship_manager=SimpleNamespace(
                get_related_entities_batch=AsyncMock(
                    return_value={"task-1": [(private, relationship)]}
                ),
            ),
        )

        with (
            patch(
                "sibyl.api.routes.graph.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            _accessible_projects(),
        ):
            result = await graph_routes.get_subgraph(
                SubgraphRequest(entity_id="task-1", depth=1, max_nodes=10),
                org=_org(),
                ctx=_ctx(),
            )

        assert [node.id for node in result.nodes] == ["task-1"]
        assert result.edges == []
