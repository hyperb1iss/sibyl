"""Tests for project-level authorization module."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from sibyl.auth import authorization as authorization_module
from sibyl.auth.authorization import (
    ProjectAuthorizationError,
    list_accessible_project_graph_ids,
)
from sibyl_core.auth import ProjectRole


class TestListAccessibleProjectGraphIds:
    """Tests for list_accessible_project_graph_ids."""

    @pytest.mark.asyncio
    async def test_public_wrapper_uses_runtime_helper(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Public authorization surface delegates project visibility to auth runtime."""
        ctx = MagicMock()
        expected = {"project_alpha"}
        helper = AsyncMock(return_value=expected)
        mock_session = AsyncMock()

        monkeypatch.setattr(
            authorization_module,
            "list_runtime_accessible_project_graph_ids",
            helper,
        )

        result = await list_accessible_project_graph_ids(mock_session, ctx)

        assert result == expected
        helper.assert_awaited_once_with(ctx)
        mock_session.execute.assert_not_called()


class TestProjectAuthorizationError:
    """Tests for ProjectAuthorizationError."""

    def test_structured_detail(self) -> None:
        """Error contains structured detail."""
        error = ProjectAuthorizationError(
            project_id="proj_123",
            required_role=ProjectRole.CONTRIBUTOR,
            actual_role=ProjectRole.VIEWER,
        )

        assert error.status_code == 403
        assert error.detail["error"] == "project_access_denied"
        # Fields are nested under "details"
        assert error.detail["details"]["project_id"] == "proj_123"
        assert error.detail["details"]["required_role"] == "project_contributor"
        assert error.detail["details"]["actual_role"] == "project_viewer"

    def test_no_access(self) -> None:
        """Error handles None actual_role."""
        error = ProjectAuthorizationError(
            project_id="proj_456",
            required_role=ProjectRole.VIEWER,
            actual_role=None,
        )

        # actual_role is set to None when no access
        assert error.detail["details"]["actual_role"] is None
