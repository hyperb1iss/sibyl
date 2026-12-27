"""Tests for sibyl-core tools layer.

Covers helpers, search, explore, and add tools with comprehensive mocking
of EntityManager dependencies.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sibyl_core.auth.memory_policy import memory_scope_policy_key
from sibyl_core.models.context import (
    ContextFacet,
    ContextIntent,
    ContextItem,
    ContextItemQualityMetadata,
    ContextPack,
    ContextSection,
)
from sibyl_core.models.entities import Entity, EntityType, RelationshipType
from sibyl_core.services.memory_source_validation import SourceReadAuthority
from sibyl_core.services.usage import (
    MemoryUsageItemKind,
    MemoryUsageSignal,
    MemoryUsageStamp,
    MemoryUsageWriteResult,
)
from sibyl_core.tools.helpers import (
    AUTO_LINK_ENTITY_TYPES,
    MAX_CONTENT_LENGTH,
    MAX_TITLE_LENGTH,
    VALID_ENTITY_TYPES,
    _auto_discover_links,
    _build_entity_metadata,
    _generate_id,
    _get_field,
    _serialize_enum,
    auto_tag_task,
    get_project_tags,
)
from sibyl_core.tools.responses import (
    AddResponse,
    EntitySummary,
    ExploreResponse,
    RelatedEntity,
    SearchResponse,
    SearchResult,
)
from sibyl_core.tools.usage_exposure import drain_pending_exposure_stamps
from tests.test_reflection_identity import runtime as _synthesis_runtime

synthesis_runtime = _synthesis_runtime

# =============================================================================
# Mock Fixtures and Helpers
# =============================================================================


def _fake_record_memory_usage_events(recorded_events: list[Any]) -> Any:
    """Stand in for the event insert: remember the events, return their rows."""

    async def record(content_client: object, events: list[Any]) -> tuple[dict[str, Any], ...]:
        recorded_events.extend(events)
        return tuple(
            {
                "organization_id": event.organization_id,
                "item_kind": str(event.item_kind),
                "item_id": event.item_id,
            }
            for event in events
        )

    return record


@dataclass
class MockEntity:
    """Mock entity for testing."""

    id: str
    entity_type: EntityType
    name: str
    description: str = ""
    content: str = ""
    source_file: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    category: str | None = None
    languages: list[str] = field(default_factory=list)
    status: Any = None
    priority: Any = None
    project_id: str | None = None
    epic_id: str | None = None
    assignees: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    # The person these tests read as. A row naming no scope and no project is
    # readable by its writer alone.
    created_by: str | None = "user-123"


class MockEnum:
    """Mock enum for testing enum serialization."""

    def __init__(self, value: str) -> None:
        self.value = value


def make_graph_runtime(
    *,
    client: Any | None = None,
    entity_manager: Any | None = None,
    relationship_manager: Any | None = None,
) -> SimpleNamespace:
    """Build a lightweight graph runtime for tool tests.

    Any manager passed in gets an async `get` unless the test defined one.
    Projection reads a parent's stored lifecycle before deriving rows from it,
    and that read fails closed rather than falling back to the caller's copy,
    so a double whose `get` returns a non-awaitable now fails the write it is
    standing in for. Real managers are async here; the doubles have to be too.
    """

    resolved_entity_manager = entity_manager if entity_manager is not None else MagicMock()
    if not isinstance(getattr(resolved_entity_manager, "get", None), AsyncMock):
        resolved_entity_manager.get = AsyncMock(return_value=None)
    resolved_client = client if client is not None else MagicMock()
    if not isinstance(getattr(resolved_client, "execute_query", None), AsyncMock):
        resolved_client.execute_query = AsyncMock(return_value=[])

    return SimpleNamespace(
        client=resolved_client,
        entity_manager=resolved_entity_manager,
        relationship_manager=(
            relationship_manager if relationship_manager is not None else MagicMock()
        ),
    )


# =============================================================================
# Helper Function Tests
# =============================================================================


class TestValidEntityTypes:
    """Test VALID_ENTITY_TYPES constant."""

    def test_valid_entity_types_contains_core_types(self) -> None:
        """VALID_ENTITY_TYPES contains expected core types."""
        assert "pattern" in VALID_ENTITY_TYPES
        assert "rule" in VALID_ENTITY_TYPES
        assert "template" in VALID_ENTITY_TYPES
        assert "topic" in VALID_ENTITY_TYPES
        assert "episode" in VALID_ENTITY_TYPES
        assert "task" in VALID_ENTITY_TYPES
        assert "project" in VALID_ENTITY_TYPES
        assert "epic" in VALID_ENTITY_TYPES
        assert "decision" in VALID_ENTITY_TYPES
        assert "idea" in VALID_ENTITY_TYPES
        assert "artifact" in VALID_ENTITY_TYPES

    def test_valid_entity_types_all_lowercase(self) -> None:
        """All valid entity types are lowercase."""
        for entity_type in VALID_ENTITY_TYPES:
            assert entity_type == entity_type.lower()

    def test_valid_entity_types_derived_from_enum(self) -> None:
        """VALID_ENTITY_TYPES matches EntityType enum values."""
        enum_values = {t.value for t in EntityType}
        assert enum_values == VALID_ENTITY_TYPES


class TestValidationConstants:
    """Test validation constants."""

    def test_max_title_length(self) -> None:
        """MAX_TITLE_LENGTH has expected value."""
        assert MAX_TITLE_LENGTH == 200

    def test_max_content_length(self) -> None:
        """MAX_CONTENT_LENGTH has expected value."""
        assert MAX_CONTENT_LENGTH == 50000


class TestGetField:
    """Test _get_field helper function."""

    def test_get_field_direct_attribute(self) -> None:
        """Gets field directly from object attribute."""
        entity = MockEntity(
            id="test_1",
            entity_type=EntityType.PATTERN,
            name="Test Pattern",
            category="testing",
        )
        assert _get_field(entity, "category") == "testing"

    def test_get_field_from_metadata(self) -> None:
        """Falls back to metadata when attribute is None."""
        entity = MockEntity(
            id="test_1",
            entity_type=EntityType.PATTERN,
            name="Test",
            metadata={"custom_field": "custom_value"},
        )
        assert _get_field(entity, "custom_field") == "custom_value"

    def test_get_field_default_value(self) -> None:
        """Returns default when field not found anywhere."""
        entity = MockEntity(
            id="test_1",
            entity_type=EntityType.PATTERN,
            name="Test",
        )
        assert _get_field(entity, "nonexistent", "default") == "default"

    def test_get_field_default_none(self) -> None:
        """Returns None when field not found and no default."""
        entity = MockEntity(
            id="test_1",
            entity_type=EntityType.PATTERN,
            name="Test",
        )
        assert _get_field(entity, "nonexistent") is None

    def test_get_field_empty_list_default(self) -> None:
        """Can use empty list as default."""
        entity = MockEntity(
            id="test_1",
            entity_type=EntityType.PATTERN,
            name="Test",
        )
        result = _get_field(entity, "languages", [])
        assert result == []

    def test_get_field_prefers_attribute_over_metadata(self) -> None:
        """Attribute takes precedence over metadata."""
        entity = MockEntity(
            id="test_1",
            entity_type=EntityType.PATTERN,
            name="Test",
            category="from_attr",
            metadata={"category": "from_metadata"},
        )
        assert _get_field(entity, "category") == "from_attr"


class TestSerializeEnum:
    """Test _serialize_enum helper function."""

    def test_serialize_enum_with_value(self) -> None:
        """Serializes enum to its value."""
        mock_enum = MockEnum("test_value")
        assert _serialize_enum(mock_enum) == "test_value"

    def test_serialize_enum_none(self) -> None:
        """Returns None for None input."""
        assert _serialize_enum(None) is None

    def test_serialize_enum_string(self) -> None:
        """Returns string as-is if not enum."""
        assert _serialize_enum("plain_string") == "plain_string"

    def test_serialize_enum_number(self) -> None:
        """Returns number as-is if not enum."""
        assert _serialize_enum(42) == 42

    def test_serialize_real_entity_type(self) -> None:
        """Works with real EntityType enum."""
        assert _serialize_enum(EntityType.PATTERN) == "pattern"
        assert _serialize_enum(EntityType.TASK) == "task"


class TestBuildEntityMetadata:
    """Test _build_entity_metadata helper function."""

    def test_build_metadata_basic(self) -> None:
        """Builds metadata with common fields."""
        entity = MockEntity(
            id="test_1",
            entity_type=EntityType.PATTERN,
            name="Test",
            category="testing",
            languages=["python", "typescript"],
            metadata={"extra": "value"},
        )
        metadata = _build_entity_metadata(entity)

        assert metadata["category"] == "testing"
        assert metadata["languages"] == ["python", "typescript"]
        assert metadata["extra"] == "value"


class TestGetProjectTags:
    """Test project tag lookup helpers."""

    @pytest.mark.asyncio
    async def test_reads_the_tag_vocabulary_without_listing_tasks(self) -> None:
        """Every task create runs this, so it must not read task rows."""
        entity_manager = MagicMock()
        entity_manager.project_task_tags = AsyncMock(return_value=["api", "backend", "urgent"])
        entity_manager.list_by_type = AsyncMock(return_value=[])
        runtime = make_graph_runtime(entity_manager=entity_manager)

        tags = await get_project_tags(runtime, "project-123")

        assert tags == ["api", "backend", "urgent"]
        entity_manager.project_task_tags.assert_awaited_once_with("project-123")
        entity_manager.list_by_type.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_lookup_leaves_auto_tagging_without_project_tags(self) -> None:
        entity_manager = MagicMock()
        entity_manager.project_task_tags = AsyncMock(side_effect=RuntimeError("socket closed"))
        runtime = make_graph_runtime(entity_manager=entity_manager)

        assert await get_project_tags(runtime, "project-123") == []

    def test_build_metadata_with_status_enum(self) -> None:
        """Serializes status enum to string."""
        entity = MockEntity(
            id="test_1",
            entity_type=EntityType.TASK,
            name="Test Task",
            status=MockEnum("doing"),
        )
        metadata = _build_entity_metadata(entity)

        assert metadata["status"] == "doing"

    def test_build_metadata_with_priority_enum(self) -> None:
        """Serializes priority enum to string."""
        entity = MockEntity(
            id="test_1",
            entity_type=EntityType.TASK,
            name="Test Task",
            priority=MockEnum("high"),
        )
        metadata = _build_entity_metadata(entity)

        assert metadata["priority"] == "high"

    def test_build_metadata_excludes_none_values(self) -> None:
        """None values are not included in extra fields."""
        entity = MockEntity(
            id="test_1",
            entity_type=EntityType.PATTERN,
            name="Test",
            metadata={},
        )
        metadata = _build_entity_metadata(entity)

        # category is None, should not be in metadata
        assert "category" not in metadata or metadata.get("category") is None

    def test_build_metadata_includes_project_id(self) -> None:
        """Includes project_id for tasks."""
        entity = MockEntity(
            id="test_1",
            entity_type=EntityType.TASK,
            name="Test Task",
            project_id="proj_abc",
        )
        metadata = _build_entity_metadata(entity)

        assert metadata["project_id"] == "proj_abc"

    def test_build_metadata_includes_assignees(self) -> None:
        """Includes assignees list for tasks."""
        entity = MockEntity(
            id="test_1",
            entity_type=EntityType.TASK,
            name="Test Task",
            assignees=["alice", "bob"],
        )
        metadata = _build_entity_metadata(entity)

        assert metadata["assignees"] == ["alice", "bob"]


class TestGenerateId:
    """Test _generate_id helper function."""

    def test_generate_id_basic(self) -> None:
        """Generates deterministic ID with prefix."""
        id1 = _generate_id("task", "Test Title", "general")
        assert id1.startswith("task_")
        assert len(id1) == len("task_") + 12  # prefix + 12 char hash

    def test_generate_id_deterministic(self) -> None:
        """Same inputs produce same ID."""
        id1 = _generate_id("task", "Test Title", "general")
        id2 = _generate_id("task", "Test Title", "general")
        assert id1 == id2

    def test_generate_id_different_inputs(self) -> None:
        """Different inputs produce different IDs."""
        id1 = _generate_id("task", "Title One", "general")
        id2 = _generate_id("task", "Title Two", "general")
        assert id1 != id2

    def test_generate_id_different_prefixes(self) -> None:
        """Different prefixes produce different IDs."""
        id1 = _generate_id("task", "Same Title", "general")
        id2 = _generate_id("epic", "Same Title", "general")
        assert id1 != id2

    def test_generate_id_truncates_long_parts(self) -> None:
        """Long parts are truncated to 100 chars each."""
        long_string = "x" * 200
        id1 = _generate_id("task", long_string, "general")
        # Should still generate valid ID
        assert id1.startswith("task_")
        assert len(id1) == len("task_") + 12


# =============================================================================
# Auto-Tagging Tests
# =============================================================================


class TestAutoTagTask:
    """Test auto_tag_task function."""

    def test_auto_tag_empty_inputs(self) -> None:
        """Empty inputs return empty tags (or minimal)."""
        tags = auto_tag_task("", "")
        # May return empty or match generic patterns
        assert isinstance(tags, list)

    def test_auto_tag_explicit_tags(self) -> None:
        """Explicit tags are included."""
        tags = auto_tag_task(
            title="Test task",
            description="A simple test",
            explicit_tags=["custom", "manual"],
        )
        assert "custom" in tags
        assert "manual" in tags

    def test_auto_tag_domain_keyword(self) -> None:
        """Matches domain keywords in content."""
        tags = auto_tag_task(
            title="Add authentication flow",
            description="Implement JWT token handling",
        )
        # Should match backend/security keywords
        assert any(t in tags for t in ["backend", "security"])

    def test_auto_tag_frontend_keywords(self) -> None:
        """Identifies frontend tasks."""
        tags = auto_tag_task(
            title="Create React component",
            description="Build a modal dialog with Tailwind CSS",
        )
        assert "frontend" in tags

    def test_auto_tag_database_keywords(self) -> None:
        """Identifies database tasks."""
        tags = auto_tag_task(
            title="Add PostgreSQL migration",
            description="Create table for user profiles",
        )
        assert "database" in tags

    def test_auto_tag_devops_keywords(self) -> None:
        """Identifies devops tasks."""
        tags = auto_tag_task(
            title="Configure Docker deployment",
            description="Set up Kubernetes pods",
        )
        assert "devops" in tags

    def test_auto_tag_testing_keywords(self) -> None:
        """Identifies testing tasks."""
        tags = auto_tag_task(
            title="Add pytest fixtures",
            description="Write unit tests for auth module",
        )
        assert "testing" in tags

    def test_auto_tag_type_feature(self) -> None:
        """Identifies feature tasks."""
        tags = auto_tag_task(
            title="Implement new dashboard",
            description="Build analytics view",
        )
        assert "feature" in tags

    def test_auto_tag_type_bug(self) -> None:
        """Identifies bug fix tasks."""
        tags = auto_tag_task(
            title="Fix login crash",
            description="Resolve null pointer error",
        )
        assert "bug" in tags

    def test_auto_tag_type_refactor(self) -> None:
        """Identifies refactor tasks."""
        tags = auto_tag_task(
            title="Refactor auth module",
            description="Clean up legacy code",
        )
        assert "refactor" in tags

    def test_auto_tag_technologies(self) -> None:
        """Includes technology tags."""
        tags = auto_tag_task(
            title="Test task",
            description="Description",
            technologies=["python", "fastapi"],
        )
        assert "python" in tags
        # fastapi maps to backend
        assert "backend" in tags

    def test_auto_tag_domain_parameter(self) -> None:
        """Domain parameter adds tag."""
        tags = auto_tag_task(
            title="Test task",
            description="Description",
            domain="authentication",
        )
        assert "authentication" in tags

    def test_auto_tag_project_tags_consistency(self) -> None:
        """Prefers existing project tags for consistency."""
        tags = auto_tag_task(
            title="Add api endpoint",
            description="Create REST handler",
            project_tags=["api-v2", "backend"],
        )
        # Project tags that match content should be included
        assert "backend" in tags

    def test_auto_tag_deduplication(self) -> None:
        """Returns deduplicated tags."""
        tags = auto_tag_task(
            title="Test",
            description="Test",
            explicit_tags=["testing", "test"],
            domain="testing",
        )
        # "testing" should only appear once
        assert tags.count("testing") == 1

    def test_auto_tag_sorted_output(self) -> None:
        """Tags are sorted alphabetically."""
        tags = auto_tag_task(
            title="Create React component",
            description="Add authentication flow",
            explicit_tags=["zebra", "alpha"],
        )
        assert tags == sorted(tags)

    def test_auto_tag_min_length_filter(self) -> None:
        """Tags shorter than 2 chars are filtered."""
        tags = auto_tag_task(
            title="Test",
            description="Description",
            explicit_tags=["a", "ab", "abc"],
        )
        assert "a" not in tags
        assert "ab" in tags
        assert "abc" in tags


# =============================================================================
# Response Model Tests
# =============================================================================


class TestSearchResult:
    """Test SearchResult dataclass."""

    def test_search_result_creation(self) -> None:
        """SearchResult can be created with required fields."""
        result = SearchResult(
            id="result_1",
            type="pattern",
            name="Test Pattern",
            content="Pattern content here",
            score=0.95,
        )
        assert result.id == "result_1"
        assert result.type == "pattern"
        assert result.name == "Test Pattern"
        assert result.content == "Pattern content here"
        assert result.score == 0.95
        assert result.result_origin == "graph"  # default

    def test_search_result_optional_fields(self) -> None:
        """SearchResult optional fields default correctly."""
        result = SearchResult(
            id="result_1",
            type="pattern",
            name="Test",
            content="Content",
            score=0.9,
        )
        assert result.source is None
        assert result.url is None
        assert result.metadata == {}

    def test_search_result_full_fields(self) -> None:
        """SearchResult can be created with all fields."""
        result = SearchResult(
            id="doc_1",
            type="document",
            name="API Docs",
            content="Documentation content",
            score=0.85,
            source="nextjs-docs",
            url="https://nextjs.org/docs",
            result_origin="document",
            metadata={"chunk_type": "text", "chunk_index": 3},
        )
        assert result.source == "nextjs-docs"
        assert result.url == "https://nextjs.org/docs"
        assert result.result_origin == "document"
        assert result.metadata["chunk_type"] == "text"


class TestSearchResponse:
    """Test SearchResponse dataclass."""

    def test_search_response_creation(self) -> None:
        """SearchResponse can be created with required fields."""
        response = SearchResponse(
            results=[],
            total=0,
            query="test query",
            filters={},
        )
        assert response.results == []
        assert response.total == 0
        assert response.query == "test query"
        assert response.graph_count == 0
        assert response.document_count == 0

    def test_search_response_with_results(self) -> None:
        """SearchResponse contains results properly."""
        results = [
            SearchResult(id="1", type="pattern", name="P1", content="C1", score=0.9),
            SearchResult(id="2", type="rule", name="R1", content="C2", score=0.8),
        ]
        response = SearchResponse(
            results=results,
            total=2,
            query="test",
            filters={"types": ["pattern", "rule"]},
            graph_count=2,
            document_count=0,
            has_more=False,
        )
        assert len(response.results) == 2
        assert response.graph_count == 2
        assert response.has_more is False

    def test_search_response_pagination(self) -> None:
        """SearchResponse supports pagination fields."""
        response = SearchResponse(
            results=[],
            total=100,
            query="big query",
            filters={},
            limit=10,
            offset=20,
            has_more=True,
        )
        assert response.limit == 10
        assert response.offset == 20
        assert response.has_more is True


class TestEntitySummary:
    """Test EntitySummary dataclass."""

    def test_entity_summary_creation(self) -> None:
        """EntitySummary can be created with required fields."""
        summary = EntitySummary(
            id="entity_1",
            type="pattern",
            name="Test Pattern",
            description="A test pattern",
        )
        assert summary.id == "entity_1"
        assert summary.type == "pattern"
        assert summary.name == "Test Pattern"
        assert summary.description == "A test pattern"
        assert summary.metadata == {}

    def test_entity_summary_with_metadata(self) -> None:
        """EntitySummary can include metadata."""
        summary = EntitySummary(
            id="task_1",
            type="task",
            name="Fix Bug",
            description="Fix the auth bug",
            metadata={"status": "doing", "priority": "high"},
        )
        assert summary.metadata["status"] == "doing"
        assert summary.metadata["priority"] == "high"


class TestRelatedEntity:
    """Test RelatedEntity dataclass."""

    def test_related_entity_creation(self) -> None:
        """RelatedEntity can be created with required fields."""
        related = RelatedEntity(
            id="related_1",
            type="pattern",
            name="Related Pattern",
            relationship="RELATED_TO",
            direction="outgoing",
        )
        assert related.id == "related_1"
        assert related.relationship == "RELATED_TO"
        assert related.direction == "outgoing"
        assert related.distance == 1  # default

    def test_related_entity_incoming(self) -> None:
        """RelatedEntity handles incoming direction."""
        related = RelatedEntity(
            id="dep_1",
            type="task",
            name="Dependency",
            relationship="DEPENDS_ON",
            direction="incoming",
            distance=2,
        )
        assert related.direction == "incoming"
        assert related.distance == 2


class TestExploreResponse:
    """Test ExploreResponse dataclass."""

    def test_explore_response_list_mode(self) -> None:
        """ExploreResponse for list mode."""
        entities = [
            EntitySummary(id="1", type="pattern", name="P1", description="D1"),
            EntitySummary(id="2", type="pattern", name="P2", description="D2"),
        ]
        response = ExploreResponse(
            mode="list",
            entities=entities,
            total=2,
            filters={"types": ["pattern"]},
        )
        assert response.mode == "list"
        assert len(response.entities) == 2
        assert response.total == 2

    def test_explore_response_related_mode(self) -> None:
        """ExploreResponse for related mode."""
        entities = [
            RelatedEntity(
                id="1",
                type="task",
                name="Task",
                relationship="DEPENDS_ON",
                direction="outgoing",
            ),
        ]
        response = ExploreResponse(
            mode="related",
            entities=entities,
            total=1,
            filters={"entity_id": "source_entity"},
        )
        assert response.mode == "related"
        assert isinstance(response.entities[0], RelatedEntity)

    def test_explore_response_pagination(self) -> None:
        """ExploreResponse supports pagination."""
        response = ExploreResponse(
            mode="list",
            entities=[],
            total=0,
            filters={},
            limit=50,
            offset=100,
            has_more=True,
            actual_total=200,
        )
        assert response.limit == 50
        assert response.offset == 100
        assert response.has_more is True
        assert response.actual_total == 200


class TestAddResponse:
    """Test AddResponse dataclass."""

    def test_add_response_success(self) -> None:
        """AddResponse for successful creation."""
        response = AddResponse(
            success=True,
            id="entity_123",
            message="Added: Test Entity",
            timestamp=datetime.now(UTC),
        )
        assert response.success is True
        assert response.id == "entity_123"
        assert "Added" in response.message

    def test_add_response_failure(self) -> None:
        """AddResponse for failed creation."""
        response = AddResponse(
            success=False,
            id=None,
            message="Title cannot be empty",
            timestamp=datetime.now(UTC),
        )
        assert response.success is False
        assert response.id is None
        assert "empty" in response.message


# =============================================================================
# Search Tool Tests
# =============================================================================


_READER: dict[str, Any] = {
    "accessible_projects": {"project-123"},
    "accessible_teams": None,
    "accessible_delegations": None,
    "allowed_memory_scope_keys": None,
}


def _reads_raw_memory(owner: str) -> Any:
    """Every raw memory a citation names is the owner's own."""
    from sibyl_core.services.surreal_content import MemoryScope

    memory = SimpleNamespace(memory_scope=MemoryScope.PRIVATE, scope_key=None, principal_id=owner)
    return patch("sibyl_core.tools.usage_citation.get_raw_memory", AsyncMock(return_value=memory))


class TestSearchTool:
    """Test search tool function."""

    def test_graph_entity_conversion_preserves_candidate_contract(self) -> None:
        from sibyl_core.tools.search import graph_entity_to_search_result

        entity = MockEntity(
            id="session_evidence",
            entity_type=EntityType.SESSION,
            name="Evidence",
            content="ordered evidence",
            project_id="project_123",
            metadata={
                "operational_source_id": "capture-1",
                "project_id": "project_123",
                "projection_kind": "raw_observation",
            },
        )

        result = graph_entity_to_search_result(
            entity,
            organization_id="org_123",
            principal_id="user_123",
            score=0.91,
        )

        assert result.id == entity.id
        assert result.content == "ordered evidence"
        assert result.metadata["operational_source_id"] == "capture-1"
        assert result.metadata["candidate_organization_id"] == "org_123"
        assert result.metadata["candidate_project_id"] == "project_123"
        assert result.metadata["candidate_principal_id"] == "user_123"
        assert result.metadata["candidate_visibility"] == "project"
        assert result.metadata["candidate_policy_reason"] == "search_scope_verified"

    @pytest.mark.asyncio
    async def test_search_requires_organization_id(self) -> None:
        """Search raises error without organization_id."""
        from sibyl_core.tools.search import search

        response = await search(
            query="test query",
            organization_id=None,  # Missing org ID
            include_documents=False,  # Skip document search
        )
        # Search returns empty results when graph search fails due to missing org
        assert response.total == 0

    @pytest.mark.asyncio
    async def test_search_clamps_limit(self) -> None:
        """Search clamps limit to valid range."""
        from sibyl_core.tools.search import search

        response = await search(
            query="test",
            limit=100,  # Over max
            organization_id="org_123",
            include_documents=False,
            include_graph=False,  # Skip graph search too
        )
        assert response.limit == 50

    @pytest.mark.asyncio
    async def test_search_clamps_offset(self) -> None:
        """Search clamps offset to non-negative."""
        from sibyl_core.tools.search import search

        response = await search(
            query="test",
            offset=-10,  # Negative
            organization_id="org_123",
            include_documents=False,
            include_graph=False,
        )
        assert response.offset == 0

    @pytest.mark.asyncio
    async def test_search_honors_explicit_graph_content_budget(self) -> None:
        from sibyl_core.retrieval.hybrid import HybridResult
        from sibyl_core.tools.search import search

        entity = MockEntity(
            id="session_evidence",
            entity_type=EntityType.SESSION,
            name="evidence",
            content="x" * 900,
        )
        entity_manager = AsyncMock()
        hybrid_search = AsyncMock(
            return_value=HybridResult(
                results=[(entity, 0.95)],
                metadata={
                    "entity_manager_search_completed": True,
                    "stage_timings_ms": {"total": 7.5},
                },
            )
        )

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=entity_manager)),
            ),
            patch("sibyl_core.tools.search.hybrid_search", hybrid_search),
        ):
            default_response = await search(
                query="evidence",
                organization_id="org_123",
                principal_id="user-123",
                include_documents=False,
                record_exposure=False,
            )
            expanded_response = await search(
                query="evidence",
                organization_id="org_123",
                principal_id="user-123",
                include_documents=False,
                content_max_chars=700,
                include_retrieval_diagnostics=True,
                record_exposure=False,
            )

        assert len(default_response.results[0].content) == 500
        assert len(expanded_response.results[0].content) == 700
        assert expanded_response.filters["content_max_chars"] == 700
        assert expanded_response.filters["graph_retrieval"]["stage_timings_ms"] == {"total": 7.5}
        assert hybrid_search.await_args.kwargs["include_metadata"] is True
        stage_timings = expanded_response.filters["stage_timings_ms"]
        assert set(stage_timings) == {
            "planning",
            "graph_search",
            "document_search",
            "raw_memory_search",
            "fusion",
            "exposure",
            "total",
        }
        assert all(value >= 0 for value in stage_timings.values())

    @pytest.mark.asyncio
    async def test_search_clamps_content_budget(self) -> None:
        from sibyl_core.tools.search import MAX_SEARCH_CONTENT_MAX_CHARS, search

        response = await search(
            query="test",
            organization_id="org_123",
            include_documents=False,
            include_graph=False,
            content_max_chars=MAX_SEARCH_CONTENT_MAX_CHARS + 1,
        )

        assert response.filters["content_max_chars"] == MAX_SEARCH_CONTENT_MAX_CHARS

    @pytest.mark.asyncio
    async def test_search_graph_runtime_skips_schema_preparation(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Search should not run schema bootstrap on the read path."""
        from sibyl_core.tools import search as search_module
        from sibyl_core.tools.search import get_graph_runtime

        seen: dict[str, object] = {}

        async def fake_runtime(group_id: str, **kwargs: object) -> object:
            seen["group_id"] = group_id
            seen.update(kwargs)
            return object()

        monkeypatch.setattr(search_module, "get_surreal_graph_runtime", fake_runtime)

        await get_graph_runtime("org_123")

        assert seen["group_id"] == "org_123"
        assert seen["ensure_schema"] is False

    @pytest.mark.asyncio
    async def test_search_graph_runtime_forwards_read_only_contract(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from sibyl_core.tools import search as search_module
        from sibyl_core.tools.search import get_graph_runtime

        seen: dict[str, object] = {}
        runtime = object()

        async def fake_runtime(
            group_id: str,
            *,
            embedding_provider: object | None = None,
            ensure_schema: bool = True,
        ) -> object:
            seen["group_id"] = group_id
            seen["embedding_provider"] = embedding_provider
            seen["ensure_schema"] = ensure_schema
            return runtime

        monkeypatch.setattr(search_module, "get_surreal_graph_runtime", fake_runtime)

        result = await get_graph_runtime("org_123")

        assert result is runtime
        assert seen["group_id"] == "org_123"
        assert seen["ensure_schema"] is False

    @pytest.mark.asyncio
    async def test_search_builds_filters_dict(self) -> None:
        """Search builds filters dict from parameters."""
        from sibyl_core.tools.search import search

        response = await search(
            query="test",
            types=["pattern", "rule"],
            language="python",
            category="auth",
            status="todo",
            project="proj_123",
            organization_id="org_123",
            include_documents=False,
            include_graph=False,
        )
        assert response.filters["types"] == ["pattern", "rule"]
        assert response.filters["language"] == "python"
        assert response.filters["category"] == "auth"
        assert response.filters["status"] == "todo"
        assert response.filters["project"] == "proj_123"

    def test_search_graph_filters_reject_private_scope_mismatch(self) -> None:
        """Projected private memories require the owning principal."""
        from sibyl_core.tools.search import _matches_graph_filters

        entity = MockEntity(
            id="private_projection",
            entity_type=EntityType.TOPIC,
            name="Private projection",
            metadata={
                "memory_scope": "private",
                "scope_key": "alice",
                "principal_id": "alice",
            },
        )

        assert not _matches_graph_filters(
            entity,
            language=None,
            category=None,
            status=None,
            project=None,
            principal_id="bob",
            allowed_memory_scope_keys=None,
            source=None,
            assignee=None,
            since_date=None,
            accessible_projects=None,
        )
        assert _matches_graph_filters(
            entity,
            language=None,
            category=None,
            status=None,
            project=None,
            principal_id="alice",
            allowed_memory_scope_keys=None,
            source=None,
            assignee=None,
            since_date=None,
            accessible_projects=None,
        )

    def test_search_graph_filters_require_api_key_memory_scope_grant(self) -> None:
        """API-key memory grants narrow projected project memories."""
        from sibyl_core.tools.search import _matches_graph_filters

        entity = MockEntity(
            id="project_projection",
            entity_type=EntityType.TOPIC,
            name="Project projection",
            metadata={
                "memory_scope": "project",
                "scope_key": "project_hidden",
                "project_id": "project_hidden",
            },
        )

        assert not _matches_graph_filters(
            entity,
            language=None,
            category=None,
            status=None,
            project=None,
            principal_id="bob",
            allowed_memory_scope_keys={memory_scope_policy_key("project", "project_visible")},
            source=None,
            assignee=None,
            since_date=None,
            accessible_projects={"project_hidden", "project_visible"},
        )

    def test_search_graph_filters_respect_as_of_validity_window(self) -> None:
        """Point-in-time graph recall hides future and invalidated facts."""
        from sibyl_core.tools.search import _matches_graph_filters

        entity = MockEntity(
            id="temporal_claim",
            entity_type=EntityType.CLAIM,
            name="Temporal claim",
            created_at=datetime(2025, 1, 1, tzinfo=UTC),
            metadata={
                "valid_from": "2025-02-01T00:00:00+00:00",
                "valid_to": "2025-04-01T00:00:00+00:00",
            },
        )
        common_filters = {
            "language": None,
            "category": None,
            "status": None,
            "project": None,
            "principal_id": "user-123",
            "allowed_memory_scope_keys": None,
            "source": None,
            "assignee": None,
            "since_date": None,
            "accessible_projects": None,
        }

        assert not _matches_graph_filters(
            entity,
            as_of=datetime(2025, 1, 15, tzinfo=UTC),
            **common_filters,
        )
        assert _matches_graph_filters(
            entity,
            as_of=datetime(2025, 3, 1, tzinfo=UTC),
            **common_filters,
        )
        assert not _matches_graph_filters(
            entity,
            as_of=datetime(2025, 4, 1, tzinfo=UTC),
            **common_filters,
        )

        future_entity = MockEntity(
            id="future_claim",
            entity_type=EntityType.CLAIM,
            name="Future claim",
            created_at=datetime(2025, 5, 1, tzinfo=UTC),
        )
        assert not _matches_graph_filters(
            future_entity,
            as_of=datetime(2025, 4, 1, tzinfo=UTC),
            **common_filters,
        )

    @pytest.mark.asyncio
    async def test_search_passes_reference_time_to_hybrid_config(self) -> None:
        """Search forwards as-of time into enhanced graph ranking."""
        from sibyl_core.retrieval.hybrid import HybridResult

        search_module = import_module("sibyl_core.tools.search")
        hybrid_search = AsyncMock(
            return_value=HybridResult(
                results=[],
                metadata={"entity_manager_search_completed": True},
            )
        )

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=AsyncMock())),
            ),
            patch("sibyl_core.tools.search.hybrid_search", hybrid_search),
        ):
            response = await search_module.search(
                query="What happened 10 days ago?",
                organization_id="org_123",
                include_documents=False,
                reference_time="2026/01/20 00:00",
            )

        config = hybrid_search.await_args.kwargs["config"]
        assert response.filters["reference_time"] == "2026/01/20 00:00"
        assert config.reference_time == datetime(2026, 1, 20, tzinfo=UTC)

    @pytest.mark.asyncio
    async def test_search_filters_enhanced_graph_results_as_of(self) -> None:
        """Search applies point-in-time validity after enhanced graph retrieval."""
        from sibyl_core.retrieval.hybrid import HybridResult

        search_module = import_module("sibyl_core.tools.search")
        current = MockEntity(
            id="current_claim",
            entity_type=EntityType.CLAIM,
            name="Current claim",
            created_at=datetime(2025, 1, 1, tzinfo=UTC),
            metadata={"valid_from": "2025-01-01T00:00:00+00:00"},
        )
        invalid = MockEntity(
            id="invalid_claim",
            entity_type=EntityType.CLAIM,
            name="Invalid claim",
            created_at=datetime(2025, 1, 1, tzinfo=UTC),
            metadata={"invalid_at": "2025-02-01T00:00:00+00:00"},
        )
        hybrid_search = AsyncMock(
            return_value=HybridResult(
                results=[(current, 0.9), (invalid, 0.8)],
                metadata={"entity_manager_search_completed": True},
            )
        )

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=AsyncMock())),
            ),
            patch("sibyl_core.tools.search.hybrid_search", hybrid_search),
        ):
            response = await search_module.search(
                query="temporal claim",
                organization_id="org_123",
                principal_id="user-123",
                include_raw_memory=False,
                include_documents=False,
                as_of="2025-03-01T00:00:00+00:00",
            )

        assert response.filters["as_of"] == "2025-03-01T00:00:00+00:00"
        assert [result.id for result in response.results] == ["current_claim"]

    @pytest.mark.asyncio
    async def test_search_filters_projected_memory_scope_from_enhanced_results(self) -> None:
        """Enhanced graph results respect projected-memory scope metadata."""
        from sibyl_core.retrieval.hybrid import HybridResult

        search_module = import_module("sibyl_core.tools.search")
        hidden = MockEntity(
            id="hidden_session",
            entity_type=EntityType.SESSION,
            name="Hidden session",
            content="Private session",
            metadata={
                "memory_scope": "private",
                "scope_key": "alice",
                "principal_id": "alice",
            },
        )
        owned = MockEntity(
            id="owned_session",
            entity_type=EntityType.SESSION,
            name="Owned session",
            content="Owned session",
            metadata={
                "memory_scope": "private",
                "scope_key": "bob",
                "principal_id": "bob",
            },
        )
        hybrid_search = AsyncMock(
            return_value=HybridResult(
                results=[(hidden, 0.99), (owned, 0.9)],
                metadata={"entity_manager_search_completed": True},
            )
        )

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=AsyncMock())),
            ),
            patch("sibyl_core.tools.search.hybrid_search", hybrid_search),
        ):
            response = await search_module.search(
                query="private",
                types=["session"],
                organization_id="org_123",
                include_documents=False,
                principal_id="bob",
            )

        assert [result.id for result in response.results] == ["owned_session"]
        assert response.results[0].metadata["candidate_kind"] == "node"
        assert response.results[0].metadata["retrieval_signals"] == ["hybrid"]
        assert response.results[0].metadata["candidate_organization_id"] == "org_123"
        assert response.results[0].metadata["candidate_memory_scope"] == "private"
        assert response.results[0].metadata["candidate_principal_id"] == "bob"
        result_filter = hybrid_search.await_args.kwargs["result_filter"]
        assert not result_filter(hidden)
        assert result_filter(owned)

    @pytest.mark.asyncio
    async def test_search_document_only_mode(self) -> None:
        """Search with types=['document'] skips graph search."""
        from sibyl_core.tools.search import search

        response = await search(
            query="test",
            types=["document"],
            organization_id="org_123",
            include_documents=False,  # Still skip actual doc search
        )
        assert response.graph_count == 0
        assert response.document_count == 0

    @pytest.mark.asyncio
    async def test_search_document_type_respects_include_documents_false(self) -> None:
        """Explicit store toggles win over document type expansion."""
        search_module = import_module("sibyl_core.tools.search")
        document_search = AsyncMock(return_value=[])

        with patch("sibyl_core.tools.search._search_documents", document_search):
            response = await search_module.search(
                query="test",
                types=["document"],
                organization_id="org_123",
                include_documents=False,
            )

        assert response.total == 0
        document_search.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_search_includes_raw_memory_with_facets(self) -> None:
        search_module = import_module("sibyl_core.tools.search")
        from sibyl_core.services.surreal_content import MemoryScope, RawMemory

        occurred_after = datetime(2014, 1, 1, tzinfo=UTC)
        occurred_before = datetime(2014, 12, 31, 23, 59, 59, tzinfo=UTC)
        as_of = datetime(2014, 7, 1, tzinfo=UTC)
        raw_memory = RawMemory(
            id="memory-1",
            organization_id="org_123",
            source_id="source-mail-1",
            principal_id="user-123",
            memory_scope=MemoryScope.PRIVATE,
            project_id="project_123",
            title="Mailbox thread",
            raw_content="Nova and Bliss discussed SurrealDB.",
            tags=["email"],
            metadata={
                "participants": ["nova@example.com", "bliss@example.com"],
                "labels": ["email"],
                "source_record_metadata": {"thread_id": "thread-1"},
            },
            capture_surface="mailbox",
            score=0.87,
            snippet="Nova and Bliss discussed <mark>SurrealDB</mark>.",
        )
        recall = AsyncMock(return_value=[raw_memory])

        with patch("sibyl_core.tools.search.recall_raw_memory", recall):
            response = await search_module.search(
                query="surrealdb",
                organization_id="org_123",
                principal_id="user-123",
                include_graph=False,
                include_documents=False,
                source_id="source-mail-1",
                project="project_123",
                accessible_projects={"project_123"},
                participants=["nova@example.com"],
                labels=["email"],
                thread_id="thread-1",
                occurred_after=occurred_after,
                occurred_before=occurred_before,
                as_of=as_of,
                limit=5,
            )

        recall.assert_awaited_once_with(
            organization_id="org_123",
            principal_id="user-123",
            source_authority=SourceReadAuthority("user-123", projects=frozenset({"project_123"})),
            query="surrealdb",
            memory_scope="private",
            scope_key=None,
            project_id="project_123",
            source_ids=["source-mail-1"],
            participants=["nova@example.com"],
            labels=["email"],
            thread_id="thread-1",
            occurred_after=occurred_after,
            occurred_before=occurred_before,
            created_after=None,
            as_of=as_of,
            limit=5,
        )
        assert response.total == 1
        assert response.raw_memory_count == 1
        result = response.results[0]
        assert result.id == "raw_memory:memory-1"
        assert result.type == "raw_memory"
        assert result.result_origin == "raw_memory"
        assert result.content == "Nova and Bliss discussed <mark>SurrealDB</mark>."
        assert result.metadata["candidate_kind"] == "raw_memory"
        assert result.metadata["candidate_memory_scope"] == "private"
        assert result.metadata["candidate_project_id"] == "project_123"
        assert result.metadata["source_id"] == "source-mail-1"

    @pytest.mark.asyncio
    async def test_search_raw_memory_reports_partial_recall_failure(self) -> None:
        search_module = import_module("sibyl_core.tools.search")
        from sibyl_core.memory_pipeline.retrieval import CandidateSourceResult
        from sibyl_core.services.surreal_content import (
            MemoryScope,
            RawMemory,
            RawMemoryRecallResult,
        )

        raw_memory = RawMemory(
            id="memory-1",
            organization_id="org_123",
            source_id="source-mail-1",
            principal_id="user-123",
            memory_scope=MemoryScope.PRIVATE,
            title="Mailbox thread",
            raw_content="Nova and Bliss discussed SurrealDB.",
            capture_surface="mailbox",
            score=0.87,
        )
        recall = AsyncMock(
            return_value=RawMemoryRecallResult(
                memories=(raw_memory,),
                sources=(
                    CandidateSourceResult.failed("raw_fulltext", "RuntimeError"),
                    CandidateSourceResult.success("raw_lexical", [raw_memory]),
                ),
            )
        )

        with patch("sibyl_core.tools.search.recall_raw_memory", recall):
            response = await search_module.search(
                query="surrealdb",
                types=["raw_memory"],
                organization_id="org_123",
                principal_id="user-123",
                include_graph=False,
                include_documents=False,
            )

        assert response.total == 1
        assert response.filters["raw_recall_degraded"] is True
        assert response.filters["raw_recall_failure_count"] == 1
        assert response.filters["search_source_degraded"] is True
        assert response.filters["search_source_failure_count"] == 1
        assert response.filters["search_source_failures"] == [
            {"source": "raw_fulltext", "error_type": "RuntimeError"}
        ]

    @pytest.mark.asyncio
    async def test_search_raw_memory_type_skips_graph_and_documents(self) -> None:
        search_module = import_module("sibyl_core.tools.search")
        recall = AsyncMock(return_value=[])
        document_search = AsyncMock(return_value=[])
        graph_runtime = AsyncMock()

        with (
            patch("sibyl_core.tools.search.recall_raw_memory", recall),
            patch("sibyl_core.tools.search._search_documents", document_search),
            patch("sibyl_core.tools.search.get_graph_runtime", graph_runtime),
        ):
            response = await search_module.search(
                query="raw memory",
                types=["raw_memory"],
                organization_id="org_123",
                principal_id="user-123",
                include_graph=True,
                include_documents=True,
            )

        assert response.total == 0
        recall.assert_awaited_once()
        document_search.assert_not_awaited()
        graph_runtime.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_search_raw_memory_respects_api_key_memory_scope_grants(self) -> None:
        search_module = import_module("sibyl_core.tools.search")
        recall = AsyncMock(return_value=[])

        with patch("sibyl_core.tools.search.recall_raw_memory", recall):
            response = await search_module.search(
                query="private memory",
                types=["raw_memory"],
                organization_id="org_123",
                principal_id="user-123",
                include_graph=False,
                include_documents=False,
                allowed_memory_scope_keys=set(),
            )

        assert response.total == 0
        recall.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_search_source_filters_respect_include_documents_false(self) -> None:
        """Graph-only searches stay graph-only even with document source filters."""
        search_module = import_module("sibyl_core.tools.search")
        document_search = AsyncMock(return_value=[])

        with patch("sibyl_core.tools.search._search_documents", document_search):
            response = await search_module.search(
                query="test",
                types=["pattern"],
                source_name="Next.js",
                organization_id="org_123",
                include_documents=False,
                include_graph=False,
            )

        assert response.total == 0
        document_search.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "scope",
        [{"project": "project_123"}, {"project_ids": ["project_123", "project_456"]}],
    )
    async def test_search_project_filter_skips_implicit_document_search(
        self, scope: dict[str, Any]
    ) -> None:
        """Project-scoped searches should not surface unscoped document results by default."""
        from sibyl_core.retrieval.hybrid import HybridResult

        search_module = import_module("sibyl_core.tools.search")
        document_search = AsyncMock(return_value=[])
        mock_entity_manager = AsyncMock()

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=mock_entity_manager)),
            ),
            patch("sibyl_core.tools.search._search_documents", document_search),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                AsyncMock(
                    return_value=HybridResult(
                        results=[],
                        metadata={"entity_manager_search_completed": True},
                    )
                ),
            ),
        ):
            response = await search_module.search(
                query="graph",
                organization_id="org_123",
                include_documents=True,
                include_graph=True,
                **scope,
            )

        assert response.document_count == 0
        assert "document_scope" not in response.filters
        document_search.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "scope_request",
        [
            {"project": "project_123", "source_name": "docs"},
            {"project_ids": ["project_123", "project_456"], "source_name": "docs"},
            {"project_ids": ["project_123"], "types": ["document"]},
            {},
        ],
    )
    async def test_search_explicit_source_name_keeps_document_search_with_project_filter(
        self, scope_request: dict[str, Any]
    ) -> None:
        """Explicit document filters keep document search enabled."""
        from sibyl_core.retrieval.hybrid import HybridResult

        search_module = import_module("sibyl_core.tools.search")
        document_search = AsyncMock(return_value=[])
        mock_entity_manager = AsyncMock()

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=mock_entity_manager)),
            ),
            patch("sibyl_core.tools.search._search_documents", document_search),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                AsyncMock(
                    return_value=HybridResult(
                        results=[],
                        metadata={"entity_manager_search_completed": True},
                    )
                ),
            ),
        ):
            response = await search_module.search(
                query="graph",
                organization_id="org_123",
                include_documents=True,
                include_graph=True,
                **scope_request,
            )

        assert response.filters["document_scope"] == "organization"
        document_search.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_search_empty_query_skips_graph(self) -> None:
        """Empty query skips graph search."""
        from sibyl_core.tools.search import search

        response = await search(
            query="",
            organization_id="org_123",
            include_documents=False,
        )
        assert response.total == 0
        assert response.query == ""

    @pytest.mark.asyncio
    async def test_search_empty_query_with_filters_lists_graph_entities(self) -> None:
        """Empty filtered graph search lists matching entities."""
        from sibyl_core.tools.search import search

        task = MockEntity(
            id="task_graph",
            entity_type=EntityType.TASK,
            name="Graph task",
            description="Filtered task",
            metadata={"project_id": "project_123", "status": "todo"},
        )
        mock_entity_manager = AsyncMock()
        mock_entity_manager.list_by_type = AsyncMock(return_value=[task])

        with patch(
            "sibyl_core.tools.search.get_graph_runtime",
            AsyncMock(return_value=make_graph_runtime(entity_manager=mock_entity_manager)),
        ):
            response = await search(
                query="",
                types=["task"],
                project="project_123",
                status="todo",
                organization_id="org_123",
                include_documents=False,
            )

        assert response.graph_count == 1
        assert response.results[0].id == "task_graph"
        mock_entity_manager.list_by_type.assert_awaited_once_with(
            EntityType.TASK,
            limit=10,
            offset=0,
            project_id="project_123",
            status="todo",
        )

    @pytest.mark.asyncio
    async def test_search_filters_project_entities_by_own_id(self) -> None:
        from sibyl_core.tools.search import search

        visible = MockEntity(
            id="project_visible",
            entity_type=EntityType.PROJECT,
            name="Visible project",
        )
        hidden = MockEntity(
            id="project_hidden",
            entity_type=EntityType.PROJECT,
            name="Hidden project",
        )
        mock_entity_manager = AsyncMock()
        mock_entity_manager.list_by_type = AsyncMock(return_value=[visible, hidden])

        with patch(
            "sibyl_core.tools.search.get_graph_runtime",
            AsyncMock(return_value=make_graph_runtime(entity_manager=mock_entity_manager)),
        ):
            response = await search(
                query="",
                types=["project"],
                accessible_projects={"project_visible"},
                organization_id="org_123",
                include_documents=False,
            )

        assert response.graph_count == 1
        assert [result.id for result in response.results] == ["project_visible"]
        mock_entity_manager.list_by_type.assert_awaited_once_with(
            EntityType.PROJECT,
            limit=10,
            offset=0,
            project_id=None,
            status=None,
        )

    @pytest.mark.asyncio
    async def test_search_empty_query_with_sparse_filters_pages_until_match(self) -> None:
        """Empty filtered graph search does not drop later matches after a short first page."""
        from sibyl_core.tools.search import search

        javascript_pattern = MockEntity(
            id="pattern_js",
            entity_type=EntityType.PATTERN,
            name="JavaScript pattern",
            languages=["javascript"],
        )
        python_pattern = MockEntity(
            id="pattern_python",
            entity_type=EntityType.PATTERN,
            name="Python pattern",
            languages=["python"],
        )

        async def list_by_type(
            entity_type: EntityType,
            *,
            limit: int,
            offset: int,
            project_id: str | None,
            status: str | None,
        ) -> list[MockEntity]:
            assert entity_type is EntityType.PATTERN
            assert limit == 1
            assert project_id is None
            assert status is None
            if offset == 0:
                return [javascript_pattern]
            if offset == 1:
                return [python_pattern]
            return []

        mock_entity_manager = AsyncMock()
        mock_entity_manager.list_by_type = AsyncMock(side_effect=list_by_type)

        with patch(
            "sibyl_core.tools.search.get_graph_runtime",
            AsyncMock(return_value=make_graph_runtime(entity_manager=mock_entity_manager)),
        ):
            response = await search(
                query="",
                types=["pattern"],
                language="python",
                organization_id="org_123",
                principal_id="user-123",
                include_documents=False,
                limit=1,
            )

        assert response.graph_count == 1
        assert response.results[0].id == "pattern_python"
        assert mock_entity_manager.list_by_type.await_count == 2

    @pytest.mark.asyncio
    async def test_search_returns_response_structure(self) -> None:
        """Search returns properly structured SearchResponse."""
        from sibyl_core.tools.search import search

        response = await search(
            query="test",
            organization_id="org_123",
            include_documents=False,
            include_graph=False,
        )
        assert isinstance(response, SearchResponse)
        assert isinstance(response.results, list)
        assert isinstance(response.total, int)
        assert isinstance(response.filters, dict)

    @pytest.mark.asyncio
    async def test_search_exposure_stamps_returned_graph_results(self) -> None:
        from sibyl_core.tools.search import search

        pattern = MockEntity(
            id="pattern_exposed",
            entity_type=EntityType.PATTERN,
            name="Exposed pattern",
        )
        mock_entity_manager = AsyncMock()
        mock_entity_manager.list_by_type = AsyncMock(return_value=[pattern])
        recorded_events: list[Any] = []
        stamp_memory_usage = AsyncMock(return_value=())

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=mock_entity_manager)),
            ),
            patch("sibyl_core.tools.usage_exposure.get_shared_surreal_content_client", AsyncMock()),
            patch("sibyl_core.tools.usage_exposure.get_surreal_graph_client", AsyncMock()),
            patch(
                "sibyl_core.tools.usage_exposure.record_memory_usage_events",
                AsyncMock(side_effect=_fake_record_memory_usage_events(recorded_events)),
            ),
            patch("sibyl_core.tools.usage_exposure.stamp_memory_usage", stamp_memory_usage),
        ):
            response = await search(
                query="",
                types=["pattern"],
                organization_id="org-123",
                principal_id="user-123",
                include_documents=False,
                include_raw_memory=False,
                limit=1,
            )
            assert await drain_pending_exposure_stamps() == 1

        summary = response.filters["usage_exposure"]
        assert summary["source_surface"] == "search"
        assert summary["returned_count"] == 1
        assert summary["stamped_count"] == 1
        assert summary["coverage_complete"] is True
        assert response.results[0].metadata["usage_exposure"]["status"] == "stamped"
        assert response.results[0].metadata["cite_id"] == "pattern_exposed"
        assert recorded_events[0].item_kind == MemoryUsageItemKind.GRAPH_ENTITY
        assert recorded_events[0].item_id == "pattern_exposed"
        stamp_memory_usage.assert_awaited_once()
        assert [target.item_id for target in stamp_memory_usage.await_args.args[1]] == [
            "pattern_exposed"
        ]

    @pytest.mark.asyncio
    async def test_search_exposure_accounts_for_document_exclusions(self) -> None:
        from sibyl_core.tools.search import search

        async def document_search(**_: object) -> list[SearchResult]:
            return [
                SearchResult(
                    id="document-1",
                    type="document",
                    name="Context docs",
                    content="docs",
                    score=0.9,
                    result_origin="document",
                    metadata={"document_id": "document-1"},
                )
            ]

        with patch("sibyl_core.tools.search._search_documents", document_search):
            response = await search(
                query="context",
                types=["document"],
                organization_id="org-123",
                include_graph=False,
                include_documents=True,
                limit=1,
            )

        summary = response.filters["usage_exposure"]
        assert summary["returned_count"] == 1
        assert summary["stamped_count"] == 0
        assert summary["excluded_count"] == 1
        assert summary["coverage_complete"] is True
        assert response.results[0].metadata["usage_exposure"]["status"] == "excluded"
        assert response.results[0].metadata["usage_exposure"]["reason"] == "unsupported_item_kind"

    @pytest.mark.asyncio
    async def test_search_exposure_keeps_raw_stamp_when_graph_stamp_fails(self) -> None:
        from sibyl_core.tools.usage_exposure import annotate_search_result_exposures

        results = [
            SearchResult(
                id="raw_memory:raw-1",
                type="raw_memory",
                name="Raw memory",
                content="raw",
                score=0.9,
                result_origin="raw_memory",
            ),
            SearchResult(
                id="pattern-1",
                type="pattern",
                name="Pattern",
                content="graph",
                score=0.8,
                result_origin="graph",
            ),
        ]
        recorded_events: list[Any] = []
        stamp_memory_usage = AsyncMock(return_value=())

        with (
            patch("sibyl_core.tools.usage_exposure.get_shared_surreal_content_client", AsyncMock()),
            patch(
                "sibyl_core.tools.usage_exposure.get_surreal_graph_client",
                AsyncMock(side_effect=RuntimeError("graph down")),
            ),
            patch(
                "sibyl_core.tools.usage_exposure.record_memory_usage_events",
                AsyncMock(side_effect=_fake_record_memory_usage_events(recorded_events)),
            ),
            patch("sibyl_core.tools.usage_exposure.stamp_memory_usage", stamp_memory_usage),
        ):
            summary = await annotate_search_result_exposures(
                results,
                organization_id="org-123",
                principal_id="user-123",
                project_id="project-123",
            )
            assert await drain_pending_exposure_stamps() == 1

        assert summary["returned_count"] == 2
        assert summary["stamped_count"] == 1
        assert summary["excluded_count"] == 1
        assert summary["coverage_complete"] is True
        assert [event.item_id for event in recorded_events] == ["raw-1"]
        assert recorded_events[0].item_kind == MemoryUsageItemKind.RAW_CAPTURE
        assert stamp_memory_usage.await_args.kwargs["graph_client"] is None
        assert results[0].metadata["usage_exposure"]["status"] == "stamped"
        assert results[1].metadata["usage_exposure"]["status"] == "excluded"
        assert results[1].metadata["usage_exposure"]["reason"] == "recording_failed"
        assert results[1].metadata["usage_exposure"]["detail"] == "RuntimeError"

    @pytest.mark.asyncio
    async def test_usage_citation_stamps_raw_and_graph_targets(self) -> None:
        from sibyl_core.tools.usage_citation import record_cited_item_usages

        recorded_events: list[Any] = []
        decision = SimpleNamespace(id="decision-1", metadata={"project_id": "project-123"})
        runtime = SimpleNamespace(
            client=object(),
            entity_manager=SimpleNamespace(get_many=AsyncMock(return_value=[decision])),
        )

        async def fake_record_memory_usage(
            content_client: object,
            events: list[Any],
            *,
            graph_client: object | None = None,
        ) -> MemoryUsageWriteResult:
            recorded_events.extend(events)
            return MemoryUsageWriteResult(
                events_processed=len(events),
                stamps=tuple(
                    MemoryUsageStamp(
                        item_kind=MemoryUsageItemKind(str(event.item_kind)),
                        item_id=event.item_id,
                        retrieval_count=0,
                        citation_count=1,
                        last_recalled_at=None,
                        last_used_at=datetime.now(UTC),
                    )
                    for event in events
                ),
            )

        with (
            patch("sibyl_core.tools.usage_citation.get_shared_surreal_content_client", AsyncMock()),
            _reads_raw_memory("user-123"),
            patch(
                "sibyl_core.tools.usage_citation.get_surreal_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch(
                "sibyl_core.tools.usage_citation.record_memory_usage",
                AsyncMock(side_effect=fake_record_memory_usage),
            ),
        ):
            summary = await record_cited_item_usages(
                ["raw_memory:raw-1", "decision-1", "decision-1", "document:doc-1"],
                organization_id="org-123",
                principal_id="user-123",
                project_id="project-123",
                source_surface="test_cite",
                **_READER,
            )

        assert summary["cited_count"] == 3
        assert summary["stamped_count"] == 2
        assert summary["excluded_count"] == 1
        assert summary["coverage_complete"] is True
        assert [event.item_kind for event in recorded_events] == [
            MemoryUsageItemKind.RAW_CAPTURE,
            MemoryUsageItemKind.GRAPH_ENTITY,
        ]
        assert [event.item_id for event in recorded_events] == ["raw-1", "decision-1"]

    @pytest.mark.asyncio
    async def test_usage_citation_keeps_raw_stamp_when_graph_stamp_fails(self) -> None:
        from sibyl_core.tools.usage_citation import record_cited_item_usages

        recorded_events: list[Any] = []

        async def fake_record_memory_usage(
            content_client: object,
            events: list[Any],
            *,
            graph_client: object | None = None,
        ) -> MemoryUsageWriteResult:
            recorded_events.extend(events)
            return MemoryUsageWriteResult(
                events_processed=len(events),
                stamps=tuple(
                    MemoryUsageStamp(
                        item_kind=MemoryUsageItemKind(str(event.item_kind)),
                        item_id=event.item_id,
                        retrieval_count=0,
                        citation_count=1,
                        last_recalled_at=None,
                        last_used_at=datetime.now(UTC),
                    )
                    for event in events
                ),
            )

        with (
            patch("sibyl_core.tools.usage_citation.get_shared_surreal_content_client", AsyncMock()),
            _reads_raw_memory("user-123"),
            patch(
                "sibyl_core.tools.usage_citation.get_surreal_graph_runtime",
                AsyncMock(side_effect=RuntimeError("graph down")),
            ),
            patch(
                "sibyl_core.tools.usage_citation.record_memory_usage",
                AsyncMock(side_effect=fake_record_memory_usage),
            ),
        ):
            summary = await record_cited_item_usages(
                "raw_memory:raw-1,decision-1",
                organization_id="org-123",
                principal_id="user-123",
                project_id="project-123",
                source_surface="test_cite",
                **_READER,
            )

        assert summary["cited_count"] == 2
        assert summary["stamped_count"] == 1
        assert summary["excluded_count"] == 1
        assert summary["coverage_complete"] is True
        assert summary["exclusions"] == [
            {
                "cited_id": "decision-1",
                "detail": "RuntimeError",
                "reason": "recording_failed",
            }
        ]
        assert recorded_events[0].item_kind == MemoryUsageItemKind.RAW_CAPTURE
        assert recorded_events[0].item_id == "raw-1"

    @pytest.mark.asyncio
    async def test_usage_citation_records_misleading_signal(self) -> None:
        from sibyl_core.tools.usage_citation import record_cited_item_usages

        recorded_events: list[Any] = []

        async def fake_record_memory_usage(
            content_client: object,
            events: list[Any],
            *,
            graph_client: object | None = None,
        ) -> MemoryUsageWriteResult:
            recorded_events.extend(events)
            return MemoryUsageWriteResult(
                events_processed=len(events),
                stamps=tuple(
                    MemoryUsageStamp(
                        item_kind=MemoryUsageItemKind(str(event.item_kind)),
                        item_id=event.item_id,
                        retrieval_count=0,
                        citation_count=0,
                        last_recalled_at=None,
                        last_used_at=None,
                        misled_count=1,
                    )
                    for event in events
                ),
            )

        with (
            patch("sibyl_core.tools.usage_citation.get_shared_surreal_content_client", AsyncMock()),
            _reads_raw_memory("user-123"),
            patch(
                "sibyl_core.tools.usage_citation.record_memory_usage",
                AsyncMock(side_effect=fake_record_memory_usage),
            ),
        ):
            summary = await record_cited_item_usages(
                ["raw_memory:raw-1"],
                organization_id="org-123",
                principal_id="user-123",
                project_id=None,
                source_surface="test_misled",
                **_READER,
                misled=True,
            )

        assert summary["signal_type"] == MemoryUsageSignal.MISLED.value
        assert summary["stamped_count"] == 1
        assert recorded_events[0].signal_type == MemoryUsageSignal.MISLED

    @pytest.mark.asyncio
    async def test_search_document_timeout_returns_without_results(self) -> None:
        search_module = import_module("sibyl_core.tools.search")

        async def slow_document_search(**_: object) -> list[SearchResult]:
            await asyncio.sleep(0.05)
            return [
                SearchResult(
                    id="doc-timeout",
                    type="document",
                    name="Too slow",
                    content="",
                    score=1.0,
                    result_origin="document",
                )
            ]

        with (
            patch("sibyl_core.tools.search._search_documents", slow_document_search),
            patch.object(search_module, "DOCUMENT_SEARCH_TIMEOUT_SECONDS", 0.001),
        ):
            response = await search_module.search(
                query="test",
                organization_id="org_123",
                include_documents=True,
                include_graph=False,
            )

        assert response.total == 0
        assert response.document_count == 0
        assert response.filters["search_source_degraded"] is True
        assert response.filters["search_source_failure_count"] == 1
        assert response.filters["search_source_failures"] == [
            {"source": "document", "error_type": "TimeoutError"}
        ]

    @pytest.mark.asyncio
    async def test_search_raw_memory_failure_reports_degraded_source(self) -> None:
        search_module = import_module("sibyl_core.tools.search")
        recall = AsyncMock(side_effect=RuntimeError("raw recall down"))

        with patch("sibyl_core.tools.search.recall_raw_memory", recall):
            response = await search_module.search(
                query="raw memory",
                types=["raw_memory"],
                organization_id="org_123",
                principal_id="user-123",
                include_graph=False,
                include_documents=False,
            )

        assert response.total == 0
        assert response.filters["search_source_degraded"] is True
        assert response.filters["search_source_failure_count"] == 1
        assert response.filters["search_source_failures"] == [
            {"source": "raw_memory", "error_type": "RuntimeError"}
        ]

    @pytest.mark.asyncio
    async def test_search_graph_failure_reports_degraded_source(self) -> None:
        search_module = import_module("sibyl_core.tools.search")

        with patch(
            "sibyl_core.tools.search.get_graph_runtime",
            AsyncMock(side_effect=RuntimeError("graph unavailable")),
        ):
            response = await search_module.search(
                query="graph memory",
                organization_id="org_123",
                include_graph=True,
                include_documents=False,
            )

        assert response.total == 0
        assert response.filters["search_source_degraded"] is True
        assert response.filters["search_source_failure_count"] == 1
        assert response.filters["search_source_failures"] == [
            {"source": "graph", "error_type": "RuntimeError"}
        ]

    @pytest.mark.asyncio
    async def test_search_drops_graph_source_when_lifecycle_lookup_fails(self) -> None:
        search_module = import_module("sibyl_core.tools.search")
        unchecked = MockEntity(
            id="edge_only_retired",
            entity_type=EntityType.PATTERN,
            name="Unchecked retired pattern",
            description="The edge lookup must decide whether this row is current.",
        )
        entity_manager = AsyncMock()
        entity_manager.search = AsyncMock(return_value=[(unchecked, 0.9)])
        entity_manager.search_exact_name = AsyncMock(return_value=[])

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=entity_manager)),
            ),
            patch(
                "sibyl_core.tools.search._apply_current_entity_gate",
                AsyncMock(side_effect=RuntimeError("lifecycle lookup failed")),
            ),
        ):
            response = await search_module.search(
                query="retired pattern",
                types=["pattern"],
                organization_id="org_123",
                include_documents=False,
                include_raw_memory=False,
                use_enhanced=False,
            )

        assert response.results == []
        assert response.graph_count == 0
        assert response.filters["search_source_failures"] == [
            {"source": "graph", "error_type": "RuntimeError"}
        ]

    @pytest.mark.asyncio
    async def test_search_regates_fallback_after_hybrid_lifecycle_failure(self) -> None:
        search_module = import_module("sibyl_core.tools.search")
        unchecked = MockEntity(
            id="edge_only_retired",
            entity_type=EntityType.PATTERN,
            name="Unchecked retired pattern",
            description="Fallback must not bypass the failed lifecycle lookup.",
        )
        entity_manager = AsyncMock()
        entity_manager.search = AsyncMock(return_value=[(unchecked, 0.9)])
        entity_manager.search_exact_name = AsyncMock(return_value=[])
        final_gate = AsyncMock(side_effect=RuntimeError("lifecycle lookup failed"))

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=entity_manager)),
            ),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                AsyncMock(side_effect=RuntimeError("hybrid lifecycle lookup failed")),
            ),
            patch("sibyl_core.tools.search._apply_current_entity_gate", final_gate),
        ):
            response = await search_module.search(
                query="retired pattern",
                types=["pattern"],
                organization_id="org_123",
                include_documents=False,
                include_raw_memory=False,
                use_enhanced=True,
            )

        assert response.results == []
        assert response.graph_count == 0
        final_gate.assert_awaited_once()
        assert response.filters["search_source_failures"] == [
            {"source": "graph_enhanced", "error_type": "RuntimeError"},
            {"source": "graph", "error_type": "RuntimeError"},
        ]

    @pytest.mark.asyncio
    async def test_search_hybrid_failure_reports_degraded_source_after_fallback(self) -> None:
        search_module = import_module("sibyl_core.tools.search")
        fallback = MockEntity(
            id="fallback_pattern",
            entity_type=EntityType.PATTERN,
            name="Fallback pattern",
            description="Recovered from entity-manager search.",
        )
        entity_manager = AsyncMock()
        entity_manager.search = AsyncMock(return_value=[(fallback, 0.8)])
        entity_manager.search_exact_name = AsyncMock(return_value=[])

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=entity_manager)),
            ),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                AsyncMock(side_effect=RuntimeError("hybrid unavailable")),
            ),
        ):
            response = await search_module.search(
                query="fallback pattern",
                organization_id="org_123",
                principal_id="user-123",
                include_raw_memory=False,
                include_documents=False,
            )

        assert [result.id for result in response.results] == ["fallback_pattern"]
        assert response.filters["search_source_degraded"] is True
        assert response.filters["search_source_failures"] == [
            {"source": "graph_enhanced", "error_type": "RuntimeError"}
        ]

    @pytest.mark.asyncio
    async def test_search_exact_name_failure_reports_degraded_source(self) -> None:
        from sibyl_core.retrieval.hybrid import HybridResult

        search_module = import_module("sibyl_core.tools.search")
        hybrid = MockEntity(
            id="hybrid_pattern",
            entity_type=EntityType.PATTERN,
            name="Hybrid pattern",
            description="Recovered from hybrid search.",
        )
        entity_manager = AsyncMock()
        entity_manager.search_exact_name = AsyncMock(
            side_effect=RuntimeError("exact name unavailable")
        )

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=entity_manager)),
            ),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                AsyncMock(return_value=HybridResult(results=[(hybrid, 0.9)])),
            ),
        ):
            response = await search_module.search(
                query="unmatched title",
                organization_id="org_123",
                principal_id="user-123",
                include_raw_memory=False,
                include_documents=False,
            )

        assert [result.id for result in response.results] == ["hybrid_pattern"]
        assert response.filters["search_source_degraded"] is True
        assert response.filters["search_source_failures"] == [
            {"source": "graph_exact_name", "error_type": "RuntimeError"}
        ]

    @pytest.mark.asyncio
    async def test_search_with_graph_cancels_slow_document_join(self) -> None:
        from sibyl_core.retrieval.hybrid import HybridResult

        search_module = import_module("sibyl_core.tools.search")
        cancelled = asyncio.Event()

        async def slow_document_search(**_: object) -> list[SearchResult]:
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return []

        async def graph_search(**_: object) -> HybridResult:
            return HybridResult(
                results=[],
                metadata={"entity_manager_search_completed": True},
            )

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=AsyncMock())),
            ),
            patch("sibyl_core.tools.search._search_documents", slow_document_search),
            patch("sibyl_core.tools.search.hybrid_search", graph_search),
            patch.object(search_module, "DOCUMENT_SEARCH_TIMEOUT_SECONDS", 1.0),
            patch.object(search_module, "DOCUMENT_SEARCH_GRAPH_JOIN_TIMEOUT_SECONDS", 0.001),
        ):
            response = await search_module.search(
                query="fast graph slow docs",
                organization_id="org_123",
                include_documents=True,
                include_graph=True,
            )

        assert cancelled.is_set()
        assert response.total == 0
        assert response.document_count == 0

    @pytest.mark.asyncio
    async def test_search_with_graph_uses_short_document_budget(self) -> None:
        from sibyl_core.retrieval.hybrid import HybridResult

        search_module = import_module("sibyl_core.tools.search")
        cancelled = asyncio.Event()

        async def slow_document_search(**_: object) -> list[SearchResult]:
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.set()
                raise
            return []

        async def graph_search(**_: object) -> HybridResult:
            await asyncio.sleep(0.02)
            return HybridResult(
                results=[],
                metadata={"entity_manager_search_completed": True},
            )

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=AsyncMock())),
            ),
            patch("sibyl_core.tools.search._search_documents", slow_document_search),
            patch("sibyl_core.tools.search.hybrid_search", graph_search),
            patch.object(search_module, "DOCUMENT_SEARCH_TIMEOUT_SECONDS", 10.0),
            patch.object(search_module, "DOCUMENT_SEARCH_GRAPH_JOIN_TIMEOUT_SECONDS", 0.001),
        ):
            response = await search_module.search(
                query="fast graph slow docs",
                organization_id="org_123",
                include_documents=True,
                include_graph=True,
            )

        assert cancelled.is_set()
        assert response.document_count == 0

    @pytest.mark.asyncio
    async def test_search_promotes_exact_title_match_over_noisy_hybrid_results(self) -> None:
        """Enhanced search should overlay exact graph title matches ahead of noisy seeds."""
        from sibyl_core.retrieval.hybrid import HybridResult
        from sibyl_core.tools.search import search

        noisy = MockEntity(
            id="pattern_noisy",
            entity_type=EntityType.PATTERN,
            name="Searchable E2E stale partial",
            description="Noisy hybrid result",
        )
        exact = MockEntity(
            id="pattern_exact",
            entity_type=EntityType.PATTERN,
            name="Searchable E2E e2e-1234",
            description="Fresh exact match",
            content="Unique searchable content e2e-1234 for verification",
        )

        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.search_exact_name = AsyncMock(return_value=[(exact, 2.0)])

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(
                    return_value=make_graph_runtime(
                        client=mock_client,
                        entity_manager=mock_entity_manager,
                    )
                ),
            ),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                new=AsyncMock(return_value=HybridResult(results=[(noisy, 0.95)])),
            ),
        ):
            response = await search(
                query="Searchable E2E e2e-1234",
                types=["pattern"],
                organization_id="org_123",
                principal_id="user-123",
                include_documents=False,
            )

        assert response.graph_count == 2
        assert [result.id for result in response.results[:2]] == ["pattern_exact", "pattern_noisy"]
        mock_entity_manager.search_exact_name.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_search_accepts_guide_type_alias(self) -> None:
        """Guide is the public name for existing guide storage rows."""
        from sibyl_core.retrieval.hybrid import HybridResult
        from sibyl_core.tools.search import search

        guide = MockEntity(
            id="guide_error_handling",
            entity_type=EntityType.GUIDE,
            name="Error handling guide",
            description="Boundary validation and Result types.",
        )

        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.search_exact_name = AsyncMock(return_value=[])
        hybrid_search = AsyncMock(return_value=HybridResult(results=[(guide, 0.95)]))

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(
                    return_value=make_graph_runtime(
                        client=mock_client,
                        entity_manager=mock_entity_manager,
                    )
                ),
            ),
            patch("sibyl_core.tools.search.hybrid_search", new=hybrid_search),
        ):
            response = await search(
                query="error handling",
                types=["guide"],
                organization_id="org_123",
                principal_id="user-123",
                include_documents=False,
            )

        assert [result.id for result in response.results] == ["guide_error_handling"]
        assert hybrid_search.await_args.kwargs["entity_types"] == [EntityType.GUIDE]

    @pytest.mark.asyncio
    async def test_search_uses_exact_title_lookup_when_fallback_search_is_empty(self) -> None:
        """Exact title lookup should still run when hybrid and fallback search miss."""
        from sibyl_core.retrieval.hybrid import HybridResult
        from sibyl_core.tools.search import search

        exact = MockEntity(
            id="pattern_exact",
            entity_type=EntityType.PATTERN,
            name="Searchable E2E e2e-1234",
            description="Fresh exact match",
            content="Unique searchable content e2e-1234 for verification",
        )

        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.search = AsyncMock(return_value=[])
        mock_entity_manager.search_exact_name = AsyncMock(return_value=[(exact, 2.0)])

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(
                    return_value=make_graph_runtime(
                        client=mock_client,
                        entity_manager=mock_entity_manager,
                    )
                ),
            ),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                new=AsyncMock(return_value=HybridResult(results=[])),
            ),
        ):
            response = await search(
                query="Searchable E2E e2e-1234",
                types=["pattern"],
                organization_id="org_123",
                principal_id="user-123",
                include_documents=False,
            )

        assert response.graph_count == 1
        assert [result.id for result in response.results] == ["pattern_exact"]
        mock_entity_manager.search.assert_awaited_once()
        mock_entity_manager.search_exact_name.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_search_still_rescues_exact_name_after_exhaustive_hybrid_miss(self) -> None:
        from sibyl_core.retrieval.hybrid import HybridResult
        from sibyl_core.tools.search import search

        exact = MockEntity(
            id="pattern_exact_after_hybrid",
            entity_type=EntityType.PATTERN,
            name="task notification bzzmrxv82 tool toolu_01s1pyuhrut1ljdyhxcbuxzk",
            description="Exact-name rescue",
            content="Exact result survives an exhaustive semantic miss.",
        )
        mock_client = AsyncMock()
        mock_client.execute_query = AsyncMock(return_value=[])
        mock_entity_manager = AsyncMock()
        mock_entity_manager.search = AsyncMock(return_value=[])
        mock_entity_manager.search_exact_name = AsyncMock(return_value=[(exact, 2.0)])

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(
                    return_value=make_graph_runtime(
                        client=mock_client,
                        entity_manager=mock_entity_manager,
                    )
                ),
            ),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                new=AsyncMock(
                    return_value=HybridResult(
                        results=[],
                        metadata={"entity_manager_search_completed": True},
                    )
                ),
            ),
        ):
            response = await search(
                query="task notification bzzmrxv82 tool toolu_01s1pyuhrut1ljdyhxcbuxzk",
                organization_id="org_123",
                principal_id="user-123",
                include_raw_memory=False,
                include_documents=False,
            )

        assert response.graph_count == 1
        assert [result.id for result in response.results] == ["pattern_exact_after_hybrid"]
        mock_entity_manager.search.assert_not_awaited()
        mock_entity_manager.search_exact_name.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_retired_exact_name_hit_cannot_block_current_exact_name_rescue(self) -> None:
        from sibyl_core.retrieval.hybrid import HybridResult
        from sibyl_core.tools.search import search

        query = "Current memory title"
        retired = MockEntity(
            id="pattern_retired_exact",
            entity_type=EntityType.PATTERN,
            name=query,
            metadata={"lifecycle_state": "superseded"},
        )
        current = MockEntity(
            id="pattern_current_exact",
            entity_type=EntityType.PATTERN,
            name=query,
        )
        mock_client = AsyncMock()
        mock_client.execute_query = AsyncMock(return_value=[])
        mock_entity_manager = AsyncMock()
        mock_entity_manager.search = AsyncMock(return_value=[])
        mock_entity_manager.search_exact_name = AsyncMock(return_value=[(current, 2.0)])

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(
                    return_value=make_graph_runtime(
                        client=mock_client,
                        entity_manager=mock_entity_manager,
                    )
                ),
            ),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                new=AsyncMock(
                    return_value=HybridResult(
                        results=[(retired, 1.0)],
                        metadata={"entity_manager_search_completed": True},
                    )
                ),
            ),
        ):
            response = await search(
                query=query,
                types=["pattern"],
                organization_id="org_123",
                principal_id="user-123",
                include_documents=False,
            )

        assert [result.id for result in response.results] == ["pattern_current_exact"]
        mock_entity_manager.search.assert_not_awaited()
        mock_entity_manager.search_exact_name.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_search_overlaps_document_search_with_graph_search(self) -> None:
        from sibyl_core.retrieval.hybrid import HybridResult
        from sibyl_core.tools.search import search

        events: list[str] = []

        async def document_search(**_: object) -> list[SearchResult]:
            events.append("document_start")
            await asyncio.sleep(0)
            events.append("document_done")
            return [
                SearchResult(
                    id="doc-1",
                    type="document",
                    name="Document",
                    content="Document result",
                    score=0.8,
                    result_origin="document",
                )
            ]

        async def graph_search(**_: object) -> HybridResult:
            events.append("graph_start")
            await asyncio.sleep(0.02)
            events.append("graph_done")
            return HybridResult(
                results=[],
                metadata={"entity_manager_search_completed": True},
            )

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=AsyncMock())),
            ),
            patch("sibyl_core.tools.search._search_documents", document_search),
            patch("sibyl_core.tools.search.hybrid_search", graph_search),
        ):
            response = await search(
                query="slow graph fast docs",
                organization_id="org_123",
                include_documents=True,
            )

        assert response.document_count == 1
        assert events.index("document_start") < events.index("graph_done")

    @pytest.mark.asyncio
    async def test_search_fuses_graph_and_document_results_by_source_rank(self) -> None:
        from sibyl_core.retrieval.hybrid import HybridResult
        from sibyl_core.tools.search import search

        task = MockEntity(
            id="task_graph",
            entity_type=EntityType.TASK,
            name="Graph task",
            description="Graph result with a low backend score.",
            content="Graph result with a low backend score.",
        )
        pattern = MockEntity(
            id="pattern_graph",
            entity_type=EntityType.PATTERN,
            name="Graph pattern",
            description="Second graph result.",
            content="Second graph result.",
        )
        doc_results = [
            SearchResult(
                id=f"doc_{index}",
                type="document",
                name=f"Doc {index}",
                content="Documentation result with a higher backend score.",
                score=0.3 - (index * 0.001),
                result_origin="document",
            )
            for index in range(5)
        ]

        mock_entity_manager = AsyncMock()
        mock_entity_manager.search_exact_name = AsyncMock(return_value=[])

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=mock_entity_manager)),
            ),
            patch("sibyl_core.tools.search._search_documents", AsyncMock(return_value=doc_results)),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                AsyncMock(
                    return_value=HybridResult(
                        results=[(task, 0.02), (pattern, 0.01)],
                        metadata={"entity_manager_search_completed": True},
                    )
                ),
            ),
        ):
            response = await search(
                query="graph",
                organization_id="org_123",
                principal_id="user-123",
                include_raw_memory=False,
                include_documents=True,
                limit=5,
            )

        assert response.graph_count == 2
        assert response.document_count == 3
        assert [result.result_origin for result in response.results] == [
            "graph",
            "document",
            "graph",
            "document",
            "document",
        ]

    @pytest.mark.asyncio
    async def test_search_skips_redundant_probes_when_fallback_search_errors(self) -> None:
        """Graph search failures should not trigger more graph probes for the same query."""
        from sibyl_core.retrieval.hybrid import HybridResult
        from sibyl_core.tools.search import search

        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.search = AsyncMock(side_effect=RuntimeError("graph search blew up"))
        mock_entity_manager.search_exact_name = AsyncMock(return_value=[])

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(
                    return_value=make_graph_runtime(
                        client=mock_client,
                        entity_manager=mock_entity_manager,
                    )
                ),
            ),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                new=AsyncMock(return_value=HybridResult(results=[])),
            ),
        ):
            response = await search(
                query="Searchable E2E e2e-1234",
                types=["pattern"],
                organization_id="org_123",
                include_documents=False,
            )

        assert response.graph_count == 0
        mock_entity_manager.search.assert_awaited_once()
        mock_entity_manager.search_exact_name.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_search_skips_untyped_retry_when_typed_fallback_errors(self) -> None:
        """Typed search failures should not immediately retry the same backend untyped."""
        from sibyl_core.retrieval.hybrid import HybridResult
        from sibyl_core.tools.search import search

        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.search = AsyncMock(side_effect=RuntimeError("graph search blew up"))
        mock_entity_manager.search_exact_name = AsyncMock(return_value=[])

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(
                    return_value=make_graph_runtime(
                        client=mock_client,
                        entity_manager=mock_entity_manager,
                    )
                ),
            ),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                new=AsyncMock(return_value=HybridResult(results=[])),
            ),
        ):
            response = await search(
                query="remember project scoped",
                types=["decision"],
                project="project_123",
                organization_id="org_123",
                include_documents=False,
            )

        assert response.graph_count == 0
        mock_entity_manager.search.assert_awaited_once()
        mock_entity_manager.search_exact_name.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_search_retries_untyped_when_typed_backend_misses(self) -> None:
        """Typed search keeps facet recall working when backend type filtering misses."""
        from sibyl_core.retrieval.hybrid import HybridResult
        from sibyl_core.tools.search import search

        decision = MockEntity(
            id="decision_project_scope",
            entity_type=EntityType.DECISION,
            name="Scoped remember captures linked project context",
            description="Project-scoped remember should be recalled.",
            content="Project-scoped remember should be recalled.",
            metadata={"project_id": "project_123"},
        )
        procedure = MockEntity(
            id="procedure_other",
            entity_type=EntityType.PROCEDURE,
            name="Unrelated procedure",
            description="Typed backend returned the wrong type.",
            content="Typed backend returned the wrong type.",
            metadata={"project_id": "project_123"},
        )

        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.search = AsyncMock(side_effect=[[(procedure, 0.9)], [(decision, 1.0)]])
        mock_entity_manager.search_exact_name = AsyncMock(return_value=[])

        with (
            patch(
                "sibyl_core.tools.search.get_graph_runtime",
                AsyncMock(
                    return_value=make_graph_runtime(
                        client=mock_client,
                        entity_manager=mock_entity_manager,
                    )
                ),
            ),
            patch(
                "sibyl_core.tools.search.hybrid_search",
                new=AsyncMock(return_value=HybridResult(results=[])),
            ),
        ):
            response = await search(
                query="remember project scoped",
                types=["decision"],
                project="project_123",
                organization_id="org_123",
                include_documents=False,
            )

        assert response.graph_count == 1
        assert [result.id for result in response.results] == ["decision_project_scope"]
        assert mock_entity_manager.search.await_count == 2


class TestDocumentSearchFusion:
    """Test document-side search fusion helpers."""

    def test_dedupe_document_rows_keeps_best_chunk_per_document(self) -> None:
        """Each document keeps only its best-scoring chunk."""
        from sibyl_core.tools.search import _dedupe_document_rows

        doc1 = MagicMock()
        doc1.id = "doc_1"
        doc2 = MagicMock()
        doc2.id = "doc_2"

        rows = [
            (MagicMock(id="chunk_a"), doc1, "Docs", "src_1", 0.61),
            (MagicMock(id="chunk_b"), doc1, "Docs", "src_1", 0.84),
            (MagicMock(id="chunk_c"), doc2, "Docs", "src_1", 0.73),
        ]

        deduped = _dedupe_document_rows(rows)

        assert [(row[1].id, row[0].id) for row in deduped] == [
            ("doc_1", "chunk_b"),
            ("doc_2", "chunk_c"),
        ]

    def test_merge_document_results_boosts_shared_documents(self) -> None:
        """Documents returned by both retrievers rank above single-source hits."""
        from sibyl_core.tools.search import _merge_document_results

        vector_results = [
            SearchResult(
                id="chunk_1",
                type="document",
                name="Doc One",
                content="Vector hit one",
                score=0.9,
                result_origin="document",
                metadata={"document_id": "doc_1"},
            ),
            SearchResult(
                id="chunk_2_vector",
                type="document",
                name="Doc Two",
                content="Vector hit two",
                score=0.8,
                result_origin="document",
                metadata={"document_id": "doc_2"},
            ),
        ]
        lexical_results = [
            SearchResult(
                id="chunk_2_lexical",
                type="document",
                name="Doc Two",
                content="Lexical hit two",
                score=0.5,
                result_origin="document",
                metadata={"document_id": "doc_2"},
            ),
            SearchResult(
                id="chunk_3",
                type="document",
                name="Doc Three",
                content="Lexical hit three",
                score=0.4,
                result_origin="document",
                metadata={"document_id": "doc_3"},
            ),
        ]

        merged = _merge_document_results(vector_results, lexical_results, limit=10)

        assert [result.metadata["document_id"] for result in merged] == [
            "doc_2",
            "doc_1",
            "doc_3",
        ]
        assert merged[0].id == "chunk_2_vector"
        assert merged[0].score > merged[1].score > merged[2].score
        assert merged[0].metadata["candidate_kind"] == "document"
        assert merged[0].metadata["retrieval_signals"] == [
            "document_vector",
            "document_fulltext",
        ]

    def test_merge_document_results_keeps_single_branch_scores_positive(self) -> None:
        """Single-branch lexical matches still return usable scores."""
        from sibyl_core.tools.search import _merge_document_results

        lexical_results = [
            SearchResult(
                id="chunk_3",
                type="document",
                name="Doc Three",
                content="Lexical hit three",
                score=0.4,
                result_origin="document",
                metadata={"document_id": "doc_3"},
            )
        ]

        merged = _merge_document_results([], lexical_results, limit=10)

        assert len(merged) == 1
        assert merged[0].metadata["document_id"] == "doc_3"
        assert merged[0].score == pytest.approx(0.3)
        assert merged[0].metadata["retrieval_signals"] == ["document_fulltext"]


# =============================================================================
# Explore Tool Tests
# =============================================================================


class TestExploreTool:
    """Test explore tool function."""

    @pytest.mark.asyncio
    async def test_explore_requires_organization_id(self) -> None:
        """Explore raises error without organization_id."""
        from sibyl_core.tools.explore import explore

        with pytest.raises(ValueError, match="organization_id is required"):
            await explore(mode="list", organization_id=None)

    @pytest.mark.asyncio
    async def test_explore_clamps_limit(self) -> None:
        """Explore clamps limit to valid range."""
        from sibyl_core.tools.explore import explore

        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.list_by_type = AsyncMock(return_value=[])

        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(
                return_value=make_graph_runtime(
                    client=mock_client,
                    entity_manager=mock_entity_manager,
                )
            ),
        ):
            response = await explore(
                mode="list",
                limit=3000,  # Over max of 1000
                organization_id="org_123",
            )
            assert response.limit == 1000

    @pytest.mark.asyncio
    async def test_explore_list_reports_more_from_the_raw_window(self) -> None:
        """A single-type page is one database window of limit + 1 rows.

        Rows the Python project filter drops shorten the page; they never
        pull the next window in, and has_more answers from the raw row count
        so a page of one visible row still says the type continues.
        """
        from sibyl_core.tools.explore import explore

        def task(index: int, project_id: str) -> MockEntity:
            return MockEntity(
                id=f"task_{project_id}_{index}",
                entity_type=EntityType.TASK,
                name=f"Task {index}",
                metadata={"project_id": project_id, "status": "todo"},
                project_id=project_id,
            )

        # limit 2 asks for a 3-row window; two of them fall to the client-side
        # project filter, so the page holds one task and still has more.
        window = [task(0, "project_a"), task(1, "project_other"), task(2, "project_other")]
        mock_entity_manager = AsyncMock()
        mock_entity_manager.list_by_type = AsyncMock(return_value=window)

        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(return_value=make_graph_runtime(entity_manager=mock_entity_manager)),
        ):
            response = await explore(
                mode="list",
                types=["task"],
                project_ids=["project_a", "project_b"],
                limit=2,
                offset=4,
                organization_id="org_123",
                principal_id="reader-1",
                accessible_projects={"project_a", "project_b", "project_other"},
            )

        assert [entity.id for entity in response.entities] == ["task_project_a_0"]
        assert response.has_more is True
        assert response.next_offset == 6
        mock_entity_manager.list_by_type.assert_awaited_once()
        kwargs = mock_entity_manager.list_by_type.await_args.kwargs
        assert kwargs["limit"] == 3
        assert kwargs["offset"] == 4
        assert kwargs["exact_window"] is True

        # A window short of limit + 1 rows is the last one.
        mock_entity_manager.list_by_type = AsyncMock(return_value=window[:-1])
        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(return_value=make_graph_runtime(entity_manager=mock_entity_manager)),
        ):
            response = await explore(
                mode="list",
                types=["task"],
                project_ids=["project_a", "project_b"],
                limit=2,
                offset=4,
                organization_id="org_123",
                principal_id="reader-1",
                accessible_projects={"project_a", "project_b", "project_other"},
            )

        assert response.has_more is False
        assert response.next_offset is None

    @pytest.mark.asyncio
    async def test_explore_list_mode_builds_filters(self) -> None:
        """Explore list mode builds filters dict."""
        from sibyl_core.tools.explore import explore

        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.list_by_type = AsyncMock(return_value=[])

        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(
                return_value=make_graph_runtime(
                    client=mock_client,
                    entity_manager=mock_entity_manager,
                )
            ),
        ):
            response = await explore(
                mode="list",
                types=["task"],
                project="proj_123",
                status="todo",
                priority="high",
                organization_id="org_123",
            )
            assert response.filters["types"] == ["task"]
            assert response.filters["project"] == "proj_123"
            assert response.filters["status"] == "todo"
            assert response.filters["priority"] == "high"

    @pytest.mark.asyncio
    async def test_explore_list_mode_keeps_unassigned_episodes_with_access_filter(self) -> None:
        """Explore lists org-level episodes even when project RBAC is scoped."""
        from sibyl_core.tools.explore import explore

        episode = MockEntity(
            id="episode_123",
            entity_type=EntityType.EPISODE,
            name="Baseline Corpus Episode",
            description="Runtime baseline seed.",
            metadata={"tags": ["baseline-corpus"]},
        )
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.list_by_type = AsyncMock(return_value=[episode])

        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(
                return_value=make_graph_runtime(
                    client=mock_client,
                    entity_manager=mock_entity_manager,
                )
            ),
        ):
            response = await explore(
                mode="list",
                types=["episode"],
                accessible_projects=set(),
                organization_id="org_123",
                principal_id="user-123",
            )

        assert response.total == 1
        assert response.entities[0].name == "Baseline Corpus Episode"
        mock_entity_manager.list_by_type.assert_awaited_once()
        assert mock_entity_manager.list_by_type.await_args.args == (EntityType.EPISODE,)

    @pytest.mark.asyncio
    async def test_explore_list_mode_builds_multi_project_filters(self) -> None:
        """Explore list mode preserves multi-project filters."""
        from sibyl_core.tools.explore import explore

        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.list_by_type = AsyncMock(return_value=[])

        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(
                return_value=make_graph_runtime(
                    client=mock_client,
                    entity_manager=mock_entity_manager,
                )
            ),
        ):
            response = await explore(
                mode="list",
                types=["task"],
                project_ids=["proj_123", "proj_456"],
                status="todo",
                organization_id="org_123",
            )
            assert response.filters["types"] == ["task"]
            assert response.filters["project_ids"] == ["proj_123", "proj_456"]
            assert response.filters["status"] == "todo"

    @pytest.mark.asyncio
    async def test_explore_filters_project_entities_by_own_id(self) -> None:
        from sibyl_core.tools.explore import explore

        visible = MockEntity(
            id="project_visible",
            entity_type=EntityType.PROJECT,
            name="Visible project",
        )
        hidden = MockEntity(
            id="project_hidden",
            entity_type=EntityType.PROJECT,
            name="Hidden project",
        )
        mock_entity_manager = AsyncMock()
        mock_entity_manager.list_by_type = AsyncMock(return_value=[visible, hidden])

        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(
                return_value=make_graph_runtime(
                    entity_manager=mock_entity_manager,
                )
            ),
        ):
            response = await explore(
                mode="list",
                types=["project"],
                project_ids=["project_visible"],
                accessible_projects={"project_visible"},
                organization_id="org_123",
                principal_id="reader-1",
            )

        assert response.total == 1
        assert [entity.id for entity in response.entities] == ["project_visible"]
        mock_entity_manager.list_by_type.assert_awaited_once()
        assert mock_entity_manager.list_by_type.await_args.kwargs["project_id"] is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("visible_edge_current", [True, False])
    async def test_explore_related_filters_project_entities_by_own_id(
        self, visible_edge_current: bool
    ) -> None:
        from sibyl_core.models.entities import Relationship, RelationshipType
        from sibyl_core.tools.explore import explore

        def relationship(target_id: str) -> Relationship:
            return Relationship(
                id=f"rel_{target_id}",
                source_id="task_visible",
                target_id=target_id,
                relationship_type=RelationshipType.RELATED_TO,
            )

        visible = MockEntity(
            id="project_visible",
            entity_type=EntityType.PROJECT,
            name="Visible project",
        )
        hidden = MockEntity(
            id="project_hidden",
            entity_type=EntityType.PROJECT,
            name="Hidden project",
        )
        unassigned = MockEntity(
            id="pattern_unassigned",
            entity_type=EntityType.PATTERN,
            name="Unassigned pattern",
        )
        relationship_manager = SimpleNamespace(
            get_related_entities=AsyncMock(
                return_value=[
                    (hidden, relationship("project_hidden")),
                    (visible, relationship("project_visible")),
                    (unassigned, relationship("pattern_unassigned")),
                ]
            )
        )

        current_relationships = {
            edge.id: edge
            for _, edge in relationship_manager.get_related_entities.return_value
            if visible_edge_current or edge.target_id != "project_visible"
        }
        available_relationships = AsyncMock(return_value=current_relationships)

        seed = MockEntity(
            id="task_visible",
            entity_type=EntityType.TASK,
            name="Seed",
            project_id="project_visible",
        )
        stored = {row.id: row for row in (seed, visible, hidden, unassigned)}

        async def available(_org, ids, **_kwargs):
            return {key: stored[key] for key in ids if key in stored}

        with (
            patch("sibyl_core.tools.explore.available_graph_entities", side_effect=available),
            patch(
                "sibyl_core.tools.explore.available_graph_relationships", available_relationships
            ),
            patch(
                "sibyl_core.tools.explore.available_graph_view",
                AsyncMock(
                    side_effect=lambda _org, ids, edges, **_kwargs: (
                        {key: stored[key] for key in ids if key in stored},
                        edges,
                    )
                ),
            ),
            patch(
                "sibyl_core.tools.explore.get_graph_runtime",
                AsyncMock(
                    return_value=make_graph_runtime(
                        relationship_manager=relationship_manager,
                    )
                ),
            ),
        ):
            response = await explore(
                mode="related",
                entity_id="task_visible",
                accessible_projects={"project_visible"},
                organization_id="org_123",
                principal_id="user-123",
            )

        assert [entity.id for entity in response.entities] == (
            ["project_visible", "pattern_unassigned"]
            if visible_edge_current
            else ["pattern_unassigned"]
        )
        available_relationships.assert_awaited_once()
        assert available_relationships.await_args.args == (
            "org_123",
            ["rel_project_hidden", "rel_project_visible", "rel_pattern_unassigned"],
        )

    @pytest.mark.asyncio
    async def test_explore_related_requires_entity_id(self) -> None:
        """Explore related mode returns error without entity_id."""
        from sibyl_core.tools.explore import explore

        response = await explore(
            mode="related",
            entity_id=None,  # Missing
            organization_id="org_123",
        )
        assert response.total == 0
        assert "error" in response.filters

    @pytest.mark.asyncio
    async def test_explore_dependencies_requires_entity_id(self) -> None:
        """Explore dependencies mode returns error without entity_id."""
        from sibyl_core.tools.explore import explore

        response = await explore(
            mode="dependencies",
            entity_id=None,  # Missing
            organization_id="org_123",
        )
        assert response.total == 0
        assert "error" in response.filters

    @pytest.mark.asyncio
    async def test_explore_dependencies_filters_inaccessible_projects(self) -> None:
        from sibyl_core.tools.explore import explore
        from tests.test_explore_dependency_availability import (
            dependency_graph,
            store_dependency_graph,
            task,
        )

        async with dependency_graph() as runtime:
            await store_dependency_graph(
                runtime,
                [
                    task("task_root", metadata={"project_id": "project_visible"}),
                    task("task_visible_dep", metadata={"project_id": "project_visible"}),
                    task("task_hidden_dep", metadata={"project_id": "project_hidden"}),
                ],
                [("task_root", "task_hidden_dep"), ("task_root", "task_visible_dep")],
            )
            with patch(
                "sibyl_core.tools.explore.get_graph_runtime", AsyncMock(return_value=runtime)
            ):
                response = await explore(
                    mode="dependencies",
                    entity_id="task_root",
                    accessible_projects={"project_visible"},
                    organization_id=runtime.client.group_id,
                )

        assert {entity.id for entity in response.entities} == {
            "task_root",
            "task_visible_dep",
        }

    @pytest.mark.asyncio
    async def test_explore_traverse_requires_entity_id(self) -> None:
        """Explore traverse mode returns error without entity_id."""
        from sibyl_core.tools.explore import explore

        response = await explore(
            mode="traverse",
            entity_id=None,  # Missing
            organization_id="org_123",
        )
        assert response.total == 0
        assert "error" in response.filters

    @pytest.mark.asyncio
    async def test_explore_returns_response_structure(self) -> None:
        """Explore returns properly structured ExploreResponse."""
        from sibyl_core.tools.explore import explore

        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.list_by_type = AsyncMock(return_value=[])

        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(
                return_value=make_graph_runtime(
                    client=mock_client,
                    entity_manager=mock_entity_manager,
                )
            ),
        ):
            response = await explore(
                mode="list",
                organization_id="org_123",
            )
            assert isinstance(response, ExploreResponse)
            assert response.mode == "list"
            assert isinstance(response.entities, list)
            assert isinstance(response.total, int)


class TestExploreEntityFilters:
    """Test explore entity filtering logic."""

    def test_passes_entity_filters_language(self) -> None:
        """Filter by language works."""
        from sibyl_core.tools.explore import _passes_entity_filters

        entity = MockEntity(
            id="1",
            entity_type=EntityType.PATTERN,
            name="Test",
            languages=["python", "typescript"],
        )
        assert _passes_entity_filters(
            entity,
            language="python",
            category=None,
            project=None,
            accessible_projects=None,
            epic=None,
            status=None,
            priority=None,
            complexity=None,
            feature=None,
            tags=None,
            include_archived=False,
        )
        assert not _passes_entity_filters(
            entity,
            language="rust",
            category=None,
            project=None,
            accessible_projects=None,
            epic=None,
            status=None,
            priority=None,
            complexity=None,
            feature=None,
            tags=None,
            include_archived=False,
        )

    def test_passes_entity_filters_category(self) -> None:
        """Filter by category works."""
        from sibyl_core.tools.explore import _passes_entity_filters

        entity = MockEntity(
            id="1",
            entity_type=EntityType.PATTERN,
            name="Test",
            category="authentication",
        )
        assert _passes_entity_filters(
            entity,
            language=None,
            category="auth",  # Partial match
            project=None,
            accessible_projects=None,
            epic=None,
            status=None,
            priority=None,
            complexity=None,
            feature=None,
            tags=None,
            include_archived=False,
        )

    def test_passes_entity_filters_status(self) -> None:
        """Filter by status works with comma-separated values."""
        from sibyl_core.tools.explore import _passes_entity_filters

        entity = MockEntity(
            id="1",
            entity_type=EntityType.TASK,
            name="Test Task",
            status=MockEnum("doing"),
        )
        assert _passes_entity_filters(
            entity,
            language=None,
            category=None,
            project=None,
            accessible_projects=None,
            epic=None,
            status="todo,doing,review",  # Multiple values
            priority=None,
            complexity=None,
            feature=None,
            tags=None,
            include_archived=False,
        )

    def test_passes_entity_filters_project_ids(self) -> None:
        """Filter by multiple project IDs works."""
        from sibyl_core.tools.explore import _passes_entity_filters

        entity = MockEntity(
            id="1",
            entity_type=EntityType.TASK,
            name="Task",
            project_id="proj_b",
        )
        assert _passes_entity_filters(
            entity,
            language=None,
            category=None,
            project=None,
            accessible_projects=None,
            epic=None,
            status=None,
            priority=None,
            complexity=None,
            feature=None,
            tags=None,
            include_archived=False,
            project_ids={"proj_a", "proj_b"},
        )
        assert not _passes_entity_filters(
            entity,
            language=None,
            category=None,
            project=None,
            accessible_projects=None,
            epic=None,
            status=None,
            priority=None,
            complexity=None,
            feature=None,
            tags=None,
            include_archived=False,
            project_ids={"proj_a"},
        )
        assert not _passes_entity_filters(
            entity,
            language=None,
            category=None,
            project=None,
            accessible_projects=None,
            epic=None,
            status="done",
            priority=None,
            complexity=None,
            feature=None,
            tags=None,
            include_archived=False,
        )


# =============================================================================
# Add Tool Tests
# =============================================================================


class TestAddTool:
    """Test add tool function."""

    @pytest.mark.asyncio
    async def test_add_validates_empty_title(self) -> None:
        """Add returns error for empty title."""
        from sibyl_core.tools.add import add

        response = await add(title="", content="Some content")
        assert response.success is False
        assert response.id is None
        assert "Title cannot be empty" in response.message

    @pytest.mark.asyncio
    async def test_add_validates_whitespace_title(self) -> None:
        """Add returns error for whitespace-only title."""
        from sibyl_core.tools.add import add

        response = await add(title="   ", content="Some content")
        assert response.success is False
        assert "Title cannot be empty" in response.message

    @pytest.mark.asyncio
    async def test_add_validates_empty_content(self) -> None:
        """Add returns error for empty content."""
        from sibyl_core.tools.add import add

        response = await add(title="Valid Title", content="")
        assert response.success is False
        assert "Content cannot be empty" in response.message

    @pytest.mark.asyncio
    async def test_add_validates_title_length(self) -> None:
        """Add returns error for title exceeding max length."""
        from sibyl_core.tools.add import add

        long_title = "x" * (MAX_TITLE_LENGTH + 1)
        response = await add(title=long_title, content="Some content")
        assert response.success is False
        assert f"exceeds {MAX_TITLE_LENGTH}" in response.message

    @pytest.mark.asyncio
    async def test_add_validates_content_length(self) -> None:
        """Add returns error for content exceeding max length."""
        from sibyl_core.tools.add import add

        long_content = "x" * (MAX_CONTENT_LENGTH + 1)
        response = await add(title="Valid Title", content=long_content)
        assert response.success is False
        assert f"exceeds {MAX_CONTENT_LENGTH}" in response.message

    @pytest.mark.asyncio
    async def test_add_requires_organization_id(self) -> None:
        """Add returns error without organization_id in metadata."""
        from sibyl_core.tools.add import add

        response = await add(
            title="Test",
            content="Content",
            metadata={},  # No org ID
        )
        assert response.success is False
        assert "organization_id is required" in response.message

    @pytest.mark.asyncio
    async def test_add_task_requires_project(self) -> None:
        """Add task returns error without project."""
        from sibyl_core.tools.add import add

        with patch(
            "sibyl_core.tools.add.get_graph_runtime",
            AsyncMock(return_value=make_graph_runtime()),
        ):
            response = await add(
                title="Test Task",
                content="Task content",
                entity_type="task",
                metadata={"organization_id": "org_123"},
                project=None,  # Missing project
            )
            assert response.success is False
            assert "require a project" in response.message

    @pytest.mark.asyncio
    async def test_add_epic_requires_project(self) -> None:
        """Add epic returns error without project."""
        from sibyl_core.tools.add import add

        with patch(
            "sibyl_core.tools.add.get_graph_runtime",
            AsyncMock(return_value=make_graph_runtime()),
        ):
            response = await add(
                title="Test Epic",
                content="Epic content",
                entity_type="epic",
                metadata={"organization_id": "org_123"},
                project=None,  # Missing project
            )
            assert response.success is False
            assert "require a project" in response.message

    @pytest.mark.asyncio
    async def test_add_rebuilds_owner_metadata_from_authorized_values(self) -> None:
        """Every graph write funnels through add(), so the stamp belongs here.

        `owner = principal_id or scope_key`, so a payload reaching this
        function must not be able to set either one for itself.
        """
        from sibyl_core.tools.add import add

        written: dict[str, Any] = {}

        class RecordingEntityManager:
            async def create(self, entity: Any, **_kwargs: Any) -> Any:
                written.update(entity.metadata)
                return entity.id

            async def upsert(self, entity: Any, **_kwargs: Any) -> Any:
                written.update(entity.metadata)
                return entity.id

            async def get(self, _entity_id: str) -> None:
                return None

        runtime = make_graph_runtime(entity_manager=RecordingEntityManager())

        with (
            patch("sibyl_core.tools.add.get_graph_runtime", AsyncMock(return_value=runtime)),
            patch("sibyl_core.tools.add._auto_discover_links", AsyncMock(return_value=[])),
            patch("sibyl_core.tools.add.get_queue_port", lambda: None),
        ):
            response = await add(
                title="Innocuous note",
                content="body",
                metadata={
                    "organization_id": "org_123",
                    "memory_scope": "private",
                    "principal_id": "victim",
                    "scope_key": "proj_not_mine",
                },
                memory_scope="private",
                principal_id="real-author",
                scope_key=None,
                check_conflicts=False,
                sync=True,
            )

        assert response.success is True
        assert written["memory_scope"] == "private"
        assert written["principal_id"] == "real-author"
        assert "scope_key" not in written

    @pytest.mark.asyncio
    async def test_add_never_keeps_an_embedding_stamp_the_caller_supplied(self) -> None:
        """Only the code that embeds a row may say which model produced its vector."""
        from sibyl_core.tools.add import add

        written: dict[str, Any] = {}

        class RecordingEntityManager:
            async def create(self, entity: Any, **_kwargs: Any) -> Any:
                written.update(entity.metadata)
                return entity.id

            async def upsert(self, entity: Any, **_kwargs: Any) -> Any:
                written.update(entity.metadata)
                return entity.id

            async def get(self, _entity_id: str) -> None:
                return None

        runtime = make_graph_runtime(entity_manager=RecordingEntityManager())

        with (
            patch("sibyl_core.tools.add.get_graph_runtime", AsyncMock(return_value=runtime)),
            patch("sibyl_core.tools.add._auto_discover_links", AsyncMock(return_value=[])),
            patch("sibyl_core.tools.add.get_queue_port", lambda: None),
        ):
            response = await add(
                title="Forged note",
                content="body",
                metadata={
                    "organization_id": "org_123",
                    "embedding_metadata": {"provider": "forged", "model": "m"},
                },
                check_conflicts=False,
                sync=True,
            )

        assert response.success is True
        assert "embedding_metadata" not in written

    @pytest.mark.parametrize(
        "authorized",
        [
            pytest.param({}, id="nothing-authorized"),
            # An authorized author does not make a declared scope safe to drop:
            # the stamp keys off memory_scope, so the row would land unscoped
            # and read as org-visible.
            pytest.param({"principal_id": "real-author"}, id="principal-only"),
            pytest.param({"scope_key": "proj_1"}, id="scope-key-only"),
        ],
    )
    @pytest.mark.asyncio
    async def test_add_refuses_a_declared_scope_it_was_not_authorized_to_keep(
        self,
        authorized: dict[str, str],
    ) -> None:
        """Silently dropping the stamp would republish a private row org-wide."""
        from sibyl_core.tools.add import add

        with (
            patch(
                "sibyl_core.tools.add.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime()),
            ),
            pytest.raises(ValueError, match="without the authorized memory_scope"),
        ):
            await add(
                title="Innocuous note",
                content="body",
                metadata={
                    "organization_id": "org_123",
                    "memory_scope": "private",
                    "principal_id": "victim",
                },
                **authorized,
            )

    @pytest.mark.asyncio
    async def test_add_returns_response_structure(self) -> None:
        """Add returns properly structured AddResponse."""
        from sibyl_core.tools.add import add

        # Just test validation response structure
        response = await add(title="", content="")
        assert isinstance(response, AddResponse)
        assert isinstance(response.success, bool)
        assert isinstance(response.message, str)
        assert isinstance(response.timestamp, datetime)

    @pytest.mark.asyncio
    async def test_add_strips_whitespace(self) -> None:
        """Add strips whitespace from title and content."""
        from sibyl_core.tools.add import add

        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.get = AsyncMock(return_value=None)
        mock_entity_manager.load_projection_source = AsyncMock(return_value=None)
        mock_entity_manager.create_direct = AsyncMock(return_value="episode_123")
        mock_entity_manager.create = AsyncMock(return_value="episode_123")

        with patch(
            "sibyl_core.tools.add.get_graph_runtime",
            AsyncMock(
                return_value=make_graph_runtime(
                    client=mock_client,
                    entity_manager=mock_entity_manager,
                )
            ),
        ):
            response = await add(
                title="  Test Title  ",
                content="  Test content  ",
                metadata={"organization_id": "org_123"},
                sync=True,  # Use sync mode to avoid ARQ
            )
            # Should succeed after stripping whitespace
            assert response.success is True

    @pytest.mark.asyncio
    async def test_add_generates_deterministic_id(self) -> None:
        """Add generates deterministic entity ID."""
        from sibyl_core.tools.add import add

        mock_client = AsyncMock()
        mock_entity_manager = MagicMock()
        mock_entity_manager.load_projection_source = AsyncMock(return_value=None)
        created_id = None

        async def capture_create(entity):
            nonlocal created_id
            created_id = entity.id
            return entity.id

        mock_entity_manager.create = capture_create
        mock_entity_manager.create_direct = capture_create

        with patch(
            "sibyl_core.tools.add.get_graph_runtime",
            AsyncMock(
                return_value=make_graph_runtime(
                    client=mock_client,
                    entity_manager=mock_entity_manager,
                )
            ),
        ):
            response = await add(
                title="Test Entity",
                content="Test content",
                entity_type="episode",
                category="testing",
                metadata={"organization_id": "org_123"},
                sync=True,  # Use sync mode to avoid ARQ import
            )
            assert response.success is True
            assert response.id is not None
            assert response.id.startswith("episode_")

    @pytest.mark.asyncio
    async def test_add_uses_higher_default_conflict_threshold(self) -> None:
        from sibyl_core.tools.add import add

        mock_entity_manager = MagicMock()
        mock_entity_manager.create_direct = AsyncMock(return_value="pattern_123")
        detect_conflicts = AsyncMock(return_value=[])

        with (
            patch(
                "sibyl_core.tools.add.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=mock_entity_manager)),
            ),
            patch("sibyl_core.tools.conflicts.detect_conflicts", detect_conflicts),
            patch("sibyl_core.tools.add._auto_discover_links", return_value=[]),
        ):
            response = await add(
                title="Cache embeddings",
                content="Reuse title embeddings inside one add call.",
                entity_type="pattern",
                metadata={"organization_id": "org_123"},
                sync=True,
            )

        assert response.success is True
        assert detect_conflicts.await_args.kwargs["min_similarity"] == 0.85

    @pytest.mark.asyncio
    async def test_add_skip_conflicts_bypasses_conflict_detection(self) -> None:
        from sibyl_core.tools.add import add

        mock_entity_manager = MagicMock()
        mock_entity_manager.create_direct = AsyncMock(return_value="pattern_123")
        detect_conflicts = AsyncMock(return_value=[])

        with (
            patch(
                "sibyl_core.tools.add.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=mock_entity_manager)),
            ),
            patch("sibyl_core.tools.conflicts.detect_conflicts", detect_conflicts),
            patch("sibyl_core.tools.add._auto_discover_links", return_value=[]),
        ):
            response = await add(
                title="Fast capture",
                content="Skip duplicate checks when latency matters.",
                entity_type="pattern",
                metadata={"organization_id": "org_123"},
                skip_conflicts=True,
                sync=True,
            )

        assert response.success is True
        detect_conflicts.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_add_async_receipt_exposes_parent_and_deferred_work(self) -> None:
        from sibyl_core.tools.add import add

        queue = SimpleNamespace(
            enqueue_create_entity=AsyncMock(return_value="create_entity:episode_123")
        )
        runtime = make_graph_runtime()

        with (
            patch(
                "sibyl_core.tools.add.get_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch("sibyl_core.tools.add.get_queue_port", return_value=queue),
        ):
            response = await add(
                title="Queue truth",
                content="The parent write schedules every derived operation.",
                metadata={"organization_id": "org_123"},
                check_conflicts=False,
                generate_embeddings=False,
            )

        assert response.success is True
        assert response.background_jobs["entity_create"] == {
            "status": "queued",
            "job_ids": ["create_entity:episode_123"],
            "entity_ids": [response.id],
        }
        assert response.background_jobs["memory_projection"]["queued_by"] == (
            "create_entity:episode_123"
        )
        assert response.background_jobs["memory_extraction"]["queued_by"] == (
            "create_entity:episode_123"
        )
        assert response.background_jobs["embedding_backfill"]["queued_by"] == (
            "create_entity:episode_123"
        )

    @pytest.mark.asyncio
    async def test_add_sync_fallback_is_explicit_in_structured_receipt(self) -> None:
        from sibyl_core.tools.add import add

        entity_manager = MagicMock()
        entity_manager.create_direct = AsyncMock(side_effect=lambda entity, **_kwargs: entity.id)
        runtime = make_graph_runtime(entity_manager=entity_manager)
        queue = SimpleNamespace(
            enqueue_create_entity=AsyncMock(side_effect=ConnectionError("queue down"))
        )
        projection = SimpleNamespace(
            errors=(),
            extracted=0,
            projected_entities=0,
            relationships=0,
            projection_state="complete",
            created_projected_entities=(),
            created_projection_relationships=(),
        )
        passages = SimpleNamespace(
            errors=(),
            passages=0,
            relationships=0,
            created_passages=(),
            created_relationships=(),
        )

        with (
            patch(
                "sibyl_core.tools.add.get_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch("sibyl_core.tools.add.get_queue_port", return_value=queue),
            patch(
                "sibyl_core.tools.add.project_memory_entity",
                AsyncMock(return_value=projection),
            ),
            patch(
                "sibyl_core.tools.add.project_entity_passages",
                AsyncMock(return_value=passages),
            ),
        ):
            response = await add(
                title="Fallback truth",
                content="Persist synchronously when the queue cannot accept work.",
                metadata={"organization_id": "org_123"},
                check_conflicts=False,
            )

        assert response.success is True
        assert response.message.startswith("Added (sync fallback):")
        assert response.background_jobs["entity_create"] == {
            "status": "complete",
            "mode": "sync_fallback",
            "job_ids": [],
            "entity_ids": [response.id],
            "reason": "queue_unavailable",
            "error_type": "ConnectionError",
        }
        assert response.background_jobs["memory_projection"]["status"] == "complete"
        assert response.background_jobs["memory_extraction"] == {
            "status": "skipped",
            "job_ids": [],
            "reason": "synchronous_fallback",
        }

    @pytest.mark.asyncio
    async def test_add_sync_and_queue_fallback_share_persistence_contract(self) -> None:
        from sibyl_core.tools.add import add

        projection = SimpleNamespace(
            errors=(),
            extracted=0,
            projected_entities=0,
            relationships=0,
            projection_state="complete",
            created_projected_entities=(),
            created_projection_relationships=(),
        )
        passages = SimpleNamespace(
            errors=(),
            passages=0,
            relationships=0,
            created_passages=(),
            created_relationships=(),
        )
        auto_links = AsyncMock(return_value=[("pattern_auto", 0.91)])
        project_passages = AsyncMock(return_value=passages)
        rehearsal_receipt = {"probes": [{"query": "where?", "rank": 1}]}
        rehearse = AsyncMock(return_value=rehearsal_receipt)
        embedding_receipt = {
            "embedding_backfill": {
                "status": "queued",
                "job_ids": ["embedding:shared"],
                "queued_entities": 1,
                "queued_relationships": 1,
            }
        }
        enqueue_backfill = AsyncMock(return_value=embedding_receipt)
        queue = SimpleNamespace(
            enqueue_create_entity=AsyncMock(side_effect=ConnectionError("queue down"))
        )

        with (
            patch(
                "sibyl_core.tools.add.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime()),
            ),
            patch("sibyl_core.tools.add.get_queue_port", return_value=queue),
            patch(
                "sibyl_core.tools.add._create_entity_record",
                AsyncMock(side_effect=lambda _manager, entity, **_kwargs: (entity.id, None)),
            ),
            patch(
                "sibyl_core.tools.add._create_relationships_bulk",
                AsyncMock(return_value=(1, 0)),
            ),
            patch("sibyl_core.tools.add._auto_discover_links", auto_links),
            patch(
                "sibyl_core.tools.add.project_memory_entity",
                AsyncMock(return_value=projection),
            ),
            patch(
                "sibyl_core.tools.add.project_entity_passages",
                project_passages,
            ),
            patch("sibyl_core.tools.add._rehearse_write", rehearse),
            patch(
                "sibyl_core.tools.add._enqueue_embedding_backfill",
                enqueue_backfill,
            ),
        ):
            direct = await add(
                title="Shared write",
                content="Both synchronous modes persist the same graph.",
                metadata={"organization_id": "org_123"},
                check_conflicts=False,
                sync=True,
                generate_embeddings=False,
            )
            fallback = await add(
                title="Shared write",
                content="Both synchronous modes persist the same graph.",
                metadata={"organization_id": "org_123"},
                check_conflicts=False,
                generate_embeddings=False,
            )

        assert direct.success is True
        assert fallback.success is True
        assert auto_links.await_count == 2
        assert project_passages.await_count == 2
        assert rehearse.await_count == 2
        assert enqueue_backfill.await_count == 2
        assert direct.probe_rehearsal == fallback.probe_rehearsal == rehearsal_receipt
        assert (
            direct.background_jobs["embedding_backfill"]
            == fallback.background_jobs["embedding_backfill"]
            == embedding_receipt["embedding_backfill"]
        )

    @pytest.mark.asyncio
    async def test_synchronous_persistence_backfills_every_derived_row(self) -> None:
        from sibyl_core.memory_pipeline.structure import build_memory_structure
        from sibyl_core.tools.add import _persist_synchronously, _SynchronousWrite

        entity = Entity(
            id="episode_parent",
            entity_type=EntityType.EPISODE,
            name="Parent",
            content="Parent body",
            organization_id="org_123",
        )
        projected = Entity(
            id="entity_projected",
            entity_type=EntityType.TOPIC,
            name="Projected",
            content="Projected body",
            organization_id="org_123",
        )
        passage = Entity(
            id="passage_1",
            entity_type=EntityType.PASSAGE,
            name="Passage",
            content="Passage body",
            organization_id="org_123",
        )
        projection = SimpleNamespace(
            errors=(),
            extracted=1,
            projected_entities=1,
            relationships=1,
            projection_state="complete",
            created_projected_entities=(projected,),
            created_projection_relationships=(
                SimpleNamespace(
                    model_dump=lambda **_kwargs: {"id": "rel_projection"},
                ),
            ),
        )
        passages = SimpleNamespace(
            errors=(),
            passages=1,
            relationships=1,
            created_passages=(passage,),
            created_relationships=(
                SimpleNamespace(
                    model_dump=lambda **_kwargs: {"id": "rel_passage"},
                ),
            ),
        )
        enqueue_backfill = AsyncMock(return_value={"embedding_backfill": {"status": "queued"}})

        with (
            patch(
                "sibyl_core.tools.add._create_entity_record",
                AsyncMock(return_value=(entity.id, None)),
            ),
            patch(
                "sibyl_core.tools.add._create_relationships_bulk",
                AsyncMock(return_value=(1, 0)),
            ),
            patch(
                "sibyl_core.tools.add._auto_discover_links",
                AsyncMock(return_value=[("pattern_auto", 0.91)]),
            ),
            patch(
                "sibyl_core.tools.add.project_memory_entity",
                AsyncMock(return_value=projection),
            ),
            patch(
                "sibyl_core.tools.add.project_entity_passages",
                AsyncMock(return_value=passages),
            ),
            patch(
                "sibyl_core.tools.add._rehearse_write",
                AsyncMock(return_value=None),
            ),
            patch(
                "sibyl_core.tools.add._enqueue_embedding_backfill",
                enqueue_backfill,
            ),
        ):
            result = await _persist_synchronously(
                _SynchronousWrite(
                    entity_manager=MagicMock(),
                    relationship_manager=MagicMock(),
                    entity=entity,
                    organization_id="org_123",
                    relationships=[{"id": "rel_explicit"}],
                    title="Parent",
                    content="Parent body",
                    technologies=[],
                    category=None,
                    generate_embeddings=False,
                    structure=build_memory_structure("Parent body"),
                    principal_id=None,
                    memory_scope=None,
                    scope_key=None,
                    project=None,
                    can_read=lambda _row: True,
                )
            )

        backfill_entities, organization_id, backfill_relationships = (
            enqueue_backfill.await_args.args
        )
        assert result.embedding_backfill == {"embedding_backfill": {"status": "queued"}}
        assert [item.id for item in backfill_entities] == [
            "episode_parent",
            "entity_projected",
            "passage_1",
        ]
        assert organization_id == "org_123"
        assert [item["id"] for item in backfill_relationships] == [
            "rel_explicit",
            "rel_episode_parent_references_pattern_auto",
            "rel_projection",
            "rel_passage",
        ]

    @pytest.mark.asyncio
    async def test_embedding_enqueue_failure_returns_repeatable_recovery_handle(self) -> None:
        from sibyl_core.tools.add import _enqueue_embedding_backfill

        entity = Entity(
            id="episode_123",
            entity_type=EntityType.EPISODE,
            name="Queue truth",
            content="The entity already exists without its vectors.",
            organization_id="org_123",
        )
        queue = SimpleNamespace(
            enqueue_entity_embedding_backfill=AsyncMock(side_effect=ConnectionError("queue down"))
        )

        with patch("sibyl_core.tools.add.get_queue_port", return_value=queue):
            receipt = await _enqueue_embedding_backfill([entity], "org_123", [])

        assert receipt["embedding_backfill"] == {
            "status": "failed",
            "job_ids": [],
            "queued_entities": 0,
            "queued_relationships": 0,
            "reason": "enqueue_failed",
            "error_type": "ConnectionError",
            "recovery": {
                "action": "repeat_add_request",
                "entity_ids": [entity.id],
            },
        }

    @pytest.mark.asyncio
    async def test_auto_discover_links_skips_empty_candidate_types(self) -> None:
        entity_manager = SimpleNamespace(
            has_entities_of_types=AsyncMock(return_value=False),
            search=AsyncMock(return_value=[]),
        )

        links = await _auto_discover_links(
            entity_manager=entity_manager,
            title="LongMemEval session",
            content="A source session with no linkable knowledge candidates.",
            technologies=[],
            category=None,
            exclude_id="session_123",
        )

        assert links == []
        entity_manager.search.assert_not_awaited()
        entity_manager.has_entities_of_types.assert_awaited_once_with(AUTO_LINK_ENTITY_TYPES)

    @pytest.mark.parametrize(
        "candidate_check",
        [AsyncMock(return_value=True), AsyncMock(side_effect=RuntimeError("probe failed"))],
        ids=["candidates-exist", "check-failed"],
    )
    async def test_auto_discover_links_searches_unless_candidates_are_known_absent(
        self, candidate_check: AsyncMock
    ) -> None:
        candidate = Entity(id="pattern_1", name="Retry pattern", entity_type=EntityType.PATTERN)
        entity_manager = SimpleNamespace(
            has_entities_of_types=candidate_check,
            get=AsyncMock(
                return_value=Entity(id="task_1", name="Retry", entity_type=EntityType.TASK)
            ),
            search=AsyncMock(return_value=[(candidate, 0.9)]),
        )

        links = await _auto_discover_links(
            entity_manager=entity_manager,
            title="Retry the export",
            content="Retries keep the original request id.",
            technologies=[],
            category=None,
            exclude_id="task_1",
        )

        assert links == [("pattern_1", 0.9)]


class TestAddEntityTypes:
    """Test add tool with different entity types."""

    @pytest.mark.asyncio
    async def test_add_pattern(self) -> None:
        """Add creates Pattern entity."""
        from sibyl_core.tools.add import add

        mock_client = AsyncMock()
        mock_entity_manager = MagicMock()
        created_entity = None

        async def capture_create(entity, **_: object):
            nonlocal created_entity
            created_entity = entity
            return entity.id

        mock_entity_manager.create_direct = capture_create

        with patch(
            "sibyl_core.tools.add.get_graph_runtime",
            AsyncMock(
                return_value=make_graph_runtime(
                    client=mock_client,
                    entity_manager=mock_entity_manager,
                )
            ),
        ):
            response = await add(
                title="Error Handling Pattern",
                content="Always use try/except blocks...",
                entity_type="pattern",
                category="error-handling",
                languages=["python"],
                metadata={"organization_id": "org_123"},
                sync=True,  # Use sync mode to avoid ARQ import
            )
            assert response.success is True
            assert created_entity is not None
            assert created_entity.entity_type == EntityType.PATTERN

    @pytest.mark.asyncio
    async def test_add_project(self) -> None:
        """Add creates Project entity."""
        from sibyl_core.tools.add import add

        mock_client = AsyncMock()
        mock_entity_manager = MagicMock()
        created_entity = None

        async def capture_create(entity, **_: object):
            nonlocal created_entity
            created_entity = entity
            return entity.id

        mock_entity_manager.create_direct = capture_create

        with patch(
            "sibyl_core.tools.add.get_graph_runtime",
            AsyncMock(
                return_value=make_graph_runtime(
                    client=mock_client,
                    entity_manager=mock_entity_manager,
                )
            ),
        ):
            response = await add(
                title="Sibyl",
                content="Collective Intelligence Runtime",
                entity_type="project",
                repository_url="https://github.com/hyperb1iss/sibyl",
                metadata={"organization_id": "org_123"},
                sync=True,  # Use sync mode to avoid ARQ import
            )
            assert response.success is True
            assert created_entity is not None
            assert created_entity.entity_type == EntityType.PROJECT

    @pytest.mark.asyncio
    async def test_add_domain_general_decision(self) -> None:
        """Add creates generic domain memory entities directly."""
        from sibyl_core.tools.add import add

        mock_client = AsyncMock()
        mock_entity_manager = MagicMock()
        created_entity = None

        async def capture_create(entity, **_: object):
            nonlocal created_entity
            created_entity = entity
            return entity.id

        mock_entity_manager.create_direct = capture_create

        with patch(
            "sibyl_core.tools.add.get_graph_runtime",
            AsyncMock(
                return_value=make_graph_runtime(
                    client=mock_client,
                    entity_manager=mock_entity_manager,
                )
            ),
        ):
            response = await add(
                title="Choose venue layout",
                content="Use a runway layout because it improves audience sight lines.",
                entity_type="decision",
                category="performance",
                metadata={"organization_id": "org_123"},
                sync=True,
            )
            assert response.success is True
            assert created_entity is not None
            assert created_entity.entity_type == EntityType.DECISION
            assert created_entity.metadata["category"] == "performance"

    @pytest.mark.asyncio
    async def test_add_project_scopes_generic_memory(self) -> None:
        """Add scopes non-task memory to projects with metadata and BELONGS_TO."""
        from sibyl_core.tools.add import add

        mock_client = AsyncMock()
        mock_entity_manager = MagicMock()
        mock_rel_manager = MagicMock()
        created_entity = None
        created_relationships = []

        async def capture_create(entity, **_: object):
            nonlocal created_entity
            created_entity = entity
            return entity.id

        async def capture_rel_create_bulk(rels):
            created_relationships.extend(rels)
            return len(rels), 0

        mock_entity_manager.create_direct = capture_create
        mock_rel_manager.create_bulk = AsyncMock(side_effect=capture_rel_create_bulk)

        with (
            patch(
                "sibyl_core.tools.add.get_graph_runtime",
                AsyncMock(
                    return_value=make_graph_runtime(
                        client=mock_client,
                        entity_manager=mock_entity_manager,
                        relationship_manager=mock_rel_manager,
                    )
                ),
            ),
            patch("sibyl_core.tools.add._auto_discover_links", return_value=[]),
        ):
            response = await add(
                title="Remember venue layout",
                content="The gala runway layout improves audience sight lines.",
                entity_type="decision",
                category="performance",
                project="project_venue",
                metadata={"organization_id": "org_123"},
                sync=True,
            )

        assert response.success is True
        assert created_entity is not None
        assert created_entity.metadata["project_id"] == "project_venue"
        assert len(created_relationships) == 1
        relationship = created_relationships[0]
        assert relationship.source_id == created_entity.id
        assert relationship.target_id == "project_venue"
        assert relationship.relationship_type == RelationshipType.BELONGS_TO

    @pytest.mark.asyncio
    async def test_add_task_with_relationships(self) -> None:
        """Add task creates BELONGS_TO relationships."""
        from sibyl_core.tools.add import add

        mock_client = AsyncMock()
        mock_entity_manager = MagicMock()
        mock_rel_manager = MagicMock()
        created_relationships = []

        async def capture_create(entity, **_: object):
            return entity.id

        async def capture_rel_create_bulk(rels):
            created_relationships.extend(rels)
            return len(rels), 0

        mock_entity_manager.create_direct = capture_create
        mock_rel_manager.create_bulk = AsyncMock(side_effect=capture_rel_create_bulk)

        with (
            patch(
                "sibyl_core.tools.add.get_graph_runtime",
                AsyncMock(
                    return_value=make_graph_runtime(
                        client=mock_client,
                        entity_manager=mock_entity_manager,
                        relationship_manager=mock_rel_manager,
                    )
                ),
            ),
            patch("sibyl_core.tools.add.get_project_tags", return_value=[]),
            patch("sibyl_core.tools.add._auto_discover_links", return_value=[]),
        ):
            response = await add(
                title="Implement feature",
                content="Build the new feature",
                entity_type="task",
                project="proj_123",
                epic="epic_456",
                metadata={"organization_id": "org_123"},
                sync=True,  # Use sync mode to test relationship creation
            )
            assert response.success is True
            # Should have created BELONGS_TO relationships
            assert len(created_relationships) >= 2
            rel_types = [r.relationship_type.value for r in created_relationships]
            assert "BELONGS_TO" in rel_types
            mock_rel_manager.create_bulk.assert_called_once()


async def _fake_synthesis_related(**kwargs: Any) -> list[Any]:
    return []


async def _fake_synthesis_search(**kwargs: Any) -> SearchResponse:
    return SearchResponse(
        results=[
            SearchResult(
                id="task:synthesis",
                type="task",
                name="Build synthesis",
                content="Synthesis should plan, draft, verify, and remember artifacts.",
                score=0.91,
            )
        ],
        total=1,
        query=kwargs["query"],
        filters={"types": kwargs["types"]},
    )


async def _fake_synthesis_context(**kwargs: Any) -> ContextPack:
    return ContextPack(
        goal=kwargs["goal"],
        intent=ContextIntent.RESEARCH,
        query=kwargs["goal"],
        domain=kwargs.get("domain"),
        project=kwargs.get("project"),
        sections=[
            ContextSection(
                facet=ContextFacet.ACTIVE_WORK,
                title="Tasks",
                items=[
                    ContextItem(
                        id="task:synthesis",
                        type="task",
                        name="Build synthesis",
                        content="D4 exposes synthesis through CLI and MCP.",
                        score=0.91,
                        facet=ContextFacet.ACTIVE_WORK,
                        reason="task explains the next synthesis surface",
                        source="source:synthesis-task",
                        quality=ContextItemQualityMetadata(
                            project_id=kwargs.get("project"),
                            updated_at="2026-05-14T12:00:00Z",
                        ),
                        metadata={"source_id": "source:synthesis-task"},
                    )
                ],
            )
        ],
        total_items=1,
    )


@pytest.mark.asyncio
async def test_synthesis_plan_tool_materializes_section_sources(
    synthesis_runtime, monkeypatch
) -> None:
    from sibyl_core.tools.synthesis import synthesis_plan

    await synthesis_runtime.entity_manager.create_direct(
        Entity(
            id="task:synthesis",
            entity_type=EntityType.TASK,
            metadata={"project_id": "project-sibyl"},
            name="Build synthesis",
            content="D4 exposes synthesis through CLI and MCP.",
        )
    )
    monkeypatch.setattr(
        "sibyl_core.services.graph_runtime.get_surreal_graph_runtime",
        AsyncMock(return_value=synthesis_runtime),
    )

    with (
        patch("sibyl_core.services.synthesis.default_search", _fake_synthesis_search),
        patch("sibyl_core.services.synthesis.default_related_sources", _fake_synthesis_related),
        patch("sibyl_core.services.synthesis.default_context_pack", _fake_synthesis_context),
    ):
        result = await synthesis_plan(
            goal="Write the roadmap",
            output_type="roadmap",
            project="project-sibyl",
            organization_id=synthesis_runtime.client.group_id,
            principal_id="user-123",
            accessible_projects={"project-sibyl"},
            allowed_memory_scope_keys=None,
        )

    assert result["outline"]["sections"][0]["title"] == "Current State"
    assert result["source_packs"][0]["source_ids"] == ["graph_entity:task:synthesis"]
    assert result["source_packs"][0]["freshness"] == {
        "graph_entity:task:synthesis": "2026-05-14T12:00:00Z"
    }


@pytest.mark.asyncio
async def test_synthesis_draft_tool_can_remember_artifact(synthesis_runtime, monkeypatch) -> None:
    from sibyl_core.tools.synthesis import synthesis_draft

    remember_calls: list[dict[str, Any]] = []

    async def fake_remember(**kwargs: Any) -> SimpleNamespace:
        remember_calls.append(kwargs)
        return SimpleNamespace(id="memory:artifact", source_id=kwargs["source_id"])

    await synthesis_runtime.entity_manager.create_direct(
        Entity(
            id="task:synthesis",
            entity_type=EntityType.TASK,
            metadata={"project_id": "project-sibyl"},
            name="Build synthesis",
            content="D4 exposes synthesis through CLI and MCP.",
        )
    )
    monkeypatch.setattr(
        "sibyl_core.services.graph_runtime.get_surreal_graph_runtime",
        AsyncMock(return_value=synthesis_runtime),
    )

    with (
        patch("sibyl_core.services.synthesis.default_search", _fake_synthesis_search),
        patch("sibyl_core.services.synthesis.default_related_sources", _fake_synthesis_related),
        patch("sibyl_core.services.synthesis.default_context_pack", _fake_synthesis_context),
        patch("sibyl_core.services.synthesis.default_remember_artifact", fake_remember),
    ):
        result = await synthesis_draft(
            goal="Write the roadmap",
            output_type="roadmap",
            output_format="json",
            remember=True,
            tags=["roadmap"],
            project="project-sibyl",
            memory_scope="project",
            scope_key="project-sibyl",
            organization_id=synthesis_runtime.client.group_id,
            principal_id="user-123",
            accessible_projects={"project-sibyl"},
            allowed_memory_scope_keys=None,
        )

    artifact = result["artifact"]
    assert result["status"] == "verified"
    assert artifact["remembered_memory_id"] == "memory:artifact"
    assert artifact["remembered_source_id"] == remember_calls[0]["source_id"]
    assert remember_calls[0]["memory_scope"] == "project"
    assert remember_calls[0]["metadata"]["source_ids"] == ["graph_entity:task:synthesis"]


@pytest.mark.asyncio
async def test_synthesis_verify_tool_reports_gaps_without_artifact() -> None:
    from sibyl_core.tools.synthesis import synthesis_verify

    async def empty_search(**kwargs: Any) -> SearchResponse:
        return SearchResponse(results=[], total=0, query=kwargs["query"], filters={})

    async def empty_context(**kwargs: Any) -> ContextPack:
        return ContextPack(
            goal=kwargs["goal"],
            intent=ContextIntent.RESEARCH,
            query=kwargs["goal"],
            domain=kwargs.get("domain"),
            project=kwargs.get("project"),
            sections=[],
            total_items=0,
        )

    with (
        patch("sibyl_core.services.synthesis.default_search", empty_search),
        patch("sibyl_core.services.synthesis.default_related_sources", _fake_synthesis_related),
        patch("sibyl_core.services.synthesis.default_context_pack", empty_context),
    ):
        result = await synthesis_verify(
            goal="Explain an unsupported mobile launch",
            required_sections=["Mobile Launch::Describe the supported mobile release"],
            organization_id="org-123",
            principal_id="user-123",
            accessible_projects=set(),
            allowed_memory_scope_keys=None,
        )

    assert "artifact" not in result
    assert result["verification"]["status"] == "gaps"
    assert result["verification"]["gaps"][0]["reason"] == "no_source_supports_requested_section"


# =============================================================================
# Integration Tests
# =============================================================================


class TestToolsIntegration:
    """Integration tests for tools working together."""

    @pytest.mark.asyncio
    async def test_add_response_timestamp_is_utc(self) -> None:
        """Add response timestamp is UTC."""
        from sibyl_core.tools.add import add

        response = await add(title="", content="")  # Validation error
        assert response.timestamp.tzinfo == UTC

    def test_response_models_are_serializable(self) -> None:
        """Response models can be serialized to dict."""
        # SearchResult
        result = SearchResult(id="1", type="pattern", name="Test", content="Content", score=0.9)
        # Dataclass has __dict__
        assert hasattr(result, "__dict__")

        # SearchResponse
        response = SearchResponse(results=[result], total=1, query="test", filters={})
        assert hasattr(response, "__dict__")

        # EntitySummary
        summary = EntitySummary(id="1", type="task", name="Task", description="Desc")
        assert hasattr(summary, "__dict__")

    def test_helpers_handle_edge_cases(self) -> None:
        """Helper functions handle edge cases gracefully."""
        # _get_field with None entity attributes
        entity = MockEntity(id="1", entity_type=EntityType.PATTERN, name="Test", metadata={})
        assert _get_field(entity, "nonexistent", "fallback") == "fallback"

        # _serialize_enum with various types
        assert _serialize_enum(None) is None
        assert _serialize_enum("string") == "string"
        assert _serialize_enum(123) == 123

        # _generate_id with special characters
        id1 = _generate_id("task", "Title with spaces!", "category/sub")
        assert id1.startswith("task_")


class TestExploreMemoryScope:
    """Browsing and traversal answer to the same scope rule search does."""

    @staticmethod
    def _private_memory(owner: str) -> MockEntity:
        return MockEntity(
            id="decision_private",
            entity_type=EntityType.DECISION,
            name="Private decision",
            description="secret rationale",
            metadata={"memory_scope": "private", "principal_id": owner},
        )

    @pytest.mark.asyncio
    async def test_list_hides_a_private_row_from_an_organization_co_member(self) -> None:
        from sibyl_core.tools.explore import explore

        entity_manager = AsyncMock()
        entity_manager.list_by_type = AsyncMock(return_value=[self._private_memory("victim")])

        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(return_value=make_graph_runtime(entity_manager=entity_manager)),
        ):
            response = await explore(
                mode="list",
                types=["decision"],
                accessible_projects=set(),
                organization_id="org_123",
                principal_id="attacker",
            )

        assert response.entities == []

    @pytest.mark.asyncio
    async def test_list_reports_when_scope_filtering_runs_without_a_principal(self) -> None:
        """An empty result and 'no matches' look identical to the caller.

        Enforcing against no reader denies every scoped row, so a caller that
        forgot to thread its principal must not fail silently. An operator
        with no reader identity opts out through enforce_memory_scope.
        """
        from sibyl_core.tools import explore as explore_module

        entity_manager = AsyncMock()
        entity_manager.list_by_type = AsyncMock(return_value=[self._private_memory("owner")])
        recorded_log = MagicMock()

        with (
            patch(
                "sibyl_core.tools.explore.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=entity_manager)),
            ),
            patch("sibyl_core.tools.helpers.log", recorded_log),
        ):
            response = await explore_module.explore(
                mode="list",
                types=["decision"],
                accessible_projects=set(),
                organization_id="org_123",
            )

        assert response.entities == []
        assert recorded_log.warning.call_args[0][0] == "explore_scope_filtered_without_principal"

    @pytest.mark.asyncio
    async def test_list_stays_quiet_when_a_principal_is_present(self) -> None:
        from sibyl_core.tools import explore as explore_module

        entity_manager = AsyncMock()
        entity_manager.list_by_type = AsyncMock(return_value=[self._private_memory("victim")])
        recorded_log = MagicMock()

        with (
            patch(
                "sibyl_core.tools.explore.get_graph_runtime",
                AsyncMock(return_value=make_graph_runtime(entity_manager=entity_manager)),
            ),
            patch("sibyl_core.tools.helpers.log", recorded_log),
        ):
            await explore_module.explore(
                mode="list",
                types=["decision"],
                accessible_projects=set(),
                organization_id="org_123",
                principal_id="attacker",
            )

        assert recorded_log.warning.call_count == 0

    @pytest.mark.asyncio
    async def test_list_keeps_a_private_row_for_its_owner(self) -> None:
        from sibyl_core.tools.explore import explore

        entity_manager = AsyncMock()
        entity_manager.list_by_type = AsyncMock(return_value=[self._private_memory("owner")])

        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(return_value=make_graph_runtime(entity_manager=entity_manager)),
        ):
            response = await explore(
                mode="list",
                types=["decision"],
                accessible_projects=set(),
                organization_id="org_123",
                principal_id="owner",
            )

        assert [entity.id for entity in response.entities] == ["decision_private"]

    @pytest.mark.asyncio
    async def test_list_hides_a_project_row_keyed_outside_accessible_projects(self) -> None:
        from sibyl_core.tools.explore import explore

        planted = MockEntity(
            id="decision_planted",
            entity_type=EntityType.DECISION,
            name="Planted decision",
            metadata={"memory_scope": "project", "scope_key": "project_victim"},
        )
        entity_manager = AsyncMock()
        entity_manager.list_by_type = AsyncMock(return_value=[planted])

        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(return_value=make_graph_runtime(entity_manager=entity_manager)),
        ):
            response = await explore(
                mode="list",
                types=["decision"],
                accessible_projects={"project_mine"},
                organization_id="org_123",
                principal_id="reader",
            )

        assert response.entities == []

    @pytest.mark.asyncio
    async def test_list_keeps_private_rows_for_an_operator_namespace_dump(self) -> None:
        from sibyl_core.tools.explore import explore

        entity_manager = AsyncMock()
        entity_manager.list_by_type = AsyncMock(return_value=[self._private_memory("victim")])

        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(return_value=make_graph_runtime(entity_manager=entity_manager)),
        ):
            response = await explore(
                mode="list",
                types=["decision"],
                organization_id="org_123",
                enforce_memory_scope=False,
            )

        assert [entity.id for entity in response.entities] == ["decision_private"]

    @pytest.mark.asyncio
    async def test_related_hides_a_private_neighbor_from_a_co_member(self) -> None:
        from sibyl_core.tools.explore import explore

        relationship_manager = SimpleNamespace(
            get_related_entities=AsyncMock(
                return_value=[
                    (
                        self._private_memory("victim"),
                        SimpleNamespace(
                            source_id="pattern_seed",
                            target_id="decision_private",
                            relationship_type=MockEnum("RELATED_TO"),
                        ),
                    )
                ]
            )
        )

        with patch(
            "sibyl_core.tools.explore.get_graph_runtime",
            AsyncMock(return_value=make_graph_runtime(relationship_manager=relationship_manager)),
        ):
            response = await explore(
                mode="related",
                entity_id="pattern_seed",
                accessible_projects=set(),
                organization_id="org_123",
                principal_id="attacker",
            )

        assert response.entities == []

    @pytest.mark.asyncio
    async def test_dependencies_hides_a_private_task_from_a_co_member(self) -> None:
        from sibyl_core.tools.explore import explore
        from tests.test_explore_dependency_availability import (
            dependency_graph,
            store_dependency_graph,
            task,
        )

        async with dependency_graph() as runtime:
            await store_dependency_graph(
                runtime,
                [
                    task("task_root", metadata={"project_id": "project_shared"}),
                    task(
                        "task_private_dep",
                        metadata={
                            "project_id": "project_shared",
                            "memory_scope": "private",
                            "principal_id": "victim",
                        },
                    ),
                ],
                [("task_root", "task_private_dep")],
            )
            with patch(
                "sibyl_core.tools.explore.get_graph_runtime", AsyncMock(return_value=runtime)
            ):
                response = await explore(
                    mode="dependencies",
                    entity_id="task_root",
                    accessible_projects={"project_shared"},
                    organization_id=runtime.client.group_id,
                    principal_id="attacker",
                )

        assert [entity.id for entity in response.entities] == ["task_root"]


@pytest.mark.asyncio
@pytest.mark.parametrize("use_enhanced", [False, True])
@pytest.mark.parametrize("lifecycle_failure", [False, True])
async def test_search_native_absent_type_preserves_legacy_fallback_gates(
    use_enhanced: bool,
    lifecycle_failure: bool,
) -> None:
    from sibyl_core.config import core_config
    from sibyl_core.services.graph_entities import EntityManager

    search_module = import_module("sibyl_core.tools.search")
    rows = []
    for uuid, extra in (
        ("attribute_note", {}),
        ("label_note", {}),
        (
            "private_note",
            {"memory_scope": "private", "scope_key": "alice", "principal_id": "alice"},
        ),
        ("other_project", {"project_id": "other", "scope_key": "other"}),
        ("deleted_note", {"lifecycle_state": "deleted"}),
        ("superseded_note", {}),
    ):
        attributes = {
            "entity_type": "note",
            "category": "operational_distillation",
            "memory_scope": "project",
            "scope_key": "project_123",
            "project_id": "project_123",
            **extra,
        }
        if uuid == "label_note":
            del attributes["entity_type"]
        rows.append(
            {
                "uuid": uuid,
                "record_id": f"entity:{uuid}",
                "group_id": "org_123",
                "name": f"Legacy recall {uuid}",
                "content": "legacy recall evidence",
                "entity_type": None,
                "labels": ["Entity", "Note"],
                "attributes": attributes,
                "created_at": datetime(2026, 8, 1, tzinfo=UTC),
                "score": 0.9,
            }
        )
    replacement = {**rows[0], "uuid": "replacement", "record_id": "entity:replacement"}
    calls: list[tuple[str, dict[str, Any]]] = []

    async def execute_query(query: str, **params: Any) -> list[dict[str, Any]]:
        calls.append((query, params))
        if params.get("_query_label") == "entity.search.type_presence":
            return []
        if "FROM relates_to" in query and params.get("predicate") == "SUPERSEDES":
            if lifecycle_failure:
                raise RuntimeError("supersession lookup failed")
            if "superseded_note" in params.get("uuids", []):
                return [
                    {
                        "uuid": "replacement_edge",
                        "source_id": "replacement",
                        "target_id": "superseded_note",
                        "created_at": datetime(2026, 8, 2, tzinfo=UTC),
                    }
                ]
            return []
        if params.get("_query_label") == "entity.search.fulltext":
            return [] if params.get("entity_types") else rows
        if "FROM entity WHERE uuid IN" in query:
            named = {identifier for value in params.values() for identifier in value}
            return [row for row in [*rows, replacement] if row["uuid"] in named]
        return []

    client = AsyncMock()
    client.execute_query = AsyncMock(side_effect=execute_query)
    manager = EntityManager(client, group_id="org_123")
    original_search = manager.search
    manager.search = AsyncMock(wraps=original_search)
    runtime = SimpleNamespace(client=client, entity_manager=manager)
    with (
        patch.object(core_config, "rerank_enabled", False),
        patch("sibyl_core.tools.search.get_graph_runtime", AsyncMock(return_value=runtime)),
    ):
        response = await search_module.search(
            query="legacy recall",
            types=["note"],
            category="operational_distillation",
            project="project_123",
            organization_id="org_123",
            principal_id="bob",
            accessible_projects={"project_123"},
            allowed_memory_scope_keys={memory_scope_policy_key("project", "project_123")},
            include_documents=False,
            include_raw_memory=False,
            use_enhanced=use_enhanced,
            boost_recent=False,
            record_exposure=False,
            limit=10,
        )

    assert {result.id for result in response.results} == (
        set() if lifecycle_failure else {"attribute_note", "label_note"}
    )
    # This is the outer fallback's limit, distinct from the hybrid linking search.
    assert any(
        call.kwargs.get("entity_types") is None and call.kwargs["limit"] == 30
        for call in manager.search.await_args_list
    )
    assert any(params.get("_query_label") == "entity.search.type_presence" for _, params in calls)
    assert all(
        not params.get("entity_types")
        for _, params in calls
        if params.get("_query_label") == "entity.search.fulltext"
    )
    if lifecycle_failure:
        assert response.filters["search_source_failures"]
