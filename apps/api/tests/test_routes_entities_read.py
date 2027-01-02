from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID

import httpx
import pytest
from fastapi import HTTPException

from sibyl.api.routes import entities, epics
from sibyl.api.routes.entity_reads import (
    get_entity,
    should_fallback_to_document_entity,
    summarize_related_entities,
)
from sibyl.auth.context import AuthContext
from sibyl.auth.errors import ProjectAccessDeniedError
from sibyl.auth.jwt import create_access_token
from sibyl.persistence.content_common import DocumentEntityRecord
from sibyl.persistence.graph_runtime import GraphEntityStore
from sibyl_core.auth import ProjectRole
from sibyl_core.auth.memory_policy import memory_metadata_read_allowed
from sibyl_core.models.entities import (
    Entity,
    EntityType,
    Procedure,
    Relationship,
    RelationshipType,
)
from sibyl_core.services.graph_runtime import get_surreal_graph_runtime
from sibyl_core.services.graph_visibility import ReaderScope
from sibyl_core.storage import EntityBundle
from tests.harness.auth import stub_auth_context
from tests.test_public_membership_adapters import (
    public_membership_runtime as public_membership_runtime,  # noqa: PLC0414
)


class _AsyncContext:
    def __init__(self, value: object) -> None:
        self.value = value

    async def __aenter__(self) -> object:
        return self.value

    async def __aexit__(self, *args: object) -> None:
        return None


def _ctx() -> AuthContext:
    return stub_auth_context()


def _reader(user_id: str) -> ReaderScope:
    return ReaderScope(user_id=user_id, accessible_projects=set(), memory_grants=None)


@pytest.mark.parametrize(
    ("entity_id", "expected"),
    [
        ("00000000-0000-0000-0000-000000000111", True),
        ("deadbeef", True),
        ("task_deadbeef", False),
        ("project_deadbeef", False),
        ("epic_deadbeef", False),
        ("not-a-chunk-id", False),
    ],
)
def test_should_fallback_to_document_entity_requires_chunk_id_shape(
    entity_id: str,
    expected: bool,
) -> None:
    assert should_fallback_to_document_entity(entity_id) is expected


def test_graph_entity_store_hydrates_native_mapping_without_node_to_entity() -> None:
    store = GraphEntityStore(SimpleNamespace(), driver=object(), group_id="org-1")

    entity = store.entity_from_node(
        {
            "uuid": "procedure-1",
            "name": "Procedure",
            "entity_type": "procedure",
            "group_id": "org-1",
            "attributes": {"metadata": {"category": None}},
        }
    )

    assert isinstance(entity, Procedure)
    assert entity.id == "procedure-1"
    assert entity.category == ""


@pytest.mark.asyncio
async def test_get_entity_uses_knowledge_service_for_graph_entities() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    task = Entity(
        id="task-1",
        entity_type=EntityType.TASK,
        name="Ship the seam",
        created_by=_ctx().user_id,
        metadata={"priority": "high"},
    )
    project = Entity(
        id="project-1",
        entity_type=EntityType.PROJECT,
        name="Sibyl Native",
    )
    relationship = Relationship(
        id="rel-1",
        relationship_type=RelationshipType.BELONGS_TO,
        source_id="task-1",
        target_id="project-1",
    )
    service = AsyncMock()
    service.get_entity_bundle.return_value = EntityBundle(
        entity=task,
        relationships=[relationship],
        related_entities=[project],
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(),
        ) as get_entity_graph_runtime,
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project-1"}),
        ),
    ):
        response = await get_entity("task-1", org=org, ctx=_ctx(), service=service)

    assert response.id == "task-1"
    assert response.metadata["priority"] == "high"
    assert response.related is not None
    assert response.related[0].id == "project-1"
    assert response.related[0].relationship == "BELONGS_TO"
    service.get_entity_bundle.assert_awaited_once_with("task-1")
    get_entity_graph_runtime.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_entity_denies_private_memory_projection_for_non_owner() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    entity = Entity(
        id="person-1",
        entity_type=EntityType.PERSON,
        name="Private Person",
        description="secret",
        metadata={"memory_scope": "private", "scope_key": "different-user"},
    )
    service = AsyncMock()
    service.get_entity_bundle.return_value = EntityBundle(entity=entity)

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(),
        ),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project-1"}),
        ),
        pytest.raises(HTTPException) as exc,
    ):
        await get_entity("person-1", org=org, ctx=_ctx(), service=service)

    assert exc.value.status_code == 404


@pytest.mark.parametrize(
    "metadata",
    [
        pytest.param({"memory_scope": "team", "scope_key": "team-x"}, id="team"),
        pytest.param({"memory_scope": "delegated", "scope_key": "del-x"}, id="delegated"),
        pytest.param({"memory_scope": "agent", "scope_key": "agent-x"}, id="agent"),
        pytest.param({"memory_scope": "sooper_sekrit", "scope_key": "x"}, id="unrecognized"),
    ],
)
def test_entity_visibility_matches_the_search_rule_on_every_scope(
    metadata: dict[str, str],
) -> None:
    """A local copy served every scope it did not name to the whole org.

    Reading a row and finding it through search ask the same question, so a
    shape either implementation allows and the other refuses is reachable on
    one surface and hidden on the other.
    """
    reader = "reader-1"
    entity = SimpleNamespace(metadata=metadata)

    route_allows = _reader(reader).may_open(entity)
    search_allows = memory_metadata_read_allowed(
        metadata,
        principal_id=reader,
        row_author_id=None,
        accessible_projects=set(),
        private_scope_granted=True,
    )

    assert route_allows is False
    assert route_allows == search_allows


def test_related_summaries_hide_a_private_neighbour_but_keep_your_own() -> None:
    """A readable row must not become a pivot onto its private neighbours.

    Neighbour summaries carry the entity name, and they were screened by
    project membership alone — which a private memory, having no project,
    passes. Both constraints are orthogonal and both have to hold.
    """
    reader = "reader-1"
    others_private = SimpleNamespace(
        id="decision_private",
        name="Acquisition target is Initech",
        entity_type="episode",
        metadata={"memory_scope": "private", "principal_id": "victim"},
    )
    own_private = SimpleNamespace(
        id="decision_mine",
        name="My own note",
        entity_type="episode",
        metadata={"memory_scope": "private", "principal_id": reader},
    )
    others_unscoped = SimpleNamespace(
        id="episode_theirs",
        name="Their loose note",
        entity_type="episode",
        created_by="victim",
        metadata={},
    )
    own_unscoped = SimpleNamespace(
        id="episode_mine",
        name="My loose note",
        entity_type="episode",
        created_by=reader,
        metadata={},
    )
    neighbours = [others_private, own_private, others_unscoped, own_unscoped]
    relationships = [
        SimpleNamespace(
            source_id="task-1",
            target_id=neighbour.id,
            relationship_type="RELATED_TO",
        )
        for neighbour in neighbours
    ]

    summaries = summarize_related_entities(
        "task-1",
        related_entities=[row for row in neighbours if _reader(reader).may_open(row)],
        relationships=relationships,
    )

    assert [summary.id for summary in summaries or []] == ["decision_mine", "episode_mine"]
    assert "Acquisition target" not in str(summaries)


def test_entity_visibility_treats_scope_key_as_a_private_owner_channel() -> None:
    """`owner = principal_id or scope_key`, so both channels resolve an owner."""
    reader = "reader-1"
    owned = SimpleNamespace(metadata={"memory_scope": "private", "scope_key": reader})
    other = SimpleNamespace(metadata={"memory_scope": "private", "scope_key": "someone-else"})

    assert _reader(reader).may_open(owned) is True
    assert _reader(reader).may_open(other) is False


@pytest.mark.asyncio
async def test_get_entity_keeps_project_summary_enrichment() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    project = Entity(
        id="project-1",
        entity_type=EntityType.PROJECT,
        name="Sibyl Native",
        metadata={"status": "active"},
    )
    service = AsyncMock()
    service.get_entity_bundle.return_value = EntityBundle(entity=project)
    manager = MagicMock()
    manager.get_project_summary = AsyncMock(
        return_value={
            "total_tasks": 3,
            "status_counts": {"todo": 2, "doing": 1},
            "progress_pct": 33.3,
            "critical_tasks": [],
            "epics": [],
            "actionable_tasks": [
                {
                    "id": "task-1",
                    "name": "Ship graph seam",
                    "status": "doing",
                }
            ],
        }
    )
    runtime = SimpleNamespace(entity_manager=manager, relationship_manager=MagicMock())

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_policy.verify_entity_project_access",
            AsyncMock(),
        ),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project-1"}),
        ),
    ):
        response = await get_entity("project-1", org=org, ctx=_ctx(), service=service)

    assert response.id == "project-1"
    assert response.metadata["total_tasks"] == 3
    assert response.metadata["actionable_tasks"][0]["id"] == "task-1"
    assert response.related is not None
    assert response.related[0].id == "task-1"
    assert response.related[0].relationship == "doing"


@pytest.mark.asyncio
async def test_get_entity_summary_without_related_skips_bundle_loading() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    project = Entity(
        id="project-1",
        entity_type=EntityType.PROJECT,
        name="Sibyl Native",
        metadata={"status": "active"},
    )
    service = AsyncMock()
    service.get_entity.return_value = project
    manager = MagicMock()
    manager.get_project_summary = AsyncMock(
        return_value={
            "total_tasks": 1,
            "status_counts": {"doing": 1},
            "progress_pct": 0,
            "critical_tasks": [],
            "epics": [],
            "actionable_tasks": [
                {
                    "id": "task-1",
                    "name": "Ship graph seam",
                    "status": "doing",
                }
            ],
        }
    )
    runtime = SimpleNamespace(entity_manager=manager, relationship_manager=MagicMock())

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_policy.verify_entity_project_access",
            AsyncMock(),
        ),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project-1"}),
        ),
    ):
        response = await get_entity(
            "project-1",
            org=org,
            ctx=_ctx(),
            service=service,
            related_limit=0,
        )

    assert response.metadata["total_tasks"] == 1
    assert response.metadata["actionable_tasks"][0]["id"] == "task-1"
    assert response.related is None
    service.get_entity.assert_awaited_once_with("project-1")
    service.get_entity_bundle.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_entity_graph_mode_skips_bundle_loading() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    task = Entity(
        id="task-1",
        entity_type=EntityType.TASK,
        name="Ship the seam",
        created_by=_ctx().user_id,
        metadata={"priority": "high"},
    )
    service = AsyncMock()
    service.get_entity.return_value = task

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(),
        ) as get_entity_graph_runtime,
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value=set()),
        ),
    ):
        response = await get_entity(
            "task-1",
            org=org,
            ctx=_ctx(),
            service=service,
            include_summary=False,
            related_limit=0,
        )

    assert response.id == "task-1"
    assert response.metadata["priority"] == "high"
    assert response.related is None
    service.get_entity.assert_awaited_once_with("task-1")
    service.get_entity_bundle.assert_not_awaited()
    get_entity_graph_runtime.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_entity_skips_document_fallback_for_typed_graph_ids() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    service = AsyncMock()
    service.get_entity_bundle.return_value = None

    with (
        patch("sibyl.api.routes.entity_reads.get_content_read_session") as read_session,
        patch(
            "sibyl.api.routes.entity_reads.content_runtime.resolve_document_entity",
            AsyncMock(),
        ) as resolve_document_entity,
        pytest.raises(HTTPException) as exc_info,
    ):
        await get_entity("task_deadbeef", org=org, ctx=_ctx(), service=service)

    assert exc_info.value.status_code == 404
    read_session.assert_not_called()
    resolve_document_entity.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_entity_keeps_document_fallback_for_uuid_shaped_ids() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    chunk_id = UUID("11111111-1111-1111-1111-111111111111")
    document_id = UUID("22222222-2222-2222-2222-222222222222")
    source_id = UUID("33333333-3333-3333-3333-333333333333")
    service = AsyncMock()
    service.get_entity_bundle.return_value = None
    record = DocumentEntityRecord(
        chunk_id=chunk_id,
        document_id=document_id,
        source_id=source_id,
        source_name="Docs",
        source_url="https://example.test",
        document_title="Install Guide",
        document_url="https://example.test/install",
        chunk_index=2,
        chunk_type=None,
        heading_path=("Guide", "Install"),
        language="python",
        content="Use the Surreal runtime.",
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        updated_at=datetime(2026, 1, 2, tzinfo=UTC),
    )
    session = object()

    with (
        patch(
            "sibyl.api.routes.entity_reads.get_content_read_session",
            return_value=_AsyncContext(session),
        ),
        patch(
            "sibyl.api.routes.entity_reads.content_runtime.resolve_document_entity",
            AsyncMock(return_value=record),
        ) as resolve_document_entity,
    ):
        response = await get_entity(str(chunk_id), org=org, ctx=_ctx(), service=service)

    assert response.entity_type == EntityType.DOCUMENT
    assert response.id == str(chunk_id)
    assert response.name == "Install Guide"
    resolve_document_entity.assert_awaited_once_with(
        session,
        organization_id=org.id,
        entity_id=str(chunk_id),
    )


@pytest.mark.asyncio
async def test_get_entity_preserves_preloaded_project_related_context() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    project = Entity(
        id="project-1",
        entity_type=EntityType.PROJECT,
        name="Sibyl Native",
        metadata={"status": "active"},
    )
    pattern = Entity(
        id="pattern-1",
        entity_type=EntityType.PATTERN,
        name="Prefer graph-light sidebars",
        created_by=_ctx().user_id,
    )
    relationship = Relationship(
        id="rel-1",
        relationship_type=RelationshipType.RELATED_TO,
        source_id="project-1",
        target_id="pattern-1",
    )
    service = AsyncMock()
    service.get_entity_bundle.return_value = EntityBundle(
        entity=project,
        relationships=[relationship],
        related_entities=[pattern],
    )
    manager = MagicMock()
    manager.get_project_summary = AsyncMock(
        return_value={
            "total_tasks": 3,
            "status_counts": {"todo": 2, "doing": 1},
            "progress_pct": 33.3,
            "critical_tasks": [],
            "epics": [],
            "actionable_tasks": [
                {
                    "id": "task-1",
                    "name": "Ship graph seam",
                    "status": "doing",
                }
            ],
        }
    )
    runtime = SimpleNamespace(entity_manager=manager, relationship_manager=MagicMock())

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_policy.verify_entity_project_access",
            AsyncMock(),
        ),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project-1"}),
        ),
    ):
        response = await get_entity("project-1", org=org, ctx=_ctx(), service=service)

    assert response.related is not None
    assert [rel.id for rel in response.related] == ["pattern-1"]
    assert response.metadata["actionable_tasks"][0]["id"] == "task-1"


@pytest.mark.asyncio
async def test_get_entity_rejects_inaccessible_project_entity() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    project = Entity(
        id="project-hidden",
        entity_type=EntityType.PROJECT,
        name="Hidden Project",
    )
    service = AsyncMock()
    service.get_entity_bundle.return_value = EntityBundle(entity=project)

    with (
        patch(
            "sibyl.api.routes.entity_policy.verify_entity_project_access",
            AsyncMock(
                side_effect=ProjectAccessDeniedError(
                    project_id="project-hidden",
                    required_role=ProjectRole.VIEWER.value,
                )
            ),
        ),
        pytest.raises(ProjectAccessDeniedError) as exc,
    ):
        await get_entity("project-hidden", org=org, ctx=_ctx(), service=service)

    assert exc.value.status_code == 403
    assert exc.value.detail["details"]["project_id"] == "project-hidden"


@pytest.mark.asyncio
async def test_get_entity_rejects_inaccessible_project_scoped_entity() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    task = Entity(
        id="task-hidden",
        entity_type=EntityType.TASK,
        name="Hidden task",
        metadata={"project_id": "project-hidden"},
    )
    service = AsyncMock()
    service.get_entity_bundle.return_value = EntityBundle(entity=task)

    with (
        patch(
            "sibyl.api.routes.entity_policy.verify_entity_project_access",
            AsyncMock(
                side_effect=ProjectAccessDeniedError(
                    project_id="project-hidden",
                    required_role=ProjectRole.VIEWER.value,
                )
            ),
        ),
        pytest.raises(ProjectAccessDeniedError) as exc,
    ):
        await get_entity("task-hidden", org=org, ctx=_ctx(), service=service)

    assert exc.value.status_code == 403
    assert exc.value.detail["details"]["project_id"] == "project-hidden"


@pytest.mark.asyncio
async def test_get_entity_filters_inaccessible_related_entities() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    task = Entity(
        id="task-1",
        entity_type=EntityType.TASK,
        name="Scoped task",
        metadata={"project_id": "project-visible"},
    )
    hidden_task = Entity(
        id="task-hidden",
        entity_type=EntityType.TASK,
        name="Hidden task",
        metadata={"project_id": "project-hidden"},
    )
    own_pattern = Entity(
        id="pattern-1",
        entity_type=EntityType.PATTERN,
        name="Visible pattern",
        created_by=_ctx().user_id,
    )
    other_pattern = Entity(
        id="pattern-2",
        entity_type=EntityType.PATTERN,
        name="Another member's pattern",
        created_by="another-member",
    )
    service = AsyncMock()
    service.get_entity_bundle.return_value = EntityBundle(
        entity=task,
        relationships=[
            Relationship(
                id="rel-hidden",
                relationship_type=RelationshipType.RELATED_TO,
                source_id="task-1",
                target_id="task-hidden",
            ),
            Relationship(
                id="rel-visible",
                relationship_type=RelationshipType.RELATED_TO,
                source_id="task-1",
                target_id="pattern-1",
            ),
            Relationship(
                id="rel-other",
                relationship_type=RelationshipType.RELATED_TO,
                source_id="task-1",
                target_id="pattern-2",
            ),
        ],
        related_entities=[hidden_task, own_pattern, other_pattern],
    )

    with (
        patch(
            "sibyl.api.routes.entity_policy.verify_entity_project_access",
            AsyncMock(),
        ),
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project-visible"}),
        ),
    ):
        response = await get_entity("task-1", org=org, ctx=_ctx(), service=service)

    assert response.related is not None
    assert [related.id for related in response.related] == ["pattern-1"]


@pytest.mark.asyncio
async def test_get_entity_graph_mode_filters_fetched_related_entities() -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    task = Entity(
        id="task-visible",
        entity_type=EntityType.TASK,
        name="Visible task",
        metadata={"project_id": "project-visible"},
    )
    hidden_task = Entity(
        id="task-hidden",
        entity_type=EntityType.TASK,
        name="Hidden task",
        metadata={"project_id": "project-hidden"},
    )
    visible_project = Entity(
        id="project-visible",
        entity_type=EntityType.PROJECT,
        name="Visible project",
    )
    hidden_project = Entity(
        id="project-hidden",
        entity_type=EntityType.PROJECT,
        name="Hidden project",
    )
    unassigned_pattern = Entity(
        id="pattern-unassigned",
        entity_type=EntityType.PATTERN,
        name="Unassigned pattern",
        created_by=_ctx().user_id,
    )
    service = AsyncMock()
    service.get_entity.return_value = task
    relationship_manager = MagicMock()
    relationship_manager.get_related_entities = AsyncMock(
        return_value=[
            (
                hidden_task,
                Relationship(
                    id="rel-hidden-task",
                    relationship_type=RelationshipType.RELATED_TO,
                    source_id="task-visible",
                    target_id="task-hidden",
                ),
            ),
            (
                hidden_project,
                Relationship(
                    id="rel-hidden-project",
                    relationship_type=RelationshipType.RELATED_TO,
                    source_id="task-visible",
                    target_id="project-hidden",
                ),
            ),
            (
                visible_project,
                Relationship(
                    id="rel-visible-project",
                    relationship_type=RelationshipType.BELONGS_TO,
                    source_id="task-visible",
                    target_id="project-visible",
                ),
            ),
            (
                unassigned_pattern,
                Relationship(
                    id="rel-unassigned",
                    relationship_type=RelationshipType.RELATED_TO,
                    source_id="task-visible",
                    target_id="pattern-unassigned",
                ),
            ),
        ]
    )
    runtime = SimpleNamespace(relationship_manager=relationship_manager)
    ctx = _ctx()

    with (
        patch(
            "sibyl.api.routes.entity_policy.get_entity_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch(
            "sibyl.api.routes.entity_policy.verify_entity_project_access",
            AsyncMock(),
        ) as verify_project,
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project-visible"}),
        ),
    ):
        response = await get_entity(
            "task-visible",
            org=org,
            ctx=ctx,
            service=service,
            include_summary=False,
            related_limit=5,
        )

    verify_project.assert_awaited_once_with(
        None,
        ctx,
        "project-visible",
        required_role=ProjectRole.VIEWER,
    )
    relationship_manager.get_related_entities.assert_awaited_once_with(
        entity_id="task-visible", limit=5, include_own_passages=False
    )
    assert response.related is not None
    assert [related.id for related in response.related] == [
        "project-visible",
        "pattern-unassigned",
    ]


@pytest.mark.parametrize(("include_summary", "related_limit"), [(False, 0), (True, 0), (True, 5)])
@pytest.mark.parametrize(
    "metadata",
    [
        {"correction_blockers": {"raw-1": {"revision": 2, "blocking": True}}},
        {"lifecycle_state": "deleted"},
        {"lifecycle_flags": ["hidden"]},
    ],
)
async def test_entity_detail_refuses_retired_memory_on_every_read_branch(
    include_summary: bool, related_limit: int, metadata: dict[str, object]
) -> None:
    org = SimpleNamespace(id=UUID("00000000-0000-0000-0000-000000000111"))
    entity = Entity(
        id="retired-note",
        entity_type=EntityType.NOTE,
        name="Withdrawn fact",
        content="Secret withdrawn text",
        metadata=metadata,
    )
    service = AsyncMock()
    service.get_entity.return_value = entity
    service.get_entity_bundle.return_value = EntityBundle(entity=entity)
    with (
        patch(
            "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project-1"}),
        ),
        pytest.raises(HTTPException) as exc,
    ):
        await get_entity(
            "retired-note",
            org=org,
            ctx=_ctx(),
            service=service,
            include_summary=include_summary,
            related_limit=related_limit,
        )
    assert exc.value.status_code == 404


def test_a_corrected_projection_is_open_to_nobody() -> None:
    entity = Entity(
        id="retired-note",
        entity_type=EntityType.NOTE,
        name="Withdrawn fact",
        created_by="reader-1",
        metadata={"correction_blockers": {"raw-1": {"revision": 2, "blocking": True}}},
    )
    assert not _reader("reader-1").may_open(entity)


def test_archived_task_stays_readable_when_memory_correction_is_restored() -> None:
    entity = Entity(
        id="task-archived",
        entity_type=EntityType.TASK,
        name="Closed work",
        created_by="reader-1",
        metadata={
            "status": "archived",
            "correction_blockers": {"raw-1": {"revision": 3, "blocking": False}},
        },
    )
    assert _reader("reader-1").may_open(entity)


@pytest.mark.asyncio
async def test_an_epic_reads_back_whatever_its_title_length(
    public_membership_runtime, monkeypatch
) -> None:
    """One long title must not cost a reader the epic, or the list it is in."""
    runtime = public_membership_runtime
    runtime.app.include_router(entities.router, prefix="/api")
    runtime.app.include_router(epics.router, prefix="/api")
    monkeypatch.setattr(epics, "broadcast_event", AsyncMock())
    graph = await get_surreal_graph_runtime(runtime.org)
    await graph.entity_manager.create_direct(
        Entity(
            id="epic-long",
            entity_type=EntityType.EPIC,
            name="Kiln rebuild",
            metadata={"project_id": runtime.project, "status": "planning"},
        )
    )
    await runtime.auth.execute_query(
        "UPDATE project_members SET role = 'project_contributor' WHERE user_id = $user;",
        user=runtime.owner,
    )
    title = " ".join(["Rebuild the kiln"] * 30)
    token = create_access_token(user_id=UUID(runtime.owner), organization_id=UUID(runtime.org))

    async with httpx.AsyncClient(
        base_url=runtime.base, headers={"Authorization": f"Bearer {token}"}
    ) as client:
        for _ in range(2):
            saved = await client.patch("/api/epics/epic-long", json={"title": title})
            assert saved.status_code == 200, saved.text
        for include_summary, related_limit in ((False, 0), (True, 0), (True, 5)):
            read = await client.get(
                "/api/entities/epic-long",
                params={"include_summary": include_summary, "related_limit": related_limit},
            )
            assert read.status_code == 200, read.text
            assert read.json()["name"] == title
        listed = await client.get("/api/entities", params={"entity_type": "epic"})
        assert listed.status_code == 200, listed.text
        assert [row["name"] for row in listed.json()["entities"]] == [title]
        edited = await client.patch("/api/entities/epic-long", json={"description": "Cone six"})
        assert edited.status_code == 200, edited.text
        assert edited.json()["name"] == title
        created = await client.post(
            "/api/entities", json={"entity_type": "epic", "name": title, "content": "Cone six"}
        )
        assert created.status_code == 422, "a new epic is loaded through the strict model"

    runtime.active_token["value"] = token
    explored = await runtime.mcp.call_tool("explore", {"mode": "list", "types": ["epic"]})
    assert [row["name"] for row in explored.structured_content["entities"]] == [title]


@pytest.mark.asyncio
@pytest.mark.parametrize("sort_by", ["updated_at", "created_at"])
async def test_a_page_without_tasks_is_full_of_memories(public_membership_runtime, sort_by):
    """Tasks saved last must not take the places of memories on a page."""
    runtime = public_membership_runtime
    runtime.app.include_router(entities.router, prefix="/api")
    graph = await get_surreal_graph_runtime(runtime.org)
    kinds = [EntityType.DECISION, EntityType.PATTERN, *[EntityType.TASK] * 3]
    for minute, kind in enumerate(kinds):
        saved = datetime(2031, 1, 1, 0, minute, tzinfo=UTC)
        await graph.entity_manager.create_direct(
            Entity(
                id=f"{kind.value}-{minute}",
                entity_type=kind,
                name=f"{kind.value} {minute}",
                created_by=runtime.owner,
                created_at=saved,
                updated_at=saved,
            )
        )
    token = create_access_token(user_id=UUID(runtime.owner), organization_id=UUID(runtime.org))

    async with httpx.AsyncClient(
        base_url=runtime.base, headers={"Authorization": f"Bearer {token}"}
    ) as client:
        asked = {"exclude_types": ["task", "project"], "page_size": 1, "sort_by": sort_by}
        pages = [
            (await client.get("/api/entities", params={**asked, "page": page})).json()
            for page in (1, 2)
        ]
        assert [[row["id"] for row in page["entities"]] for page in pages] == [
            ["pattern-1"],
            ["decision-0"],
        ]
        assert pages[0]["has_more"] is True

        both = await client.get("/api/entities", params={**asked, "entity_type": "task"})
        assert both.status_code == 422, both.text
