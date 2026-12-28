from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock

import pytest

from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.reflection import (
    ReflectionCandidate,
    memory_lifecycle_from_metadata,
    reflection_findings_from_metadata,
)
from sibyl_core.services import memory_correction as correction_module
from sibyl_core.services import memory_lifecycle as lifecycle_module
from sibyl_core.services import memory_reflection as reflection_module
from sibyl_core.services import memory_sharing as sharing_module
from sibyl_core.services.content_models import raw_memory_matches_as_of
from sibyl_core.services.memory import (
    ReflectionWriteResult,
    apply_memory_correction,
    preview_memory_access,
    preview_memory_correction,
    preview_memory_share,
    preview_raw_memory_promotion,
    preview_reflection_candidate_promotion,
    promote_raw_memory,
    promote_reflection_candidate_review,
    share_memory,
)
from sibyl_core.services.surreal_content import MemoryScope, RawMemory
from sibyl_core.tools.responses import AddResponse


@pytest.fixture(autouse=True)
def promotion_snapshots(monkeypatch):
    """Adapt this module's mocked content rows to its mocked source ledger."""
    from sibyl_core.memory_pipeline.observations import (
        SourceIdentity,
        SourceKind,
        SourceObservation,
        evidence_hash,
    )
    from sibyl_core.services.source_state_store import RawSourceSnapshot

    async def snapshot(organization_id, memory_id, module=reflection_module):
        memory = await module.get_raw_memory(organization_id=organization_id, memory_id=memory_id)
        if memory is None:
            return None
        return RawSourceSnapshot(
            memory,
            SourceObservation(
                SourceIdentity(organization_id, SourceKind.RAW_CAPTURE, memory.id),
                1,
                evidence_hash(memory.raw_content),
                memory.revision,
                True,
            ),
        )

    monkeypatch.setattr(reflection_module, "load_promotion_source", snapshot)
    monkeypatch.setattr(
        sharing_module,
        "load_promotion_source",
        lambda org, memory_id: snapshot(org, memory_id, sharing_module),
    )
    from sibyl_core.services import memory_derivations
    from sibyl_core.services.source_observations import SourceUnavailableError, observe_raw_capture

    async def authorized_snapshot(source, authority, *, organization_id):
        result = await snapshot(organization_id, source.id)
        if result is None:
            raise SourceUnavailableError()
        observe_raw_capture(result.memory, authority)
        return result

    monkeypatch.setattr(memory_derivations, "load_authorized_source_snapshot", authorized_snapshot)
    monkeypatch.setattr(memory_derivations, "load_raw_derivation", AsyncMock(return_value=None))


def _raw_review_candidate(**overrides: object) -> RawMemory:
    values = {
        "id": "candidate-1",
        "organization_id": "org-1",
        "source_id": "source-1",
        "principal_id": "user-1",
        "memory_scope": MemoryScope.PRIVATE,
        "scope_key": None,
        "review_state": "pending",
        "entity_type": "decision",
        "title": "Decision: Promote review candidates",
        "raw_content": "We decided review candidates need explicit promotion.",
        "tags": ["reflection", "decision"],
        "metadata": {
            "capture_surface": "reflection_candidate",
            "remember_kind": "decision",
            "reflection_reason": "captures a durable decision",
            "confidence": 0.86,
            "raw_source_ids": ["source-1"],
            "suggested_memory_scope": "private",
            "suggested_scope_key": None,
            "domain": "sibyl",
        },
        "provenance": {"raw_source_ids": ["source-1"]},
        "capture_surface": "reflection_candidate",
        "captured_at": datetime(2026, 5, 12, 12, 0, 0, tzinfo=UTC),
        "created_at": datetime(2026, 5, 12, 12, 0, 0, tzinfo=UTC),
    }
    values.update(overrides)
    values.setdefault("observed_revision", values.get("revision", 1))
    return RawMemory(**values)


def _raw_import_memory(**overrides: object) -> RawMemory:
    values = {
        "id": "raw-1",
        "organization_id": "org-1",
        "source_id": "mailbox:thread-1",
        "principal_id": "user-1",
        "memory_scope": MemoryScope.PRIVATE,
        "scope_key": None,
        "review_state": "pending",
        "entity_type": "episode",
        "title": "Mailbox thread",
        "raw_content": "Bliss and Nova discussed the import promotion path.",
        "tags": ["mailbox"],
        "metadata": {
            "domain": "sibyl",
            "participants": ["bliss@example.com", "nova@example.com"],
        },
        "provenance": {"source_type": "email"},
        "capture_surface": "raw_memory",
        "captured_at": datetime(2026, 5, 12, 12, 0, 0, tzinfo=UTC),
        "created_at": datetime(2026, 5, 12, 12, 0, 0, tzinfo=UTC),
    }
    values.update(overrides)
    values.setdefault("observed_revision", values.get("revision", 1))
    return RawMemory(**values)


@pytest.mark.asyncio
async def test_preview_review_candidate_returns_policy_grounded_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _raw_review_candidate(
        metadata={
            **_raw_review_candidate().metadata,
            "suggested_memory_scope": "project",
            "suggested_scope_key": "project_123",
        }
    )
    source = _raw_review_candidate(id="source-1")
    monkeypatch.setattr(
        reflection_module,
        "get_raw_memory",
        AsyncMock(side_effect=[candidate, source]),
    )
    persist = AsyncMock()
    save = AsyncMock()
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", persist)
    monkeypatch.setattr(reflection_module, "save_raw_memory", save)

    result = await preview_reflection_candidate_promotion(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        project="project_123",
        accessible_projects={"project_123"},
    )

    assert result.allowed
    assert result.reason == "promotion_preview_allowed"
    assert result.memory_scope is MemoryScope.PROJECT
    assert result.scope_key == "project_123"
    assert result.raw_source_ids == ["source-1"]
    assert result.metadata is not None
    assert result.metadata["policy_reasons"] == [
        "same_scope_reflect_allowed",
        "same_scope_write_allowed",
    ]
    assert result.metadata["input_scopes"] == [
        {"id": "candidate-1", "memory_scope": "private", "scope_key": None},
        {"id": "source-1", "memory_scope": "private", "scope_key": None},
    ]
    persist.assert_not_awaited()
    save.assert_not_awaited()


@pytest.mark.asyncio
async def test_preview_review_candidate_returns_missing_without_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reflection_module, "get_raw_memory", AsyncMock(return_value=None))
    persist = AsyncMock()
    save = AsyncMock()
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", persist)
    monkeypatch.setattr(reflection_module, "save_raw_memory", save)

    result = await preview_reflection_candidate_promotion(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
    )

    assert not result.allowed
    assert result.reason == "candidate_not_found"
    assert result.raw_source_ids == []
    persist.assert_not_awaited()
    save.assert_not_awaited()


@pytest.mark.parametrize(
    ("source_state", "missing", "reason"),
    [
        ("available", True, "source_not_recallable"),
        ("revoked", False, "source_not_recallable"),
        ("other_owner", True, "principal_mismatch"),
    ],
)
async def test_preview_review_source_completeness_preserves_lifecycle_and_owner_denials(
    monkeypatch: pytest.MonkeyPatch, source_state: str, missing: bool, reason: str
) -> None:
    source_ids = ["source-1", "missing"] if missing else ["source-1"]
    candidate = _raw_review_candidate(
        metadata={**_raw_review_candidate().metadata, "raw_source_ids": source_ids}
    )
    source = _raw_import_memory(
        id="source-1",
        principal_id="other-user" if source_state == "other_owner" else "user-1",
        metadata={"lifecycle_state": "revoked"} if source_state == "revoked" else {},
    )
    monkeypatch.setattr(
        reflection_module, "get_raw_memory", AsyncMock(side_effect=[candidate, source, None])
    )
    reserve = AsyncMock()
    monkeypatch.setattr(reflection_module, "_reserve_promotion", reserve)

    result = await preview_reflection_candidate_promotion(
        candidate_id=candidate.id,
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        accessible_projects={"project_123"},
    )

    assert not result.allowed
    assert result.reason == reason
    assert result.raw_source_ids == source_ids
    reserve.assert_not_awaited()


@pytest.mark.parametrize(
    ("source_id", "declared"),
    [
        ("reflection:input:0123456789abcde", ["reflection:input:0123456789abcde"]),
        ("reflection:input:0123456789abcdef0", ["reflection:input:0123456789abcdef0"]),
        ("reflection:input:0123456789abcdeg", ["reflection:input:0123456789abcdeg"]),
        ("reflection:input:0123456789ABCDEF", ["reflection:input:0123456789ABCDEF"]),
        ("reflection:input:0123456789abcdef\n", ["reflection:input:0123456789abcdef\n"]),
        ("retained-source", ["reflection:input:0123456789abcdef"]),
        (
            "reflection:input:0123456789abcdef",
            ["reflection:input:0123456789abcdef", "reflection:input:fedcba9876543210"],
        ),
        (
            "reflection:input:0123456789abcdef",
            ["reflection:input:0123456789abcdef", "missing-retained-source"],
        ),
    ],
)
async def test_review_input_anchor_does_not_exempt_other_or_malformed_sources(
    monkeypatch: pytest.MonkeyPatch, source_id: str, declared: list[str]
) -> None:
    candidate = _raw_review_candidate(
        source_id=source_id,
        metadata={**_raw_review_candidate().metadata, "raw_source_ids": declared},
    )
    monkeypatch.setattr(
        reflection_module,
        "get_raw_memory",
        AsyncMock(
            side_effect=lambda **kwargs: candidate if kwargs["memory_id"] == candidate.id else None
        ),
    )
    result = await preview_reflection_candidate_promotion(
        candidate_id=candidate.id,
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="private",
    )
    assert not result.allowed
    assert result.reason == "source_not_recallable"


@pytest.mark.parametrize(
    ("source_state", "reason"),
    [("revoked", "source_not_recallable"), ("other_owner", "principal_mismatch")],
)
async def test_present_input_anchor_rows_still_require_lifecycle_and_ownership(
    monkeypatch: pytest.MonkeyPatch, source_state: str, reason: str
) -> None:
    anchor = "reflection:input:0123456789abcdef"
    candidate = _raw_review_candidate(
        source_id=anchor,
        metadata={**_raw_review_candidate().metadata, "raw_source_ids": [anchor]},
    )
    source = _raw_import_memory(
        id=anchor,
        principal_id="other-user" if source_state == "other_owner" else "user-1",
        metadata={"lifecycle_state": "revoked"} if source_state == "revoked" else {},
    )
    monkeypatch.setattr(
        reflection_module, "get_raw_memory", AsyncMock(side_effect=[candidate, source])
    )
    result = await preview_reflection_candidate_promotion(
        candidate_id=candidate.id,
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="private",
    )
    assert not result.allowed
    assert result.reason == reason


@pytest.mark.asyncio
async def test_preview_raw_memory_promotion_uses_write_policy_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_import_memory()
    monkeypatch.setattr(reflection_module, "get_raw_memory", AsyncMock(return_value=memory))
    persist = AsyncMock()
    save = AsyncMock()
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", persist)
    monkeypatch.setattr(reflection_module, "save_raw_memory", save)

    result = await preview_raw_memory_promotion(
        raw_memory_id="raw-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        project="project_123",
        accessible_projects={"project_123"},
    )

    assert result.allowed
    assert result.reason == "promotion_preview_allowed"
    assert result.memory_scope is MemoryScope.PROJECT
    assert result.scope_key == "project_123"
    assert result.raw_source_ids == ["raw-1"]
    assert result.metadata is not None
    assert result.metadata["source_family"] == "raw_memory"
    assert result.metadata["input_scopes"] == [
        {"id": "raw-1", "memory_scope": "private", "scope_key": None}
    ]
    persist.assert_not_awaited()
    save.assert_not_awaited()


@pytest.mark.asyncio
async def test_share_preview_denies_organization_target_without_writing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _raw_review_candidate(id="source-1")
    monkeypatch.setattr(sharing_module, "get_raw_memory", AsyncMock(return_value=source))

    result = await preview_memory_share(
        source_ids=["source-1"],
        organization_id="org-1",
        principal_id="user-1",
        target_scope="organization",
    )

    assert not result.allowed
    assert result.reason == "scope_not_enabled"
    assert result.target_scope is MemoryScope.ORGANIZATION
    assert result.source_ids == ["source-1"]
    assert result.visible_source_ids == ["source-1"]
    assert result.denied_source_ids == []
    assert result.redacted_count == 0
    assert result.hidden_but_relevant_count == 0
    assert result.metadata is not None
    assert result.metadata["policy_reasons"] == [
        "scope_not_enabled",
        "private_principal_bound",
    ]


@pytest.mark.asyncio
async def test_share_preview_redacts_unreadable_and_missing_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _raw_review_candidate(id="source-1", principal_id="other-user")
    monkeypatch.setattr(
        sharing_module,
        "get_raw_memory",
        AsyncMock(side_effect=[source, None]),
    )

    result = await preview_memory_share(
        source_ids=["source-1", "missing-1"],
        organization_id="org-1",
        principal_id="user-1",
        target_scope="shared",
    )

    assert not result.allowed
    assert result.reason == "scope_not_enabled"
    assert result.visible_source_ids == []
    assert result.denied_source_ids == ["source-1", "missing-1"]
    assert result.missing_source_ids == ["missing-1"]
    assert result.redacted_count == 1
    assert result.hidden_but_relevant_count == 1
    assert result.metadata is not None
    assert result.metadata["input_scopes"] == []
    assert result.metadata["missing_source_ids"] == ["missing-1"]
    assert result.metadata["source_denial_reasons"] == {
        "source-1": "principal_mismatch",
        "missing-1": "source_not_found",
    }
    assert result.metadata["policy_reasons"] == [
        "scope_not_enabled",
        "principal_mismatch",
        "source_not_found",
    ]


@pytest.mark.asyncio
async def test_access_preview_uses_selected_project_space_as_membership(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_memory = _raw_review_candidate(
        id="raw-1",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        principal_id="user-2",
    )
    list_memories = AsyncMock(return_value=[raw_memory])
    monkeypatch.setattr(sharing_module, "list_raw_memories_for_scope", list_memories)

    result = await preview_memory_access(
        organization_id="org-1",
        actor_user_id="user-1",
        target_principal_type="agent",
        target_principal_id="agent:nova",
        memory_spaces=[
            {
                "id": "space-1",
                "memory_scope": "project",
                "scope_key": "project_123",
                "state": "active",
            }
        ],
        limit=25,
    )

    assert result.allowed
    assert result.reason == "access_preview_allowed"
    assert result.visible_source_ids == ["raw-1"]
    assert result.metadata is not None
    assert result.metadata["access_state"] == "allowed"
    assert result.metadata["policy_reasons"] == ["project_access_verified"]
    list_memories.assert_awaited_once_with(
        organization_id="org-1",
        principal_id="user-1",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        agent_id=None,
        limit=100,
        include_lifecycle_hidden=True,
    )


@pytest.mark.asyncio
async def test_access_preview_denies_disabled_space_without_listing_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    list_memories = AsyncMock()
    monkeypatch.setattr(sharing_module, "list_raw_memories_for_scope", list_memories)

    result = await preview_memory_access(
        organization_id="org-1",
        actor_user_id="user-1",
        target_principal_type="agent",
        target_principal_id="agent:nova",
        memory_spaces=[
            {
                "id": "space-1",
                "memory_scope": "team",
                "scope_key": "team_123",
                "state": "disabled",
                "disabled_reason": "scope_not_enabled",
            }
        ],
    )

    assert not result.allowed
    assert result.reason == "scope_not_enabled"
    assert result.visible_source_ids == []
    assert result.redacted_count == 1
    assert result.hidden_but_relevant_count == 1
    assert result.metadata is not None
    assert result.metadata["access_state"] == "denied"
    assert result.metadata["denied_memory_space_ids"] == ["space-1"]
    list_memories.assert_not_awaited()


@pytest.mark.asyncio
async def test_access_preview_keeps_denials_after_source_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_memory = _raw_review_candidate(
        id="raw-1",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        principal_id="user-2",
    )
    list_memories = AsyncMock(return_value=[raw_memory])
    monkeypatch.setattr(sharing_module, "list_raw_memories_for_scope", list_memories)

    result = await preview_memory_access(
        organization_id="org-1",
        actor_user_id="user-1",
        target_principal_type="agent",
        target_principal_id="agent:nova",
        memory_spaces=[
            {
                "id": "space-1",
                "memory_scope": "project",
                "scope_key": "project_123",
                "state": "active",
            },
            {
                "id": "space-2",
                "memory_scope": "team",
                "scope_key": "team_123",
                "state": "disabled",
                "disabled_reason": "scope_not_enabled",
            },
        ],
        limit=1,
    )

    assert not result.allowed
    assert result.reason == "scope_not_enabled"
    assert result.visible_source_ids == ["raw-1"]
    assert result.redacted_count == 1
    assert result.metadata is not None
    assert result.metadata["access_state"] == "partial"
    assert result.metadata["denied_memory_space_ids"] == ["space-2"]
    assert result.metadata["policy_reasons"] == [
        "project_access_verified",
        "scope_not_enabled",
    ]


@pytest.mark.asyncio
async def test_access_preview_counts_lifecycle_hidden_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hidden_memory = _raw_review_candidate(
        id="hidden-1",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        principal_id="user-2",
        review_state="hidden",
    )
    visible_memory = _raw_review_candidate(
        id="visible-1",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
        principal_id="user-2",
    )
    list_memories = AsyncMock(return_value=[hidden_memory, visible_memory])
    monkeypatch.setattr(sharing_module, "list_raw_memories_for_scope", list_memories)

    result = await preview_memory_access(
        organization_id="org-1",
        actor_user_id="user-1",
        target_principal_type="agent",
        target_principal_id="agent:nova",
        memory_spaces=[
            {
                "id": "space-1",
                "memory_scope": "project",
                "scope_key": "project_123",
                "state": "active",
            }
        ],
        limit=5,
    )

    assert not result.allowed
    assert result.reason == "lifecycle_hidden"
    assert result.visible_source_ids == ["visible-1"]
    assert result.denied_source_ids == ["hidden-1"]
    assert result.redacted_count == 1
    assert result.metadata is not None
    assert result.metadata["access_state"] == "partial"
    assert result.metadata["lifecycle_hidden_source_ids"] == ["hidden-1"]


@pytest.mark.asyncio
async def test_memory_correction_preview_requires_supersede_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_review_candidate(id="source-1")
    monkeypatch.setattr(correction_module, "get_raw_memory", AsyncMock(return_value=memory))
    monkeypatch.setattr(correction_module, "get_raw_memory_by_source_id", AsyncMock())

    result = await preview_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="supersede",
    )

    assert not result.allowed
    assert result.reason == "missing_replacement_source"
    assert result.target_lifecycle_state == "superseded"
    assert result.target_lifecycle_flags == []


@pytest.mark.asyncio
async def test_memory_correction_preview_treats_deferred_review_as_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_review_candidate(id="source-1", review_state="deferred")
    monkeypatch.setattr(correction_module, "get_raw_memory", AsyncMock(return_value=memory))
    monkeypatch.setattr(correction_module, "get_raw_memory_by_source_id", AsyncMock())

    result = await preview_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="hide",
    )

    assert result.allowed
    assert result.target_lifecycle_state == "active"
    assert result.target_lifecycle_flags == ["hidden"]


@pytest.mark.asyncio
async def test_memory_correction_preview_fails_closed_for_unknown_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_review_candidate(
        id="source-1",
        metadata={"lifecycle_state": "bogus"},
    )
    monkeypatch.setattr(correction_module, "get_raw_memory", AsyncMock(return_value=memory))
    monkeypatch.setattr(correction_module, "get_raw_memory_by_source_id", AsyncMock())

    result = await preview_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="redact",
    )

    assert result.allowed
    assert result.target_lifecycle_state == "contested"
    assert result.target_lifecycle_flags == ["redacted"]


@pytest.mark.asyncio
async def test_apply_memory_correction_marks_hidden_and_preserves_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_review_candidate(
        id="source-1",
        principal_id="user-1",
        metadata={"correction_history": [{"action": "mark_stale"}]},
    )
    save_raw_memory = AsyncMock(side_effect=lambda updated, **_kwargs: updated)
    monkeypatch.setattr(correction_module, "get_raw_memory", AsyncMock(return_value=memory))
    monkeypatch.setattr(correction_module, "get_raw_memory_by_source_id", AsyncMock())
    monkeypatch.setattr(correction_module, "save_raw_memory", save_raw_memory)

    result = await apply_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="hide",
        reason="No longer useful",
    )

    assert result.applied
    assert result.preview.allowed
    assert result.preview.audit_action == "memory.correction.hide"
    assert result.updated_memory is not None
    assert result.updated_memory.review_state == "pending"
    assert result.updated_memory.metadata["lifecycle_state"] == "active"
    assert result.updated_memory.metadata["lifecycle_flags"] == ["hidden"]
    assert result.updated_memory.metadata["lifecycle_reason"] == "No longer useful"
    lifecycle = memory_lifecycle_from_metadata(
        result.updated_memory.metadata,
        source_id="source-1",
        review_state=result.updated_memory.review_state,
    )
    findings = reflection_findings_from_metadata(result.updated_memory.metadata)
    assert lifecycle.state == "active"
    assert lifecycle.flags == ["hidden"]
    assert lifecycle.action == "hide"
    assert findings[-1].kind == "correction"
    assert findings[-1].target_source_id == "source-1"
    assert result.updated_memory.metadata["correction_history"][0] == {"action": "mark_stale"}
    assert result.updated_memory.metadata["correction_history"][1]["action"] == "hide"
    save_raw_memory.assert_awaited_once()

    assert save_raw_memory.await_args.kwargs["expected_revision"] == memory.revision


@pytest.mark.asyncio
async def test_apply_memory_correction_revises_content_and_preserves_prior_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_review_candidate(
        id="source-1",
        principal_id="user-1",
        raw_content="The original canonical body.",
        revision=4,
    )
    saved_memory = _raw_review_candidate(
        id="source-1",
        principal_id="user-1",
        raw_content="The corrected canonical body.",
        revision=5,
    )
    save_raw_memory = AsyncMock(return_value=saved_memory)
    monkeypatch.setattr(correction_module, "get_raw_memory", AsyncMock(return_value=memory))
    monkeypatch.setattr(correction_module, "get_raw_memory_by_source_id", AsyncMock())
    monkeypatch.setattr(correction_module, "save_raw_memory", save_raw_memory)

    result = await apply_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="revise",
        reason="The prior wording was misleading",
        revised_content="The corrected canonical body.",
        expected_revision=4,
    )

    assert result.applied
    assert result.preview.target_lifecycle_state == "active"
    assert result.preview.recall_impact["excluded_from_recall"] is False
    updated = save_raw_memory.await_args.args[0]
    assert updated.raw_content == "The corrected canonical body."
    assert updated.metadata["content_revisions"] == [
        {
            "revision": 4,
            "title": "Decision: Promote review candidates",
            "content": "The original canonical body.",
            "reason": "The prior wording was misleading",
            "created_at": updated.metadata["content_revisions"][0]["created_at"],
            "created_by_user_id": "user-1",
        }
    ]
    assert updated.metadata["correction_history"][-1]["action"] == "revise"
    assert updated.metadata["correction_history"][-1]["prior_revision"] == 4
    save_raw_memory.assert_awaited_once_with(updated, expected_revision=4, correction_due_at=ANY)


@pytest.mark.asyncio
async def test_memory_correction_rejects_private_memory_owned_by_another_principal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_review_candidate(id="source-1", principal_id="other-user")
    monkeypatch.setattr(correction_module, "get_raw_memory", AsyncMock(return_value=memory))
    monkeypatch.setattr(correction_module, "get_raw_memory_by_source_id", AsyncMock())

    result = await preview_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="mark_wrong",
        reason="Incorrect",
    )

    assert not result.allowed
    assert result.reason == "principal_mismatch"


@pytest.mark.asyncio
async def test_memory_correction_accepts_agent_facing_action_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_review_candidate(id="source-1", principal_id="user-1")
    monkeypatch.setattr(correction_module, "get_raw_memory", AsyncMock(return_value=memory))
    monkeypatch.setattr(correction_module, "get_raw_memory_by_source_id", AsyncMock())

    result = await preview_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="wrong",
        reason="Incorrect",
    )

    assert result.allowed
    assert result.action == "mark_wrong"


@pytest.mark.asyncio
async def test_memory_correction_preview_canonicalizes_supersede_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_review_candidate(id="source-1")
    replacement = _raw_review_candidate(id="replacement-1", source_id="external:replacement")
    monkeypatch.setattr(
        correction_module,
        "get_raw_memory",
        AsyncMock(side_effect=[memory, None]),
    )
    monkeypatch.setattr(
        correction_module,
        "get_raw_memory_by_source_id",
        AsyncMock(return_value=replacement),
    )

    result = await preview_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="supersede",
        replacement_source_id="external:replacement",
    )

    assert result.allowed
    assert result.metadata is not None
    assert result.metadata["replacement_source_id"] == "replacement-1"


@pytest.mark.asyncio
async def test_memory_correction_hides_inaccessible_reference_targets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_review_candidate(id="source-1", principal_id="user-1")
    replacement = _raw_review_candidate(id="replacement-1", principal_id="other-user")
    monkeypatch.setattr(
        correction_module,
        "get_raw_memory",
        AsyncMock(side_effect=[memory, replacement]),
    )
    monkeypatch.setattr(correction_module, "get_raw_memory_by_source_id", AsyncMock())

    result = await preview_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="superseded",
        replacement_source_id="replacement-1",
    )

    assert not result.allowed
    assert result.reason == "replacement_source_not_found"


@pytest.mark.asyncio
async def test_apply_supersede_persists_lineage_with_correction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_review_candidate(id="source-1", principal_id="user-1")
    replacement = _raw_review_candidate(id="replacement-1", principal_id="user-1")
    save_raw_memory = AsyncMock(side_effect=lambda updated, **_: updated)
    monkeypatch.setattr(
        correction_module,
        "get_raw_memory",
        AsyncMock(side_effect=[memory, replacement, memory]),
    )
    monkeypatch.setattr(correction_module, "get_raw_memory_by_source_id", AsyncMock())
    monkeypatch.setattr(correction_module, "save_raw_memory", save_raw_memory)

    result = await apply_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="superseded",
        reason="Replaced",
        replacement_source_id="replacement-1",
        expected_revision=1,
    )

    assert result.applied
    updated = save_raw_memory.await_args.args[0]
    save_raw_memory.assert_awaited_once_with(
        updated,
        expected_revision=1,
        superseded_by_memory_id="replacement-1",
        correction_due_at=ANY,
    )


@pytest.mark.asyncio
async def test_memory_correction_preview_rejects_self_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_review_candidate(id="source-1")
    monkeypatch.setattr(
        correction_module,
        "get_raw_memory",
        AsyncMock(side_effect=[memory, memory]),
    )
    monkeypatch.setattr(correction_module, "get_raw_memory_by_source_id", AsyncMock())

    result = await preview_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="mark_duplicate",
        duplicate_of_source_id="source-1",
    )

    assert not result.allowed
    assert result.reason == "duplicate_source_self_reference"


@pytest.mark.asyncio
async def test_apply_memory_correction_restore_preserves_prior_review_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_review_candidate(
        id="source-1",
        principal_id="user-1",
        review_state="hidden",
        metadata={
            "correction_history": [{"action": "hide"}],
            "hidden_at": "2026-05-14T12:00:00+00:00",
            "lifecycle_state": "hidden",
            "prior_review_state": "promoted",
        },
    )
    save_raw_memory = AsyncMock(side_effect=lambda updated, **_kwargs: updated)
    monkeypatch.setattr(correction_module, "get_raw_memory", AsyncMock(return_value=memory))
    monkeypatch.setattr(correction_module, "get_raw_memory_by_source_id", AsyncMock())
    monkeypatch.setattr(correction_module, "save_raw_memory", save_raw_memory)

    result = await apply_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="restore",
    )

    assert result.applied
    assert result.updated_memory is not None
    assert result.updated_memory.review_state == "promoted"
    assert result.updated_memory.metadata["correction_history"][1]["action"] == "restore"
    assert "prior_review_state" not in result.updated_memory.metadata
    assert "hidden_at" not in result.updated_memory.metadata
    lifecycle = memory_lifecycle_from_metadata(
        result.updated_memory.metadata,
        source_id="source-1",
        review_state=result.updated_memory.review_state,
    )
    findings = reflection_findings_from_metadata(result.updated_memory.metadata)
    assert lifecycle.state == "active"
    assert lifecycle.flags == []
    assert lifecycle.action == "restore"
    assert findings[-1].action == "restore"

    assert save_raw_memory.await_args.kwargs["expected_revision"] == memory.revision


@pytest.mark.asyncio
async def test_share_preview_allows_visible_project_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _raw_review_candidate(
        id="source-1",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
    )
    monkeypatch.setattr(sharing_module, "get_raw_memory", AsyncMock(return_value=source))

    result = await preview_memory_share(
        source_ids=["source-1"],
        organization_id="org-1",
        principal_id="user-1",
        target_scope="shared",
        accessible_projects={"project_123"},
    )

    assert not result.allowed
    assert result.reason == "scope_not_enabled"
    assert result.visible_source_ids == ["source-1"]
    assert result.denied_source_ids == []
    assert result.missing_source_ids == []
    assert result.metadata is not None
    assert result.metadata["input_scopes"] == [
        {
            "id": "source-1",
            "memory_scope": "project",
            "scope_key": "project_123",
        }
    ]
    assert result.metadata["policy_reasons"] == [
        "scope_not_enabled",
        "project_access_verified",
    ]


@pytest.mark.asyncio
async def test_share_preview_cross_org_remains_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _raw_review_candidate(id="source-1")
    monkeypatch.setattr(sharing_module, "get_raw_memory", AsyncMock(return_value=source))

    result = await preview_memory_share(
        source_ids=["source-1"],
        organization_id="org-1",
        principal_id="user-1",
        target_scope="project",
        target_scope_key="project_123",
        recipient_organization_id="org-2",
        accessible_projects={"project_123"},
    )

    assert not result.allowed
    assert result.reason == "scope_not_enabled"
    assert result.target_scope is MemoryScope.PROJECT
    assert result.visible_source_ids == ["source-1"]
    assert result.metadata is not None
    assert result.metadata["cross_organization"] is True
    assert result.metadata["target_policy_reason"] == "scope_not_enabled"


@pytest.mark.asyncio
async def test_share_preview_redacts_sources_for_unverified_team_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    get_raw = AsyncMock()
    monkeypatch.setattr(sharing_module, "get_raw_memory", get_raw)

    result = await preview_memory_share(
        source_ids=["private-source", "project-source"],
        organization_id="org-1",
        principal_id="user-1",
        target_scope="team",
        target_scope_key="team_123",
        accessible_teams={"team_other"},
    )

    assert not result.allowed
    assert result.reason == "unverified_membership"
    assert result.visible_source_ids == []
    assert result.denied_source_ids == ["private-source", "project-source"]
    assert result.redacted_count == 2
    assert result.hidden_but_relevant_count == 2
    assert result.metadata is not None
    assert result.metadata["visible_count"] == 0
    assert result.metadata["source_denial_reasons"] == {
        "private-source": "unverified_membership",
        "project-source": "unverified_membership",
    }
    get_raw.assert_not_awaited()


@pytest.mark.parametrize(
    ("source", "expected_reason", "kwargs"),
    [
        (
            _raw_import_memory(id="private-source", principal_id="other-user"),
            "principal_mismatch",
            {},
        ),
        (
            _raw_import_memory(
                id="delegated-source",
                memory_scope=MemoryScope.DELEGATED,
                scope_key="delegation_123",
            ),
            "unverified_membership",
            {},
        ),
        (
            _raw_import_memory(
                id="project-source",
                memory_scope=MemoryScope.PROJECT,
                scope_key="project_123",
            ),
            "unverified_membership",
            {"accessible_projects": {"project_other"}},
        ),
    ],
)
@pytest.mark.asyncio
async def test_share_preview_redacts_unauthorized_sources_for_team_target(
    monkeypatch: pytest.MonkeyPatch,
    source: RawMemory,
    expected_reason: str,
    kwargs: dict[str, object],
) -> None:
    monkeypatch.setattr(sharing_module, "get_raw_memory", AsyncMock(return_value=source))

    result = await preview_memory_share(
        source_ids=[source.id],
        organization_id="org-1",
        principal_id="user-1",
        target_scope="team",
        target_scope_key="team_123",
        accessible_teams={"team_123"},
        **kwargs,
    )

    assert not result.allowed
    assert result.reason == "scope_crossing_requires_promotion"
    assert result.visible_source_ids == []
    assert result.denied_source_ids == [source.id]
    assert result.redacted_count == 1
    assert result.hidden_but_relevant_count == 1
    assert result.metadata is not None
    assert result.metadata["source_denial_reasons"] == {source.id: expected_reason}


@pytest.mark.asyncio
async def test_share_preview_refuses_when_one_source_would_be_left_behind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own = _raw_import_memory(id="own-source")
    someone_elses = _raw_import_memory(id="private-source", principal_id="other-user")
    monkeypatch.setattr(
        sharing_module, "get_raw_memory", AsyncMock(side_effect=[own, someone_elses])
    )

    result = await preview_memory_share(
        source_ids=["own-source", "private-source"],
        organization_id="org-1",
        principal_id="user-1",
        target_scope="team",
        target_scope_key="team_123",
        accessible_teams={"team_123"},
    )

    assert not result.allowed
    assert result.visible_source_ids == ["own-source"]
    assert result.denied_source_ids == ["private-source"]


@pytest.mark.asyncio
async def test_share_memory_promotes_same_org_visible_sources_without_marking_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _raw_import_memory(
        id="source-1",
        metadata={**_raw_import_memory().metadata, "domain": "sibyl"},
    )
    monkeypatch.setattr(sharing_module, "get_raw_memory", AsyncMock(return_value=source))
    persist = AsyncMock(
        return_value=ReflectionWriteResult(
            response=AddResponse(
                success=True,
                id="entity-1",
                message="Promoted natively: Mailbox thread",
                timestamp=datetime.now(UTC),
            ),
            metadata={
                "policy_allowed": True,
                "policy_reasons": ["same_scope_reflect_allowed", "project_access_verified"],
            },
        )
    )
    monkeypatch.setattr(sharing_module, "persist_reflection_candidate", persist)

    result = await share_memory(
        source_ids=["source-1"],
        organization_id="org-1",
        principal_id="user-1",
        target_scope="project",
        target_scope_key="project_123",
        accessible_projects={"project_123"},
        writable_projects={"project_123"},
    )

    assert result.applied is True
    assert result.reason == "shared"
    assert result.preview.allowed is True
    assert result.preview.reason == "scope_crossing_requires_promotion"
    assert result.preview.visible_source_ids == ["source-1"]
    assert result.promotions[0].success is True
    assert result.promotions[0].promoted_id == "entity-1"
    assert result.promotions[0].reason == "shared"
    assert result.promotions[0].review_state == source.review_state
    assert result.promotions[0].metadata is not None
    assert result.promotions[0].metadata["share_source_scope"] == "private"
    assert result.promotions[0].metadata["share_target_scope"] == "project"
    persist.assert_awaited_once()
    candidate = persist.await_args.kwargs["candidate"]
    assert candidate.metadata["native_write_path"] == "memory_share"
    assert candidate.metadata["share_source_id"] == "source-1"
    assert candidate.metadata["share_target_scope_key"] == "project_123"
    assert "share_original_provenance" not in candidate.metadata
    assert "share_source_created_by_user_id" not in candidate.metadata
    assert "share_source_principal_id" not in candidate.metadata


@pytest.mark.asyncio
async def test_share_memory_promotes_visible_source_into_verified_team_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _raw_import_memory(
        id="source-1",
        metadata={**_raw_import_memory().metadata, "domain": "sibyl"},
    )
    monkeypatch.setattr(sharing_module, "get_raw_memory", AsyncMock(return_value=source))
    persist = AsyncMock(
        return_value=ReflectionWriteResult(
            response=AddResponse(
                success=True,
                id="entity-1",
                message="Promoted natively: Mailbox thread",
                timestamp=datetime.now(UTC),
            ),
            metadata={
                "policy_allowed": True,
                "policy_reasons": ["team_access_verified"],
            },
        )
    )
    monkeypatch.setattr(sharing_module, "persist_reflection_candidate", persist)

    result = await share_memory(
        source_ids=["source-1"],
        organization_id="org-1",
        principal_id="user-1",
        target_scope="team",
        target_scope_key="team_123",
        accessible_teams={"team_123"},
    )

    assert result.applied is True
    assert result.reason == "shared"
    assert result.preview.allowed is True
    assert result.preview.reason == "scope_crossing_requires_promotion"
    assert result.preview.visible_source_ids == ["source-1"]
    assert result.promotions[0].success is True
    assert result.promotions[0].promoted_id == "entity-1"
    assert result.promotions[0].metadata is not None
    assert result.promotions[0].metadata["share_source_scope"] == "private"
    assert result.promotions[0].metadata["share_target_scope"] == "team"
    assert result.promotions[0].metadata["share_target_scope_key"] == "team_123"
    persist.assert_awaited_once()
    assert persist.await_args.kwargs["memory_scope"] is MemoryScope.TEAM
    assert persist.await_args.kwargs["scope_key"] == "team_123"
    assert persist.await_args.kwargs["accessible_teams"] == {"team_123"}
    candidate = persist.await_args.kwargs["candidate"]
    assert candidate.metadata["native_write_path"] == "memory_share"
    assert candidate.metadata["share_source_id"] == "source-1"
    assert candidate.metadata["share_target_scope"] == "team"
    assert candidate.metadata["share_target_scope_key"] == "team_123"


@pytest.mark.asyncio
async def test_share_memory_keeps_cross_org_denied_without_writing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = _raw_import_memory(id="source-1")
    monkeypatch.setattr(reflection_module, "get_raw_memory", AsyncMock(return_value=source))
    persist = AsyncMock()
    save = AsyncMock()
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", persist)
    monkeypatch.setattr(reflection_module, "save_raw_memory", save)

    result = await share_memory(
        source_ids=["source-1"],
        organization_id="org-1",
        principal_id="user-1",
        target_scope="project",
        target_scope_key="project_123",
        recipient_organization_id="org-2",
        accessible_projects={"project_123"},
    )

    assert result.applied is False
    assert result.reason == "scope_not_enabled"
    assert result.preview.metadata is not None
    assert result.preview.metadata["cross_organization"] is True
    persist.assert_not_awaited()
    save.assert_not_awaited()


@pytest.mark.asyncio
async def test_preview_review_candidate_denies_unverified_project_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _raw_review_candidate()
    source = _raw_review_candidate(id="source-1")
    monkeypatch.setattr(
        reflection_module,
        "get_raw_memory",
        AsyncMock(side_effect=[candidate, source]),
    )
    persist = AsyncMock()
    save = AsyncMock()
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", persist)
    monkeypatch.setattr(reflection_module, "save_raw_memory", save)

    result = await preview_reflection_candidate_promotion(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        accessible_projects={"project_other"},
    )

    assert not result.allowed
    assert result.reason == "unverified_membership"
    assert result.memory_scope is MemoryScope.PROJECT
    assert result.scope_key == "project_123"
    assert result.metadata is not None
    assert result.metadata["policy_reasons"] == [
        "unverified_membership",
        "unverified_membership",
    ]
    persist.assert_not_awaited()
    save.assert_not_awaited()


@pytest.mark.asyncio
async def test_promote_review_candidate_requires_explicit_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _raw_review_candidate()
    monkeypatch.setattr(
        reflection_module,
        "get_raw_memory",
        AsyncMock(side_effect=[candidate, _raw_review_candidate(id="source-1")]),
    )
    persist = AsyncMock()
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", persist)

    result = await promote_reflection_candidate_review(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope=None,
    )

    assert not result.success
    assert result.reason == "missing_promote_to_scope"
    persist.assert_not_awaited()


@pytest.mark.asyncio
async def test_promote_review_candidate_denies_mixed_scope_without_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _raw_review_candidate()
    source = _raw_review_candidate(
        id="source-1",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
    )
    monkeypatch.setattr(
        reflection_module,
        "get_raw_memory",
        AsyncMock(side_effect=[candidate, source]),
    )
    persist = AsyncMock()
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", persist)

    result = await promote_reflection_candidate_review(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope=None,
        accessible_projects={"project_123"},
    )

    assert not result.success
    assert result.reason == "mixed_scope_inputs_require_promote_to_scope"
    persist.assert_not_awaited()


@pytest.mark.asyncio
async def test_promote_review_candidate_requires_broadest_mixed_scope_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _raw_review_candidate()
    source = _raw_review_candidate(
        id="source-1",
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_123",
    )
    monkeypatch.setattr(
        reflection_module,
        "get_raw_memory",
        AsyncMock(side_effect=[candidate, source]),
    )
    persist = AsyncMock()
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", persist)

    result = await promote_reflection_candidate_review(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="private",
        accessible_projects={"project_123"},
    )

    assert not result.success
    assert result.reason == "promote_to_scope_must_match_broadest_input_scope"
    persist.assert_not_awaited()


@pytest.mark.asyncio
async def test_promote_review_candidate_denies_inaccessible_source_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _raw_review_candidate(
        memory_scope=MemoryScope.PROJECT,
        scope_key="project_secret",
        principal_id="victim-user",
    )
    source = _raw_review_candidate(id="source-1", principal_id="attacker-user")
    monkeypatch.setattr(
        reflection_module,
        "get_raw_memory",
        AsyncMock(side_effect=[candidate, source]),
    )
    persist = AsyncMock()
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", persist)

    result = await promote_reflection_candidate_review(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="attacker-user",
        promote_to_scope="private",
        accessible_projects=set(),
    )

    assert not result.success
    assert result.reason == "unverified_membership"
    assert result.memory_scope is MemoryScope.PROJECT
    assert result.scope_key == "project_secret"
    persist.assert_not_awaited()


@pytest.mark.asyncio
async def test_promote_review_candidate_persists_native_record_and_marks_promoted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _raw_review_candidate(
        metadata={
            **_raw_review_candidate().metadata,
            "suggested_memory_scope": "project",
            "suggested_scope_key": "project_123",
        }
    )
    source = _raw_review_candidate(id="source-1")
    saved: list[RawMemory] = []
    memories = {candidate.id: candidate, source.id: source}

    async def fake_persist(**kwargs):
        assert kwargs["memory_scope"] is MemoryScope.PROJECT
        assert kwargs["scope_key"] == "project_123"
        assert kwargs["source_id"] == "source-1"
        assert kwargs["accessible_projects"] == {"project_123"}
        assert kwargs["candidate"].metadata["review_capture_id"] == "candidate-1"
        return ReflectionWriteResult(
            response=AddResponse(
                success=True,
                id="decision_123",
                message="promoted",
                timestamp=datetime.now(UTC),
            ),
            metadata={
                "policy_allowed": True,
                "policy_reasons": [
                    "same_scope_reflect_allowed",
                    "same_scope_write_allowed",
                ],
                "native_write_path": "reflection_promotion",
            },
        )

    async def fake_save(
        memory: RawMemory,
        *,
        expected_revision=None,
        validation_promotion=None,
        validation_derivation=None,
    ) -> RawMemory:
        assert validation_promotion is None
        assert validation_derivation is None
        saved.append(memory)
        memories[memory.id] = memory
        return memory

    monkeypatch.setattr(
        reflection_module,
        "get_raw_memory",
        AsyncMock(side_effect=lambda **kwargs: memories.get(kwargs["memory_id"])),
    )
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", fake_persist)
    monkeypatch.setattr(reflection_module, "save_raw_memory", fake_save)

    monkeypatch.setattr(
        reflection_module, "get_surreal_graph_runtime", AsyncMock(return_value=SimpleNamespace())
    )

    result = await promote_reflection_candidate_review(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        project="project_123",
        accessible_projects={"project_123"},
    )

    assert result.success
    assert result.promoted_id == "decision_123"
    assert result.reason == "promoted"
    assert saved[-1].review_state == "promoted"
    assert saved[-1].metadata["promoted_entity_id"] == "decision_123"
    lifecycle = memory_lifecycle_from_metadata(
        saved[-1].metadata,
        source_id="candidate-1",
        review_state=saved[-1].review_state,
    )
    findings = reflection_findings_from_metadata(saved[-1].metadata)
    assert lifecycle.state == "active"
    assert lifecycle.source_id == "candidate-1"
    assert lifecycle.derived_ids == ["decision_123"]
    assert findings[-1].kind == "promotion"
    assert findings[-1].target_source_id == "candidate-1"
    assert findings[-1].related_source_ids == ["decision_123"]


@pytest.mark.asyncio
async def test_persist_reflection_candidate_reports_partial_relationship_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = ReflectionCandidate(
        kind="decision",
        title="Decision: keep receipts honest",
        content="Relationship writes can partially fail after entity promotion.",
        reason="captures a reliability invariant",
        confidence=0.9,
        tags=["reflection", "decision"],
    )

    async def get_related(entity_id):
        # Promotion drops targets it cannot resolve, so a partial-write receipt
        # needs both declared links to be real and visible rows.
        return Entity(
            id=entity_id,
            entity_type=EntityType.EPISODE,
            name="Linked memory",
            description="",
            content="",
            metadata={"memory_scope": "private", "principal_id": "user-1"},
        )

    entity_manager = SimpleNamespace(
        create_direct_if_absent=AsyncMock(side_effect=lambda entity, **kwargs: (entity, True)),
        update=AsyncMock(
            return_value=Entity(id="receipt", entity_type=EntityType.DECISION, name="Receipt")
        ),
        get=AsyncMock(side_effect=get_related),
    )

    async def create_relationships(relationships):
        return (1, len(relationships) - 1)

    relationship_manager = SimpleNamespace(create_bulk=AsyncMock(side_effect=create_relationships))
    runtime = SimpleNamespace(
        client=SimpleNamespace(group_id="org-1"),
        entity_manager=entity_manager,
        relationship_manager=relationship_manager,
    )

    monkeypatch.setattr(
        reflection_module, "get_surreal_graph_runtime", AsyncMock(return_value=runtime)
    )

    result = await reflection_module.persist_reflection_candidate(
        candidate=candidate,
        organization_id="org-1",
        principal_id="user-1",
        related_to=["related_one", "related_two"],
        memory_scope=MemoryScope.PRIVATE,
    )

    assert result.response.success
    assert result.metadata["native_relationship_requested_count"] == 2
    assert result.metadata["native_relationship_count"] == 1
    assert result.metadata["native_relationship_failed_count"] == 1
    assert result.metadata["promotion_state"] == "partial"
    assert result.metadata["promotion_errors"] == ["1 promotion relationships failed"]


@pytest.mark.asyncio
async def test_promote_review_candidate_bounds_contradicted_source_for_as_of_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cutoff = "2026-02-01T00:00:00+00:00"
    candidate = _raw_review_candidate(
        metadata={
            **_raw_review_candidate().metadata,
            "raw_source_ids": ["source-new"],
            "source_ids": ["source-new"],
            "contradiction_source_ids": ["source-old"],
            "valid_at": cutoff,
        }
    )
    source = _raw_import_memory(id="source-new", metadata={"valid_at": cutoff})
    contradicted = _raw_import_memory(
        id="source-old",
        metadata={
            "valid_at": "2026-01-01T00:00:00+00:00",
            "promoted_entity_id": "decision_old",
        },
        captured_at=datetime(2026, 1, 1, tzinfo=UTC),
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    memories = {memory.id: memory for memory in (candidate, source, contradicted)}
    saved: list[RawMemory] = []

    class FakeEntityManager:
        def __init__(self) -> None:
            self.updated: list[tuple[str, dict[str, object]]] = []

        async def create_direct_if_absent(self, entity, **kwargs):
            self.created_entity = entity
            return entity, True

        async def get(self, entity_id: str):
            if entity_id == "decision_old":
                return SimpleNamespace(
                    created_by="user-1",
                    metadata={"valid_at": "2026-01-01T00:00:00+00:00"},
                )
            return None

        async def update(
            self,
            entity_id: str,
            updates: dict[str, object],
            *,
            expected_revision=None,
            replace_metadata_keys=(),
        ):
            if expected_revision is not None:
                assert entity_id == self.created_entity.id
                self.created_entity.metadata.update(updates["metadata"])
                return self.created_entity
            self.updated.append((entity_id, updates))
            return SimpleNamespace(id=entity_id, metadata=updates.get("metadata", {}))

    entity_manager = FakeEntityManager()
    runtime = SimpleNamespace(
        client=SimpleNamespace(group_id="org-1"),
        entity_manager=entity_manager,
        relationship_manager=SimpleNamespace(
            create_bulk=AsyncMock(return_value=(0, 0)),
        ),
    )

    async def fake_get_raw_memory(*, organization_id: str, memory_id: str):
        assert organization_id == "org-1"
        return memories.get(memory_id)

    async def fake_save_raw_memory(
        memory: RawMemory,
        *,
        expected_revision=None,
        validation_promotion=None,
        validation_derivation=None,
    ) -> RawMemory:
        assert validation_promotion is None
        assert validation_derivation is None
        memories[memory.id] = memory
        saved.append(memory)
        return memory

    monkeypatch.setattr(reflection_module, "get_raw_memory", fake_get_raw_memory)
    monkeypatch.setattr(reflection_module, "save_raw_memory", fake_save_raw_memory)
    monkeypatch.setattr(
        lifecycle_module,
        "list_raw_memories_by_source_id",
        AsyncMock(return_value=[contradicted]),
    )
    monkeypatch.setattr(lifecycle_module, "save_raw_memory", fake_save_raw_memory)
    monkeypatch.setattr(
        reflection_module, "get_surreal_graph_runtime", AsyncMock(return_value=runtime)
    )

    result = await promote_reflection_candidate_review(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="private",
    )

    assert result.success
    assert result.metadata is not None
    assert result.metadata["invalidated_source_ids"] == ["source-old"]
    assert result.metadata["invalidated_entity_ids"] == ["decision_old"]
    invalidated = next(memory for memory in saved if memory.id == "source-old")
    assert invalidated.metadata["invalid_at"] == cutoff
    assert invalidated.metadata["valid_to"] == cutoff
    assert invalidated.metadata["invalidated_by_entity_id"] == result.promoted_id
    assert raw_memory_matches_as_of(
        invalidated,
        datetime(2026, 1, 15, tzinfo=UTC),
    )
    assert not raw_memory_matches_as_of(
        invalidated,
        datetime(2026, 2, 2, tzinfo=UTC),
    )
    entity_id, entity_updates = entity_manager.updated[0]
    assert entity_id == "decision_old"
    entity_metadata = entity_updates["metadata"]
    assert isinstance(entity_metadata, dict)
    assert entity_metadata["valid_to"] == cutoff


@pytest.mark.asyncio
async def test_promote_review_candidate_skips_other_private_principal_invalidations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _raw_review_candidate(
        metadata={
            **_raw_review_candidate().metadata,
            "raw_source_ids": ["source-new"],
            "source_ids": ["source-new"],
            "contradiction_source_ids": ["source-foreign"],
            "valid_at": "2026-02-01T00:00:00+00:00",
        }
    )
    source = _raw_import_memory(id="source-new")
    foreign = _raw_import_memory(
        id="source-foreign",
        principal_id="user-2",
        metadata={"promoted_entity_id": "decision_foreign"},
    )
    memories = {memory.id: memory for memory in (candidate, source, foreign)}
    saved: list[RawMemory] = []

    class FakeEntityManager:
        def __init__(self) -> None:
            self.updated: list[tuple[str, dict[str, object]]] = []

        async def create_direct_if_absent(self, entity, **kwargs):
            self.created_entity = entity
            return entity, True

        async def get(self, entity_id: str):
            return None

        async def update(
            self,
            entity_id: str,
            updates: dict[str, object],
            *,
            expected_revision=None,
            replace_metadata_keys=(),
        ):
            if expected_revision is not None:
                assert entity_id == self.created_entity.id
                self.created_entity.metadata.update(updates["metadata"])
                return self.created_entity
            self.updated.append((entity_id, updates))
            return SimpleNamespace(id=entity_id, metadata=updates.get("metadata", {}))

    entity_manager = FakeEntityManager()
    runtime = SimpleNamespace(
        client=SimpleNamespace(group_id="org-1"),
        entity_manager=entity_manager,
        relationship_manager=SimpleNamespace(
            create_bulk=AsyncMock(return_value=(0, 0)),
        ),
    )

    async def fake_get_raw_memory(*, organization_id: str, memory_id: str):
        assert organization_id == "org-1"
        return memories.get(memory_id)

    async def fake_save_raw_memory(
        memory: RawMemory,
        *,
        expected_revision=None,
        validation_promotion=None,
        validation_derivation=None,
    ) -> RawMemory:
        assert validation_promotion is None
        assert validation_derivation is None
        memories[memory.id] = memory
        saved.append(memory)
        return memory

    monkeypatch.setattr(reflection_module, "get_raw_memory", fake_get_raw_memory)
    monkeypatch.setattr(
        lifecycle_module,
        "list_raw_memories_by_source_id",
        AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(reflection_module, "save_raw_memory", fake_save_raw_memory)
    monkeypatch.setattr(
        reflection_module, "get_surreal_graph_runtime", AsyncMock(return_value=runtime)
    )

    result = await promote_reflection_candidate_review(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="private",
    )

    assert result.success
    assert result.metadata is not None
    assert result.metadata["invalidated_source_ids"] == []
    assert result.metadata["invalidation_skipped_source_ids"] == ["source-foreign"]
    assert all(memory.id != "source-foreign" for memory in saved)
    assert entity_manager.updated == []


@pytest.mark.asyncio
async def test_promote_review_candidate_skips_foreign_private_superseded_entity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _raw_review_candidate(
        metadata={
            **_raw_review_candidate().metadata,
            "raw_source_ids": ["source-new"],
            "source_ids": ["source-new"],
            "supersedes_entity_ids": ["decision_foreign"],
            "valid_at": "2026-02-01T00:00:00+00:00",
        }
    )
    source = _raw_import_memory(id="source-new")
    memories = {memory.id: memory for memory in (candidate, source)}

    class FakeEntityManager:
        def __init__(self) -> None:
            self.created_metadata: dict[str, object] | None = None
            self.updated: list[tuple[str, dict[str, object]]] = []

        async def create_direct_if_absent(self, entity, **kwargs):
            self.created_metadata = entity.metadata
            self.created_entity = entity
            return entity, True

        async def get(self, entity_id: str):
            if entity_id == "decision_foreign":
                return SimpleNamespace(
                    created_by="user-2",
                    metadata={"memory_scope": "private"},
                )
            return None

        async def update(
            self,
            entity_id: str,
            updates: dict[str, object],
            *,
            expected_revision=None,
            replace_metadata_keys=(),
        ):
            if expected_revision is not None:
                assert entity_id == self.created_entity.id
                self.created_entity.metadata.update(updates["metadata"])
                return self.created_entity
            self.updated.append((entity_id, updates))
            return SimpleNamespace(id=entity_id, metadata=updates.get("metadata", {}))

    entity_manager = FakeEntityManager()
    runtime = SimpleNamespace(
        client=SimpleNamespace(group_id="org-1"),
        entity_manager=entity_manager,
        relationship_manager=SimpleNamespace(
            create_bulk=AsyncMock(return_value=(0, 0)),
        ),
    )

    async def fake_get_raw_memory(*, organization_id: str, memory_id: str):
        assert organization_id == "org-1"
        return memories.get(memory_id)

    monkeypatch.setattr(reflection_module, "get_raw_memory", fake_get_raw_memory)
    monkeypatch.setattr(
        reflection_module, "save_raw_memory", AsyncMock(side_effect=lambda memory, **kwargs: memory)
    )
    monkeypatch.setattr(
        reflection_module, "get_surreal_graph_runtime", AsyncMock(return_value=runtime)
    )

    result = await promote_reflection_candidate_review(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="private",
    )

    assert result.success
    assert result.metadata is not None
    assert result.metadata["invalidated_entity_ids"] == []
    assert entity_manager.created_metadata is not None
    assert entity_manager.created_metadata.get("supersedes_entity_ids") == []
    assert entity_manager.updated == []


@pytest.mark.asyncio
async def test_promote_raw_memory_persists_native_record_and_marks_promoted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_import_memory()
    saved: list[RawMemory] = []
    memories = {memory.id: memory}

    async def fake_persist(**kwargs):
        assert kwargs["memory_scope"] is MemoryScope.PROJECT
        assert kwargs["scope_key"] == "project_123"
        assert kwargs["source_id"] == "raw-1"
        assert kwargs["accessible_projects"] == {"project_123"}
        assert kwargs["candidate"].metadata["native_write_path"] == "raw_memory_promotion"
        assert kwargs["candidate"].metadata["imported_capture_id"] == "raw-1"
        return ReflectionWriteResult(
            response=AddResponse(
                success=True,
                id="episode_123",
                message="promoted",
                timestamp=datetime.now(UTC),
            ),
            metadata={
                "policy_allowed": True,
                "policy_reasons": [
                    "same_scope_reflect_allowed",
                    "same_scope_write_allowed",
                ],
                "native_write_path": "raw_memory_promotion",
            },
        )

    async def fake_save(
        memory: RawMemory,
        *,
        expected_revision=None,
        validation_promotion=None,
        validation_derivation=None,
    ) -> RawMemory:
        assert validation_promotion is None
        assert validation_derivation is None
        saved.append(memory)
        memories[memory.id] = memory
        return memory

    monkeypatch.setattr(
        reflection_module,
        "get_raw_memory",
        AsyncMock(side_effect=lambda **kwargs: memories.get(kwargs["memory_id"])),
    )
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", fake_persist)
    monkeypatch.setattr(reflection_module, "save_raw_memory", fake_save)

    monkeypatch.setattr(
        reflection_module, "get_surreal_graph_runtime", AsyncMock(return_value=SimpleNamespace())
    )

    result = await promote_raw_memory(
        raw_memory_id="raw-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="project",
        promote_to_scope_key="project_123",
        project="project_123",
        accessible_projects={"project_123"},
    )

    assert result.success
    assert result.promoted_id == "episode_123"
    assert result.reason == "promoted"
    assert saved[-1].review_state == "promoted"
    assert saved[-1].metadata["promoted_entity_id"] == "episode_123"
    assert saved[-1].metadata["native_write_path"] == "raw_memory_promotion"
    lifecycle = memory_lifecycle_from_metadata(
        saved[-1].metadata,
        source_id="raw-1",
        review_state=saved[-1].review_state,
    )
    findings = reflection_findings_from_metadata(saved[-1].metadata)
    assert lifecycle.state == "active"
    assert lifecycle.source_id == "raw-1"
    assert lifecycle.derived_ids == ["episode_123"]
    assert findings[-1].target_source_id == "raw-1"


@pytest.mark.asyncio
async def test_memory_correction_preview_returns_the_revision_it_was_drawn_against(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An apply pins itself to this revision, so a change after the preview is refused."""
    memory = replace(_raw_review_candidate(id="source-1"), observed_revision=7)
    monkeypatch.setattr(correction_module, "get_raw_memory", AsyncMock(return_value=memory))
    monkeypatch.setattr(correction_module, "get_raw_memory_by_source_id", AsyncMock())

    result = await preview_memory_correction(
        organization_id="org-1",
        source_id="source-1",
        principal_id="user-1",
        action="hide",
    )

    assert result.allowed
    assert result.metadata is not None
    assert result.metadata["observed_revision"] == 7


def _team_nominated_candidate(team_key: str | None) -> RawMemory:
    return _raw_review_candidate(
        metadata={
            **_raw_review_candidate().metadata,
            "suggested_memory_scope": "team",
            "suggested_scope_key": team_key,
        }
    )


@pytest.mark.parametrize(
    ("accessible_teams", "allowed", "reason"),
    [
        ({"team-a"}, True, "promotion_preview_allowed"),
        ({"team-b"}, False, "unverified_membership"),
        (None, False, "unverified_membership"),
    ],
)
async def test_preview_team_promotion_checks_resolved_membership(
    monkeypatch: pytest.MonkeyPatch,
    accessible_teams: set[str] | None,
    allowed: bool,
    reason: str,
) -> None:
    candidate = _raw_review_candidate()
    source = _raw_review_candidate(id="source-1")
    monkeypatch.setattr(
        reflection_module, "get_raw_memory", AsyncMock(side_effect=[candidate, source])
    )

    result = await preview_reflection_candidate_promotion(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="team",
        promote_to_scope_key="team-a",
        accessible_teams=accessible_teams,
    )

    assert result.allowed is allowed
    assert result.reason == reason
    assert result.memory_scope is MemoryScope.TEAM
    assert result.scope_key == "team-a"


@pytest.mark.parametrize(
    ("suggested_key", "allowed", "reason"),
    [
        ("team-a", True, "promotion_preview_allowed"),
        # A nomination naming a team the reviewer is not in stays a hint the
        # membership check refuses.
        ("team-forged", False, "unverified_membership"),
    ],
)
async def test_team_promotion_falls_back_to_the_nominated_team(
    monkeypatch: pytest.MonkeyPatch,
    suggested_key: str,
    allowed: bool,
    reason: str,
) -> None:
    candidate = _team_nominated_candidate(suggested_key)
    source = _raw_review_candidate(id="source-1")
    monkeypatch.setattr(
        reflection_module, "get_raw_memory", AsyncMock(side_effect=[candidate, source])
    )

    result = await preview_reflection_candidate_promotion(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="team",
        accessible_teams={"team-a"},
    )

    assert result.allowed is allowed
    assert result.reason == reason
    assert result.memory_scope is MemoryScope.TEAM
    assert result.scope_key == suggested_key


async def test_team_promotion_ignores_a_project_nomination_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _raw_review_candidate(
        metadata={
            **_raw_review_candidate().metadata,
            "suggested_memory_scope": "project",
            "suggested_scope_key": "team-a",
        }
    )
    source = _raw_review_candidate(id="source-1")
    monkeypatch.setattr(
        reflection_module, "get_raw_memory", AsyncMock(side_effect=[candidate, source])
    )

    result = await preview_reflection_candidate_promotion(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="team",
        accessible_teams={"team-a"},
    )

    assert not result.allowed
    assert result.reason == "missing_scope_key"
    assert result.scope_key is None


async def test_preview_raw_team_nomination_promotes_for_a_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _raw_import_memory(
        metadata={
            **_raw_import_memory().metadata,
            "suggested_memory_scope": "team",
            "suggested_scope_key": "team-a",
        }
    )
    monkeypatch.setattr(reflection_module, "get_raw_memory", AsyncMock(return_value=memory))

    member = await preview_raw_memory_promotion(
        raw_memory_id="raw-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="team",
        accessible_teams={"team-a"},
    )
    outsider = await preview_raw_memory_promotion(
        raw_memory_id="raw-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="team",
        accessible_teams=set(),
    )

    assert member.allowed
    assert member.scope_key == "team-a"
    assert not outsider.allowed
    assert outsider.reason == "unverified_membership"


async def test_promote_review_candidate_to_member_team_persists_team_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidate = _team_nominated_candidate("team-a")
    source = _raw_review_candidate(id="source-1")
    memories = {candidate.id: candidate, source.id: source}
    persisted: list[dict[str, object]] = []

    async def fake_persist(**kwargs):
        persisted.append(kwargs)
        return ReflectionWriteResult(
            response=AddResponse(
                success=True, id="rule_team", message="promoted", timestamp=datetime.now(UTC)
            ),
            metadata={"policy_allowed": True, "native_write_path": "reflection_promotion"},
        )

    async def fake_save(memory: RawMemory, **kwargs) -> RawMemory:
        memories[memory.id] = memory
        return memory

    monkeypatch.setattr(
        reflection_module,
        "get_raw_memory",
        AsyncMock(side_effect=lambda **kwargs: memories.get(kwargs["memory_id"])),
    )
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", fake_persist)
    monkeypatch.setattr(reflection_module, "save_raw_memory", fake_save)
    monkeypatch.setattr(
        reflection_module, "get_surreal_graph_runtime", AsyncMock(return_value=SimpleNamespace())
    )

    result = await promote_reflection_candidate_review(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="team",
        accessible_teams={"team-a"},
        allowed_memory_scope_keys={"private\x1fuser-1", "team\x1fteam-a"},
    )

    assert result.success
    assert result.promoted_id == "rule_team"
    assert result.memory_scope is MemoryScope.TEAM
    assert result.scope_key == "team-a"
    assert persisted[0]["memory_scope"] is MemoryScope.TEAM
    assert persisted[0]["scope_key"] == "team-a"
    assert persisted[0]["accessible_teams"] == {"team-a"}


@pytest.mark.parametrize(
    ("granted", "reason"),
    [
        ({"private\x1fuser-1"}, "api_key_memory_space_denied"),
        ({"team\x1fteam-b"}, "api_key_memory_space_denied"),
    ],
)
async def test_team_promotion_respects_api_key_memory_spaces(
    monkeypatch: pytest.MonkeyPatch, granted: set[str], reason: str
) -> None:
    candidate = _team_nominated_candidate("team-a")
    source = _raw_review_candidate(id="source-1")
    memories = {candidate.id: candidate, source.id: source}
    persist = AsyncMock()
    monkeypatch.setattr(
        reflection_module,
        "get_raw_memory",
        AsyncMock(side_effect=lambda **kwargs: memories.get(kwargs["memory_id"])),
    )
    monkeypatch.setattr(reflection_module, "persist_reflection_candidate", persist)

    result = await promote_reflection_candidate_review(
        candidate_id="candidate-1",
        organization_id="org-1",
        principal_id="user-1",
        promote_to_scope="team",
        accessible_teams={"team-a"},
        allowed_memory_scope_keys=granted | {"private\x1fuser-1"},
    )

    assert not result.success
    assert result.reason == reason
    assert result.scope_key == "team-a"
    persist.assert_not_awaited()
