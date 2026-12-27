from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from sibyl.api.routes.memory_promotion import (
    preview_memory_promotion,
    preview_reflection_promotion,
    promote_memory,
    promote_reflection_candidate,
)
from sibyl.api.routes.memory_raw import cite_memory, list_memory_audit, recall_raw, remember_raw
from sibyl.api.routes.memory_review import (
    auto_review_reflection_candidate,
    drain_reflection_review,
)
from sibyl.api.routes.memory_serialization import (
    audit_event_response,
    memory_source_inspect_response,
)
from sibyl.api.routes.memory_sharing import preview_memory_share_route, share_memory_route
from sibyl.api.routes.memory_sources import (
    apply_memory_correction_route,
    blame_memory_source,
    get_memory_source_import_status,
    inspect_memory_source,
    preview_memory_correction_route,
)
from sibyl.api.routes.memory_spaces import (
    add_memory_space_member_record,
    create_memory_space_record,
    get_memory_space_record,
    list_memory_space_records,
    preview_memory_space_member_access,
    update_memory_space_record,
)
from sibyl.api.schemas import (
    MemoryCitationRequest,
    MemoryCorrectionRequest,
    MemorySharePreviewRequest,
    MemoryShareRequest,
    MemorySpaceAccessPreviewRequest,
    MemorySpaceCreateRequest,
    MemorySpaceMemberCreateRequest,
    MemorySpaceUpdateRequest,
    RawMemoryRecallRequest,
    RawMemoryRememberRequest,
    ReflectionAutonomyRequest,
    ReflectionPromotionRequest,
    ReflectionReviewDrainRequest,
)
from sibyl.auth.api_key_common import api_key_memory_scope_key
from sibyl.jobs import source_imports
from sibyl.services.recall_limits import RecallConcurrencyLimitExceededError
from sibyl_core.auth import OrganizationRole, ProjectRole
from sibyl_core.auth.memory_policy import MemoryPolicyAction, MemoryPolicyDecision
from sibyl_core.memory_pipeline.retrieval import CandidateSourceResult
from sibyl_core.services.memory import (
    MemoryAccessPreview,
    MemoryCorrectionPreview,
    MemoryCorrectionResult,
    MemorySharePreview,
    MemoryShareResult,
    ReflectionPromotionPreview,
    ReflectionPromotionResult,
)
from sibyl_core.services.memory_source_validation import SourceReadAuthority
from sibyl_core.services.surreal_content import MemoryScope, RawMemory, RawMemoryRecallResult


def _org() -> MagicMock:
    org = MagicMock()
    org.id = uuid4()
    return org


def _ctx(
    *,
    user_id: str = "user-123",
    org_role: OrganizationRole = OrganizationRole.MEMBER,
    api_key_memory_scope_keys: set[str] | None = None,
) -> MagicMock:
    ctx = MagicMock()
    ctx.user_id = user_id
    ctx.organization_id = "org-1"
    ctx.org_role = org_role
    # Set explicitly: a bare MagicMock would hand production code an
    # auto-created attribute that is neither a grant set nor None.
    ctx.api_key_memory_scope_keys = api_key_memory_scope_keys
    return ctx


def _http_request() -> SimpleNamespace:
    return SimpleNamespace(
        client=SimpleNamespace(host="10.0.0.5"),
        headers={"user-agent": "SibylTest/1.0"},
    )


def _memory(**overrides: object) -> RawMemory:
    values = {
        "id": "memory-1",
        "organization_id": "org-1",
        "source_id": "cli:manual",
        "principal_id": "user-123",
        "memory_scope": MemoryScope.PRIVATE,
        "scope_key": None,
        "title": "Raw note",
        "raw_content": "Sibyl stores raw memory before reflection.",
        "tags": ["memory"],
        "metadata": {"domain": "sibyl"},
        "provenance": {"message_id": "msg-1"},
        "capture_surface": "cli",
        "captured_at": datetime(2026, 4, 27, 12, 0, 0, tzinfo=UTC),
        "created_at": datetime(2026, 4, 27, 12, 0, 0, tzinfo=UTC),
        "score": 0.5,
    }
    values.update(overrides)
    return RawMemory(**values)


def _space(**overrides: object) -> SimpleNamespace:
    values = {
        "id": uuid4(),
        "organization_id": uuid4(),
        "memory_scope": "private",
        "scope_key": "user-123",
        "name": "Private memory",
        "description": "Personal source truth",
        "state": "active",
        "disabled_reason": None,
        "metadata": {"source": "test"},
        "created_by_user_id": uuid4(),
        "created_at": datetime(2026, 5, 14, 12, 0, 0, tzinfo=UTC),
        "updated_at": datetime(2026, 5, 14, 12, 0, 0, tzinfo=UTC),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _space_member(**overrides: object) -> SimpleNamespace:
    values = {
        "id": uuid4(),
        "organization_id": uuid4(),
        "space_id": uuid4(),
        "principal_type": "user",
        "principal_id": "user-123",
        "role": "reader",
        "permissions": ["read"],
        "expires_at": None,
        "created_by_user_id": uuid4(),
        "created_at": datetime(2026, 5, 14, 12, 0, 0, tzinfo=UTC),
        "updated_at": datetime(2026, 5, 14, 12, 0, 0, tzinfo=UTC),
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.fixture(autouse=True)
def _clear_source_imports() -> Iterator[None]:
    source_imports.clear_source_import_runs()
    yield
    source_imports.clear_source_import_runs()


@pytest.mark.asyncio
async def test_memory_source_import_status_returns_source_safe_progress() -> None:
    org = _org()
    run = source_imports.SourceImportRun(
        import_id="source_import:test",
        organization_id=str(org.id),
        principal_id="user-123",
        source_uri="/private/mailbox.mbox",
        adapter_name="mbox",
        options={},
        policy_context={
            "actor_user_id": "user-123",
            "organization_id": str(org.id),
            "organization_role": "member",
            "memory_space": "private",
            "scope_key": None,
            "source_surface": "source_import",
        },
        batch_size=1,
        promotion_preview_approved=False,
        status=source_imports.SourceImportStatus.PAUSED,
        imported_count=1,
        skipped_count=2,
        dedupe_count=1,
    )
    with patch(
        "sibyl.jobs.source_imports._load_persisted_run",
        AsyncMock(return_value=run),
    ):
        response = await get_memory_source_import_status(run.import_id, org=org, ctx=_ctx())

    assert response.import_id == run.import_id
    assert response.status == "paused"
    assert response.progress.imported_count == 1
    assert response.progress.skipped_count == 2
    assert response.progress.dedupe_count == 1
    assert not hasattr(response, "source_uri")


@pytest.mark.asyncio
async def test_remember_raw_uses_current_org_and_principal() -> None:
    org = _org()
    http_request = _http_request()
    with (
        patch(
            "sibyl.api.routes.memory_raw.remember_raw_memory",
            AsyncMock(return_value=_memory(organization_id=str(org.id), source_id="source-1")),
        ) as remember,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
        patch(
            "sibyl.api.routes.memory_raw.publish_raw_capture_changed",
            AsyncMock(),
        ) as publish_changed,
    ):
        response = await remember_raw(
            RawMemoryRememberRequest(
                title="Raw note",
                raw_content="Sibyl stores raw memory before reflection.",
                source_id="source-1",
                tags=["memory"],
                provenance={"message_id": "msg-1"},
                capture_surface="cli",
            ),
            http_request=http_request,
            org=org,
            ctx=_ctx(),
        )

    remember.assert_awaited_once_with(
        organization_id=str(org.id),
        principal_id="user-123",
        source_id="source-1",
        raw_content="Sibyl stores raw memory before reflection.",
        title="Raw note",
        memory_scope="private",
        scope_key=None,
        tags=["memory"],
        metadata={},
        provenance={"message_id": "msg-1"},
        capture_surface="cli",
    )
    audit.assert_awaited_once_with(
        action="memory.remember",
        user_id="user-123",
        organization_id="org-1",
        request=http_request,
        memory_scope="private",
        scope_key=None,
        project_id=None,
        source_surface="cli",
        source_ids=["source-1"],
        derived_ids=["memory-1"],
        policy_allowed=True,
        policy_reason="same_scope_write_allowed",
        details={
            "agent_id": None,
            "capture_flags": {
                "basis": None,
                "pinned": None,
                "proposed_scope": None,
            },
            "diary": False,
            # No scope named and no project: private, and the audit says why.
            "scope_resolution": "default_scope_no_project",
            "tag_count": 1,
        },
    )
    assert response.id == "memory-1"
    assert response.source_id == "source-1"
    assert response.principal_id == "user-123"
    assert response.revision == 1
    assert response.mutation_receipt is not None
    assert response.mutation_receipt.applied is True
    assert response.mutation_receipt.revision == 1
    assert response.mutation_receipt.affected_records == ["raw_captures:memory-1"]
    assert response.policy_reason == "same_scope_write_allowed"
    publish_changed.assert_awaited_once_with(
        organization_id=str(org.id),
        raw_memory_ids=["memory-1"],
    )


@pytest.mark.asyncio
async def test_cite_memory_records_usage_and_audit() -> None:
    org = _org()
    ctx = _ctx()
    http_request = _http_request()
    record_citations = AsyncMock(
        return_value={
            "cited_count": 2,
            "coverage_complete": True,
            "stamped_count": 2,
        }
    )

    with (
        patch("sibyl.api.routes.memory_raw.verify_entity_project_access", AsyncMock()) as verify,
        patch(
            "sibyl_core.tools.usage_citation.record_cited_item_usages",
            record_citations,
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await cite_memory(
            MemoryCitationRequest(
                cited_ids=["decision-1", "raw_memory:raw-1"],
                project_id="project-123",
                source_surface="cli_cite",
                metadata={"command": "sibyl cite"},
            ),
            http_request=http_request,
            org=org,
            ctx=ctx,
        )

    verify.assert_awaited_once()
    record_citations.assert_awaited_once_with(
        ["decision-1", "raw_memory:raw-1"],
        organization_id=str(org.id),
        principal_id="user-123",
        project_id="project-123",
        source_surface="cli_cite",
        accessible_projects=set(),
        accessible_teams=ctx.accessible_teams,
        accessible_delegations=ctx.accessible_delegations,
        allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
        request_metadata={
            "metadata": {"command": "sibyl cite"},
            "route": "memory_cite",
        },
        misled=False,
    )
    audit.assert_awaited_once()
    assert response.usage["stamped_count"] == 2
    assert response.cited_ids == ["decision-1", "raw_memory:raw-1"]


@pytest.mark.asyncio
async def test_cite_memory_records_misleading_feedback_and_audit() -> None:
    org = _org()
    ctx = _ctx()
    http_request = _http_request()
    usage = {"signal_type": "misled", "stamped_count": 1}
    record_citations = AsyncMock(return_value=usage)

    with (
        patch(
            "sibyl_core.tools.usage_citation.record_cited_item_usages",
            record_citations,
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await cite_memory(
            MemoryCitationRequest(cited_ids=["decision-1"], misled=True),
            http_request=http_request,
            org=org,
            ctx=ctx,
        )

    record_citations.assert_awaited_once_with(
        ["decision-1"],
        organization_id=str(org.id),
        principal_id="user-123",
        project_id=None,
        source_surface="cli_cite",
        accessible_projects=set(),
        accessible_teams=ctx.accessible_teams,
        accessible_delegations=ctx.accessible_delegations,
        allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
        request_metadata={"metadata": {}, "route": "memory_cite"},
        misled=True,
    )
    audit.assert_awaited_once_with(
        action="memory.misled",
        user_id="user-123",
        organization_id="org-1",
        request=http_request,
        memory_scope=None,
        scope_key=None,
        project_id=None,
        source_surface="cli_cite",
        source_ids=["decision-1"],
        derived_ids=None,
        policy_allowed=True,
        policy_reason="misled_recorded",
        details={"usage": usage, "metadata": {}, "misled": True},
    )
    assert response.usage["signal_type"] == "misled"


@pytest.mark.asyncio
async def test_remember_raw_audits_project_filter_denial() -> None:
    org = _org()
    ctx = _ctx()
    http_request = _http_request()
    denial = HTTPException(status_code=403, detail="project_access_denied")
    with (
        patch(
            "sibyl.api.routes.memory_auth.verify_entity_project_access",
            AsyncMock(side_effect=denial),
        ) as verify,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
        patch("sibyl.api.routes.memory_raw.remember_raw_memory", AsyncMock()) as remember,
        pytest.raises(HTTPException) as exc,
    ):
        await remember_raw(
            RawMemoryRememberRequest(
                title="Project note",
                raw_content="Should not write without project access.",
                project_id="project_123",
            ),
            http_request=http_request,
            org=org,
            ctx=ctx,
        )

    assert exc.value.status_code == 403
    assert exc.value.detail == "project_access_denied"
    verify.assert_awaited_once_with(
        None,
        ctx,
        "project_123",
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
    )
    audit.assert_awaited_once_with(
        action="memory.policy_deny",
        user_id="user-123",
        organization_id="org-1",
        request=http_request,
        memory_scope="private",
        scope_key=None,
        project_id="project_123",
        source_surface="raw_remember",
        source_ids=None,
        derived_ids=None,
        policy_allowed=False,
        policy_reason="project_access_denied",
        details={
            "policy_action": "write",
            "required_project_role": "project_contributor",
        },
    )
    remember.assert_not_awaited()


@pytest.mark.asyncio
async def test_remember_raw_diary_sets_agent_metadata_and_surface() -> None:
    org = _org()
    ctx = _ctx()
    with (
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()) as verify,
        patch(
            "sibyl.api.routes.memory_raw.remember_raw_memory",
            AsyncMock(
                return_value=_memory(
                    organization_id=str(org.id),
                    source_id="agent_diary:manual",
                    capture_surface="agent_diary",
                    metadata={
                        "agent_id": "nova",
                        "memory_kind": "agent_diary",
                        "project_id": "project_123",
                    },
                )
            ),
        ) as remember,
    ):
        response = await remember_raw(
            RawMemoryRememberRequest(
                title="Nova diary",
                raw_content="Keep track of private implementation state.",
                diary=True,
                agent_id="nova",
                project_id="project_123",
            ),
            org=org,
            ctx=ctx,
        )

    verify.assert_awaited_once_with(
        None,
        ctx,
        "project_123",
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
    )
    remember.assert_awaited_once_with(
        organization_id=str(org.id),
        principal_id="user-123",
        source_id="agent_diary:manual",
        raw_content="Keep track of private implementation state.",
        title="Nova diary",
        memory_scope="private",
        scope_key=None,
        tags=[],
        metadata={
            "agent_id": "nova",
            "memory_kind": "agent_diary",
            "project_id": "project_123",
        },
        provenance={},
        capture_surface="agent_diary",
    )
    assert response.metadata["agent_id"] == "nova"
    assert response.capture_surface == "agent_diary"
    assert response.policy_reason == "same_scope_write_allowed"


@pytest.mark.asyncio
async def test_remember_raw_diary_requires_agent_id() -> None:
    with (
        patch("sibyl.api.routes.memory_raw.remember_raw_memory", AsyncMock()) as remember,
        pytest.raises(HTTPException) as exc,
    ):
        await remember_raw(
            RawMemoryRememberRequest(raw_content="private state", diary=True),
            org=_org(),
            ctx=_ctx(),
        )

    assert exc.value.status_code == 400
    remember.assert_not_awaited()


@pytest.mark.asyncio
async def test_remember_raw_diary_requires_private_scope() -> None:
    with (
        patch("sibyl.api.routes.memory_raw.remember_raw_memory", AsyncMock()) as remember,
        pytest.raises(HTTPException) as exc,
    ):
        await remember_raw(
            RawMemoryRememberRequest(
                raw_content="private state",
                diary=True,
                agent_id="nova",
                memory_scope="project",
                scope_key="project_123",
            ),
            org=_org(),
            ctx=_ctx(),
        )

    assert exc.value.status_code == 400
    remember.assert_not_awaited()


@pytest.mark.asyncio
async def test_remember_raw_defaults_source_id_from_surface() -> None:
    org = _org()
    with patch(
        "sibyl.api.routes.memory_raw.remember_raw_memory",
        AsyncMock(return_value=_memory(source_id="api:manual")),
    ) as remember:
        await remember_raw(
            RawMemoryRememberRequest(raw_content="small note"),
            org=org,
            ctx=_ctx(),
        )

    assert remember.await_args.kwargs["source_id"] == "api:manual"


@pytest.mark.asyncio
async def test_remember_raw_uses_shared_policy_for_project_scope_write() -> None:
    org = _org()
    ctx = _ctx()
    with (
        patch(
            "sibyl.api.routes.memory_auth.verify_entity_project_access",
            AsyncMock(),
        ) as verify_access,
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_123"}),
        ) as accessible_projects,
        patch("sibyl.api.routes.memory_auth.log") as route_log,
        patch(
            "sibyl.api.routes.memory_raw.remember_raw_memory",
            AsyncMock(return_value=_memory(organization_id=str(org.id), scope_key="project_123")),
        ),
    ):
        response = await remember_raw(
            RawMemoryRememberRequest(
                raw_content="project note",
                memory_scope="project",
                scope_key="project_123",
            ),
            org=org,
            ctx=ctx,
        )

    verify_access.assert_awaited_once_with(
        None,
        ctx,
        "project_123",
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
    )
    accessible_projects.assert_awaited_once_with(ctx)
    route_log.info.assert_any_call(
        "memory_policy_decision",
        action="write",
        allowed=True,
        memory_scope="project",
        organization_id="org-1",
        policy_reason="same_scope_write_allowed",
        principal_id="user-123",
        scope_key="project_123",
        surface="raw_remember",
    )
    assert response.policy_reason == "same_scope_write_allowed"


@pytest.mark.asyncio
async def test_remember_raw_denies_disallowed_api_key_memory_space() -> None:
    ctx = _ctx()
    ctx.api_key_memory_scope_keys = [api_key_memory_scope_key("project", "project_allowed")]
    with (
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_123"}),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
        patch("sibyl.api.routes.memory_raw.remember_raw_memory", AsyncMock()) as remember,
        pytest.raises(HTTPException) as exc,
    ):
        await remember_raw(
            RawMemoryRememberRequest(
                raw_content="project note",
                memory_scope="project",
                scope_key="project_123",
            ),
            org=_org(),
            ctx=ctx,
        )

    assert exc.value.status_code == 403
    assert exc.value.detail == (
        'api_key_memory_space_denied: this API key writes only to project "project_allowed"'
    )
    remember.assert_not_awaited()
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["policy_reason"] == "api_key_memory_space_denied"


@pytest.mark.asyncio
async def test_remember_raw_denies_project_scope_without_policy_membership() -> None:
    http_request = _http_request()
    with (
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_other"}),
        ),
        patch("sibyl.api.routes.memory_auth.log") as route_log,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
        patch("sibyl.api.routes.memory_raw.remember_raw_memory", AsyncMock()) as remember,
        pytest.raises(HTTPException) as exc,
    ):
        await remember_raw(
            RawMemoryRememberRequest(
                raw_content="project note",
                memory_scope="project",
                scope_key="project_123",
            ),
            http_request=http_request,
            org=_org(),
            ctx=_ctx(),
        )

    assert exc.value.status_code == 403
    assert exc.value.detail == "unverified_membership"
    audit.assert_awaited_once_with(
        action="memory.policy_deny",
        user_id="user-123",
        organization_id="org-1",
        request=http_request,
        memory_scope="project",
        scope_key="project_123",
        project_id=None,
        source_surface="raw_remember",
        source_ids=None,
        derived_ids=None,
        policy_allowed=False,
        policy_reason="unverified_membership",
        details={"policy_action": "write"},
    )
    route_log.info.assert_any_call(
        "memory_policy_decision",
        action="write",
        allowed=False,
        memory_scope="project",
        organization_id="org-1",
        policy_reason="unverified_membership",
        principal_id="user-123",
        scope_key="project_123",
        surface="raw_remember",
    )
    remember.assert_not_awaited()


@pytest.mark.asyncio
async def test_remember_raw_denies_project_scope_without_contributor_role() -> None:
    with (
        patch(
            "sibyl.api.routes.memory_auth.verify_entity_project_access",
            AsyncMock(side_effect=HTTPException(status_code=403, detail="project_access_denied")),
        ),
        patch("sibyl.api.routes.memory_raw.remember_raw_memory", AsyncMock()) as remember,
        pytest.raises(HTTPException) as exc,
    ):
        await remember_raw(
            RawMemoryRememberRequest(
                raw_content="project note",
                memory_scope="project",
                scope_key="project_123",
            ),
            org=_org(),
            ctx=_ctx(),
        )

    assert exc.value.status_code == 403
    assert exc.value.detail == "project_access_denied"
    remember.assert_not_awaited()


@pytest.mark.asyncio
async def test_recall_raw_returns_scoped_memories(correction_memberships) -> None:
    org = _org()
    http_request = _http_request()
    with (
        patch(
            "sibyl.api.routes.memory_raw.recall_raw_memory",
            AsyncMock(
                return_value=[
                    _memory(
                        organization_id=str(org.id),
                        snippet="Sibyl stores <mark>raw memory</mark> before reflection.",
                    )
                ]
            ),
        ) as recall,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await recall_raw(
            RawMemoryRecallRequest(query="raw memory", limit=5),
            http_request=http_request,
            org=org,
            ctx=_ctx(),
        )

    recall.assert_awaited_once_with(
        organization_id=str(org.id),
        principal_id="user-123",
        source_authority=SourceReadAuthority("user-123"),
        query="raw memory",
        memory_scope="private",
        scope_key=None,
        agent_id=None,
        project_id=None,
        limit=5,
    )
    audit.assert_awaited_once_with(
        action="memory.recall",
        user_id="user-123",
        organization_id="org-1",
        request=http_request,
        memory_scope="private",
        scope_key=None,
        project_id=None,
        source_surface="raw_recall",
        source_ids=["cli:manual"],
        derived_ids=["memory-1"],
        policy_allowed=True,
        policy_reason="private_principal_bound",
        details={"agent_id": None, "diary": False, "limit": 5, "result_count": 1},
    )
    assert response.query == "raw memory"
    assert response.limit == 5
    assert response.policy_reason == "private_principal_bound"
    assert [memory.id for memory in response.memories] == ["memory-1"]
    assert response.memories[0].snippet == "Sibyl stores <mark>raw memory</mark> before reflection."
    assert response.memories[0].policy_reason == "private_principal_bound"


@pytest.mark.asyncio
async def test_recall_raw_response_reports_degraded_sources(correction_memberships) -> None:
    org = _org()
    raw_memory = _memory(
        organization_id=str(org.id),
        snippet="Sibyl stores <mark>raw memory</mark> before reflection.",
    )
    recall_result = RawMemoryRecallResult(
        memories=(raw_memory,),
        sources=(
            CandidateSourceResult.failed("raw_fulltext", "RuntimeError"),
            CandidateSourceResult.success("raw_lexical", [raw_memory]),
        ),
    )
    with (
        patch(
            "sibyl.api.routes.memory_raw.recall_raw_memory",
            AsyncMock(return_value=recall_result),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
    ):
        response = await recall_raw(
            RawMemoryRecallRequest(query="raw memory", limit=5),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(),
        )

    assert [memory.id for memory in response.memories] == ["memory-1"]
    assert response.source_degraded is True
    assert response.source_failure_count == 1
    assert response.source_failures == [{"source": "raw_fulltext", "error_type": "RuntimeError"}]


@pytest.mark.asyncio
async def test_recall_raw_forwards_import_metadata_filters(correction_memberships) -> None:
    org = _org()
    http_request = _http_request()
    occurred_after = datetime(2014, 1, 1, tzinfo=UTC)
    occurred_before = datetime(2014, 12, 31, 23, 59, 59, tzinfo=UTC)
    as_of = datetime(2014, 7, 1, tzinfo=UTC)
    with (
        patch(
            "sibyl.api.routes.memory_raw.recall_raw_memory", AsyncMock(return_value=[])
        ) as recall,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        await recall_raw(
            RawMemoryRecallRequest(
                query="surrealdb",
                participants=["nova@example.com"],
                labels=["email"],
                thread_id="thread-1",
                occurred_after=occurred_after,
                occurred_before=occurred_before,
                as_of=as_of,
                limit=5,
            ),
            http_request=http_request,
            org=org,
            ctx=_ctx(),
        )

    recall.assert_awaited_once_with(
        organization_id=str(org.id),
        principal_id="user-123",
        source_authority=SourceReadAuthority("user-123"),
        query="surrealdb",
        memory_scope="private",
        scope_key=None,
        agent_id=None,
        project_id=None,
        limit=5,
        participants=["nova@example.com"],
        labels=["email"],
        thread_id="thread-1",
        occurred_after=occurred_after,
        occurred_before=occurred_before,
        as_of=as_of,
    )
    audit_details = audit.await_args.kwargs["details"]
    assert audit_details["participants"] == ["nova@example.com"]
    assert audit_details["labels"] == ["email"]
    assert audit_details["thread_id"] == "thread-1"
    assert audit_details["as_of"] == as_of.isoformat()


@pytest.mark.asyncio
async def test_recall_raw_rate_limits_concurrent_member_recall() -> None:
    with (
        patch(
            "sibyl.api.routes.memory_raw.recall_concurrency_slot",
            side_effect=RecallConcurrencyLimitExceededError(
                user_id="user-123",
                max_concurrent=3,
            ),
        ),
        patch("sibyl.api.routes.memory_raw.recall_raw_memory", AsyncMock()) as recall,
        pytest.raises(HTTPException) as exc,
    ):
        await recall_raw(
            RawMemoryRecallRequest(query="raw memory", limit=5),
            org=_org(),
            ctx=_ctx(),
        )

    assert exc.value.status_code == 429
    assert exc.value.detail == {
        "error": "recall_concurrency_limit_exceeded",
        "max_concurrent": 3,
    }
    recall.assert_not_awaited()


@pytest.mark.asyncio
async def test_recall_raw_diary_filters_agent_and_project(correction_memberships) -> None:
    org = _org()
    ctx = _ctx()
    with (
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()) as verify,
        patch(
            "sibyl.api.routes.memory_raw.recall_raw_memory", AsyncMock(return_value=[])
        ) as recall,
    ):
        response = await recall_raw(
            RawMemoryRecallRequest(
                query="implementation state",
                diary=True,
                agent_id="nova",
                project_id="project_123",
            ),
            org=org,
            ctx=ctx,
        )

    verify.assert_awaited_once_with(
        None,
        ctx,
        "project_123",
        required_role=ProjectRole.VIEWER,
        require_existing_project=True,
    )
    recall.assert_awaited_once_with(
        organization_id=str(org.id),
        principal_id="user-123",
        source_authority=SourceReadAuthority("user-123"),
        query="implementation state",
        memory_scope="private",
        scope_key=None,
        agent_id="nova",
        project_id="project_123",
        limit=10,
    )
    assert response.policy_reason == "agent_diary_private_read_allowed"


@pytest.mark.asyncio
async def test_recall_raw_diary_requires_agent_id() -> None:
    with (
        patch("sibyl.api.routes.memory_raw.recall_raw_memory", AsyncMock()) as recall,
        pytest.raises(HTTPException) as exc,
    ):
        await recall_raw(
            RawMemoryRecallRequest(query="implementation state", diary=True),
            org=_org(),
            ctx=_ctx(),
        )

    assert exc.value.status_code == 400
    recall.assert_not_awaited()


@pytest.mark.asyncio
async def test_recall_raw_diary_requires_private_scope() -> None:
    with (
        patch("sibyl.api.routes.memory_raw.recall_raw_memory", AsyncMock()) as recall,
        pytest.raises(HTTPException) as exc,
    ):
        await recall_raw(
            RawMemoryRecallRequest(
                query="implementation state",
                diary=True,
                agent_id="nova",
                memory_scope="project",
                scope_key="project_123",
            ),
            org=_org(),
            ctx=_ctx(),
        )

    assert exc.value.status_code == 400
    recall.assert_not_awaited()


@pytest.mark.asyncio
async def test_recall_raw_uses_shared_policy_for_project_scope_read(correction_memberships) -> None:
    org = _org()
    ctx = _ctx()
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_123"}),
        ) as accessible_projects,
        patch("sibyl.api.routes.memory_raw.recall_raw_memory", AsyncMock(return_value=[])),
    ):
        response = await recall_raw(
            RawMemoryRecallRequest(
                query="project memory",
                memory_scope="project",
                scope_key="project_123",
            ),
            org=org,
            ctx=ctx,
        )

    accessible_projects.assert_awaited_once_with(ctx)
    assert response.policy_reason == "project_access_verified"


@pytest.mark.asyncio
async def test_recall_raw_allows_matching_api_key_memory_space() -> None:
    org = _org()
    ctx = _ctx()
    ctx.api_key_memory_scope_keys = [api_key_memory_scope_key("project", "project_123")]
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_123"}),
        ),
        patch(
            "sibyl.api.routes.memory_raw.recall_raw_memory", AsyncMock(return_value=[])
        ) as recall,
    ):
        response = await recall_raw(
            RawMemoryRecallRequest(
                query="project memory",
                memory_scope="project",
                scope_key="project_123",
            ),
            org=org,
            ctx=ctx,
        )

    recall.assert_awaited_once()
    assert response.policy_reason == "project_access_verified"


@pytest.mark.asyncio
async def test_recall_raw_denies_unverified_team_scope() -> None:
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_team_scope_keys",
            AsyncMock(return_value={"team_other"}),
        ) as accessible_teams,
        patch("sibyl.api.routes.memory_raw.recall_raw_memory", AsyncMock()) as recall,
        pytest.raises(HTTPException) as exc,
    ):
        await recall_raw(
            RawMemoryRecallRequest(query="team memory", memory_scope="team", scope_key="team_123"),
            org=_org(),
            ctx=_ctx(),
        )

    accessible_teams.assert_awaited_once()
    assert exc.value.status_code == 403
    assert exc.value.detail == "unverified_membership"
    recall.assert_not_awaited()


@pytest.mark.asyncio
async def test_recall_raw_uses_shared_policy_for_team_scope_read(correction_memberships) -> None:
    org = _org()
    ctx = _ctx()
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_team_scope_keys",
            AsyncMock(return_value={"team_123"}),
        ) as accessible_teams,
        patch("sibyl.api.routes.memory_raw.recall_raw_memory", AsyncMock(return_value=[])),
    ):
        response = await recall_raw(
            RawMemoryRecallRequest(
                query="team memory",
                memory_scope="team",
                scope_key="team_123",
            ),
            org=org,
            ctx=ctx,
        )

    accessible_teams.assert_awaited_once_with(ctx)
    assert response.policy_reason == "team_access_verified"


@pytest.mark.asyncio
async def test_recall_raw_maps_scope_errors_to_400() -> None:
    with (
        patch("sibyl.api.routes.memory_raw.recall_raw_memory", AsyncMock()) as recall,
        pytest.raises(HTTPException) as exc,
    ):
        await recall_raw(
            RawMemoryRecallRequest(query="raw memory", memory_scope="project", limit=5),
            org=_org(),
            ctx=_ctx(),
        )

    assert exc.value.status_code == 400
    assert exc.value.detail == "missing_scope_key"
    recall.assert_not_awaited()


@pytest.mark.asyncio
async def test_list_memory_space_records_returns_disabled_reason() -> None:
    org = _org()
    space = _space(
        organization_id=org.id,
        memory_scope="team",
        state="disabled",
        disabled_reason="scope_not_enabled",
    )

    with patch(
        "sibyl.api.routes.memory_spaces.list_memory_spaces",
        AsyncMock(return_value=[space]),
    ) as list_spaces:
        response = await list_memory_space_records(org=org)

    list_spaces.assert_awaited_once_with(organization_id=org.id)
    assert len(response.spaces) == 1
    assert response.spaces[0].memory_scope == "team"
    assert response.spaces[0].state == "disabled"
    assert response.spaces[0].disabled_reason == "scope_not_enabled"
    assert response.spaces[0].members == []


@pytest.mark.asyncio
async def test_create_memory_space_record_uses_authenticated_actor() -> None:
    org = _org()
    actor_id = uuid4()
    space = _space(
        organization_id=org.id,
        created_by_user_id=actor_id,
        memory_scope="project",
        scope_key="project_alpha",
        name="Project memory",
    )

    with patch(
        "sibyl.api.routes.memory_spaces.create_memory_space",
        AsyncMock(return_value=space),
    ) as create_space:
        response = await create_memory_space_record(
            MemorySpaceCreateRequest(
                memory_scope="project",
                scope_key="project_alpha",
                name="Project memory",
                metadata={"kind": "roadmap"},
            ),
            org=org,
            ctx=_ctx(user_id=str(actor_id), org_role=OrganizationRole.OWNER),
        )

    create_space.assert_awaited_once_with(
        organization_id=org.id,
        created_by_user_id=actor_id,
        memory_scope="project",
        scope_key="project_alpha",
        name="Project memory",
        description=None,
        metadata={"kind": "roadmap"},
    )
    assert response.id == str(space.id)
    assert response.created_by_user_id == str(actor_id)


@pytest.mark.asyncio
async def test_get_memory_space_record_includes_memberships() -> None:
    org = _org()
    space_id = uuid4()
    space = _space(organization_id=org.id, id=space_id)
    member = _space_member(
        organization_id=org.id,
        space_id=space_id,
        principal_type="agent",
        principal_id="agent:nova",
        role="reader",
    )

    with (
        patch(
            "sibyl.api.routes.memory_spaces.get_memory_space",
            AsyncMock(return_value=space),
        ) as get_space,
        patch(
            "sibyl.api.routes.memory_spaces.list_memory_space_members",
            AsyncMock(return_value=[member]),
        ) as list_members,
    ):
        response = await get_memory_space_record(space_id, org=org)

    get_space.assert_awaited_once_with(organization_id=org.id, space_id=space_id)
    list_members.assert_awaited_once_with(organization_id=org.id, space_id=space_id)
    assert response.id == str(space_id)
    assert response.members[0].principal_type == "agent"
    assert response.members[0].principal_id == "agent:nova"


@pytest.mark.asyncio
async def test_update_memory_space_record_returns_memberships() -> None:
    org = _org()
    space_id = uuid4()
    space = _space(organization_id=org.id, id=space_id, name="Renamed memory")
    member = _space_member(organization_id=org.id, space_id=space_id)

    with (
        patch(
            "sibyl.api.routes.memory_spaces.update_memory_space",
            AsyncMock(return_value=space),
        ) as update_space,
        patch(
            "sibyl.api.routes.memory_spaces.list_memory_space_members",
            AsyncMock(return_value=[member]),
        ) as list_members,
    ):
        response = await update_memory_space_record(
            space_id,
            MemorySpaceUpdateRequest(name="Renamed memory", metadata={"fresh": True}),
            org=org,
        )

    update_space.assert_awaited_once_with(
        organization_id=org.id,
        space_id=space_id,
        name="Renamed memory",
        description=None,
        state=None,
        metadata={"fresh": True},
    )
    list_members.assert_awaited_once_with(organization_id=org.id, space_id=space_id)
    assert response.name == "Renamed memory"
    assert response.members[0].principal_id == "user-123"


@pytest.mark.asyncio
async def test_add_memory_space_member_record_returns_grant() -> None:
    org = _org()
    actor_id = uuid4()
    space_id = uuid4()
    member = _space_member(
        organization_id=org.id,
        space_id=space_id,
        principal_type="agent",
        principal_id="agent:nova",
        created_by_user_id=actor_id,
    )

    with patch(
        "sibyl.api.routes.memory_spaces.add_memory_space_member",
        AsyncMock(return_value=member),
    ) as add_member:
        response = await add_memory_space_member_record(
            space_id,
            MemorySpaceMemberCreateRequest(
                principal_type="agent",
                principal_id="agent:nova",
                permissions=["read"],
            ),
            org=org,
            ctx=_ctx(user_id=str(actor_id), org_role=OrganizationRole.OWNER),
        )

    add_member.assert_awaited_once_with(
        organization_id=org.id,
        space_id=space_id,
        created_by_user_id=actor_id,
        principal_type="agent",
        principal_id="agent:nova",
        role="reader",
        permissions=["read"],
        expires_at=None,
    )
    assert response.principal_type == "agent"
    assert response.principal_id == "agent:nova"


@pytest.mark.asyncio
async def test_preview_memory_space_member_access_audits_agent_visibility() -> None:
    org = _org()
    actor_id = uuid4()
    space_id = uuid4()
    space = _space(
        organization_id=org.id,
        id=space_id,
        memory_scope="project",
        scope_key="project_alpha",
    )
    result = MemoryAccessPreview(
        allowed=True,
        reason="access_preview_allowed",
        target_principal_type="agent",
        target_principal_id="agent:nova",
        memory_space_ids=[str(space_id)],
        visible_source_ids=["raw-1"],
        denied_source_ids=[],
        missing_source_ids=[],
        redacted_count=0,
        hidden_but_relevant_count=0,
        metadata={"policy_reasons": ["project_access_verified"]},
    )

    with (
        patch(
            "sibyl.api.routes.memory_spaces.get_memory_space",
            AsyncMock(return_value=space),
        ) as get_space,
        patch(
            "sibyl.api.routes.memory_spaces.preview_memory_access",
            AsyncMock(return_value=result),
        ) as preview_access,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await preview_memory_space_member_access(
            space_id,
            MemorySpaceAccessPreviewRequest(
                target_principal_type="agent",
                target_principal_id="agent:nova",
                limit=25,
            ),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(user_id=str(actor_id), org_role=OrganizationRole.OWNER),
        )

    get_space.assert_awaited_once_with(organization_id=org.id, space_id=space_id)
    preview_access.assert_awaited_once_with(
        organization_id=str(org.id),
        actor_user_id=str(actor_id),
        target_principal_type="agent",
        target_principal_id="agent:nova",
        memory_spaces=[space],
        limit=25,
    )
    audit.assert_awaited_once()
    assert response.allowed is True
    assert response.visible_source_ids == ["raw-1"]
    assert response.memory_space_ids == [str(space_id)]
    assert response.policy_reasons == ["project_access_verified"]


@pytest.mark.asyncio
async def test_list_memory_audit_returns_inspectable_events() -> None:
    org = _org()
    created_at = datetime(2026, 5, 13, 12, 0, 0, tzinfo=UTC)
    with patch(
        "sibyl.api.routes.memory_raw.list_memory_audit_events",
        AsyncMock(
            return_value=[
                {
                    "uuid": "audit-1",
                    "organization_id": str(org.id),
                    "user_id": "user-123",
                    "action": "memory.remember",
                    "details": {
                        "memory_scope": "project",
                        "scope_key": "project_123",
                        "project_id": "project_123",
                        "source_surface": "cli",
                        "source_ids": ["source-1"],
                        "source_ids_truncated": 2,
                        "derived_ids": ["memory-1"],
                        "policy_allowed": True,
                        "policy_reason": "same_scope_write_allowed",
                        "details": {"tag_count": 1},
                    },
                    "created_at": created_at,
                }
            ]
        ),
    ) as list_events:
        response = await list_memory_audit(
            org=org,
            action="memory.remember",
            actor_user_id="user-123",
            source_id="source-1",
            derived_id=None,
            memory_scope="project",
            project_id="project_123",
            policy_allowed=True,
            limit=25,
        )

    list_events.assert_awaited_once_with(
        organization_id=org.id,
        user_id="user-123",
        action="memory.remember",
        source_id="source-1",
        derived_id=None,
        memory_scope="project",
        project_id="project_123",
        policy_allowed=True,
        limit=25,
    )
    assert response.limit == 25
    event = response.events[0]
    assert event.id == "audit-1"
    assert event.organization_id == str(org.id)
    assert event.user_id == "user-123"
    assert event.action == "memory.remember"
    assert event.memory_scope == "project"
    assert event.scope_key == "project_123"
    assert event.source_ids == ["source-1"]
    assert event.source_ids_truncated == 2
    assert event.derived_ids == ["memory-1"]
    assert event.policy_allowed is True
    assert event.policy_reason == "same_scope_write_allowed"
    assert event.details == {"tag_count": 1}
    assert event.created_at == created_at


@pytest.mark.asyncio
async def test_list_memory_audit_rejects_non_memory_action() -> None:
    with pytest.raises(HTTPException) as exc:
        await list_memory_audit(
            org=_org(),
            action="auth.login",
            actor_user_id=None,
            source_id=None,
            derived_id=None,
            memory_scope=None,
            project_id=None,
            policy_allowed=None,
            limit=25,
        )

    assert exc.value.status_code == 400
    assert exc.value.detail == "invalid_memory_audit_action"


@pytest.mark.asyncio
async def test_inspect_memory_source_returns_metadata_and_visible_content() -> None:
    org = _org()
    remember_created_at = datetime(2026, 5, 13, 12, 0, 0, tzinfo=UTC)
    promote_created_at = datetime(2026, 5, 13, 12, 1, 0, tzinfo=UTC)
    memory = _memory(
        id="memory-1",
        organization_id=str(org.id),
        source_id="source-1",
        entity_type="procedure",
        review_state="promoted",
        project_id="project_123",
        metadata={
            "domain": "sibyl",
            "correction_history": [{"action": "mark_stale", "reason": "outdated"}],
            "promoted_entity_id": "entity-1",
            "promoted_at": "2026-05-13T12:02:00+00:00",
            "transform_version": "native-v1",
            "memory_lifecycle": {
                "state": "promoted",
                "source_id": "memory-1",
                "action": "promote",
                "reason": "accepted",
                "derived_ids": ["entity-1"],
            },
            "reflection_findings": [
                {
                    "kind": "promotion",
                    "target_source_id": "memory-1",
                    "reason": "accepted",
                    "related_source_ids": ["entity-1"],
                }
            ],
            "claim_records": [
                {
                    "content": "Sibyl stores raw memory before reflection.",
                    "confidence": 0.91,
                    "source_ids": ["memory-1"],
                }
            ],
        },
    )
    remember_event = {
        "uuid": "audit-1",
        "organization_id": str(org.id),
        "user_id": "user-123",
        "action": "memory.remember",
        "details": {
            "memory_scope": "private",
            "source_ids": ["source-1"],
            "derived_ids": ["memory-1"],
            "policy_allowed": True,
            "policy_reason": "private_principal_bound",
        },
        "created_at": remember_created_at,
    }
    promote_event = {
        "uuid": "audit-2",
        "organization_id": str(org.id),
        "user_id": "user-123",
        "action": "memory.reflect.promote",
        "details": {
            "memory_scope": "project",
            "source_ids": ["memory-1"],
            "derived_ids": ["entity-1"],
            "policy_allowed": True,
            "policy_reason": "promotion_allowed",
        },
        "created_at": promote_created_at,
    }

    async def list_events(**kwargs: object) -> list[dict[str, object]]:
        if kwargs.get("source_id") == "memory-1":
            return [promote_event]
        if kwargs.get("source_id") == "source-1":
            return [remember_event]
        if kwargs.get("derived_id") == "memory-1":
            return [remember_event]
        return []

    with (
        patch(
            "sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)
        ) as get_raw,
        patch(
            "sibyl.api.routes.memory_auth.get_raw_memory_by_source_id",
            AsyncMock(),
        ) as get_by_source,
        patch(
            "sibyl.api.routes.memory_serialization.list_memory_audit_events",
            AsyncMock(side_effect=list_events),
        ) as audit_events,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await inspect_memory_source(
            "memory-1",
            http_request=_http_request(),
            org=org,
            ctx=_ctx(org_role=OrganizationRole.OWNER),
        )

    get_raw.assert_awaited_once_with(organization_id=str(org.id), memory_id="memory-1")
    get_by_source.assert_not_awaited()
    assert audit_events.await_count == 3
    assert response.id == "memory-1"
    assert response.source_id == "source-1"
    assert response.project_id == "project_123"
    assert response.raw_content == "Sibyl stores raw memory before reflection."
    assert response.content_redacted is False
    assert response.policy_allowed is True
    assert response.policy_reason == "private_principal_bound"
    assert response.visibility["content_visible"] is True
    assert response.visibility["project_id"] == "project_123"
    assert response.lifecycle["state"] == "active"
    assert response.lifecycle["derived_ids"] == ["entity-1"]
    assert response.reflection_findings[0]["kind"] == "promotion"
    assert response.reflection_findings[0]["related_source_ids"] == ["entity-1"]
    assert response.claim_records[0]["content"] == "Sibyl stores raw memory before reflection."
    assert response.correction_history == [{"action": "mark_stale", "reason": "outdated"}]
    assert response.promotion_state["state"] == "promoted"
    assert response.promotion_state["promoted_id"] == "entity-1"
    assert response.share_state == {"state": "none", "audit_event_ids": []}
    assert response.transform_versions == {"transform_version": "native-v1"}
    assert response.available_actions[0] == {
        "action": "inspect",
        "available": True,
        "preview_required": False,
    }
    assert response.derived_ids == ["entity-1"]
    assert response.derived_types == ["graph_entity"]
    assert response.audit_event_count == 2
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["action"] == "memory.inspect"
    assert audit.await_args.kwargs["derived_ids"] == []
    assert audit.await_args.kwargs["policy_allowed"] is True


def test_only_records_made_from_a_note_count_as_derived() -> None:
    """Reading a note next to others, or checking it, makes nothing."""
    made = {
        "memory.promote": "promoted",
        "memory.reflect.promote": "promoted-in-review",
        "memory.reflect.auto_promote": "promoted-on-review",
        "memory.reflect.dream_promote": "promoted-overnight",
        "memory.share.apply": "shared",
        "memory.task_learning.episode": "episode",
        "memory.task_learning.procedure": "procedure",
    }
    only_read = (
        "memory.recall",
        "memory.context_pack",
        "memory.inspect",
        "memory.blame",
        "memory.access.preview",
        "memory.promote.preview",
        "memory.correction.mark_stale",
        "memory.remember",
    )
    memory = _memory(id="memory-1", metadata={"promoted_entity_id": "from-metadata"})
    events = [
        audit_event_response(
            {
                "uuid": action,
                "organization_id": "org-1",
                "action": action,
                "details": {"source_ids": ["memory-1"], "derived_ids": [derived_id, "memory-1"]},
            }
        )
        for action, derived_id in [
            *((action, f"read-by-{action}") for action in only_read),
            *made.items(),
        ]
    ]

    response = memory_source_inspect_response(
        memory=memory,
        policy_decision=MemoryPolicyDecision(
            allowed=True,
            action=MemoryPolicyAction.READ,
            memory_scope=MemoryScope.PRIVATE,
            scope_key=None,
            reason="private_principal_bound",
        ),
        audit_events=events,
    )

    assert response.derived_ids == ["from-metadata", *made.values()]


@pytest.mark.asyncio
async def test_inspect_memory_source_redacts_project_content_without_access() -> None:
    org = _org()
    memory = _memory(
        id="memory-1",
        organization_id=str(org.id),
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_hidden",
        project_id="project_hidden",
        raw_content="Private project detail.",
        metadata={
            "domain": "sibyl",
            "memory_lifecycle": {"state": "promoted"},
            "reflection_findings": [{"kind": "promotion"}],
            "claim_records": [{"content": "Private project detail."}],
        },
    )
    event = {
        "uuid": "audit-1",
        "organization_id": str(org.id),
        "user_id": "user-123",
        "action": "memory.recall",
        "details": {
            "memory_scope": "project",
            "source_ids": ["cli:manual"],
            "derived_ids": ["memory-1"],
            "policy_allowed": True,
            "details": {"content_preview": "Private project detail."},
        },
        "created_at": datetime(2026, 5, 13, 12, 0, 0, tzinfo=UTC),
    }

    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value=set()),
        ) as accessible_projects,
        patch(
            "sibyl.api.routes.memory_serialization.list_memory_audit_events",
            AsyncMock(return_value=[event]),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await inspect_memory_source(
            "memory-1",
            http_request=_http_request(),
            org=org,
            ctx=_ctx(org_role=OrganizationRole.ADMIN),
        )

    accessible_projects.assert_awaited_once()
    assert response.raw_content is None
    assert response.content_redacted is True
    assert response.raw_content_length == len("Private project detail.")
    assert response.policy_allowed is False
    assert response.policy_reason == "unverified_membership"
    assert response.visibility["content_visible"] is False
    assert response.available_actions[1]["available"] is False
    assert response.metadata == {}
    assert response.lifecycle == {}
    assert response.reflection_findings == []
    assert response.claim_records == []
    assert response.recent_audit_events[0].details == {}
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["policy_allowed"] is False
    assert audit.await_args.kwargs["policy_reason"] == "unverified_membership"


@pytest.mark.asyncio
async def test_inspect_memory_source_redacts_other_private_principal() -> None:
    org = _org()
    memory = _memory(
        id="memory-1",
        organization_id=str(org.id),
        principal_id="other-user",
        source_id="reflection:Salary talks",
        title="Salary talks",
        raw_content="Another user's private note.",
        tags=["salary"],
        metadata={
            "domain": "salary",
            "agent_memory": {"agent": "claude", "file": "salary.md", "memory_name": "salary"},
            "attachments": [{"filename": "salary.xlsx"}],
            "basis": "salary",
            "correction_history": [{"action": "mark_stale", "reason": "salary changed"}],
            "extraction_version": "salary-mail-1",
            "lifecycle_reason": "salary changed",
            "lifecycle_state": "active",
            "memory_lifecycle": {"state": "active"},
            "participants": ["salary-team@example.test"],
            "projected_capture_id": "capture-1",
            "reflection_findings": [{"kind": "correction"}],
            "claim_records": [{"content": "Another user's private note."}],
            "source_record_metadata": {"subject": "Salary talks"},
        },
        provenance={"source_uri": "file:///mail/salary.mbox"},
    )
    event = {
        "uuid": "audit-1",
        "organization_id": str(org.id),
        "user_id": "other-user",
        "action": "memory.correction.mark_stale",
        "details": {
            "source_ids": ["memory-1", "reflection:Salary talks", "reflection:Other salary"],
            "policy_allowed": True,
            "policy_reason": "salary changed",
            "details": {"metadata": {"note": "salary"}},
        },
        "created_at": datetime(2026, 5, 13, 12, 0, 0, tzinfo=UTC),
    }

    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_serialization.list_memory_audit_events",
            AsyncMock(return_value=[event]),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await inspect_memory_source(
            "memory-1",
            http_request=_http_request(),
            org=org,
            ctx=_ctx(user_id="user-123", org_role=OrganizationRole.OWNER),
        )

    assert response.raw_content is None
    assert response.content_redacted is True
    assert response.policy_allowed is False
    assert response.policy_reason == "principal_mismatch"
    assert response.metadata == {"lifecycle_state": "active", "projected_capture_id": "capture-1"}
    assert (response.source_id, response.title, response.tags) == ("memory-1", "", [])
    assert [entry["action"] for entry in response.correction_history] == [
        "memory.correction.mark_stale"
    ]
    assert response.recent_audit_events[0].source_ids == ["memory-1"]
    assert "salary" not in response.model_dump_json().lower()
    assert response.lifecycle == {}
    assert response.reflection_findings == []
    assert response.claim_records == []
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["policy_reason"] == "principal_mismatch"


@pytest.mark.asyncio
async def test_inspect_memory_source_can_lookup_by_provenance_source_id() -> None:
    org = _org()
    memory = _memory(
        id="memory-1",
        organization_id=str(org.id),
        source_id="source/provenance",
    )

    with (
        patch(
            "sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=None)
        ) as get_raw,
        patch(
            "sibyl.api.routes.memory_auth.get_raw_memory_by_source_id",
            AsyncMock(return_value=memory),
        ) as get_by_source,
        patch(
            "sibyl.api.routes.memory_serialization.list_memory_audit_events",
            AsyncMock(return_value=[]),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
    ):
        response = await inspect_memory_source(
            "source/provenance",
            http_request=_http_request(),
            org=org,
            ctx=_ctx(org_role=OrganizationRole.OWNER),
        )

    get_raw.assert_awaited_once_with(
        organization_id=str(org.id),
        memory_id="source/provenance",
    )
    get_by_source.assert_awaited_once_with(
        organization_id=str(org.id),
        source_id="source/provenance",
    )
    assert response.id == "memory-1"
    assert response.source_id == "source/provenance"


@pytest.mark.asyncio
async def test_inspect_memory_source_returns_404_for_missing_source() -> None:
    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=None)),
        patch(
            "sibyl.api.routes.memory_auth.get_raw_memory_by_source_id",
            AsyncMock(return_value=None),
        ),
        pytest.raises(HTTPException) as exc,
    ):
        await inspect_memory_source(
            "missing-memory",
            http_request=_http_request(),
            org=_org(),
            ctx=_ctx(org_role=OrganizationRole.OWNER),
        )

    assert exc.value.status_code == 404
    assert exc.value.detail == "memory_source_not_found"


@pytest.mark.asyncio
async def test_blame_memory_source_returns_revisions_audits_and_lineage() -> None:
    org = _org()
    memory = _memory(
        id="memory-1",
        organization_id=str(org.id),
        source_id="source-1",
        revision=3,
        metadata={
            "content_revisions": [
                {
                    "revision": 2,
                    "content": "Prior body",
                    "reason": "Clarified",
                }
            ],
            "correction_history": [{"action": "revise", "reason": "Clarified"}],
        },
    )
    lineage = {
        "derived_from": [
            {
                "uuid": "lineage-1",
                "raw_memory_id": "memory-1",
                "source_import_id": "import-1",
            }
        ],
        "supersessions": [
            {
                "uuid": "supersedes-1",
                "raw_memory_id": "memory-2",
                "superseded_raw_memory_id": "memory-1",
            }
        ],
    }

    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_serialization.list_memory_audit_events",
            AsyncMock(return_value=[]),
        ),
        patch(
            "sibyl.api.routes.memory_sources.get_raw_memory_lineage",
            AsyncMock(return_value=lineage),
        ) as get_lineage,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await blame_memory_source(
            "memory-1",
            http_request=_http_request(),
            org=org,
            ctx=_ctx(),
        )

    assert response.source.id == "memory-1"
    assert response.source.revision == 3
    assert response.content_revisions[0]["content"] == "Prior body"
    assert response.derived_from[0]["source_import_id"] == "import-1"
    assert response.supersessions[0]["raw_memory_id"] == "memory-2"
    get_lineage.assert_awaited_once_with(
        organization_id=str(org.id),
        memory_id="memory-1",
    )
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["action"] == "memory.blame"
    assert audit.await_args.kwargs["derived_ids"] == []


@pytest.mark.asyncio
async def test_blame_memory_source_hides_revision_bodies_after_redaction() -> None:
    org = _org()
    memory = _memory(
        id="memory-1",
        organization_id=str(org.id),
        source_id="source-1",
        title="Sensitive title",
        tags=["sensitive-tag"],
        metadata={
            "memory_lifecycle": {
                "state": "active",
                "source_id": "memory-1",
                "action": "redact",
                "reason": "Sensitive reason",
                "flags": ["redacted"],
            },
            "content_revisions": [{"revision": 1, "content": "Sensitive prior body"}],
        },
    )

    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_serialization.list_memory_audit_events",
            AsyncMock(return_value=[]),
        ),
        patch(
            "sibyl.api.routes.memory_sources.get_raw_memory_lineage",
            AsyncMock(return_value={"derived_from": [], "supersessions": []}),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
    ):
        response = await blame_memory_source(
            "memory-1",
            http_request=_http_request(),
            org=org,
            ctx=_ctx(),
        )

    assert response.source.content_redacted is True
    assert response.source.raw_content is None
    assert response.content_revisions == []
    assert (response.source.title, response.source.tags) == ("", [])
    assert "sensitive" not in response.model_dump_json().lower()


@pytest.fixture
def correction_memberships():
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value=set()),
        ),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_team_scope_keys",
            AsyncMock(return_value=set()),
        ),
    ):
        yield


@pytest.mark.asyncio
async def test_preview_memory_correction_audits_lifecycle_action(correction_memberships) -> None:
    org = _org()
    memory = _memory(id="memory-1", organization_id=str(org.id), source_id="source-1")
    preview = MemoryCorrectionPreview(
        allowed=True,
        source_id="memory-1",
        action="hide",
        reason="outdated",
        target_lifecycle_state="active",
        target_lifecycle_flags=["hidden"],
        affected_source_ids=["memory-1"],
        affected_derived_ids=["entity-1"],
        reversible=True,
        recall_impact={"excluded_from_recall": True},
        synthesis_impact={"excluded_from_synthesis": True},
        audit_action="memory.correction.hide",
        metadata={"policy_reasons": ["private_principal_bound"]},
    )

    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_sources.preview_memory_correction",
            AsyncMock(return_value=preview),
        ) as preview_call,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await preview_memory_correction_route(
            "memory-1",
            MemoryCorrectionRequest(action="hide", reason="outdated"),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(org_role=OrganizationRole.OWNER),
        )

    assert response.allowed is True
    assert response.applied is False
    assert response.audit_action == "memory.correction.hide"
    assert response.affected_derived_ids == ["entity-1"]
    preview_call.assert_awaited_once_with(
        organization_id=str(org.id),
        source_id="memory-1",
        principal_id="user-123",
        action="hide",
        reason="outdated",
        accessible_projects=set(),
        writable_projects=set(),
        maintained_projects=set(),
        accessible_teams=set(),
        replacement_source_id=None,
        duplicate_of_source_id=None,
        revised_content=None,
        allowed_memory_scope_keys=None,
    )
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["action"] == "memory.correction.hide.preview"
    assert "outdated" not in str(audit.await_args.kwargs)
    assert audit.await_args.kwargs["source_ids"] == ["memory-1"]


@pytest.mark.asyncio
async def test_apply_memory_correction_returns_updated_review_state(correction_memberships) -> None:
    org = _org()
    memory = _memory(id="memory-1", organization_id=str(org.id), source_id="source-1")
    updated = _memory(
        id="memory-1",
        organization_id=str(org.id),
        source_id="source-1",
        review_state="pending",
        metadata={
            "memory_lifecycle": {
                "state": "active",
                "source_id": "memory-1",
                "action": "hide",
                "reason": "outdated",
                "flags": ["hidden"],
            },
            "reflection_findings": [
                {
                    "kind": "correction",
                    "target_source_id": "memory-1",
                    "reason": "outdated",
                    "action": "hide",
                    "lifecycle_state": "active",
                }
            ],
        },
    )
    preview = MemoryCorrectionPreview(
        allowed=True,
        source_id="memory-1",
        action="hide",
        reason="outdated",
        target_lifecycle_state="active",
        target_lifecycle_flags=["hidden"],
        affected_source_ids=["memory-1"],
        affected_derived_ids=[],
        reversible=True,
        recall_impact={"excluded_from_recall": True},
        synthesis_impact={"excluded_from_synthesis": True},
        audit_action="memory.correction.hide",
        metadata={"policy_reasons": ["private_principal_bound"]},
    )
    updated.revision = 2
    result = MemoryCorrectionResult(applied=True, preview=preview, updated_memory=updated)

    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_sources.apply_memory_correction",
            AsyncMock(return_value=result),
        ) as apply_call,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await apply_memory_correction_route(
            "memory-1",
            MemoryCorrectionRequest(action="hide", reason="outdated", expected_revision=1),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(org_role=OrganizationRole.OWNER),
        )

    assert response.applied is True
    assert response.updated_review_state == "pending"
    assert response.lifecycle["state"] == "active"
    assert response.lifecycle["flags"] == ["hidden"]
    assert response.lifecycle["action"] == "hide"
    assert response.reflection_finding is not None
    assert response.reflection_finding["kind"] == "correction"
    assert response.revision == 2
    assert response.mutation_receipt is not None
    assert response.mutation_receipt.revision == 2
    assert response.mutation_receipt.affected_records == ["raw_captures:memory-1"]
    apply_call.assert_awaited_once_with(
        organization_id=str(org.id),
        source_id="memory-1",
        principal_id="user-123",
        action="hide",
        reason="outdated",
        accessible_projects=set(),
        writable_projects=set(),
        maintained_projects=set(),
        accessible_teams=set(),
        replacement_source_id=None,
        duplicate_of_source_id=None,
        revised_content=None,
        allowed_memory_scope_keys=None,
        expected_revision=1,
    )
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["action"] == "memory.correction.hide"
    assert audit.await_args.kwargs["policy_allowed"] is True
    assert "outdated" not in str(audit.await_args.kwargs)


@pytest.mark.asyncio
async def test_correction_receipt_names_the_graph_rows_it_retired(correction_memberships) -> None:
    """The receipt has to show the write reached retrieval, not just the capture.

    A correction that stamps entity rows but reports only `raw_captures:` reads
    exactly like the old behavior, where the blast radius genuinely stopped at
    the substrate retrieval mostly does not read.
    """

    org = _org()
    memory = _memory(id="memory-1", organization_id=str(org.id), source_id="source-1")
    updated = _memory(
        id="memory-1",
        organization_id=str(org.id),
        source_id="source-1",
        review_state="pending",
    )
    preview = MemoryCorrectionPreview(
        allowed=True,
        source_id="memory-1",
        action="mark_wrong",
        reason="wrong",
        target_lifecycle_state="contested",
        target_lifecycle_flags=[],
        affected_source_ids=["memory-1"],
        affected_derived_ids=[],
        reversible=True,
        recall_impact={"excluded_from_recall": True},
        synthesis_impact={"excluded_from_synthesis": True},
        audit_action="memory.correction.mark_wrong",
    )
    updated.revision = 2
    result = MemoryCorrectionResult(
        applied=True,
        preview=preview,
        updated_memory=updated,
        affected_entity_ids=["entity-1", "entity-2"],
        affected_raw_memory_ids=["memory-2", "memory-1"],
    )

    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_sources.apply_memory_correction",
            AsyncMock(return_value=result),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
    ):
        response = await apply_memory_correction_route(
            "memory-1",
            MemoryCorrectionRequest(action="mark_wrong", reason="wrong"),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(org_role=OrganizationRole.OWNER),
        )

    assert response.mutation_receipt is not None
    assert response.mutation_receipt.affected_records == [
        "raw_captures:memory-1",
        "raw_captures:memory-2",
        "entity:entity-1",
        "entity:entity-2",
    ]
    assert response.recall_impact["graph_entity_ids"] == ["entity-1", "entity-2"]
    assert "refused_entity_ids" not in response.recall_impact
    assert "partially_applied" not in response.recall_impact


@pytest.mark.asyncio
async def test_a_partially_applied_correction_says_so_in_recall_impact(
    correction_memberships,
) -> None:
    """`applied: true` with a refused target must not read as a complete write."""

    org = _org()
    memory = _memory(id="memory-1", organization_id=str(org.id), source_id="source-1")
    updated = _memory(
        id="memory-1",
        organization_id=str(org.id),
        source_id="source-1",
        review_state="pending",
    )
    preview = MemoryCorrectionPreview(
        allowed=True,
        source_id="memory-1",
        action="mark_wrong",
        reason="wrong",
        target_lifecycle_state="contested",
        target_lifecycle_flags=[],
        affected_source_ids=["memory-1"],
        affected_derived_ids=[],
        reversible=True,
        recall_impact={"excluded_from_recall": True},
        synthesis_impact={"excluded_from_synthesis": True},
        audit_action="memory.correction.mark_wrong",
    )
    updated.revision = 2
    result = MemoryCorrectionResult(
        applied=True,
        preview=preview,
        updated_memory=updated,
        affected_entity_ids=["entity-own"],
        refused_entity_ids=["entity-victim"],
    )

    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_sources.apply_memory_correction",
            AsyncMock(return_value=result),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
    ):
        response = await apply_memory_correction_route(
            "memory-1",
            MemoryCorrectionRequest(action="mark_wrong", reason="wrong"),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(org_role=OrganizationRole.OWNER),
        )

    assert response.applied is True
    assert response.recall_impact["graph_entity_ids"] == ["entity-own"]
    assert response.recall_impact["refused_entity_ids"] == ["entity-victim"]
    assert response.recall_impact["partially_applied"] is True


@pytest.mark.asyncio
async def test_denied_memory_correction_receipt_reports_no_write(correction_memberships) -> None:
    org = _org()
    memory = _memory(id="memory-1", organization_id=str(org.id), source_id="source-1")
    preview = MemoryCorrectionPreview(
        allowed=False,
        source_id="memory-1",
        action="hide",
        reason="reference_scope_mismatch",
        target_lifecycle_state="active",
        target_lifecycle_flags=["hidden"],
        affected_source_ids=[],
        affected_derived_ids=[],
        reversible=True,
        recall_impact={},
        synthesis_impact={},
        audit_action="memory.correction.hide",
    )
    result = MemoryCorrectionResult(applied=False, preview=preview)

    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_sources.apply_memory_correction",
            AsyncMock(return_value=result),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
    ):
        response = await apply_memory_correction_route(
            "memory-1",
            MemoryCorrectionRequest(action="hide", reason="outdated"),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(org_role=OrganizationRole.OWNER),
        )

    assert response.applied is False
    assert response.revision is None
    assert response.mutation_receipt is not None
    assert response.mutation_receipt.applied is False
    assert response.mutation_receipt.revision is None
    assert response.mutation_receipt.affected_records == []


@pytest.mark.asyncio
async def test_preview_memory_share_returns_disabled_contract_and_audit() -> None:
    org = _org()
    ctx = _ctx()
    http_request = _http_request()
    result = MemorySharePreview(
        allowed=False,
        reason="scope_not_enabled",
        target_scope=MemoryScope.ORGANIZATION,
        target_scope_key=None,
        source_ids=["memory-1"],
        visible_source_ids=["memory-1"],
        denied_source_ids=[],
        missing_source_ids=[],
        redacted_count=0,
        hidden_but_relevant_count=0,
        metadata={
            "input_scopes": [
                {
                    "id": "memory-1",
                    "memory_scope": "private",
                    "scope_key": None,
                }
            ],
            "policy_reasons": [
                "scope_not_enabled",
                "private_principal_bound",
            ],
            "source_count": 1,
            "visible_count": 1,
        },
    )
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_123"}),
        ) as accessible,
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_team_scope_keys",
            AsyncMock(return_value=set()),
        ) as accessible_teams,
        patch(
            "sibyl.api.routes.memory_sharing.preview_memory_share",
            AsyncMock(return_value=result),
        ) as preview,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await preview_memory_share_route(
            MemorySharePreviewRequest(
                source_ids=["memory-1"],
                target_scope="organization",
                recipient_organization_id="org-2",
            ),
            http_request=http_request,
            org=org,
            ctx=ctx,
        )

    assert accessible.await_count == 2
    assert accessible.await_args_list[0].args == (ctx,)
    assert accessible.await_args_list[0].kwargs == {}
    assert accessible.await_args_list[1].args == (ctx,)
    assert accessible.await_args_list[1].kwargs == {"required_role": ProjectRole.CONTRIBUTOR}
    accessible_teams.assert_awaited_once_with(ctx)
    preview.assert_awaited_once_with(
        allowed_memory_scope_keys=None,
        source_ids=["memory-1"],
        organization_id=str(org.id),
        principal_id="user-123",
        target_scope="organization",
        target_scope_key=None,
        recipient_organization_id="org-2",
        accessible_projects={"project_123"},
        writable_projects={"project_123"},
        accessible_teams=set(),
    )
    audit.assert_awaited_once_with(
        action="memory.share.preview",
        user_id="user-123",
        organization_id="org-1",
        request=http_request,
        memory_scope="organization",
        scope_key=None,
        project_id=None,
        source_surface="memory_share_preview",
        source_ids=["memory-1"],
        derived_ids=[],
        policy_allowed=False,
        policy_reason="scope_not_enabled",
        details={
            "denied_source_count": 0,
            "hidden_but_relevant_count": 0,
            "preview": True,
            "recipient_organization_id": "org-2",
            "redacted_count": 0,
            "target_scope": "organization",
            "visible_source_count": 1,
        },
    )
    assert response.allowed is False
    assert response.reason == "scope_not_enabled"
    assert response.target_scope == "organization"
    assert response.visible_source_ids == ["memory-1"]
    assert response.denied_source_ids == []
    assert response.missing_source_ids == []
    assert response.policy_reasons == [
        "scope_not_enabled",
        "private_principal_bound",
    ]
    assert response.input_scopes[0].id == "memory-1"


@pytest.mark.asyncio
async def test_preview_memory_share_denies_disallowed_api_key_target_space() -> None:
    org = _org()
    ctx = _ctx()
    ctx.api_key_memory_scope_keys = [api_key_memory_scope_key("project", "project_allowed")]
    http_request = _http_request()

    with (
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_secret"}),
        ),
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock()) as get_raw,
        patch("sibyl.api.routes.memory_sharing.preview_memory_share", AsyncMock()) as preview,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
        pytest.raises(HTTPException) as exc,
    ):
        await preview_memory_share_route(
            MemorySharePreviewRequest(
                source_ids=["memory-1"],
                target_scope="project",
                target_scope_key="project_secret",
            ),
            http_request=http_request,
            org=org,
            ctx=ctx,
        )

    assert exc.value.status_code == 403
    assert exc.value.detail == "api_key_memory_space_denied"
    get_raw.assert_not_awaited()
    preview.assert_not_awaited()
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["memory_scope"] == "project"
    assert audit.await_args.kwargs["scope_key"] == "project_secret"
    assert audit.await_args.kwargs["source_surface"] == "memory_share_preview"
    assert audit.await_args.kwargs["policy_reason"] == "api_key_memory_space_denied"


@pytest.mark.asyncio
async def test_share_memory_applies_promotions_and_returns_audit_receipt() -> None:
    org = _org()
    ctx = _ctx()
    http_request = _http_request()
    preview = MemorySharePreview(
        allowed=False,
        reason="scope_crossing_requires_promotion",
        target_scope=MemoryScope.PROJECT,
        target_scope_key="project_123",
        source_ids=["memory-1"],
        visible_source_ids=["memory-1"],
        denied_source_ids=[],
        missing_source_ids=[],
        redacted_count=0,
        hidden_but_relevant_count=0,
        metadata={
            "policy_reasons": [
                "scope_crossing_requires_promotion",
                "private_principal_bound",
            ],
            "target_policy_reason": "scope_crossing_requires_promotion",
        },
    )
    promotion = ReflectionPromotionResult(
        success=True,
        candidate_id="memory-1",
        promoted_id="entity-1",
        reason="shared",
        review_state="pending",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        raw_source_ids=["memory-1"],
        metadata={
            "policy_reasons": ["project_access_verified"],
            "share_source_scope": "private",
            "share_target_scope": "project",
        },
    )
    result = MemoryShareResult(
        applied=True,
        reason="shared",
        preview=preview,
        promotions=(promotion,),
        metadata={"promotion_count": 1, "promoted_count": 1},
    )
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_123"}),
        ),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_team_scope_keys",
            AsyncMock(return_value=set()),
        ) as accessible_teams,
        patch("sibyl.api.routes.memory_auth.authorize_project_filter", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_sharing.share_memory", AsyncMock(return_value=result)
        ) as share,
        patch(
            "sibyl.api.routes.memory_auth.log_memory_audit_event",
            AsyncMock(return_value="audit-1"),
        ) as audit,
    ):
        response = await share_memory_route(
            MemoryShareRequest(
                source_ids=["memory-1"],
                target_scope="project",
                target_scope_key="project_123",
            ),
            http_request=http_request,
            org=org,
            ctx=ctx,
        )

    accessible_teams.assert_awaited_once_with(ctx)
    share.assert_awaited_once_with(
        allowed_memory_scope_keys=None,
        source_ids=["memory-1"],
        organization_id=str(org.id),
        principal_id="user-123",
        target_scope="project",
        target_scope_key="project_123",
        recipient_organization_id=None,
        project="project_123",
        accessible_projects={"project_123"},
        writable_projects={"project_123"},
        accessible_teams=set(),
    )
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["action"] == "memory.share.apply"
    assert audit.await_args.kwargs["source_ids"] == ["memory-1"]
    assert audit.await_args.kwargs["derived_ids"] == ["entity-1"]
    assert audit.await_args.kwargs["policy_allowed"] is True
    assert audit.await_args.kwargs["policy_reason"] == "shared"
    assert response.applied is True
    assert response.reason == "shared"
    assert response.promoted_ids == ["entity-1"]
    assert response.audit_event_ids == ["audit-1"]
    assert response.preview.reason == "scope_crossing_requires_promotion"
    assert response.promotions[0].metadata["share_target_scope"] == "project"


@pytest.mark.asyncio
async def test_share_memory_applies_team_promotions_with_membership_scope() -> None:
    org = _org()
    ctx = _ctx()
    http_request = _http_request()
    preview = MemorySharePreview(
        allowed=False,
        reason="scope_crossing_requires_promotion",
        target_scope=MemoryScope.TEAM,
        target_scope_key="team_123",
        source_ids=["memory-1"],
        visible_source_ids=["memory-1"],
        denied_source_ids=[],
        missing_source_ids=[],
        redacted_count=0,
        hidden_but_relevant_count=0,
        metadata={
            "policy_reasons": [
                "scope_crossing_requires_promotion",
                "private_principal_bound",
            ],
            "target_policy_reason": "scope_crossing_requires_promotion",
        },
    )
    promotion = ReflectionPromotionResult(
        success=True,
        candidate_id="memory-1",
        promoted_id="entity-1",
        reason="shared",
        review_state="pending",
        memory_scope=MemoryScope.TEAM,
        scope_key="team_123",
        raw_source_ids=["memory-1"],
        metadata={
            "policy_reasons": ["team_access_verified"],
            "share_source_scope": "private",
            "share_target_scope": "team",
        },
    )
    result = MemoryShareResult(
        applied=True,
        reason="shared",
        preview=preview,
        promotions=(promotion,),
        metadata={"promotion_count": 1, "promoted_count": 1},
    )
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_123"}),
        ),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_team_scope_keys",
            AsyncMock(return_value={"team_123"}),
        ) as accessible_teams,
        patch(
            "sibyl.api.routes.memory_sharing.share_memory", AsyncMock(return_value=result)
        ) as share,
        patch(
            "sibyl.api.routes.memory_auth.log_memory_audit_event",
            AsyncMock(return_value="audit-1"),
        ) as audit,
    ):
        response = await share_memory_route(
            MemoryShareRequest(
                source_ids=["memory-1"],
                target_scope="team",
                target_scope_key="team_123",
            ),
            http_request=http_request,
            org=org,
            ctx=ctx,
        )

    accessible_teams.assert_awaited_once_with(ctx)
    share.assert_awaited_once_with(
        allowed_memory_scope_keys=None,
        source_ids=["memory-1"],
        organization_id=str(org.id),
        principal_id="user-123",
        target_scope="team",
        target_scope_key="team_123",
        recipient_organization_id=None,
        project=None,
        accessible_projects={"project_123"},
        writable_projects={"project_123"},
        accessible_teams={"team_123"},
    )
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["memory_scope"] == "team"
    assert audit.await_args.kwargs["scope_key"] == "team_123"
    assert audit.await_args.kwargs["source_ids"] == ["memory-1"]
    assert audit.await_args.kwargs["derived_ids"] == ["entity-1"]
    assert audit.await_args.kwargs["policy_allowed"] is True
    assert response.applied is True
    assert response.promoted_ids == ["entity-1"]
    assert response.promotions[0].metadata["share_target_scope"] == "team"


@pytest.mark.asyncio
async def test_share_memory_denies_disallowed_api_key_source_space() -> None:
    org = _org()
    ctx = _ctx()
    ctx.api_key_memory_scope_keys = [api_key_memory_scope_key("project", "project_allowed")]
    http_request = _http_request()

    with (
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_allowed"}),
        ),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_team_scope_keys",
            AsyncMock(return_value=set()),
        ) as accessible_teams,
        patch(
            "sibyl.api.routes.memory_auth.get_raw_memory",
            AsyncMock(
                return_value=_memory(
                    id="memory-1",
                    memory_scope=MemoryScope.PROJECT,
                    scope_key="project_secret",
                    metadata={"project_id": "project_secret"},
                )
            ),
        ),
        patch("sibyl.api.routes.memory_sharing.share_memory", AsyncMock()) as share,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
        pytest.raises(HTTPException) as exc,
    ):
        await share_memory_route(
            MemoryShareRequest(
                source_ids=["memory-1"],
                target_scope="project",
                target_scope_key="project_allowed",
            ),
            http_request=http_request,
            org=org,
            ctx=ctx,
        )

    assert exc.value.status_code == 403
    assert exc.value.detail == "api_key_memory_space_denied"
    accessible_teams.assert_awaited_once_with(ctx)
    share.assert_not_awaited()
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["memory_scope"] == "project"
    assert audit.await_args.kwargs["scope_key"] == "project_secret"
    assert audit.await_args.kwargs["source_surface"] == "memory_share"
    assert audit.await_args.kwargs["source_ids"] == ["memory-1"]
    assert audit.await_args.kwargs["policy_reason"] == "api_key_memory_space_denied"


@pytest.mark.asyncio
async def test_preview_memory_share_requires_authenticated_user() -> None:
    ctx = _ctx()
    ctx.user_id = None

    with pytest.raises(HTTPException) as exc:
        await preview_memory_share_route(
            MemorySharePreviewRequest(
                source_ids=["memory-1"],
                target_scope="organization",
            ),
            http_request=_http_request(),
            org=_org(),
            ctx=ctx,
        )

    assert exc.value.status_code == 401
    assert exc.value.detail == "Not authenticated"


@pytest.mark.asyncio
async def test_preview_reflection_promotion_verifies_project_target() -> None:
    org = _org()
    ctx = _ctx()
    http_request = _http_request()
    result = ReflectionPromotionPreview(
        allowed=True,
        candidate_id="candidate-1",
        reason="promotion_preview_allowed",
        review_state="pending",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        raw_source_ids=["source-1"],
        metadata={
            "policy_reasons": [
                "same_scope_reflect_allowed",
                "same_scope_write_allowed",
            ],
            "input_scopes": [
                {
                    "id": "candidate-1",
                    "memory_scope": "private",
                    "scope_key": None,
                }
            ],
            "source_count": 1,
        },
    )
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(
                side_effect=lambda ctx, required_role=ProjectRole.VIEWER: (
                    {"project_123"}
                    if required_role == ProjectRole.CONTRIBUTOR
                    else {"project_123", "read_only_source"}
                )
            ),
        ),
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()) as verify,
        patch(
            "sibyl.api.routes.memory_promotion.preview_reflection_candidate_promotion",
            AsyncMock(return_value=result),
        ) as preview,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await preview_reflection_promotion(
            ReflectionPromotionRequest(
                candidate_id="candidate-1",
                promote_to_scope="project",
                promote_to_scope_key="project_123",
                project="project_123",
                domain="sibyl",
                related_to=["task_123"],
            ),
            http_request=http_request,
            org=org,
            ctx=ctx,
        )

    verify.assert_awaited_once_with(
        None,
        ctx,
        "project_123",
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
    )
    preview.assert_awaited_once_with(
        allowed_memory_scope_keys=None,
        candidate_id="candidate-1",
        organization_id=str(org.id),
        principal_id="user-123",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        domain="sibyl",
        project="project_123",
        accessible_projects={"project_123", "read_only_source"},
        accessible_teams=set(),
        writable_projects={"project_123"},
    )
    audit.assert_awaited_once_with(
        action="memory.reflect.promote.preview",
        user_id="user-123",
        organization_id="org-1",
        request=http_request,
        memory_scope="project",
        scope_key="project_123",
        project_id="project_123",
        source_surface="reflection_promote_preview",
        source_ids=["candidate-1", "source-1"],
        derived_ids=[],
        policy_allowed=True,
        policy_reason="promotion_preview_allowed",
        details={
            "domain": "sibyl",
            "preview": True,
            "related_to_count": 1,
            "review_state": "pending",
            "source_count": 1,
        },
    )
    assert response.allowed is True
    assert response.reason == "promotion_preview_allowed"
    assert response.promote_to_scope == "project"
    assert response.promote_to_scope_key == "project_123"
    assert response.raw_source_ids == ["source-1"]
    assert response.policy_reasons == [
        "same_scope_reflect_allowed",
        "same_scope_write_allowed",
    ]
    assert response.input_scopes[0].id == "candidate-1"


@pytest.mark.asyncio
async def test_preview_memory_promotion_routes_imported_raw_memory() -> None:
    org = _org()
    ctx = _ctx()
    raw_result = ReflectionPromotionPreview(
        allowed=True,
        candidate_id="raw-1",
        reason="promotion_preview_allowed",
        review_state="pending",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        raw_source_ids=["raw-1"],
        metadata={"policy_reasons": ["same_scope_write_allowed"]},
    )
    reflection_result = ReflectionPromotionPreview(
        allowed=False,
        candidate_id="raw-1",
        reason="not_reflection_candidate",
        review_state="pending",
        memory_scope=MemoryScope.PRIVATE,
        scope_key=None,
        raw_source_ids=[],
    )

    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(
                side_effect=lambda ctx, required_role=ProjectRole.VIEWER: (
                    {"project_123"}
                    if required_role == ProjectRole.CONTRIBUTOR
                    else {"project_123", "read_only_source"}
                )
            ),
        ),
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_promotion.preview_reflection_candidate_promotion",
            AsyncMock(return_value=reflection_result),
        ) as reflection_preview,
        patch(
            "sibyl.api.routes.memory_promotion.preview_raw_memory_promotion",
            AsyncMock(return_value=raw_result),
        ) as raw_preview,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await preview_memory_promotion(
            ReflectionPromotionRequest(
                candidate_id="raw-1",
                promote_to_scope="project",
                promote_to_scope_key="project_123",
                project="project_123",
            ),
            http_request=_http_request(),
            org=org,
            ctx=ctx,
        )

    reflection_preview.assert_awaited_once()
    raw_preview.assert_awaited_once_with(
        allowed_memory_scope_keys=None,
        raw_memory_id="raw-1",
        organization_id=str(org.id),
        principal_id="user-123",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        domain=None,
        project="project_123",
        accessible_projects={"project_123", "read_only_source"},
        accessible_teams=set(),
        writable_projects={"project_123"},
    )
    audit.assert_awaited_once()
    assert response.allowed is True
    assert response.candidate_id == "raw-1"
    assert response.raw_source_ids == ["raw-1"]


@pytest.mark.asyncio
async def test_preview_memory_promotion_denies_raw_source_outside_api_key_memory_space() -> None:
    org = _org()
    ctx = _ctx()
    ctx.api_key_memory_scope_keys = [api_key_memory_scope_key("project", "project_allowed")]
    reflection_result = ReflectionPromotionPreview(
        allowed=False,
        candidate_id="raw-1",
        reason="not_reflection_candidate",
        review_state="pending",
        memory_scope=MemoryScope.PRIVATE,
        scope_key=None,
        raw_source_ids=[],
    )

    with (
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_promotion.preview_reflection_candidate_promotion",
            AsyncMock(return_value=reflection_result),
        ),
        patch(
            "sibyl.api.routes.memory_auth.get_raw_memory",
            AsyncMock(
                return_value=_memory(
                    id="raw-1",
                    memory_scope=MemoryScope.PROJECT,
                    scope_key="project_secret",
                    metadata={"project_id": "project_secret"},
                )
            ),
        ),
        patch(
            "sibyl.api.routes.memory_promotion.preview_raw_memory_promotion", AsyncMock()
        ) as raw_preview,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
        pytest.raises(HTTPException) as exc,
    ):
        await preview_memory_promotion(
            ReflectionPromotionRequest(
                candidate_id="raw-1",
                promote_to_scope="project",
                promote_to_scope_key="project_allowed",
                project="project_allowed",
            ),
            http_request=_http_request(),
            org=org,
            ctx=ctx,
        )

    assert exc.value.status_code == 403
    assert exc.value.detail == "api_key_memory_space_denied"
    raw_preview.assert_not_awaited()
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["memory_scope"] == "project"
    assert audit.await_args.kwargs["scope_key"] == "project_secret"
    assert audit.await_args.kwargs["policy_reason"] == "api_key_memory_space_denied"


@pytest.mark.asyncio
async def test_promote_memory_denies_raw_target_outside_api_key_memory_space() -> None:
    org = _org()
    ctx = _ctx()
    ctx.api_key_memory_scope_keys = [api_key_memory_scope_key("project", "project_allowed")]
    reflection_result = ReflectionPromotionResult(
        success=False,
        candidate_id="raw-1",
        promoted_id=None,
        reason="not_reflection_candidate",
        review_state="pending",
        memory_scope=MemoryScope.PRIVATE,
        scope_key=None,
        raw_source_ids=[],
    )

    with (
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_promotion.promote_reflection_candidate_review",
            AsyncMock(return_value=reflection_result),
        ),
        patch(
            "sibyl.api.routes.memory_auth.get_raw_memory",
            AsyncMock(
                return_value=_memory(
                    id="raw-1",
                    memory_scope=MemoryScope.PROJECT,
                    scope_key="project_allowed",
                    metadata={"project_id": "project_allowed"},
                )
            ),
        ),
        patch("sibyl.api.routes.memory_promotion.promote_raw_memory", AsyncMock()) as raw_promote,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
        pytest.raises(HTTPException) as exc,
    ):
        await promote_memory(
            ReflectionPromotionRequest(
                candidate_id="raw-1",
                promote_to_scope="project",
                promote_to_scope_key="project_secret",
                project="project_secret",
            ),
            http_request=_http_request(),
            org=org,
            ctx=ctx,
        )

    assert exc.value.status_code == 403
    assert exc.value.detail == "api_key_memory_space_denied"
    raw_promote.assert_not_awaited()
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["memory_scope"] == "project"
    assert audit.await_args.kwargs["scope_key"] == "project_secret"
    assert audit.await_args.kwargs["policy_reason"] == "api_key_memory_space_denied"


@pytest.mark.asyncio
async def test_auto_review_reflection_candidate_promotes_safe_candidate() -> None:
    org = _org()
    ctx = _ctx()
    http_request = _http_request()
    preview = ReflectionPromotionPreview(
        allowed=True,
        candidate_id="candidate-1",
        reason="promotion_preview_allowed",
        review_state="pending",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        raw_source_ids=["source-1"],
        metadata={
            "policy_reasons": [
                "same_scope_reflect_allowed",
                "same_scope_write_allowed",
            ],
            "confidence": 0.91,
            "source_count": 1,
        },
    )
    promotion = ReflectionPromotionResult(
        success=True,
        candidate_id="candidate-1",
        promoted_id="decision_123",
        reason="promoted",
        review_state="promoted",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        raw_source_ids=["source-1"],
        metadata={
            "policy_reasons": [
                "same_scope_reflect_allowed",
                "same_scope_write_allowed",
            ],
        },
    )
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(
                side_effect=lambda ctx, required_role=ProjectRole.VIEWER: (
                    {"project_123"}
                    if required_role == ProjectRole.CONTRIBUTOR
                    else {"project_123", "read_only_source"}
                )
            ),
        ),
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()) as verify,
        patch(
            "sibyl.api.routes.memory_review.preview_reflection_candidate_promotion",
            AsyncMock(return_value=preview),
        ) as preview_call,
        patch(
            "sibyl.api.routes.memory_review.promote_reflection_candidate_review",
            AsyncMock(return_value=promotion),
        ) as promote,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await auto_review_reflection_candidate(
            ReflectionAutonomyRequest(
                candidate_id="candidate-1",
                promote_to_scope="project",
                promote_to_scope_key="project_123",
                project="project_123",
                domain="sibyl",
                related_to=["task_123"],
            ),
            http_request=http_request,
            org=org,
            ctx=ctx,
        )

    verify.assert_awaited_once_with(
        None,
        ctx,
        "project_123",
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
    )
    preview_call.assert_awaited_once_with(
        allowed_memory_scope_keys=None,
        candidate_id="candidate-1",
        organization_id=str(org.id),
        principal_id="user-123",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        domain="sibyl",
        project="project_123",
        accessible_projects={"project_123", "read_only_source"},
        accessible_teams=set(),
        writable_projects={"project_123"},
    )
    promote.assert_awaited_once_with(
        allowed_memory_scope_keys=None,
        candidate_id="candidate-1",
        organization_id=str(org.id),
        principal_id="user-123",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        domain="sibyl",
        project="project_123",
        related_to=["task_123"],
        accessible_projects={"project_123", "read_only_source"},
        accessible_teams=set(),
        writable_projects={"project_123"},
        maintained_projects={"project_123", "read_only_source"},
    )
    audit.assert_awaited_once_with(
        action="memory.reflect.auto_promote",
        user_id="user-123",
        organization_id="org-1",
        request=http_request,
        memory_scope="project",
        scope_key="project_123",
        project_id="project_123",
        source_surface="reflection_auto_review",
        source_ids=["candidate-1", "source-1"],
        derived_ids=["decision_123"],
        policy_allowed=True,
        policy_reason="auto_promote_candidate",
        details={
            "action_succeeded": True,
            "confidence": 0.91,
            "confidence_threshold": 0.8,
            "domain": "sibyl",
            "dry_run": False,
            "exception_reasons": [],
            "outcome": "auto_promote",
            "recommended_action": "promote",
            "related_to_count": 1,
            "review_state": "promoted",
            "source_count": 1,
        },
    )
    assert response.outcome == "auto_promote"
    assert response.applied is True
    assert response.promoted_id == "decision_123"
    assert response.promotion is not None
    assert response.promotion.promoted_id == "decision_123"


@pytest.mark.asyncio
async def test_auto_review_reflection_candidate_dry_run_does_not_promote() -> None:
    preview = ReflectionPromotionPreview(
        allowed=True,
        candidate_id="candidate-1",
        reason="promotion_preview_allowed",
        review_state="pending",
        memory_scope=MemoryScope.PRIVATE,
        scope_key=None,
        raw_source_ids=["source-1"],
        metadata={
            "policy_reasons": [
                "same_scope_reflect_allowed",
                "same_scope_write_allowed",
            ],
            "confidence": 0.9,
        },
    )
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value=set()),
        ),
        patch(
            "sibyl.api.routes.memory_review.preview_reflection_candidate_promotion",
            AsyncMock(return_value=preview),
        ),
        patch(
            "sibyl.api.routes.memory_review.promote_reflection_candidate_review",
            AsyncMock(),
        ) as promote,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
    ):
        response = await auto_review_reflection_candidate(
            ReflectionAutonomyRequest(
                candidate_id="candidate-1",
                promote_to_scope="private",
                dry_run=True,
            ),
            org=_org(),
            ctx=_ctx(),
        )

    promote.assert_not_awaited()
    assert response.outcome == "auto_promote"
    assert response.recommended_action == "promote"
    assert response.applied is False
    assert response.dry_run is True
    assert response.promoted_id is None


@pytest.mark.asyncio
async def test_auto_review_reflection_candidate_routes_exceptions() -> None:
    preview = ReflectionPromotionPreview(
        allowed=False,
        candidate_id="candidate-1",
        reason="unverified_membership",
        review_state="pending",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        raw_source_ids=["source-1"],
        metadata={
            "policy_reasons": ["unverified_membership"],
            "confidence": 0.9,
        },
    )
    with (
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_other"}),
        ),
        patch(
            "sibyl.api.routes.memory_review.preview_reflection_candidate_promotion",
            AsyncMock(return_value=preview),
        ),
        patch(
            "sibyl.api.routes.memory_review.promote_reflection_candidate_review",
            AsyncMock(),
        ) as promote,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await auto_review_reflection_candidate(
            ReflectionAutonomyRequest(
                candidate_id="candidate-1",
                promote_to_scope="project",
                promote_to_scope_key="project_123",
            ),
            org=_org(),
            ctx=_ctx(),
        )

    promote.assert_not_awaited()
    assert response.outcome == "exception"
    assert response.recommended_action == "route_to_review"
    assert response.applied is False
    assert response.reason == "policy_denied"
    assert response.exception_reasons == ["policy_denied"]
    audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_drain_reflection_review_dry_run_summarizes_pending_candidates() -> None:
    safe_preview = ReflectionPromotionPreview(
        allowed=True,
        candidate_id="candidate-safe",
        reason="promotion_preview_allowed",
        review_state="pending",
        memory_scope=MemoryScope.PRIVATE,
        scope_key=None,
        raw_source_ids=["source-safe"],
        metadata={"confidence": 0.92},
    )
    exception_preview = ReflectionPromotionPreview(
        allowed=False,
        candidate_id="candidate-exception",
        reason="unverified_membership",
        review_state="pending",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        raw_source_ids=["source-exception"],
        metadata={
            "policy_reasons": ["unverified_membership"],
            "confidence": 0.91,
        },
    )
    candidates = [
        RawMemory(
            id="candidate-safe",
            organization_id="org-1",
            source_id="source-safe",
            principal_id="user-123",
            capture_surface="reflection_candidate",
        ),
        RawMemory(
            id="candidate-exception",
            organization_id="org-1",
            source_id="source-exception",
            principal_id="user-123",
            capture_surface="reflection_candidate",
        ),
    ]
    org = _org()
    with (
        patch(
            "sibyl.api.routes.memory_review.list_reflection_candidate_reviews",
            AsyncMock(return_value=candidates),
        ) as list_candidates,
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value=set()),
        ) as access,
        patch(
            "sibyl.api.routes.memory_review.preview_reflection_candidate_promotion",
            AsyncMock(side_effect=[safe_preview, exception_preview]),
        ),
        patch(
            "sibyl.api.routes.memory_review.promote_reflection_candidate_review",
            AsyncMock(),
        ) as promote,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
    ):
        response = await drain_reflection_review(
            ReflectionReviewDrainRequest(
                dry_run=True,
                limit=2,
                promote_to_scope="private",
            ),
            org=org,
            ctx=_ctx(),
        )

    list_candidates.assert_awaited_once_with(
        organization_id=str(org.id),
        review_state="pending",
        limit=2,
    )
    access.assert_awaited()
    promote.assert_not_awaited()
    assert response.scanned_count == 2
    assert response.auto_promote_count == 1
    assert response.exception_count == 1
    assert response.applied_count == 0
    assert response.results[0].candidate_id == "candidate-safe"
    assert response.results[0].outcome == "auto_promote"
    assert response.results[1].candidate_id == "candidate-exception"
    assert response.results[1].reason == "policy_denied"


@pytest.mark.asyncio
async def test_drain_reflection_review_skips_inaccessible_candidate_scope() -> None:
    inaccessible_candidate = RawMemory(
        id="candidate-secret",
        organization_id="org-1",
        source_id="source-secret",
        principal_id="owner-user",
        memory_scope=MemoryScope.PROJECT,
        scope_key="secret-project",
        metadata={"project_id": "secret-project"},
        capture_surface="reflection_candidate",
    )
    with (
        patch(
            "sibyl.api.routes.memory_review.list_reflection_candidate_reviews",
            AsyncMock(return_value=[inaccessible_candidate]),
        ),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"open-project"}),
        ),
        patch(
            "sibyl.api.routes.memory_auth.accessible_projects_for_promotion",
            AsyncMock(return_value={"open-project"}),
        ),
        patch(
            "sibyl.api.routes.memory_review.preview_reflection_candidate_promotion",
            AsyncMock(),
        ) as preview,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
    ):
        response = await drain_reflection_review(
            ReflectionReviewDrainRequest(
                dry_run=False,
                limit=1,
                promote_to_scope="project",
                promote_to_scope_key="open-project",
            ),
            org=_org(),
            ctx=_ctx(),
        )

    preview.assert_not_awaited()
    assert response.scanned_count == 1
    assert response.skip_count == 1
    assert response.results[0].candidate_id == "candidate-secret"
    assert response.results[0].reason == "policy_denied"
    assert response.results[0].policy_reasons == ["unverified_membership"]


@pytest.mark.asyncio
async def test_drain_reflection_review_archives_terminal_exceptions() -> None:
    preview = ReflectionPromotionPreview(
        allowed=True,
        candidate_id="candidate-duplicate",
        reason="promotion_preview_allowed",
        review_state="pending",
        memory_scope=MemoryScope.PRIVATE,
        scope_key=None,
        raw_source_ids=["source-1"],
        metadata={
            "candidate_duplicate_of_source_id": "source-0",
            "confidence": 0.94,
        },
    )
    candidate = RawMemory(
        id="candidate-duplicate",
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-123",
        capture_surface="reflection_candidate",
    )
    archived = RawMemory(
        id="candidate-duplicate",
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-123",
        review_state="archived",
        capture_surface="reflection_candidate",
    )
    with (
        patch(
            "sibyl.api.routes.memory_review.list_reflection_candidate_reviews",
            AsyncMock(return_value=[candidate]),
        ),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value=set()),
        ),
        patch(
            "sibyl.api.routes.memory_review.preview_reflection_candidate_promotion",
            AsyncMock(return_value=preview),
        ),
        patch(
            "sibyl.api.routes.memory_review.promote_reflection_candidate_review",
            AsyncMock(),
        ) as promote,
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=candidate)),
        patch(
            "sibyl.api.routes.memory_review.save_raw_memory", AsyncMock(return_value=archived)
        ) as save,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await drain_reflection_review(
            ReflectionReviewDrainRequest(
                dry_run=False,
                limit=1,
                promote_to_scope="private",
                archive_exceptions=True,
            ),
            org=_org(),
            ctx=_ctx(),
        )

    promote.assert_not_awaited()
    save.assert_awaited_once()
    assert audit.await_count == 2
    assert response.archived_count == 1
    assert response.results[0].archived is True
    assert response.results[0].review_state == "archived"
    assert response.results[0].exception_reasons == ["duplicate_candidate"]


@pytest.mark.asyncio
async def test_promote_reflection_candidate_verifies_project_target() -> None:
    org = _org()
    ctx = _ctx()
    http_request = _http_request()
    result = ReflectionPromotionResult(
        success=True,
        candidate_id="candidate-1",
        promoted_id="decision_123",
        reason="promoted",
        review_state="promoted",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        raw_source_ids=["source-1"],
        metadata={
            "policy_reasons": [
                "same_scope_reflect_allowed",
                "same_scope_write_allowed",
            ],
        },
    )
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(
                side_effect=lambda ctx, required_role=ProjectRole.VIEWER: (
                    {"project_123"}
                    if required_role == ProjectRole.CONTRIBUTOR
                    else {"project_123", "read_only_source"}
                )
            ),
        ),
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()) as verify,
        patch(
            "sibyl.api.routes.memory_promotion.promote_reflection_candidate_review",
            AsyncMock(return_value=result),
        ) as promote,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await promote_reflection_candidate(
            ReflectionPromotionRequest(
                candidate_id="candidate-1",
                promote_to_scope="project",
                promote_to_scope_key="project_123",
                project="project_123",
                domain="sibyl",
                related_to=["task_123"],
            ),
            http_request=http_request,
            org=org,
            ctx=ctx,
        )

    verify.assert_awaited_once_with(
        None,
        ctx,
        "project_123",
        required_role=ProjectRole.CONTRIBUTOR,
        require_existing_project=True,
    )
    promote.assert_awaited_once_with(
        allowed_memory_scope_keys=None,
        candidate_id="candidate-1",
        organization_id=str(org.id),
        principal_id="user-123",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        domain="sibyl",
        project="project_123",
        related_to=["task_123"],
        accessible_projects={"project_123", "read_only_source"},
        accessible_teams=set(),
        writable_projects={"project_123"},
        maintained_projects={"project_123", "read_only_source"},
    )
    audit.assert_awaited_once_with(
        action="memory.reflect.promote",
        user_id="user-123",
        organization_id="org-1",
        request=http_request,
        memory_scope="project",
        scope_key="project_123",
        project_id="project_123",
        source_surface="reflection_promote",
        source_ids=["candidate-1", "source-1"],
        derived_ids=["decision_123"],
        policy_allowed=True,
        policy_reason="promoted",
        details={
            "action_succeeded": True,
            "domain": "sibyl",
            "related_to_count": 1,
            "review_state": "promoted",
        },
    )
    assert response.success is True
    assert response.promoted_id == "decision_123"
    assert response.policy_reasons == [
        "same_scope_reflect_allowed",
        "same_scope_write_allowed",
    ]


@pytest.mark.asyncio
async def test_promote_memory_routes_imported_raw_memory() -> None:
    org = _org()
    raw_result = ReflectionPromotionResult(
        success=True,
        candidate_id="raw-1",
        promoted_id="episode_123",
        reason="promoted",
        review_state="promoted",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        raw_source_ids=["raw-1"],
        metadata={"policy_reasons": ["same_scope_write_allowed"]},
    )
    reflection_result = ReflectionPromotionResult(
        success=False,
        candidate_id="raw-1",
        promoted_id=None,
        reason="not_reflection_candidate",
        review_state="pending",
        memory_scope=MemoryScope.PRIVATE,
        scope_key=None,
        raw_source_ids=[],
    )
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(
                side_effect=lambda ctx, required_role=ProjectRole.VIEWER: (
                    {"project_123"}
                    if required_role == ProjectRole.CONTRIBUTOR
                    else {"project_123", "read_only_source"}
                )
            ),
        ),
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_promotion.promote_reflection_candidate_review",
            AsyncMock(return_value=reflection_result),
        ) as reflection_promote,
        patch(
            "sibyl.api.routes.memory_promotion.promote_raw_memory",
            AsyncMock(return_value=raw_result),
        ) as raw_promote,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await promote_memory(
            ReflectionPromotionRequest(
                candidate_id="raw-1",
                promote_to_scope="project",
                promote_to_scope_key="project_123",
                project="project_123",
            ),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(),
        )

    reflection_promote.assert_awaited_once()
    raw_promote.assert_awaited_once_with(
        allowed_memory_scope_keys=None,
        raw_memory_id="raw-1",
        organization_id=str(org.id),
        principal_id="user-123",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        domain=None,
        project="project_123",
        related_to=[],
        accessible_projects={"project_123", "read_only_source"},
        accessible_teams=set(),
        writable_projects={"project_123"},
        maintained_projects={"project_123", "read_only_source"},
    )
    audit.assert_awaited_once()
    assert response.success is True
    assert response.promoted_id == "episode_123"
    assert response.raw_source_ids == ["raw-1"]


@pytest.mark.asyncio
async def test_promote_reflection_candidate_returns_policy_denial() -> None:
    org = _org()
    result = ReflectionPromotionResult(
        success=False,
        candidate_id="candidate-1",
        promoted_id=None,
        reason="missing_promote_to_scope",
        review_state="pending",
        memory_scope=MemoryScope.PRIVATE,
        scope_key=None,
        raw_source_ids=["source-1"],
        metadata={"policy_reasons": ["missing_promote_to_scope"]},
    )
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_123"}),
        ),
        patch(
            "sibyl.api.routes.memory_promotion.promote_reflection_candidate_review",
            AsyncMock(return_value=result),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await promote_reflection_candidate(
            ReflectionPromotionRequest(candidate_id="candidate-1"),
            org=org,
            ctx=_ctx(),
        )

    assert response.success is False
    assert response.reason == "missing_promote_to_scope"
    assert response.policy_reasons == ["missing_promote_to_scope"]
    audit.assert_awaited_once_with(
        action="memory.reflect.promote",
        user_id="user-123",
        organization_id="org-1",
        request=None,
        memory_scope="private",
        scope_key=None,
        project_id=None,
        source_surface="reflection_promote",
        source_ids=["candidate-1", "source-1"],
        derived_ids=[],
        policy_allowed=False,
        policy_reason="missing_promote_to_scope",
        details={
            "action_succeeded": False,
            "domain": None,
            "related_to_count": 0,
            "review_state": "pending",
        },
    )


@pytest.mark.asyncio
async def test_promote_reflection_candidate_returns_404_for_missing_candidate() -> None:
    result = ReflectionPromotionResult(
        success=False,
        candidate_id="missing",
        promoted_id=None,
        reason="candidate_not_found",
        review_state="missing",
        memory_scope=None,
        scope_key=None,
        raw_source_ids=[],
    )
    with (
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value=set()),
        ),
        patch(
            "sibyl.api.routes.memory_promotion.promote_reflection_candidate_review",
            AsyncMock(return_value=result),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
        pytest.raises(HTTPException) as exc,
    ):
        await promote_reflection_candidate(
            ReflectionPromotionRequest(candidate_id="missing"),
            org=_org(),
            ctx=_ctx(),
        )

    assert exc.value.status_code == 404
    audit.assert_awaited_once_with(
        action="memory.reflect.promote",
        user_id="user-123",
        organization_id="org-1",
        request=None,
        memory_scope=None,
        scope_key=None,
        project_id=None,
        source_surface="reflection_promote",
        source_ids=["missing"],
        derived_ids=[],
        policy_allowed=None,
        policy_reason="candidate_not_found",
        details={
            "action_succeeded": False,
            "domain": None,
            "related_to_count": 0,
            "review_state": "missing",
        },
    )


@pytest.mark.asyncio
async def test_a_truncated_projection_walk_says_the_correction_was_partial(
    correction_memberships,
) -> None:
    """The lineage walk stopping early is a partial write, not a complete one.

    A capture with more projected rows than the walk's page ceiling admits
    leaves some of them servable. The caller is told `applied: true` either
    way, so the qualifier is the only signal that the retirement did not reach
    everything it was supposed to.
    """

    org = _org()
    memory = _memory(id="memory-1", organization_id=str(org.id), source_id="source-1")
    updated = _memory(
        id="memory-1",
        organization_id=str(org.id),
        source_id="source-1",
        review_state="pending",
    )
    preview = MemoryCorrectionPreview(
        allowed=True,
        source_id="memory-1",
        action="mark_wrong",
        reason="wrong",
        target_lifecycle_state="contested",
        target_lifecycle_flags=[],
        affected_source_ids=["memory-1"],
        affected_derived_ids=[],
        reversible=True,
        recall_impact={"excluded_from_recall": True},
        synthesis_impact={"excluded_from_synthesis": True},
        audit_action="memory.correction.mark_wrong",
    )
    updated.revision = 2
    result = MemoryCorrectionResult(
        applied=True,
        preview=preview,
        updated_memory=updated,
        affected_entity_ids=["entity-1"],
        projection_walk_truncated=True,
    )

    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_sources.apply_memory_correction",
            AsyncMock(return_value=result),
        ),
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
    ):
        response = await apply_memory_correction_route(
            "memory-1",
            MemoryCorrectionRequest(action="mark_wrong", reason="wrong"),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(org_role=OrganizationRole.OWNER),
        )

    assert response.recall_impact["projection_walk_truncated"] is True
    assert response.recall_impact["partially_applied"] is True


@pytest.mark.asyncio
async def test_remember_raw_forwards_source_memberships_and_credential_grants() -> None:
    org = _org()
    grants = {api_key_memory_scope_key("private", "user-123")}
    ctx = _ctx(api_key_memory_scope_keys=grants)
    with (
        patch(
            "sibyl.api.routes.memory_raw.remember_raw_memory",
            AsyncMock(return_value=_memory(organization_id=str(org.id))),
        ) as remember,
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"source-project", "other-project"}),
        ) as projects,
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_team_scope_keys",
            AsyncMock(return_value={"source-team"}),
        ) as teams,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
        patch("sibyl.api.routes.memory_raw.publish_raw_capture_changed", AsyncMock()),
    ):
        await remember_raw(
            RawMemoryRememberRequest(
                raw_content="Private note derived from shared source material.",
                metadata={"raw_source_ids": ["source-capture"]},
            ),
            http_request=_http_request(),
            org=org,
            ctx=ctx,
        )
    projects.assert_awaited_once_with(ctx)
    teams.assert_awaited_once_with(ctx)
    assert remember.await_args.kwargs["accessible_projects"] == {"source-project", "other-project"}
    assert remember.await_args.kwargs["accessible_teams"] == {"source-team"}
    assert remember.await_args.kwargs["allowed_memory_scope_keys"] == grants


@pytest.mark.asyncio
async def test_preview_memory_correction_answers_a_revision_conflict_with_409(
    correction_memberships,
) -> None:
    """The preview route shares the apply route's error handling, not a bare 500."""
    from sibyl_core.errors import RevisionConflictError

    org = _org()
    memory = _memory(id="memory-1", organization_id=str(org.id), source_id="source-1")

    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_sources.preview_memory_correction",
            AsyncMock(side_effect=RevisionConflictError("memory-1", 2, 3)),
        ),
        pytest.raises(HTTPException) as excinfo,
    ):
        await preview_memory_correction_route(
            "memory-1",
            MemoryCorrectionRequest(action="hide", reason="outdated"),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(org_role=OrganizationRole.OWNER),
        )

    from sibyl.api.errors import http_exception_payload

    assert excinfo.value.status_code == 409
    payload = http_exception_payload(excinfo.value, "req_test")
    assert payload["error"] == "revision_conflict"
    assert payload["details"] == {"expected": "2", "actual": "3"}


@pytest.mark.asyncio
async def test_apply_memory_correction_names_both_revisions_on_a_conflict(
    correction_memberships,
) -> None:
    """A client pinned to a stale revision needs to know it, not retry blind."""
    from sibyl.api.errors import http_exception_payload
    from sibyl_core.errors import RevisionConflictError

    org = _org()
    memory = _memory(id="memory-1", organization_id=str(org.id), source_id="source-1")

    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_sources.apply_memory_correction",
            AsyncMock(side_effect=RevisionConflictError("memory-1", 3, 4)),
        ),
        pytest.raises(HTTPException) as excinfo,
    ):
        await apply_memory_correction_route(
            "memory-1",
            MemoryCorrectionRequest(action="hide", reason="outdated", expected_revision=3),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(org_role=OrganizationRole.OWNER),
        )

    assert excinfo.value.status_code == 409
    payload = http_exception_payload(excinfo.value, "req_test")
    assert payload["error"] == "revision_conflict"
    assert "revision 3" in str(payload["message"])
    assert "revision 4" in str(payload["message"])
    assert payload["details"] == {"expected": "3", "actual": "4"}


@pytest.mark.asyncio
async def test_correction_preview_honors_an_explicit_expected_revision(correction_memberships):
    """A stale explicit expectation is refused by the read-only preview too."""
    from sibyl.api.errors import http_exception_payload

    org = _org()
    memory = _memory(id="memory-1", organization_id=str(org.id), source_id="source-1")
    preview = MemoryCorrectionPreview(
        allowed=True,
        source_id="memory-1",
        action="hide",
        reason="same_scope_write_allowed",
        target_lifecycle_state="active",
        target_lifecycle_flags=["hidden"],
        affected_source_ids=["memory-1"],
        affected_derived_ids=[],
        reversible=True,
        recall_impact={},
        synthesis_impact={},
        audit_action="memory.correction.hide",
        metadata={"observed_revision": 4},
    )
    with (
        patch("sibyl.api.routes.memory_auth.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl.api.routes.memory_sources.preview_memory_correction",
            AsyncMock(return_value=preview),
        ),
        pytest.raises(HTTPException) as excinfo,
    ):
        await preview_memory_correction_route(
            "memory-1",
            MemoryCorrectionRequest(action="hide", reason="outdated", expected_revision=3),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(org_role=OrganizationRole.OWNER),
        )
    assert excinfo.value.status_code == 409
    assert http_exception_payload(excinfo.value, "req_test")["details"] == {
        "expected": "3",
        "actual": "4",
    }


@pytest.mark.asyncio
async def test_remember_raw_without_a_scope_lands_in_a_shared_project() -> None:
    from sibyl_core.auth.memory_policy import DefaultWriteScope

    org = _org()
    resolved = DefaultWriteScope(MemoryScope.PROJECT, "project_oncall", "default_scope_project")
    with (
        patch(
            "sibyl.api.routes.memory_auth.resolve_capture_default_scope",
            AsyncMock(return_value=resolved),
        ) as resolve,
        patch("sibyl.api.routes.memory_auth.authorize_project_scope_write", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_auth.list_accessible_project_graph_ids",
            AsyncMock(return_value={"project_oncall"}),
        ),
        patch(
            "sibyl.api.routes.memory_raw.remember_raw_memory",
            AsyncMock(
                return_value=_memory(
                    organization_id=str(org.id),
                    memory_scope=MemoryScope.PROJECT,
                    scope_key="project_oncall",
                )
            ),
        ) as remember,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()) as audit,
        patch("sibyl.api.routes.memory_raw.publish_raw_capture_changed", AsyncMock()),
    ):
        response = await remember_raw(
            RawMemoryRememberRequest(
                raw_content="Checkout 500s trace to the payments pool.",
                metadata={"project_id": "project_oncall"},
            ),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(),
        )

    assert resolve.await_args.kwargs["project_id"] == "project_oncall"
    assert remember.await_args.kwargs["memory_scope"] == "project"
    assert remember.await_args.kwargs["scope_key"] == "project_oncall"
    assert response.memory_scope == "project"
    assert response.scope_resolution == "default_scope_project"
    assert audit.await_args.kwargs["details"]["scope_resolution"] == "default_scope_project"


@pytest.mark.asyncio
async def test_remember_raw_with_an_explicit_scope_ignores_the_project_default() -> None:
    org = _org()
    with (
        patch("sibyl.api.routes.memory_auth.resolve_capture_default_scope", AsyncMock()) as resolve,
        patch(
            "sibyl.api.routes.memory_raw.remember_raw_memory",
            AsyncMock(return_value=_memory(organization_id=str(org.id))),
        ) as remember,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
        patch("sibyl.api.routes.memory_raw.publish_raw_capture_changed", AsyncMock()),
    ):
        response = await remember_raw(
            RawMemoryRememberRequest(
                raw_content="My own shell alias, not the team's business.",
                memory_scope="private",
                metadata={"project_id": "project_oncall"},
            ),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(),
        )

    resolve.assert_not_awaited()
    assert remember.await_args.kwargs["memory_scope"] == "private"
    assert response.scope_resolution is None


@pytest.mark.asyncio
async def test_remember_raw_diary_never_consults_the_project_default() -> None:
    org = _org()
    with (
        patch(
            "sibyl.api.routes.memory_auth.get_project_default_memory_scope", AsyncMock()
        ) as lookup,
        patch("sibyl.api.routes.memory_auth.authorize_project_filter", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_raw.remember_raw_memory",
            AsyncMock(return_value=_memory(organization_id=str(org.id))),
        ) as remember,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
        patch("sibyl.api.routes.memory_raw.publish_raw_capture_changed", AsyncMock()),
    ):
        await remember_raw(
            RawMemoryRememberRequest(
                raw_content="Diary: the deploy felt shaky.",
                diary=True,
                agent_id="oncall-agent",
                project_id="project_oncall",
            ),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(),
        )

    lookup.assert_not_awaited()
    assert remember.await_args.kwargs["memory_scope"] == "private"


@pytest.mark.asyncio
async def test_remember_raw_refuses_a_scope_key_without_a_scope() -> None:
    with (
        patch("sibyl.api.routes.memory_raw.remember_raw_memory", AsyncMock()) as remember,
        pytest.raises(HTTPException) as exc_info,
    ):
        await remember_raw(
            RawMemoryRememberRequest(raw_content="note", scope_key="team-uuid"),
            http_request=_http_request(),
            org=_org(),
            ctx=_ctx(),
        )

    assert exc_info.value.status_code == 422
    remember.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["project", "team"])
@pytest.mark.parametrize("named_in", ["project_id", "metadata"])
async def test_remember_raw_refuses_a_scope_key_for_another_project(scope, named_in) -> None:
    """The graph row of this capture is refused, so the note must not land before it.

    A team note names a team as its key, whichever project it was written in.
    """
    org = _org()
    project = {"project_id": "project_checkout"}
    request = RawMemoryRememberRequest(
        raw_content="Rotate the key",
        memory_scope=scope,
        scope_key="project_chosen",
        **(project if named_in == "project_id" else {"metadata": project}),
    )
    allowed = SimpleNamespace(allowed=True, reason="allowed", scope_key="project_chosen")
    with (
        patch("sibyl.api.routes.memory_auth.verify_entity_project_access", AsyncMock()),
        patch(
            "sibyl.api.routes.memory_auth.authorize_memory_policy", AsyncMock(return_value=allowed)
        ),
        patch(
            "sibyl.api.routes.memory_raw.remember_raw_memory",
            AsyncMock(return_value=_memory(organization_id=str(org.id))),
        ) as remember,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
        patch("sibyl.api.routes.memory_raw.publish_raw_capture_changed", AsyncMock()),
    ):
        write = remember_raw(request, http_request=_http_request(), org=org, ctx=_ctx())
        if scope == "team":
            await write
            remember.assert_awaited_once()
            return
        with pytest.raises(HTTPException) as refused:
            await write

    assert (refused.value.status_code, refused.value.detail) == (400, "project_scope_key_mismatch")
    remember.assert_not_awaited()


@pytest.mark.asyncio
async def test_remember_raw_stamps_a_validated_expiry() -> None:
    org = _org()
    before = datetime.now(UTC)
    with (
        patch(
            "sibyl.api.routes.memory_raw.remember_raw_memory",
            AsyncMock(return_value=_memory(organization_id=str(org.id), source_id="incident")),
        ) as remember,
        patch("sibyl.api.routes.memory_auth.log_memory_audit_event", AsyncMock()),
        patch("sibyl.api.routes.memory_raw.publish_raw_capture_changed", AsyncMock()),
    ):
        await remember_raw(
            RawMemoryRememberRequest(
                title="Checkout outage",
                raw_content="Checkout is down; hold every deploy.",
                source_id="incident",
                expires_in="2h",
                metadata={"expires_at": "2099-01-01T00:00:00Z"},
            ),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(),
        )

    kwargs = remember.await_args.kwargs
    expires_at = kwargs["expires_at"]
    assert timedelta(hours=2) - timedelta(seconds=5) <= expires_at - before
    assert expires_at - before <= timedelta(hours=2, seconds=5)


@pytest.mark.asyncio
@pytest.mark.parametrize("expires_in", ["45d", "soon", "10s"])
async def test_remember_raw_rejects_an_expiry_outside_the_cap(expires_in: str) -> None:
    org = _org()
    remember = AsyncMock()
    with (
        patch("sibyl.api.routes.memory_raw.remember_raw_memory", remember),
        pytest.raises(HTTPException) as raised,
    ):
        await remember_raw(
            RawMemoryRememberRequest(
                title="Outage",
                raw_content="Body",
                expires_in=expires_in,
            ),
            http_request=_http_request(),
            org=org,
            ctx=_ctx(),
        )

    assert raised.value.status_code == 400
    remember.assert_not_awaited()
