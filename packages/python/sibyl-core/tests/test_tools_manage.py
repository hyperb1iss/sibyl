"""Tests for sibyl-core manage tool.

Covers the manage() function and its action handlers:
- Input validation (action, entity_id, organization_id)
- Edits of tasks and epics, and notes
- Sources and planning questions
- Response formatting (success/error cases)
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, get_args
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest

from sibyl_core.errors import EntityNotFoundError
from sibyl_core.models.entities import EntityType
from sibyl_core.services.graph_visibility import ReaderScope
from sibyl_core.tasks.dependencies import CycleResult
from sibyl_core.tools.link_graph_status import (
    LinkGraphSourceStatusData,
    LinkGraphStatusData,
)
from sibyl_core.tools.manage import (
    ALL_ACTIONS,
    ANALYSIS_ACTIONS,
    EPIC_ACTIONS,
    SOURCE_ACTIONS,
    TASK_ACTIONS,
    AnalysisAction,
    EpicAction,
    ManageResponse,
    SourceAction,
    TaskAction,
    manage,
)

from .conftest import (
    make_entity,
)

# =============================================================================
# Action Constants Tests
# =============================================================================


class TestActionConstants:
    """Test action type constants."""

    def test_task_actions_contains_expected(self) -> None:
        """TASK_ACTIONS contains all expected task actions."""
        expected = {
            "update_task",
            "add_note",
        }
        assert expected == TASK_ACTIONS

    def test_epic_actions_contains_expected(self) -> None:
        """EPIC_ACTIONS contains all expected epic actions."""
        expected = {"update_epic"}
        assert expected == EPIC_ACTIONS

    def test_source_actions_contains_expected(self) -> None:
        """SOURCE_ACTIONS contains all expected source operations."""
        expected = {
            "crawl",
            "sync",
            "refresh",
            "link_graph",
            "link_graph_status",
        }
        assert expected == SOURCE_ACTIONS

    def test_analysis_actions_contains_expected(self) -> None:
        """ANALYSIS_ACTIONS contains all expected analysis actions."""
        expected = {
            "estimate",
            "prioritize",
            "detect_cycles",
            "suggest",
        }
        assert expected == ANALYSIS_ACTIONS

    def test_all_actions_is_union(self) -> None:
        """ALL_ACTIONS is the union of all action sets."""
        assert ALL_ACTIONS == TASK_ACTIONS | EPIC_ACTIONS | SOURCE_ACTIONS | ANALYSIS_ACTIONS


class TestTypedActionSurface:
    """The runtime action sets are derived from the Literal type aliases."""

    def test_runtime_sets_match_literal_members(self) -> None:
        """Each frozenset equals the members of its Literal alias (no drift)."""
        assert set(get_args(TaskAction.__value__)) == TASK_ACTIONS
        assert set(get_args(EpicAction.__value__)) == EPIC_ACTIONS
        assert set(get_args(SourceAction.__value__)) == SOURCE_ACTIONS
        assert set(get_args(AnalysisAction.__value__)) == ANALYSIS_ACTIONS

    def test_action_sets_are_disjoint(self) -> None:
        """No action is claimed by two categories (dispatch stays unambiguous)."""
        categories = [TASK_ACTIONS, EPIC_ACTIONS, SOURCE_ACTIONS, ANALYSIS_ACTIONS]
        seen: set[str] = set()
        for category in categories:
            assert not (seen & category)
            seen |= category

    def test_action_sets_are_frozen(self) -> None:
        """Action sets are immutable so callers cannot mutate the dispatch table."""
        assert isinstance(ALL_ACTIONS, frozenset)
        assert isinstance(TASK_ACTIONS, frozenset)


# =============================================================================
# ManageResponse Tests
# =============================================================================


class TestManageResponse:
    """Test ManageResponse dataclass."""

    def test_manage_response_success(self) -> None:
        """ManageResponse for successful operation."""
        response = ManageResponse(
            success=True,
            action="update_task",
            entity_id="task_123",
            message="Task updated",
            data={"status": "doing"},
        )
        assert response.success is True
        assert response.action == "update_task"
        assert response.entity_id == "task_123"
        assert response.message == "Task updated"
        assert response.data["status"] == "doing"
        assert response.timestamp.tzinfo == UTC

    def test_manage_response_failure(self) -> None:
        """ManageResponse for failed operation."""
        response = ManageResponse(
            success=False,
            action="update_task",
            entity_id="task_456",
            message="Invalid transition: todo -> done",
            data={"from_status": "todo", "to_status": "done"},
        )
        assert response.success is False
        assert "Invalid transition" in response.message

    def test_manage_response_defaults(self) -> None:
        """ManageResponse has correct defaults."""
        response = ManageResponse(success=True, action="test")
        assert response.entity_id is None
        assert response.message == ""
        assert response.data == {}
        assert isinstance(response.timestamp, datetime)


# =============================================================================
# Input Validation Tests
# =============================================================================


class TestInputValidation:
    """Test manage() input validation."""

    @pytest.mark.asyncio
    async def test_unknown_action_returns_error(self) -> None:
        """Unknown action returns error response listing the valid actions."""
        response = await manage(
            action="nonexistent_action",
            organization_id="org_123",
        )
        assert response.success is False
        assert "Unknown action" in response.message
        assert "nonexistent_action" in response.message
        # The clean-rejection message points the caller at the valid surface.
        for valid in ("update_task", "crawl", "estimate"):
            assert valid in response.message

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", sorted(ALL_ACTIONS))
    async def test_every_declared_action_dispatches(self, action: str) -> None:
        """Every action in ALL_ACTIONS routes to a handler, never an unknown miss.

        Handlers fail on missing dependencies here, but reaching them proves the
        dispatch table covers every declared action exhaustively.
        """
        response = await manage(action=action, organization_id="org_123")
        assert "Unknown action" not in response.message
        assert response.action == action

    @pytest.mark.asyncio
    async def test_action_is_case_insensitive(self) -> None:
        """Action is normalized to lowercase."""
        # Should not error on case (but will fail on missing entity_id)
        response = await manage(
            action="UPDATE_TASK",
            organization_id="org_123",
        )
        # Should get entity_id required error, not unknown action
        assert "entity_id required" in response.message or "Unknown action" not in response.message

    @pytest.mark.asyncio
    async def test_action_is_trimmed(self) -> None:
        """Action whitespace is trimmed."""
        response = await manage(
            action="  update_task  ",
            organization_id="org_123",
        )
        # Should get entity_id required, not unknown action
        assert "Unknown action" not in response.message

    @pytest.mark.asyncio
    async def test_missing_organization_id(self) -> None:
        """Missing organization_id returns error."""
        response = await manage(
            action="update_task",
            entity_id="task_123",
            organization_id=None,
        )
        assert response.success is False
        assert "organization_id required" in response.message

    @pytest.mark.asyncio
    async def test_update_task_requires_entity_id(self) -> None:
        """update_task also requires entity_id."""
        mock_client = AsyncMock()
        with patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client):
            response = await manage(
                action="update_task",
                entity_id=None,
                data={"title": "New Title"},
                organization_id="org_123",
            )
            assert response.success is False
            assert "entity_id required" in response.message

    @pytest.mark.asyncio
    async def test_epic_action_requires_entity_id(self) -> None:
        """Epic actions require entity_id."""
        mock_client = AsyncMock()
        with patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client):
            response = await manage(
                action="update_epic",
                entity_id=None,
                organization_id="org_123",
            )
            assert response.success is False
            assert "entity_id required" in response.message


# =============================================================================
# Task Action Tests
# =============================================================================


# =============================================================================
# Update Task Tests
# =============================================================================


class TestUpdateTask:
    """Test update_task action."""

    @pytest.mark.asyncio
    async def test_update_task_success(self) -> None:
        """update_task updates allowed fields."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.update = AsyncMock(return_value=make_entity())

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
            patch("sibyl_core.tools.manage._relationship_manager_factory"),
        ):
            response = await manage(
                action="update_task",
                entity_id="task_123",
                data={
                    "title": "Updated Title",
                    "priority": "high",
                    "description": "New description",
                },
                organization_id="org_123",
            )
            assert response.success is True
            assert "updated" in response.message.lower()
            assert "title" in response.data["updated_fields"]
            assert "priority" in response.data["updated_fields"]

    @pytest.mark.asyncio
    async def test_update_task_filters_invalid_fields(self) -> None:
        """update_task ignores fields not in allowed set."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.update = AsyncMock(return_value=make_entity())

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
            patch("sibyl_core.tools.manage._relationship_manager_factory"),
        ):
            response = await manage(
                action="update_task",
                entity_id="task_123",
                data={
                    "title": "Valid Update",
                    "invalid_field": "Should be ignored",
                    "organization_id": "Should also be ignored",
                },
                organization_id="org_123",
            )
            assert response.success is True
            assert "title" in response.data["updated_fields"]
            assert "invalid_field" not in response.data["updated_fields"]

    @pytest.mark.asyncio
    async def test_update_task_no_valid_fields(self) -> None:
        """update_task returns error when no valid fields provided."""
        mock_client = AsyncMock()

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch("sibyl_core.tools.manage._entity_manager_factory"),
            patch("sibyl_core.tools.manage._relationship_manager_factory"),
        ):
            response = await manage(
                action="update_task",
                entity_id="task_123",
                data={"invalid_field": "No valid fields here"},
                organization_id="org_123",
            )
            assert response.success is False
            assert "No valid fields" in response.message

    @pytest.mark.asyncio
    async def test_update_task_failed(self) -> None:
        """update_task returns error when update fails."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.update = AsyncMock(return_value=None)

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
            patch("sibyl_core.tools.manage._relationship_manager_factory"),
        ):
            response = await manage(
                action="update_task",
                entity_id="task_123",
                data={"title": "New Title"},
                organization_id="org_123",
            )
            assert response.success is False
            assert "Failed to update" in response.message

    @pytest.mark.asyncio
    async def test_a_title_no_reader_could_load_is_not_written(self) -> None:
        entity_manager = AsyncMock()
        entity_manager.get.return_value = make_entity(entity_type=EntityType.TASK)

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=AsyncMock()),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=entity_manager,
            ),
        ):
            response = await manage(
                action="update_task",
                entity_id="row",
                data={"title": "t" * 201},
                organization_id="org_123",
            )

        assert (response.success, response.message) == (False, "Title exceeds 200 characters")
        entity_manager.update.assert_not_awaited()


# =============================================================================
# Add Note Tests
# =============================================================================


class TestAddNote:
    """Test add_note action."""

    @pytest.mark.asyncio
    async def test_add_note_success(self) -> None:
        """add_note creates a note linked to task."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.get = AsyncMock(return_value=make_entity(entity_type=EntityType.TASK))
        mock_entity_manager.create_direct_if_absent = AsyncMock(
            side_effect=lambda note, **_: (note, True)
        )

        mock_rel_manager = AsyncMock()
        mock_rel_manager.create = AsyncMock(return_value="rel_123")

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
            patch(
                "sibyl_core.tools.manage._relationship_manager_factory",
                return_value=mock_rel_manager,
            ),
        ):
            response = await manage(
                action="add_note",
                entity_id="task_123",
                data={
                    "content": "This is a note about the implementation",
                    "author_type": "agent",
                    "author_name": "claude",
                },
                organization_id="org_123",
            )
            assert response.success is True
            assert "Note added" in response.message
            assert response.data["task_id"] == "task_123"
            assert response.data["author_type"] == "agent"

    @pytest.mark.asyncio
    async def test_add_note_requires_content(self) -> None:
        """add_note requires content."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.get = AsyncMock(return_value=make_entity(entity_type=EntityType.TASK))

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
            patch("sibyl_core.tools.manage._relationship_manager_factory"),
        ):
            response = await manage(
                action="add_note",
                entity_id="task_123",
                data={},  # No content
                organization_id="org_123",
            )
            assert response.success is False
            assert "content required" in response.message

    @pytest.mark.asyncio
    async def test_add_note_task_not_found(self) -> None:
        """add_note returns error when task not found."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.get = AsyncMock(side_effect=EntityNotFoundError("Task", "task_123"))

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
            patch("sibyl_core.tools.manage._relationship_manager_factory"),
        ):
            response = await manage(
                action="add_note",
                entity_id="task_123",
                data={"content": "Note content"},
                organization_id="org_123",
            )
            assert response.success is False
            assert "not found" in response.message

    @pytest.mark.asyncio
    async def test_add_note_default_author_type(self) -> None:
        """add_note defaults author_type to user."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.get = AsyncMock(return_value=make_entity(entity_type=EntityType.TASK))
        mock_entity_manager.create_direct_if_absent = AsyncMock(
            side_effect=lambda note, **_: (note, True)
        )

        mock_rel_manager = AsyncMock()
        mock_rel_manager.create = AsyncMock(return_value="rel_123")

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
            patch(
                "sibyl_core.tools.manage._relationship_manager_factory",
                return_value=mock_rel_manager,
            ),
        ):
            response = await manage(
                action="add_note",
                entity_id="task_123",
                data={"content": "Note without author_type"},
                organization_id="org_123",
            )
            assert response.success is True
            assert response.data["author_type"] == "user"

    @pytest.mark.asyncio
    async def test_add_note_invalid_author_type_fallback(self) -> None:
        """add_note falls back to user for invalid author_type."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.get = AsyncMock(return_value=make_entity(entity_type=EntityType.TASK))
        mock_entity_manager.create_direct_if_absent = AsyncMock(
            side_effect=lambda note, **_: (note, True)
        )

        mock_rel_manager = AsyncMock()
        mock_rel_manager.create = AsyncMock(return_value="rel_123")

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
            patch(
                "sibyl_core.tools.manage._relationship_manager_factory",
                return_value=mock_rel_manager,
            ),
        ):
            response = await manage(
                action="add_note",
                entity_id="task_123",
                data={"content": "Note", "author_type": "invalid_type"},
                organization_id="org_123",
            )
            assert response.success is True
            assert response.data["author_type"] == "user"


# =============================================================================
# Epic Action Tests
# =============================================================================


class TestEpicActions:
    """Test what an edit of an epic is refused for."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("action", ["add_note", "update_epic", "estimate", "suggest"])
    @pytest.mark.parametrize(
        ("error", "message"),
        [
            (KeyError("item_1"), "not found: item_1"),
            (ConnectionError("no close frame received"), "The action did not finish."),
        ],
        ids=["missing", "connection-lost"],
    )
    async def test_only_a_missing_item_is_called_not_found(
        self, action: Any, error: Exception, message: str
    ) -> None:
        manager = AsyncMock()
        manager.get = AsyncMock(side_effect=error)

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=AsyncMock()),
            patch("sibyl_core.tools.manage._entity_manager_factory", return_value=manager),
            patch("sibyl_core.tools.manage._relationship_manager_factory"),
        ):
            response = await manage(
                action=action,
                entity_id="item_1",
                data={"content": "Note content"},
                organization_id="org_123",
            )

        assert response.success is False
        assert message in response.message
        assert "close frame" not in response.message

    @pytest.mark.asyncio
    async def test_epic_not_found(self) -> None:
        """Epic action returns error when epic not found."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_entity_manager.get = AsyncMock(return_value=None)

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
        ):
            response = await manage(
                action="update_epic",
                entity_id="epic_123",
                organization_id="org_123",
            )
            assert response.success is False
            assert "not found" in response.message.lower()

    @pytest.mark.asyncio
    async def test_entity_not_epic_error(self) -> None:
        """Epic action returns error when entity is not an epic."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        # Return a task instead of an epic
        mock_task = make_entity(entity_type=EntityType.TASK)
        mock_entity_manager.get = AsyncMock(return_value=mock_task)

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
        ):
            response = await manage(
                action="update_epic",
                entity_id="task_123",  # This is actually a task
                organization_id="org_123",
            )
            assert response.success is False
            assert "not an epic" in response.message


# =============================================================================
# Update Epic Tests
# =============================================================================


class TestUpdateEpic:
    """Test update_epic action."""

    @pytest.mark.asyncio
    async def test_update_epic_success(self) -> None:
        """update_epic updates allowed fields."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_epic = make_entity(entity_type=EntityType.EPIC)
        mock_entity_manager.get = AsyncMock(return_value=mock_epic)
        mock_entity_manager.update = AsyncMock(return_value=mock_epic)

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
        ):
            response = await manage(
                action="update_epic",
                entity_id="epic_123",
                data={
                    "title": "Updated Epic Title",
                    "priority": "high",
                    "tags": ["refactor", "q1"],
                },
                organization_id="org_123",
            )
            assert response.success is True
            assert "updated" in response.message.lower()
            assert "title" in response.data["updated_fields"]

    @pytest.mark.asyncio
    async def test_an_epic_keeps_a_long_title_an_update_sends_back(self) -> None:
        """Only a task's row is loaded with a title limit."""
        entity_manager = AsyncMock()
        entity_manager.get.return_value = make_entity(entity_type=EntityType.EPIC)

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=AsyncMock()),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=entity_manager,
            ),
        ):
            response = await manage(
                action="update_epic",
                entity_id="row",
                data={"title": "t" * 201},
                organization_id="org_123",
            )

        assert response.success is True
        entity_manager.update.assert_awaited_once_with("row", {"title": "t" * 201})

    @pytest.mark.asyncio
    async def test_update_epic_no_valid_fields(self) -> None:
        """update_epic returns error when no valid fields provided."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_epic = make_entity(entity_type=EntityType.EPIC)
        mock_entity_manager.get = AsyncMock(return_value=mock_epic)

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
        ):
            response = await manage(
                action="update_epic",
                entity_id="epic_123",
                data={"invalid_field": "Should be filtered out"},
                organization_id="org_123",
            )
            assert response.success is False
            assert "No valid fields" in response.message


# =============================================================================
# Source Action Tests
# =============================================================================


class TestSourceActions:
    """Test source operation actions."""

    @pytest.mark.asyncio
    async def test_crawl_requires_url(self) -> None:
        """crawl action requires data.url."""
        response = await manage(
            action="crawl",
            data={},  # No URL
            organization_id="org_123",
        )
        assert response.success is False
        assert "url required" in response.message

    @pytest.mark.asyncio
    async def test_sync_requires_entity_id(self) -> None:
        """sync action requires entity_id."""
        response = await manage(
            action="sync",
            entity_id=None,
            organization_id="org_123",
        )
        assert response.success is False
        assert "entity_id" in response.message or "source ID" in response.message

    @pytest.mark.asyncio
    async def test_link_graph_scopes_chunks_by_org_and_forwards_create_new(
        self,
    ) -> None:
        """link_graph should only inspect org-owned chunks and pass create-new through."""
        org_id = "00000000-0000-0000-0000-000000000111"
        source_id = "00000000-0000-0000-0000-000000000222"
        chunk = MagicMock()
        graph_client = MagicMock()

        stats = MagicMock(
            chunks_processed=1,
            entities_extracted=2,
            entities_linked=2,
            new_entities_created=1,
            errors=0,
        )
        integration = MagicMock()
        integration.process_chunks = AsyncMock(return_value=stats)

        with (
            patch(
                "sibyl_core.tools.manage.list_unlinked_document_chunks",
                AsyncMock(return_value=[chunk]),
            ) as list_chunks,
            patch(
                "sibyl_core.tools.manage.get_graph_runtime",
                AsyncMock(return_value=MagicMock(client=graph_client)),
            ),
            patch(
                "sibyl_core.tools.manage.GraphIntegrationService",
                return_value=integration,
            ) as integration_cls,
        ):
            response = await manage(
                action="link_graph",
                entity_id=source_id,
                data={"create_new_entities": True},
                organization_id=org_id,
            )

        assert response.success is True
        assert response.data["create_new_entities"] is True
        assert response.data["new_entities_created"] == 1
        assert response.data["entities_linked"] == 2
        list_chunks.assert_awaited_once_with(
            organization_id=org_id,
            source_id=source_id,
            limit=1000,
        )
        integration_cls.assert_called_once_with(
            graph_client,
            org_id,
            create_new_entities=True,
        )

    @pytest.mark.asyncio
    async def test_link_graph_empty_result_preserves_response_contract(self) -> None:
        """link_graph should include the full response shape when nothing needs linking."""
        org_id = "00000000-0000-0000-0000-000000000111"
        source_id = "00000000-0000-0000-0000-000000000222"

        with patch(
            "sibyl_core.tools.manage.list_unlinked_document_chunks",
            AsyncMock(return_value=[]),
        ) as list_chunks:
            response = await manage(
                action="link_graph",
                entity_id=source_id,
                data={"create_new_entities": True},
                organization_id=org_id,
            )

        assert response.success is True
        assert response.message == "No unlinked chunks to process"
        list_chunks.assert_awaited_once_with(
            organization_id=org_id,
            source_id=source_id,
            limit=1000,
        )
        assert response.data == {
            "chunks_processed": 0,
            "entities_extracted": 0,
            "entities_linked": 0,
            "new_entities_created": 0,
            "errors": 0,
            "create_new_entities": True,
        }

    @pytest.mark.asyncio
    async def test_link_graph_status_is_org_scoped_and_keeps_sources_distinct(
        self,
    ) -> None:
        """link_graph_status should scope counts by org and avoid merging same-name sources."""
        org_id = "00000000-0000-0000-0000-000000000111"
        session = AsyncMock()
        status = LinkGraphStatusData(
            total_chunks=12,
            chunks_with_entities=5,
            sources=[
                LinkGraphSourceStatusData(
                    source_id="00000000-0000-0000-0000-000000000aaa",
                    name="Docs",
                    pending=4,
                ),
                LinkGraphSourceStatusData(
                    source_id="00000000-0000-0000-0000-000000000bbb",
                    name="Docs",
                    pending=3,
                ),
            ],
        )

        @asynccontextmanager
        async def mock_session():
            yield session

        helper = AsyncMock(return_value=status)
        with (
            patch("sibyl_core.tools.manage._get_content_read_session", mock_session),
            patch("sibyl_core.tools.manage.get_link_graph_status_data", helper),
        ):
            response = await manage(
                action="link_graph_status",
                organization_id=org_id,
            )

        helper.assert_awaited_once_with(session, org_id)
        assert response.success is True
        assert response.message == "7 chunks pending linking"
        assert response.data["total_chunks"] == 12
        assert response.data["chunks_with_entities"] == 5
        assert response.data["chunks_pending"] == 7
        assert response.data["sources"] == [
            {
                "source_id": "00000000-0000-0000-0000-000000000aaa",
                "name": "Docs",
                "pending": 4,
            },
            {
                "source_id": "00000000-0000-0000-0000-000000000bbb",
                "name": "Docs",
                "pending": 3,
            },
        ]

    @pytest.mark.asyncio
    async def test_link_graph_status_skips_sql_session_in_surreal_mode(
        self,
    ) -> None:
        """link_graph_status should call the shared helper directly in surreal mode."""
        org_id = "00000000-0000-0000-0000-000000000111"
        status = LinkGraphStatusData(
            total_chunks=2,
            chunks_with_entities=1,
            sources=[
                LinkGraphSourceStatusData(
                    source_id="00000000-0000-0000-0000-000000000aaa",
                    name="Docs",
                    pending=1,
                )
            ],
        )

        helper = AsyncMock(return_value=status)

        @asynccontextmanager
        async def mock_session():
            yield None

        with (
            patch("sibyl_core.tools.manage._get_content_read_session", mock_session),
            patch("sibyl_core.tools.manage.get_link_graph_status_data", helper),
        ):
            response = await manage(
                action="link_graph_status",
                organization_id=org_id,
            )

        helper.assert_awaited_once_with(None, org_id)
        assert response.success is True
        assert response.data["chunks_pending"] == 1


# =============================================================================
# Analysis Action Tests
# =============================================================================


class TestAnalysisActions:
    """Test analysis actions."""

    @pytest.mark.asyncio
    async def test_estimate_requires_entity_id(self) -> None:
        """estimate action requires entity_id."""
        response = await manage(
            action="estimate",
            entity_id=None,
            organization_id="org_123",
        )
        assert response.success is False
        assert "entity_id required" in response.message

    @pytest.mark.asyncio
    async def test_prioritize_requires_entity_id(self) -> None:
        """prioritize action requires entity_id."""
        response = await manage(
            action="prioritize",
            entity_id=None,
            organization_id="org_123",
        )
        assert response.success is False
        assert "entity_id required" in response.message

    @pytest.mark.asyncio
    async def test_prioritize_pushes_project_filter_into_list_query(self) -> None:
        """prioritize should scope the graph query to the requested project."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_rel_manager = AsyncMock()
        mock_entity_manager.list_by_type = AsyncMock(
            return_value=[
                make_entity(
                    entity_id="task_low",
                    name="Low",
                    entity_type=EntityType.TASK,
                    metadata={
                        "project_id": "project_123",
                        "priority": "low",
                        "status": "todo",
                        "task_order": 1,
                    },
                ),
                make_entity(
                    entity_id="task_high",
                    name="High",
                    entity_type=EntityType.TASK,
                    metadata={
                        "project_id": "project_123",
                        "priority": "high",
                        "status": "doing",
                        "task_order": 5,
                    },
                ),
            ]
        )

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
            patch(
                "sibyl_core.tools.manage._relationship_manager_factory",
                return_value=mock_rel_manager,
            ),
        ):
            response = await manage(
                action="prioritize",
                entity_id="project_123",
                organization_id="org_123",
                principal_id="reader-1",
                accessible_projects={"project_123"},
            )

        assert response.success is True
        assert response.message == "Prioritized 2 tasks"
        assert response.data["tasks"] == [
            {
                "id": "task_high",
                "name": "High",
                "priority": "high",
                "status": "doing",
            },
            {
                "id": "task_low",
                "name": "Low",
                "priority": "low",
                "status": "todo",
            },
        ]
        mock_entity_manager.list_by_type.assert_awaited_once_with(
            EntityType.TASK,
            limit=500,
            offset=0,
            project_id="project_123",
        )

    @pytest.mark.asyncio
    async def test_prioritize_pages_past_first_500_tasks(self) -> None:
        """prioritize should keep loading tasks until the project is exhausted."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_rel_manager = AsyncMock()
        first_page = [
            make_entity(
                entity_id=f"task_{index:03}",
                name=f"Task {index}",
                entity_type=EntityType.TASK,
                metadata={
                    "project_id": "project_123",
                    "priority": "low",
                    "status": "todo",
                    "task_order": index,
                },
            )
            for index in range(500)
        ]
        second_page = [
            make_entity(
                entity_id="task_critical",
                name="Critical",
                entity_type=EntityType.TASK,
                metadata={
                    "project_id": "project_123",
                    "priority": "critical",
                    "status": "doing",
                    "task_order": 999,
                },
            )
        ]
        mock_entity_manager.list_by_type = AsyncMock(side_effect=[first_page, second_page])

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
            patch(
                "sibyl_core.tools.manage._relationship_manager_factory",
                return_value=mock_rel_manager,
            ),
        ):
            response = await manage(
                action="prioritize",
                entity_id="project_123",
                organization_id="org_123",
                principal_id="reader-1",
                accessible_projects={"project_123"},
            )

        assert response.success is True
        assert response.message == "Prioritized 501 tasks"
        assert response.data["tasks"][0] == {
            "id": "task_critical",
            "name": "Critical",
            "priority": "critical",
            "status": "doing",
        }
        assert mock_entity_manager.list_by_type.await_args_list == [
            call(
                EntityType.TASK,
                limit=500,
                offset=0,
                project_id="project_123",
            ),
            call(
                EntityType.TASK,
                limit=500,
                offset=500,
                project_id="project_123",
            ),
        ]

    @pytest.mark.asyncio
    async def test_detect_cycles_returns_result(self) -> None:
        """detect_cycles returns cycle detection result."""
        mock_client = AsyncMock()
        mock_entity_manager = AsyncMock()
        mock_rel_manager = AsyncMock()
        cycle_result = CycleResult(
            has_cycles=True,
            cycles=[["task-a", "task-b", "task-a"]],
            message="Found 1 cycle(s)",
        )

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=mock_client),
            patch(
                "sibyl_core.tools.manage._entity_manager_factory",
                return_value=mock_entity_manager,
            ),
            patch(
                "sibyl_core.tools.manage._relationship_manager_factory",
                return_value=mock_rel_manager,
            ),
            patch(
                "sibyl_core.tools.manage.detect_dependency_cycles",
                AsyncMock(return_value=cycle_result),
            ) as mock_detect_cycles,
        ):
            response = await manage(
                action="detect_cycles",
                entity_id="project_123",
                organization_id="org_123",
                principal_id="reader-1",
                accessible_projects={"project_123"},
            )
            assert response.success is True
            assert response.message == "Found 1 cycle(s)"
            assert response.data["has_cycles"] is True
            assert response.data["cycles"] == [["task-a", "task-b", "task-a"]]
            assert response.data["cycle_count"] == 1
            mock_detect_cycles.assert_awaited_once_with(
                mock_client,
                "org_123",
                project_id="project_123",
                entity_manager=mock_entity_manager,
                relationship_manager=mock_rel_manager,
                reader=ReaderScope(
                    user_id="reader-1",
                    accessible_projects={"project_123"},
                    memory_grants=None,
                ),
            )


# =============================================================================
# Error Handling Tests
# =============================================================================


class TestErrorHandling:
    """Test error handling in manage()."""

    @pytest.mark.asyncio
    async def test_exception_returns_error_response(self) -> None:
        """Unhandled exceptions return error response."""
        manager = AsyncMock()
        manager.update = AsyncMock(side_effect=RuntimeError("Unexpected error"))

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=AsyncMock()),
            patch("sibyl_core.tools.manage._entity_manager_factory", return_value=manager),
            patch("sibyl_core.tools.manage._relationship_manager_factory"),
        ):
            response = await manage(
                action="update_task",
                entity_id="task_123",
                data={"title": "New"},
                organization_id="org_123",
            )
            assert response.success is False
            assert "did not finish" in response.message
            assert "Unexpected error" not in response.message

    @pytest.mark.asyncio
    async def test_null_data_handled(self) -> None:
        """None data is handled gracefully (converted to empty dict)."""
        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=AsyncMock()),
            patch("sibyl_core.tools.manage._entity_manager_factory"),
            patch("sibyl_core.tools.manage._relationship_manager_factory"),
        ):
            response = await manage(
                action="update_task",
                entity_id="task_123",
                data=None,
                organization_id="org_123",
            )
        assert response.success is False
        assert "No valid fields" in response.message


# =============================================================================
# Response Formatting Tests
# =============================================================================


class TestResponseFormatting:
    """Test response formatting."""

    @pytest.mark.asyncio
    async def test_success_response_structure(self) -> None:
        """Success responses have correct structure."""
        manager = AsyncMock()
        manager.update = AsyncMock(return_value=make_entity())

        with (
            patch("sibyl_core.tools.manage.get_graph_client", return_value=AsyncMock()),
            patch("sibyl_core.tools.manage._entity_manager_factory", return_value=manager),
            patch("sibyl_core.tools.manage._relationship_manager_factory"),
        ):
            response = await manage(
                action="update_task",
                entity_id="task_123",
                data={"title": "New"},
                organization_id="org_123",
            )
            assert isinstance(response, ManageResponse)
            assert response.success is True
            assert response.action == "update_task"
            assert response.entity_id == "task_123"
            assert isinstance(response.message, str)
            assert isinstance(response.data, dict)
            assert isinstance(response.timestamp, datetime)

    @pytest.mark.asyncio
    async def test_error_response_structure(self) -> None:
        """Error responses have correct structure."""
        response = await manage(
            action="invalid_action",
            organization_id="org_123",
        )
        assert isinstance(response, ManageResponse)
        assert response.success is False
        assert response.action == "invalid_action"
        assert len(response.message) > 0
        assert isinstance(response.timestamp, datetime)

    @pytest.mark.asyncio
    async def test_timestamp_is_utc(self) -> None:
        """Response timestamps are in UTC."""
        response = await manage(
            action="unknown_action",
            organization_id="org_123",
        )
        assert response.timestamp.tzinfo == UTC


class TestAddNoteAudienceChannel:
    """A note is addressed by the project its parent task belongs to.

    Notes carry free-text agent output and no memory scope of their own, so
    without the project channel they had neither: the scope rule reads an
    absent scope as unscoped, and no project id meant the project screen had
    nothing to match on either.
    """

    @staticmethod
    def _runtime(written: dict[str, Any]):
        task = SimpleNamespace(
            id="task-1",
            entity_type=SimpleNamespace(value="task"),
            metadata={"project_id": "proj-secret"},
            project_id="proj-secret",
        )

        class _Entities:
            async def get(self, _entity_id: str):
                return task

            async def create_direct_if_absent(self, entity: Any, **_kwargs: Any):
                written["note"] = entity
                return entity, True

        class _Relationships:
            async def create(self, *_args: Any, **_kwargs: Any):
                return None

        return SimpleNamespace(
            client=object(),
            entity_manager=_Entities(),
            relationship_manager=_Relationships(),
        )

    @pytest.mark.asyncio
    async def test_note_inherits_its_tasks_project(self) -> None:
        from sibyl_core.tools.manage import manage

        written: dict[str, Any] = {}
        with patch(
            "sibyl_core.tools.manage.get_graph_runtime",
            AsyncMock(return_value=self._runtime(written)),
        ):
            response = await manage(
                "add_note",
                entity_id="task-1",
                data={"content": "internal finding: do not disclose"},
                organization_id="org-1",
            )

        assert response.success is True
        assert written["note"].metadata["project_id"] == "proj-secret"

    @pytest.mark.asyncio
    async def test_note_without_the_project_would_be_lost_to_its_members(self) -> None:
        """Pins why the project id matters rather than just that it is set."""
        from sibyl_core.auth.memory_policy import memory_metadata_read_allowed

        ungated = {}
        gated = {"project_id": "proj-secret"}

        assert not memory_metadata_read_allowed(
            ungated,
            principal_id="member",
            row_author_id=None,
            accessible_projects={"proj-secret"},
            private_scope_granted=True,
        )
        assert not memory_metadata_read_allowed(
            gated,
            principal_id="outsider",
            row_author_id=None,
            accessible_projects=set(),
            private_scope_granted=True,
        )
        assert memory_metadata_read_allowed(
            gated,
            principal_id="member",
            row_author_id=None,
            accessible_projects={"proj-secret"},
            private_scope_granted=True,
        )
        # The API-side project screen consumes the same channel; that half is
        # pinned in apps/api/tests, which is where the sibyl package imports.
