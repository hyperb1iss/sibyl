"""Tests for RAG API endpoints.

Tests the RAG search, code example search, and page retrieval endpoints.
Uses mocked database and embedding service.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from sibyl_core.models.entities import Entity, EntityType

# Test organization ID for multi-tenancy
TEST_ORG_ID = "test-org-rag-api"


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def mock_auth_context():
    """Create a mock AuthContext with organization."""
    from sibyl.auth.context import AuthContext

    # Create mock User
    mock_user = MagicMock()
    mock_user.id = uuid4()
    mock_user.email = "test@example.com"

    # Create mock Organization
    mock_org = MagicMock()
    mock_org.id = uuid4()
    mock_org.name = "Test Organization"

    # Create mock OrgRole
    mock_role = MagicMock()
    mock_role.role = "admin"

    return AuthContext(
        user=mock_user,
        organization=mock_org,
        org_role=mock_role,
        scopes=frozenset(["read", "write"]),
    )


QUERY_CHUNK_SPACE = {
    "provider": "openai",
    "model": "text-embedding-3-small",
    "dimensions": 1536,
    "text_version": "document-chunk-v1",
}


@pytest.fixture
def mock_embed_text():
    """Mock the query embedder to return a fake embedding and its chunk space."""

    async def fake_embed(text: str) -> tuple[list[float], dict[str, object]]:
        # Return a fake 1536-dim embedding
        return [0.1] * 1536, dict(QUERY_CHUNK_SPACE)

    with patch("sibyl.api.routes.rag.embed_query_with_metadata", fake_embed):
        yield fake_embed


@pytest.fixture
def refused_query_embedding(monkeypatch):
    """An embedding provider that refuses the deployment's key."""
    from sibyl.api.routes import rag
    from sibyl.crawler.embedder import EmbeddingService

    async def refuse(_text: str) -> tuple[list[float], dict[str, object]]:
        error = RuntimeError("Incorrect API key provided: secret-key-hint")
        error.status_code = 401
        raise error

    async def stamp(_self) -> tuple[dict[str, object], bool]:
        return dict(QUERY_CHUNK_SPACE), True

    monkeypatch.setattr(rag, "embed_query_with_metadata", refuse)
    monkeypatch.setattr(EmbeddingService, "chunk_embedding_metadata", stamp)


@pytest.fixture
def mock_session():
    """Mock database session."""
    session = AsyncMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.__aexit__ = AsyncMock(return_value=None)
    return session


@pytest.fixture
def mock_content_session(mock_session):
    """Mock content runtime session seam."""

    @asynccontextmanager
    async def _mock_content_session():
        yield mock_session

    return _mock_content_session


@pytest.fixture
def sample_chunk():
    """Create a sample DocumentChunk for testing."""
    chunk = MagicMock()
    chunk.id = uuid4()
    chunk.document_id = uuid4()
    chunk.chunk_index = 0
    chunk.chunk_type = MagicMock()
    chunk.chunk_type.value = "text"
    chunk.content = "This is sample chunk content about authentication patterns."
    chunk.context = "Document: Auth Guide | Section: Best Practices"
    chunk.heading_path = ["Authentication", "Best Practices"]
    chunk.language = None
    chunk.snippet = "sample <mark>authentication</mark> snippet"
    chunk.embedding = [0.1] * 1536
    return chunk


@pytest.fixture
def sample_document():
    """Create a sample CrawledDocument for testing."""
    doc = MagicMock()
    doc.id = uuid4()
    doc.source_id = uuid4()
    doc.url = "https://docs.example.com/auth"
    doc.title = "Authentication Guide"
    doc.content = "Full document content about authentication..."
    doc.raw_content = "<html>...</html>"
    doc.word_count = 500
    doc.token_count = 650
    doc.has_code = True
    doc.is_index = False
    doc.depth = 1
    doc.headings = ["Introduction", "OAuth", "JWT"]
    doc.code_languages = ["python", "javascript"]
    doc.links = ["https://docs.example.com/oauth"]
    doc.crawled_at = datetime.now(UTC)
    return doc


@pytest.fixture
def sample_source():
    """Create a sample CrawlSource for testing."""
    source = MagicMock()
    source.id = uuid4()
    source.name = "Example Docs"
    source.url = "https://docs.example.com"
    return source


# =============================================================================
# RAG Search Endpoint Tests
# =============================================================================


class TestRAGSearchEndpoint:
    """Tests for POST /rag/search endpoint."""

    @pytest.mark.asyncio
    async def test_basic_search(
        self,
        mock_embed_text,
        mock_content_session,
        mock_auth_context,
        sample_chunk,
        sample_document,
        sample_source,
    ):
        """Test basic RAG search functionality."""
        rows = [(sample_chunk, sample_document, sample_source.name, sample_source.id, 0.85)]
        search = AsyncMock(return_value=rows)

        with (
            patch("sibyl.api.routes.rag.get_content_read_session", mock_content_session),
            patch("sibyl.api.routes.rag.search_rag_chunks", search),
        ):
            from sibyl.api.routes.rag import rag_search
            from sibyl.api.schemas import RAGSearchRequest

            request = RAGSearchRequest(
                query="authentication patterns",
                match_count=10,
            )

            response = await rag_search(request, auth=mock_auth_context)

            # The vector lane is told which chunk space the query lives in.
            assert search.await_args.kwargs["embedding_metadata"] == QUERY_CHUNK_SPACE

            assert response.query == "authentication patterns"
            assert response.return_mode == "chunks"
            assert len(response.results) == 1
            assert response.results[0].snippet == "sample <mark>authentication</mark> snippet"

    @pytest.mark.asyncio
    async def test_search_with_source_filter(
        self,
        mock_embed_text,
        mock_session,
        mock_content_session,
        mock_auth_context,
        sample_chunk,
        sample_document,
        sample_source,
    ):
        """Test RAG search with source ID filter."""
        mock_result = MagicMock()
        mock_result.all.return_value = []
        mock_session.execute = AsyncMock(return_value=mock_result)

        with patch("sibyl.api.routes.rag.get_content_read_session", mock_content_session):
            from sibyl.api.routes.rag import rag_search
            from sibyl.api.schemas import RAGSearchRequest

            request = RAGSearchRequest(
                query="test query",
                source_id=str(sample_source.id),
                match_count=5,
            )

            response = await rag_search(request, auth=mock_auth_context)

            assert response.source_filter == str(sample_source.id)

    @pytest.mark.asyncio
    async def test_search_pages_mode(
        self,
        mock_embed_text,
        mock_session,
        mock_content_session,
        mock_auth_context,
        sample_chunk,
        sample_document,
        sample_source,
    ):
        """Test RAG search returning pages instead of chunks."""
        mock_result = MagicMock()
        mock_result.all.return_value = [
            (sample_chunk, sample_document, sample_source.name, sample_source.id, 0.85)
        ]
        mock_session.execute = AsyncMock(return_value=mock_result)

        with patch("sibyl.api.routes.rag.get_content_read_session", mock_content_session):
            from sibyl.api.routes.rag import rag_search
            from sibyl.api.schemas import RAGSearchRequest

            request = RAGSearchRequest(
                query="test query",
                return_mode="pages",
                match_count=10,
            )

            response = await rag_search(request, auth=mock_auth_context)

            assert response.return_mode == "pages"

    @pytest.mark.asyncio
    async def test_search_similarity_threshold(
        self, mock_embed_text, mock_session, mock_content_session, mock_auth_context
    ):
        """Test that similarity threshold filters low-score results."""
        mock_result = MagicMock()
        mock_result.all.return_value = []  # No results above threshold
        mock_session.execute = AsyncMock(return_value=mock_result)

        with patch("sibyl.api.routes.rag.get_content_read_session", mock_content_session):
            from sibyl.api.routes.rag import rag_search
            from sibyl.api.schemas import RAGSearchRequest

            request = RAGSearchRequest(
                query="very specific query",
                similarity_threshold=0.9,  # High threshold
                match_count=10,
            )

            response = await rag_search(request, auth=mock_auth_context)

            # Should have no results if nothing meets threshold
            assert response.total == 0


# =============================================================================
# Code Example Search Tests
# =============================================================================


class TestCodeExampleSearch:
    """Tests for POST /rag/code-examples endpoint."""

    @pytest.fixture
    def sample_code_chunk(self):
        """Create a sample code chunk."""
        chunk = MagicMock()
        chunk.id = uuid4()
        chunk.document_id = uuid4()
        chunk.chunk_index = 0
        chunk.chunk_type = MagicMock()
        chunk.chunk_type.value = "code"
        chunk.content = "```python\ndef authenticate(user):\n    pass\n```"
        chunk.context = "Document: Auth | Section: Functions"
        chunk.heading_path = ["Functions", "authenticate"]
        chunk.language = "python"
        chunk.embedding = [0.1] * 1536
        return chunk

    @pytest.mark.asyncio
    async def test_code_search(
        self,
        mock_embed_text,
        mock_content_session,
        mock_auth_context,
        sample_code_chunk,
        sample_document,
        sample_source,
    ):
        """Test code example search."""
        rows = [(sample_code_chunk, sample_document, sample_source.id, sample_source.name, 0.82)]

        with (
            patch("sibyl.api.routes.rag.get_content_read_session", mock_content_session),
            patch("sibyl.api.routes.rag.search_code_example_chunks", AsyncMock(return_value=rows)),
        ):
            from sibyl.api.routes.rag import search_code_examples
            from sibyl.api.schemas import CodeExampleRequest

            request = CodeExampleRequest(
                query="authentication function",
                match_count=5,
            )

            response = await search_code_examples(request, auth=mock_auth_context)

            assert response.query == "authentication function"
            assert len(response.examples) == 1
            assert response.examples[0].language == "python"

    @pytest.mark.asyncio
    async def test_code_search_with_language_filter(
        self,
        mock_embed_text,
        mock_session,
        mock_content_session,
        mock_auth_context,
        sample_code_chunk,
        sample_document,
        sample_source,
    ):
        """Test code search with language filter."""
        mock_result = MagicMock()
        mock_result.all.return_value = [
            (sample_code_chunk, sample_document, sample_source.id, sample_source.name, 0.82)
        ]
        mock_session.execute = AsyncMock(return_value=mock_result)

        with patch("sibyl.api.routes.rag.get_content_read_session", mock_content_session):
            from sibyl.api.routes.rag import search_code_examples
            from sibyl.api.schemas import CodeExampleRequest

            request = CodeExampleRequest(
                query="authentication",
                language="python",
                match_count=5,
            )

            response = await search_code_examples(request, auth=mock_auth_context)

            assert response.language_filter == "python"


# =============================================================================
# Page Retrieval Tests
# =============================================================================


class TestPageRetrieval:
    """Tests for page listing and full page retrieval."""

    @pytest.mark.asyncio
    async def test_list_source_pages(self, mock_auth_context, sample_document, sample_source):
        """Test listing pages for a source."""
        # Set source org ID to match auth context
        sample_source.organization_id = mock_auth_context.organization_id

        @asynccontextmanager
        async def mock_content_session():
            yield None

        with (
            patch("sibyl.api.routes.rag.get_content_read_session", mock_content_session),
            patch(
                "sibyl.api.routes.rag.get_org_crawl_source",
                AsyncMock(return_value=sample_source),
            ) as get_source,
            patch(
                "sibyl.api.routes.rag.list_source_documents_page",
                AsyncMock(return_value=([sample_document], 1)),
            ) as list_documents_page,
        ):
            from sibyl.api.routes.rag import list_source_pages

            response = await list_source_pages(
                source_id=str(sample_source.id),
                limit=50,
                auth=mock_auth_context,
            )

            assert response.source_id == str(sample_source.id)
            assert response.source_name == sample_source.name
            get_source.assert_awaited_once()
            list_documents_page.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_get_full_page(self, mock_auth_context, sample_document, sample_source):
        """Test getting full page content."""
        # Set source org ID to match auth context
        sample_source.organization_id = mock_auth_context.organization_id

        @asynccontextmanager
        async def mock_content_session():
            yield None

        with (
            patch("sibyl.api.routes.rag.get_content_read_session", mock_content_session),
            patch(
                "sibyl.api.routes.rag.get_crawled_document_for_org",
                AsyncMock(return_value=sample_document),
            ) as get_document,
            patch(
                "sibyl.api.routes.rag.get_org_crawl_source",
                AsyncMock(return_value=sample_source),
            ) as get_source,
        ):
            from sibyl.api.routes.rag import get_full_page

            response = await get_full_page(
                document_id=str(sample_document.id), auth=mock_auth_context
            )

            assert response.document_id == str(sample_document.id)
            assert response.title == sample_document.title
            assert response.content == sample_document.content
            assert response.has_code == sample_document.has_code
            get_document.assert_awaited_once()
            get_source.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_get_page_not_found(self, mock_auth_context):
        """Test 404 when page not found."""

        @asynccontextmanager
        async def mock_content_session():
            yield None

        with (
            patch("sibyl.api.routes.rag.get_content_read_session", mock_content_session),
            patch(
                "sibyl.api.routes.rag.get_crawled_document_for_org",
                AsyncMock(return_value=None),
            ),
        ):
            from fastapi import HTTPException

            from sibyl.api.routes.rag import get_full_page

            # Use a valid UUID format that doesn't exist
            with pytest.raises(HTTPException) as exc_info:
                await get_full_page(
                    document_id="00000000-0000-0000-0000-000000000000", auth=mock_auth_context
                )

            assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_get_page_invalid_uuid(self, mock_session, mock_auth_context):
        """Test 400 when document ID is not a valid UUID."""
        from fastapi import HTTPException

        from sibyl.api.routes.rag import get_full_page

        with pytest.raises(HTTPException) as exc_info:
            await get_full_page(document_id="not-a-valid-uuid", auth=mock_auth_context)

        assert exc_info.value.status_code == 400
        assert "Invalid document ID format" in exc_info.value.detail


class TestDocumentRelatedEntities:
    """Tests for document-related entity lookup."""

    @pytest.mark.asyncio
    async def test_get_document_related_entities_uses_entity_runtime_search(
        self,
        mock_session,
        mock_content_session,
        mock_auth_context,
        sample_document,
        sample_source,
    ):
        """Test document entity lookup through the legacy graph seam."""
        sample_source.organization_id = mock_auth_context.organization_id
        mock_session.get = AsyncMock(side_effect=[sample_document, sample_source])

        entity, blocked = (
            Entity(
                id=f"task-{project}",
                name="Ship auth docs",
                entity_type=EntityType.TASK,
                description="Tighten the docs pipeline",
                metadata={"project_id": project},
            )
            for project in ("proj-1", "proj-2")
        )
        runtime = MagicMock()
        runtime.entity_manager.search = AsyncMock(return_value=[(entity, 0.7), (blocked, 0.8)])

        with (
            patch("sibyl.api.routes.rag.get_content_read_session", mock_content_session),
            patch(
                "sibyl.api.routes.rag.get_crawled_document_for_org",
                AsyncMock(return_value=sample_document),
            ),
            patch(
                "sibyl.api.routes.entity_policy.list_accessible_project_graph_ids",
                AsyncMock(return_value={"proj-1"}),
            ),
            patch(
                "sibyl.api.routes.rag.get_entity_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
        ):
            from sibyl.api.routes.rag import get_document_related_entities

            response = await get_document_related_entities(
                document_id=str(sample_document.id),
                auth=mock_auth_context,
            )

        assert response.document_id == str(sample_document.id)
        assert response.total == 1
        assert response.entities[0].id == entity.id
        runtime.entity_manager.search.assert_awaited_once()
        asked = runtime.entity_manager.search.await_args.kwargs
        assert (asked["query"], asked["limit"]) == (sample_document.title, 15)
        assert asked["rows"].params["project_ids"] == ["proj-1"]


# =============================================================================
# Hybrid Search Tests
# =============================================================================


class TestHybridSearch:
    """Tests for hybrid (vector + full-text) search."""

    @pytest.mark.asyncio
    async def test_hybrid_search(
        self,
        mock_embed_text,
        mock_session,
        mock_content_session,
        mock_auth_context,
        sample_chunk,
        sample_document,
        sample_source,
    ):
        """Test hybrid search combining vector and full-text."""
        mock_result = MagicMock()
        mock_result.all.return_value = [
            (sample_chunk, sample_document, sample_source.name, sample_source.id, 0.85, 0.7)
        ]
        mock_session.execute = AsyncMock(return_value=mock_result)

        with patch("sibyl.api.routes.rag.get_content_read_session", mock_content_session):
            from sibyl.api.routes.rag import hybrid_search
            from sibyl.api.schemas import RAGSearchRequest

            request = RAGSearchRequest(
                query="authentication patterns best practices",
                match_count=10,
            )

            response = await hybrid_search(request, auth=mock_auth_context)

            assert response.query == "authentication patterns best practices"
            # Hybrid search always returns chunks
            assert response.return_mode == "chunks"


# =============================================================================
# Error Handling Tests
# =============================================================================


class TestErrorHandling:
    """Tests for error handling in RAG endpoints."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("endpoint", ["rag_search", "search_code_examples"])
    async def test_search_by_meaning_says_the_provider_is_down(
        self, mock_auth_context, refused_query_embedding, endpoint
    ):
        from fastapi import HTTPException

        from sibyl.api.routes import rag
        from sibyl.api.schemas import CodeExampleRequest, RAGSearchRequest

        request = (RAGSearchRequest if endpoint == "rag_search" else CodeExampleRequest)(
            query="rotate the key"
        )
        with pytest.raises(HTTPException) as refused:
            await getattr(rag, endpoint)(request, auth=mock_auth_context)

        assert refused.value.status_code == 503
        assert "openai" in refused.value.detail
        assert "secret-key-hint" not in refused.value.detail

    @pytest.mark.asyncio
    async def test_hybrid_search_answers_from_the_words_when_the_provider_is_down(
        self, mock_auth_context, refused_query_embedding, monkeypatch
    ):
        from sibyl.api.routes.rag import hybrid_search
        from sibyl.api.schemas import RAGSearchRequest
        from sibyl.persistence.surreal import content as content_store
        from sibyl_core.backends.surreal import SurrealContentClient, bootstrap_content_schema
        from sibyl_core.services import content_client

        client = SurrealContentClient(url="memory://", namespace="rag-provider-down")

        @asynccontextmanager
        async def session():
            yield client

        monkeypatch.setattr(content_store, "surreal_content_client", session)
        organization_id = str(mock_auth_context.organization_id)
        source_id, document_id = str(uuid4()), str(uuid4())
        scope = {"organization_id": organization_id, "source_id": source_id}
        records = {
            "crawl_sources": {
                "uuid": source_id,
                "organization_id": organization_id,
                "name": "Operations guide",
                "url": "https://docs.example.test",
            },
            "crawled_documents": {
                "uuid": document_id,
                **scope,
                "url": "https://docs.example.test/keys",
                "title": "Keys",
                "content": "body",
            },
            "document_chunks": {
                "uuid": str(uuid4()),
                **scope,
                "document_id": document_id,
                "content": "Rotate the signing key every quarter.",
                "chunk_type": "text",
            },
        }
        try:
            await bootstrap_content_schema(client, reset=True)
            for table, record in records.items():
                await content_client.select_many(
                    client, f"CREATE {table} CONTENT $record RETURN NONE;", record=record
                )
            response = await hybrid_search(
                RAGSearchRequest(query="signing key"), auth=mock_auth_context
            )
        finally:
            await client.close()

        assert [result.content for result in response.results] == [
            "Rotate the signing key every quarter."
        ]

    @pytest.mark.asyncio
    async def test_source_not_found(self, mock_session, mock_auth_context):
        """Test 404 when source not found."""

        @asynccontextmanager
        async def mock_content_session():
            yield None

        with (
            patch("sibyl.api.routes.rag.get_content_read_session", mock_content_session),
            patch(
                "sibyl.api.routes.rag.get_org_crawl_source",
                AsyncMock(return_value=None),
            ),
        ):
            from fastapi import HTTPException

            from sibyl.api.routes.rag import list_source_pages

            # Use a valid UUID format that doesn't exist
            with pytest.raises(HTTPException) as exc_info:
                await list_source_pages(
                    source_id="00000000-0000-0000-0000-000000000000", auth=mock_auth_context
                )

            assert exc_info.value.status_code == 404

    @pytest.mark.asyncio
    async def test_source_invalid_uuid(self, mock_session, mock_auth_context):
        """Test 400 when source ID is not a valid UUID."""
        from fastapi import HTTPException

        from sibyl.api.routes.rag import list_source_pages

        with pytest.raises(HTTPException) as exc_info:
            await list_source_pages(source_id="invalid-source-id", auth=mock_auth_context)

        assert exc_info.value.status_code == 400
        assert "Invalid source ID format" in exc_info.value.detail


# =============================================================================
# Schema Validation Tests
# =============================================================================


class TestSchemaValidation:
    """Tests for request/response schema validation."""

    def test_rag_search_request_validation(self):
        """Test RAGSearchRequest validation."""
        from pydantic import ValidationError

        from sibyl.api.schemas import RAGSearchRequest

        # Valid request
        req = RAGSearchRequest(query="test query")
        assert req.match_count == 10  # Default
        assert req.return_mode == "chunks"  # Default

        # Empty query should fail
        with pytest.raises(ValidationError):
            RAGSearchRequest(query="")

        # Invalid match_count
        with pytest.raises(ValidationError):
            RAGSearchRequest(query="test", match_count=0)

        # Invalid similarity threshold
        with pytest.raises(ValidationError):
            RAGSearchRequest(query="test", similarity_threshold=1.5)

    def test_code_example_request_validation(self):
        """Test CodeExampleRequest validation."""
        from pydantic import ValidationError

        from sibyl.api.schemas import CodeExampleRequest

        # Valid request
        req = CodeExampleRequest(query="auth function")
        assert req.match_count == 10
        assert req.language is None

        # Empty query should fail
        with pytest.raises(ValidationError):
            CodeExampleRequest(query="")

    def test_response_models(self):
        """Test response model structures."""
        from sibyl.api.schemas import (
            CodeExampleResult,
            RAGChunkResult,
            RAGPageResult,
        )

        # RAGChunkResult
        chunk_result = RAGChunkResult(
            chunk_id="chunk-1",
            document_id="doc-1",
            source_id="source-1",
            source_name="Test Source",
            url="https://example.com",
            title="Test Page",
            content="Test content",
            similarity=0.85,
            chunk_type="text",
            chunk_index=0,
        )
        assert chunk_result.chunk_id == "chunk-1"
        assert chunk_result.snippet is None

        # RAGPageResult
        page_result = RAGPageResult(
            document_id="doc-1",
            source_id="source-1",
            source_name="Test Source",
            url="https://example.com",
            title="Test Page",
            content="Full content",
            word_count=100,
            has_code=False,
            best_chunk_similarity=0.9,
        )
        assert page_result.word_count == 100

        # CodeExampleResult
        code_result = CodeExampleResult(
            chunk_id="chunk-1",
            document_id="doc-1",
            source_id="source-1",
            source_name="Test Source",
            url="https://example.com",
            title="API Reference",
            code="def test(): pass",
            similarity=0.8,
        )
        assert code_result.code == "def test(): pass"
