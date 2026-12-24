"""Tests for RAG organization filtering.

Verifies that all RAG endpoints properly scope queries to the user's organization,
preventing cross-org data access.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import get_auth_context, get_current_org_role
from sibyl_core.auth import OrganizationRole


def make_mock_user(user_id=None) -> SimpleNamespace:
    """Create a mock User object."""
    return SimpleNamespace(id=user_id or uuid4())


def make_mock_org(org_id=None) -> SimpleNamespace:
    """Create a mock Organization object."""
    return SimpleNamespace(id=org_id or uuid4())


def make_auth_context(with_org: bool = True, org_id=None) -> AuthContext:
    """Create an AuthContext for testing."""
    user = make_mock_user()
    org = make_mock_org(org_id) if with_org else None
    role = OrganizationRole.MEMBER if with_org else None
    return AuthContext(user=user, organization=org, org_role=role)


class TestRAGOrgFiltering:
    """Tests for organization filtering in RAG endpoints."""

    @pytest.mark.asyncio
    async def test_rag_search_requires_org_context(self) -> None:
        """RAG search should reject requests without organization context."""
        from sibyl.api.routes.rag import rag_search
        from sibyl.api.schemas import RAGSearchRequest

        # Auth context without org
        auth = make_auth_context(with_org=False)
        request = RAGSearchRequest(query="test query")

        # Should raise 403 when no org context
        with pytest.raises(HTTPException) as exc_info:
            await rag_search(request, auth)

        assert exc_info.value.status_code == 403
        assert "Organization context required" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_code_examples_requires_org_context(self) -> None:
        """Code examples search should reject requests without organization context."""
        from sibyl.api.routes.rag import search_code_examples
        from sibyl.api.schemas import CodeExampleRequest

        auth = make_auth_context(with_org=False)
        request = CodeExampleRequest(query="test query")

        with pytest.raises(HTTPException) as exc_info:
            await search_code_examples(request, auth)

        assert exc_info.value.status_code == 403
        assert "Organization context required" in str(exc_info.value.detail)

    @pytest.mark.asyncio
    async def test_hybrid_search_requires_org_context(self) -> None:
        """Hybrid search should reject requests without organization context."""
        from sibyl.api.routes.rag import hybrid_search
        from sibyl.api.schemas import RAGSearchRequest

        auth = make_auth_context(with_org=False)
        request = RAGSearchRequest(query="test query")

        with pytest.raises(HTTPException) as exc_info:
            await hybrid_search(request, auth)

        assert exc_info.value.status_code == 403
        assert "Organization context required" in str(exc_info.value.detail)


class TestSourcePagesOrgVerification:
    """Tests for source ownership verification in page listing."""

    @pytest.mark.asyncio
    async def test_list_pages_verifies_source_ownership(self) -> None:
        """list_source_pages should verify the source belongs to the user's org."""
        from sibyl.api.routes.rag import list_source_pages

        user_org_id = uuid4()
        source_id = str(uuid4())  # String ID

        auth = make_auth_context(with_org=True, org_id=user_org_id)

        with (
            patch(
                "sibyl.api.routes.rag.get_org_crawl_source",
                AsyncMock(return_value=None),
            ),
            pytest.raises(HTTPException) as exc_info,
        ):
            await list_source_pages(source_id=source_id, auth=auth)

        # Should return 404 (not 403) to prevent org enumeration
        assert exc_info.value.status_code == 404
        assert "Source not found" in str(exc_info.value.detail)


class TestDocumentOrgVerification:
    """Tests for document ownership verification."""

    @pytest.mark.asyncio
    async def test_get_full_page_verifies_org_ownership(self) -> None:
        """get_full_page should verify the document's source belongs to user's org."""
        from sibyl.api.routes.rag import get_full_page

        user_org_id = uuid4()
        document_id = str(uuid4())  # String ID
        auth = make_auth_context(with_org=True, org_id=user_org_id)

        with (
            patch(
                "sibyl.api.routes.rag.get_crawled_document_for_org",
                AsyncMock(return_value=None),
            ),
            pytest.raises(HTTPException) as exc_info,
        ):
            await get_full_page(document_id=document_id, auth=auth)

        assert exc_info.value.status_code == 404
        assert "not found" in str(exc_info.value.detail).lower()

    @pytest.mark.asyncio
    async def test_update_document_verifies_org_ownership(self) -> None:
        """update_document should verify the document's source belongs to user's org."""
        from sibyl.api.routes.rag import update_document
        from sibyl.api.schemas import DocumentUpdateRequest

        user_org_id = uuid4()
        document_id = str(uuid4())  # String ID
        auth = make_auth_context(with_org=True, org_id=user_org_id)

        # Use title (required field for update)
        request = DocumentUpdateRequest(title="Updated title")

        with (
            patch(
                "sibyl.api.routes.rag.get_crawled_document_for_org",
                AsyncMock(return_value=None),
            ),
            pytest.raises(HTTPException) as exc_info,
        ):
            await update_document(document_id=document_id, request=request, auth=auth)

        assert exc_info.value.status_code == 404
        assert "Document not found" in str(exc_info.value.detail)

    @pytest.mark.parametrize("role", list(OrganizationRole))
    def test_a_viewer_reads_pages_but_does_not_change_them(self, role: OrganizationRole) -> None:
        from sibyl.api.routes.rag import router

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_auth_context] = make_auth_context
        app.dependency_overrides[get_current_org_role] = lambda: role
        find_page = AsyncMock(return_value=None)
        page = f"/rag/pages/{uuid4()}"
        with (
            patch("sibyl.api.routes.rag.get_crawled_document_for_org", find_page),
            TestClient(app) as client,
        ):
            assert client.get(page).status_code == 404
            changed = client.patch(page, json={"title": "Updated title"})

        refused = role is OrganizationRole.VIEWER
        assert changed.status_code == (403 if refused else 404)
        assert find_page.await_count == (1 if refused else 2)

    @pytest.mark.asyncio
    async def test_get_related_entities_verifies_org_ownership(self) -> None:
        """get_document_related_entities should verify org ownership."""
        from sibyl.api.routes.rag import get_document_related_entities

        user_org_id = uuid4()
        document_id = str(uuid4())  # String ID
        auth = make_auth_context(with_org=True, org_id=user_org_id)

        with (
            patch(
                "sibyl.api.routes.rag.get_crawled_document_for_org",
                AsyncMock(return_value=None),
            ),
            pytest.raises(HTTPException) as exc_info,
        ):
            await get_document_related_entities(document_id=document_id, auth=auth)

        assert exc_info.value.status_code == 404
        assert "Document not found" in str(exc_info.value.detail)


class TestAuthContextProperties:
    """Tests for AuthContext convenience properties."""

    def test_organization_id_property_returns_string(self) -> None:
        """AuthContext.organization_id should return org ID as string."""
        org_id = uuid4()
        auth = make_auth_context(with_org=True, org_id=org_id)

        assert auth.organization_id == str(org_id)

    def test_organization_id_property_returns_none_when_no_org(self) -> None:
        """AuthContext.organization_id should return None when no org."""
        auth = make_auth_context(with_org=False)

        assert auth.organization_id is None

    def test_user_id_property_returns_string(self) -> None:
        """AuthContext.user_id should return user ID as string."""
        auth = make_auth_context(with_org=True)

        assert auth.user_id is not None
        assert isinstance(auth.user_id, str)
