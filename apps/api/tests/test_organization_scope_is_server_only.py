"""Only the server says `organization`; every write a caller can make refuses it.

Any member reads a graph row stamped `organization`, so a caller who could name
that scope could publish to everybody. The entity routes, the bulk route, the
project default, sharing and promotion pin the same refusal beside their own
tests. Here are the raw capture, import, archive and synthesis writes, and the
MCP tools.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from sibyl.api.routes import archive_import_preview, ingestion, synthesis
from sibyl.api.routes.memory_raw import remember_raw
from sibyl.api.schemas import RawMemoryRememberRequest
from sibyl.api.schemas.ingestion import SourceImportStartRequest
from sibyl.api.schemas.synthesis import SynthesisDraftRequest
from sibyl.crawler.graph_integration import ExtractedEntity, GraphIntegrationService
from sibyl.crawler.pipeline import IngestionPipeline
from sibyl.jobs import source_imports
from sibyl.mcp_tools import context as mcp_context
from sibyl.mcp_tools.context import McpContext
from sibyl.mcp_tools.memory import _add_mcp_entity
from sibyl.mcp_tools.synthesis import _synthesis_mcp_draft
from sibyl_core.auth.memory_policy import MemoryPolicyContext
from tests.harness.auth import DEFAULT_ORG_ID, stub_auth_context

ORG = SimpleNamespace(id=DEFAULT_ORG_ID)
pytestmark = pytest.mark.usefixtures("silent_audit")


@pytest.fixture
def silent_audit():
    with patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()):
        yield


async def test_a_raw_capture_is_refused() -> None:
    remember = AsyncMock()
    with (
        patch("sibyl.api.routes.memory_raw.remember_raw_memory", remember),
        pytest.raises(HTTPException) as refused,
    ):
        await remember_raw(
            RawMemoryRememberRequest(raw_content="for all of you", memory_scope="organization"),
            org=ORG,
            ctx=stub_auth_context(),
        )

    assert (refused.value.status_code, refused.value.detail) == (403, "scope_not_enabled")
    remember.assert_not_awaited()


async def test_an_import_is_refused_when_it_is_started() -> None:
    start = AsyncMock()
    with (
        patch("sibyl.api.routes.ingestion.start_source_import", start),
        pytest.raises(HTTPException) as refused,
    ):
        await ingestion.start_source_import_route(
            SourceImportStartRequest(
                source_uri="imaps://mail.example.com/INBOX",
                adapter_name="imap",
                target_memory_scope="organization",
            ),
            org=ORG,
            ctx=stub_auth_context(),
        )

    assert (refused.value.status_code, refused.value.detail) == (403, "scope_not_enabled")
    start.assert_not_awaited()


@pytest.mark.parametrize(
    ("admitted", "reason"),
    [("organization", "scope_not_enabled"), ("private", "job_policy_context_stale")],
)
def test_a_queued_import_is_refused_again_by_its_worker(admitted: str, reason: str) -> None:
    """An adapter's own options can name a scope the route never saw."""
    authority = MemoryPolicyContext(
        actor_user_id="ada", organization_id=str(DEFAULT_ORG_ID), memory_space=admitted
    )

    with pytest.raises(ValueError, match=reason):
        source_imports._authorize_source_import(
            authority, manifest_target_scope="organization", manifest_target_scope_key=None
        )


def test_an_uploaded_archive_is_refused() -> None:
    with pytest.raises(HTTPException, match="archive_destination_unavailable"):
        archive_import_preview._scope_fields(
            {"memory_scope": "organization", "principal_id": "ada"},
            actor_id="ada",
            identity="row-1",
        )


async def test_a_synthesis_artifact_is_refused() -> None:
    remember = AsyncMock()
    with (
        patch("sibyl_core.services.synthesis.remember_synthesis_artifact", remember),
        pytest.raises(HTTPException) as refused,
    ):
        await synthesis.draft_synthesis_route(
            SynthesisDraftRequest(goal="Summarize it", remember=True, memory_scope="organization"),
            org=ORG,
            ctx=stub_auth_context(),
        )

    assert (refused.value.status_code, refused.value.detail) == (403, "scope_not_enabled")
    remember.assert_not_awaited()


@pytest.fixture
def mcp_caller(monkeypatch: pytest.MonkeyPatch) -> McpContext:
    ctx = McpContext(org_id=str(DEFAULT_ORG_ID), user_id="ada", scopes=["mcp"])
    monkeypatch.setattr(mcp_context, "require_context", AsyncMock(return_value=ctx))
    monkeypatch.setattr(mcp_context, "resolve_project_scope", AsyncMock(return_value=set()))
    return ctx


async def test_an_mcp_synthesis_is_refused(mcp_caller: McpContext) -> None:
    draft = AsyncMock()
    with (
        patch("sibyl_core.tools.core.synthesis_draft", draft),
        pytest.raises(ValueError, match="scope_not_enabled"),
    ):
        await _synthesis_mcp_draft(goal="Summarize it", remember=True, memory_scope="organization")

    draft.assert_not_awaited()


async def test_an_mcp_add_ignores_a_scope_in_its_metadata(mcp_caller: McpContext) -> None:
    add = AsyncMock(return_value={"success": True, "id": "episode_1"})
    with patch("sibyl_core.tools.core.add", add):
        await _add_mcp_entity(
            title="For all of you",
            content="A bag is not a declaration.",
            entity_type="episode",
            category=None,
            languages=None,
            tags=None,
            related_to=None,
            metadata={"memory_scope": "organization", "scope_key": "everyone"},
            project=None,
            priority=None,
            assignees=None,
            due_date=None,
            technologies=None,
            depends_on=None,
            repository_url=None,
        )

    stored = add.await_args.kwargs["metadata"]
    assert stored["memory_scope"] == "private"
    assert stored["principal_id"] == "ada"
    assert "scope_key" not in stored


async def test_the_crawler_keeps_its_pages_for_the_organization() -> None:
    created = AsyncMock(side_effect=lambda entity: entity.id)
    service = GraphIntegrationService(
        graph_client=SimpleNamespace(), organization_id=str(DEFAULT_ORG_ID)
    )
    service.entity_manager = SimpleNamespace(create_direct=created)
    pipeline = IngestionPipeline.__new__(IngestionPipeline)
    pipeline._entity_manager = service.entity_manager

    page = service._build_document_entity(
        uuid4(), document_title="Install", document_url="https://docs.example.com/install"
    )
    await service._create_entities_for_unlinked(
        [
            ExtractedEntity(
                name="uv",
                entity_type="tool",
                description="A package manager",
                confidence=0.9,
                source_chunk_id=uuid4(),
                source_url="https://docs.example.com/install",
            )
        ]
    )
    await pipeline._create_guidance_entity(
        SimpleNamespace(
            id=uuid4(),
            source_id=uuid4(),
            url="file:///srv/imports/team-rules.md",
            title="Team rules",
            content="Read this first.",
            word_count=3,
            headings=[],
        )
    )

    rows = [page, *(call.args[0] for call in created.await_args_list)]
    assert [row.metadata.get("memory_scope") for row in rows] == ["organization"] * 3
