from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from sibyl.api.idempotency import idempotency_request_hash
from sibyl.auth.api_key_common import api_key_memory_scope_key
from sibyl.mcp_tools import context as mcp_context_module, management as management_module
from sibyl.mcp_tools.context import (
    McpContext,
    get_accessible_projects as _get_accessible_projects,
    get_context as _get_mcp_context,
    require_context as _require_mcp_context,
    resolve_project_scope as _resolve_mcp_project_scope,
)
from sibyl.mcp_tools.contracts import ToolRefusedError
from sibyl.mcp_tools.management import (
    _authorize_mcp_manage_action,
    _manage_mcp_action,
    _manage_memory_correction,
    _manage_workflow_transition,
)
from sibyl.mcp_tools.memory import (
    _add_mcp_entity,
    _reflect_mcp_memory,
    _remember_mcp_memory,
)
from sibyl.mcp_tools.policy import (
    authorize_memory_request as _authorize_mcp_memory_write,
    resolve_capture_links as _resolve_mcp_capture_links,
)
from sibyl.mcp_tools.retrieval import compile_context_pack as _compile_mcp_context_pack
from sibyl.mcp_tools.synthesis import (
    _synthesis_mcp_draft,
    _synthesis_mcp_plan,
    _synthesis_mcp_verify,
)
from sibyl_core.auth import AuthOrganization, AuthUser
from sibyl_core.models.context import (
    ContextFacet,
    ContextIntent,
    ContextItem,
    ContextLayer,
    ContextPack,
    ContextSection,
)
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.models.reflection import ReflectionCandidate, ReflectionPack
from sibyl_core.services.memory_contract import MemoryCorrectionPreview, MemoryCorrectionResult
from sibyl_core.services.surreal_content import MemoryScope
from tests.harness.auth import stub_auth_context


def _context_pack() -> ContextPack:
    return ContextPack(
        goal="ship faster",
        intent=ContextIntent.BUILD,
        query="ship faster",
        domain="sibyl",
        project="project-a",
        sections=[
            ContextSection(
                facet=ContextFacet.DECISIONS,
                title="Decisions",
                items=[
                    ContextItem(
                        id="decision_1",
                        type="decision",
                        name="Use context packs",
                        content="Agents should receive precise grouped memory.",
                        score=0.91,
                        facet=ContextFacet.DECISIONS,
                        reason="decision records a choice",
                        source="Northstar",
                    )
                ],
            )
        ],
        total_items=1,
        layer=ContextLayer.WAKE,
    )


@pytest.mark.asyncio
async def test_accessible_projects_intersects_with_api_key_scope() -> None:
    user = AuthUser(id=uuid4(), email="nova@example.com", name="Nova")
    organization = AuthOrganization(id=uuid4(), name="Sibyl", slug="sibyl")
    ctx = McpContext(
        org_id=str(organization.id),
        user_id=str(user.id),
        scopes=["api:read"],
        api_key_project_ids=["project-a", "project-b"],
    )
    resolve_projects = AsyncMock(return_value=(frozenset({"project-b"}), frozenset()))

    with patch("sibyl.mcp_tools.context.resolve_project_graph_grants", resolve_projects):
        result = await _get_accessible_projects(ctx)

    assert result == {"project-b"}
    resolve_projects.assert_awaited_once_with(
        user_id=ctx.user_id,
        org_id=ctx.org_id,
        scopes=ctx.scopes,
        api_key_project_ids=ctx.api_key_project_ids,
        authority=None,
    )


@pytest.mark.asyncio
async def test_accessible_projects_returns_empty_when_user_disappears() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["api:read"])
    with patch(
        "sibyl.mcp_tools.context.resolve_project_graph_grants",
        AsyncMock(return_value=(frozenset(), frozenset())),
    ):
        result = await _get_accessible_projects(ctx)

    assert result == set()


@pytest.mark.asyncio
async def test_resolve_mcp_project_scope_filters_unscoped_reads() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])

    with patch(
        "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
    ):
        result = await _resolve_mcp_project_scope(ctx, project=None)

    assert result == {"project-a"}


@pytest.mark.asyncio
async def test_resolve_mcp_project_scope_allows_explicit_accessible_project() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])

    with patch(
        "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
    ):
        result = await _resolve_mcp_project_scope(ctx, project="project-a")

    assert result == {"project-a"}


@pytest.mark.asyncio
async def test_resolve_mcp_project_scope_returns_explicit_project_for_unfiltered_context() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])

    with patch("sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value=None)):
        result = await _resolve_mcp_project_scope(ctx, project="project-a")

    assert result == {"project-a"}


@pytest.mark.asyncio
async def test_resolve_mcp_project_scope_rejects_inaccessible_project() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])

    with (
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        pytest.raises(ValueError, match="Project access denied: project-b"),
    ):
        await _resolve_mcp_project_scope(ctx, project="project-b")


@pytest.mark.asyncio
async def test_resolve_mcp_project_scope_requires_project_for_restricted_writes() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])

    with (
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        pytest.raises(ValueError, match="Project is required"),
    ):
        await _resolve_mcp_project_scope(
            ctx,
            project=None,
            require_project_when_restricted=True,
        )


@pytest.mark.asyncio
async def test_compile_mcp_context_pack_audits_render_receipt() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    compile_context = AsyncMock(return_value=_context_pack())

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.resolve_project_scope",
            AsyncMock(return_value={"project-a"}),
        ) as resolve_scope,
        patch("sibyl_core.tools.core.compile_context", compile_context),
        patch("sibyl.api.context_audit.log_memory_audit_event", AsyncMock()) as audit,
    ):
        result = await _compile_mcp_context_pack(
            goal="ship faster",
            intent="build",
            layer="wake",
            domain="sibyl",
            project="project-a",
            agent_id="nova",
            limit=8,
            include_related=False,
            related_limit=0,
        )

    assert result["layer"] == ContextLayer.WAKE
    assert result["markdown"].startswith("# Sibyl Context Pack")
    from sibyl_core.tools.context import validate_context_render_payload

    assert result["render_receipt"]["schema_version"] == "sibyl-context-render-v2"
    assert validate_context_render_payload(result) == []
    resolve_scope.assert_awaited_once_with(ctx, "project-a")
    compile_context.assert_awaited_once()
    assert compile_context.await_args.kwargs["accessible_projects"] == {"project-a"}
    assert compile_context.await_args.kwargs["allowed_memory_scope_keys"] is None
    audit.assert_awaited_once()
    kwargs = audit.await_args.kwargs
    assert kwargs["action"] == "memory.context_pack"
    assert kwargs["user_id"] == ctx.user_id
    assert kwargs["organization_id"] == ctx.org_id
    assert kwargs["memory_scope"] == "project"
    assert kwargs["scope_key"] == "project-a"
    assert kwargs["project_id"] == "project-a"
    assert kwargs["source_surface"] == "mcp_context"
    assert kwargs["source_ids"] == []
    assert kwargs["derived_ids"] == ["decision_1"]
    assert kwargs["details"]["agent_id"] == "nova"
    assert kwargs["details"]["layer"] == "wake"
    assert kwargs["details"]["accessible_project_count"] == 1


@pytest.mark.asyncio
async def test_compile_mcp_context_pack_denies_api_key_memory_scope_mismatch() -> None:
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id="user-1",
        scopes=["mcp"],
        api_key_memory_scope_keys=[api_key_memory_scope_key("project", "project-a")],
    )

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.resolve_project_scope", AsyncMock(return_value={"project-b"})
        ),
        pytest.raises(ValueError, match="api_key_memory_space_denied"),
    ):
        await _compile_mcp_context_pack(
            goal="ship faster",
            intent="build",
            layer="wake",
            domain="sibyl",
            project="project-b",
            agent_id="nova",
            limit=8,
            include_related=False,
            related_limit=0,
        )


@pytest.mark.asyncio
async def test_compile_mcp_context_pack_allows_unscoped_project_memory_grant() -> None:
    """A project-scoped grant still permits a pack over every project, asked for by name."""
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id="user-1",
        scopes=["mcp"],
        api_key_memory_scope_keys=[api_key_memory_scope_key("project", "project-a")],
    )
    compile_context = AsyncMock(return_value=_context_pack())

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.resolve_project_scope",
            AsyncMock(return_value={"project-a", "project-b"}),
        ) as resolve_scope,
        patch("sibyl_core.tools.core.compile_context", compile_context),
        patch("sibyl.api.context_audit.log_memory_audit_event", AsyncMock()) as audit,
    ):
        await _compile_mcp_context_pack(
            goal="ship faster",
            intent="build",
            layer="wake",
            domain="sibyl",
            project=None,
            agent_id="nova",
            limit=8,
            include_related=False,
            related_limit=0,
            all_projects=True,
        )

    resolve_scope.assert_awaited_once_with(ctx, None)
    kwargs = compile_context.await_args.kwargs
    assert kwargs["project"] is None
    assert kwargs["accessible_projects"] == {"project-a", "project-b"}
    assert kwargs["allowed_memory_scope_keys"] == {api_key_memory_scope_key("project", "project-a")}
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["memory_scope"] == "mixed"


@pytest.mark.asyncio
async def test_synthesis_mcp_plan_scopes_accessible_projects() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    synthesis_plan = AsyncMock(return_value={"run_id": "synthesis:1"})

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.synthesis_plan", synthesis_plan),
    ):
        result = await _synthesis_mcp_plan(
            goal="Write roadmap",
            output_type="roadmap",
            project="project-a",
            task_ids=["task-1"],
        )

    assert result == {"run_id": "synthesis:1"}
    synthesis_plan.assert_awaited_once_with(
        goal="Write roadmap",
        output_type="roadmap",
        audience=None,
        depth="standard",
        seed_query=None,
        project="project-a",
        domain=None,
        entity_ids=None,
        decision_ids=None,
        task_ids=["task-1"],
        artifact_ids=None,
        required_sections=None,
        constraints=None,
        max_sections=6,
        include_neighborhoods=True,
        organization_id=ctx.org_id,
        principal_id=ctx.user_id,
        accessible_projects={"project-a"},
        allowed_memory_scope_keys=None,
    )


@pytest.mark.asyncio
async def test_synthesis_mcp_verify_returns_verified_run() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    synthesis_verify = AsyncMock(return_value={"verification": {"status": "pass"}})

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.synthesis_verify", synthesis_verify),
    ):
        result = await _synthesis_mcp_verify(goal="Verify roadmap", project="project-a")

    assert result == {"verification": {"status": "pass"}}
    assert synthesis_verify.await_args.kwargs["accessible_projects"] == {"project-a"}
    assert synthesis_verify.await_args.kwargs["principal_id"] == ctx.user_id


@pytest.mark.asyncio
async def test_synthesis_mcp_draft_authorizes_remembered_artifact(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    synthesis_draft = AsyncMock(
        return_value={"artifact": {"remembered_memory_id": "memory:artifact"}}
    )

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.synthesis_draft", synthesis_draft),
    ):
        result = await _synthesis_mcp_draft(
            goal="Write roadmap",
            project="project-a",
            remember=True,
            memory_scope="project",
            tags=["roadmap"],
        )

    assert result == {
        "artifact": {"remembered_memory_id": "memory:artifact"},
        "policy_reason": "same_scope_write_allowed",
    }
    synthesis_draft.assert_awaited_once()
    kwargs = synthesis_draft.await_args.kwargs
    assert kwargs["remember"] is True
    assert kwargs["memory_scope"] == "project"
    assert kwargs["scope_key"] == "project-a"
    assert kwargs["tags"] == ["roadmap"]
    assert kwargs["accessible_projects"] == {"project-a"}


@pytest.mark.asyncio
async def test_synthesis_mcp_draft_denies_inaccessible_remember_scope() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    synthesis_draft = AsyncMock()

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.synthesis_draft", synthesis_draft),
        pytest.raises(ValueError, match="Project access denied: project-b"),
    ):
        await _synthesis_mcp_draft(
            goal="Write roadmap",
            project="project-a",
            remember=True,
            memory_scope="project",
            scope_key="project-b",
        )

    synthesis_draft.assert_not_awaited()


@pytest.mark.asyncio
async def test_remember_mcp_memory_scopes_project_metadata(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    add = AsyncMock(return_value={"success": True, "id": "decision_123", "revision": 1})
    remember_raw = AsyncMock(
        return_value=SimpleNamespace(
            id="raw_123",
            source_id="mcp:remember:decision",
            raw_content="Remember writes should attach to the target project.",
            revision=1,
            metadata={},
        )
    )
    link_raw = AsyncMock(return_value=True)

    with (
        # A project that opted into project scope: an unscoped remember lands there.
        patch(
            "sibyl.mcp_tools.policy.get_project_default_memory_scope",
            AsyncMock(return_value=MemoryScope.PROJECT),
        ),
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.add", add),
        patch("sibyl_core.services.surreal_content.remember_raw_memory", remember_raw),
        patch(
            "sibyl_core.tools.core.explore",
            AsyncMock(return_value=SimpleNamespace(entities=[])),
        ),
        patch("sibyl.mcp_tools.policy.validate_relationship_targets_for_caller", AsyncMock()),
        patch(
            "sibyl.mcp_tools.memory.content_runtime.mark_raw_memory_projected_entity",
            link_raw,
        ),
    ):
        result = await _remember_mcp_memory(
            title="Use scoped memory",
            content="Remember writes should attach to the target project.",
            kind="decision",
            domain="sibyl",
            project="project-a",
            tags=["memory"],
            related_to=["plan_1"],
            metadata={"source": "test"},
        )

    receipt = result.pop("mutation_receipt")
    assert result == {
        "success": True,
        "id": "decision_123",
        "revision": 1,
        "raw_memory_id": "raw_123",
        "raw_source_id": "mcp:remember:decision",
        "policy_reason": "same_scope_write_allowed",
        "memory_scope": "project",
        "scope_resolution": "default_scope_project",
    }
    operation_id = receipt.pop("operation_id")
    UUID(operation_id)
    assert receipt == {
        "applied": True,
        "revision": 1,
        "affected_records": ["raw_captures:raw_123"],
        "idempotency_key": None,
        "replayed": False,
    }
    # The raw memory is linked to the row it became, so it is one act, not two.
    link_raw.assert_awaited_once_with(
        None,
        organization_id=UUID(ctx.org_id),
        raw_capture_id="raw_123",
        entity_id="decision_123",
        principal_id=ctx.user_id,
    )
    remember_raw.assert_awaited_once_with(
        memory_id=ANY,
        organization_id=ctx.org_id,
        principal_id=ctx.user_id,
        source_id="mcp:remember:decision",
        raw_content="Remember writes should attach to the target project.",
        title="Use scoped memory",
        memory_scope="project",
        scope_key="project-a",
        tags=["memory"],
        metadata={
            "source": "test",
            "capture_kind": "decision",
            "organization_id": ctx.org_id,
            "domain": "sibyl",
            "project_id": "project-a",
            "created_by": ctx.user_id,
        },
        provenance={"remember_kind": "decision", "related_to": ["plan_1"]},
        capture_surface="mcp",
    )
    add.assert_awaited_once_with(
        title="Use scoped memory",
        content="Remember writes should attach to the target project.",
        entity_type="decision",
        category="sibyl",
        tags=["memory"],
        related_to=["plan_1"],
        metadata={
            "source": "test",
            "capture_kind": "decision",
            "organization_id": ctx.org_id,
            "domain": "sibyl",
            "project_id": "project-a",
            "created_by": ctx.user_id,
            "memory_scope": "project",
            "scope_key": "project-a",
            "principal_id": ctx.user_id,
            "source_bindings": {"raw_123": 1},
            "raw_memory_id": "raw_123",
            "raw_source_id": "mcp:remember:decision",
        },
        # Provenance rides here as well as in the metadata bag, because the
        # graph writer strips server-owned keys out of that bag. Without this
        # argument the row reaches the graph naming no capture, and a later
        # correction on this memory can neither find it nor retire it.
        capture_provenance={
            "source_bindings": {"raw_123": 1},
            "raw_memory_id": "raw_123",
            "raw_source_id": "mcp:remember:decision",
        },
        project="project-a",
        memory_scope="project",
        scope_key="project-a",
        principal_id=ctx.user_id,
        # The suppression gate answers "may this writer see the row it calls
        # stale", so it reads the same scope resolution as the rest of the
        # request rather than re-deriving one.
        accessible_projects={"project-a"},
        allowed_memory_scope_keys=None,
        accessible_teams=frozenset(),
        accessible_delegations=frozenset(),
        may_change=ANY,
        # This capture declares no exact-match keys, and None says exactly that,
        # so the write preserves whatever keys the row already carries.
        retrieval_keys=None,
        spans=None,
        atomic=None,
        probes=None,
        scope_from_default=True,
    )


@pytest.mark.asyncio
async def test_remember_mcp_memory_replays_idempotent_receipt(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    add = AsyncMock(return_value={"success": True, "id": "decision_123", "revision": 1})
    remember_raw = AsyncMock(
        return_value=SimpleNamespace(
            id="raw_123",
            source_id="mcp:remember:decision",
            raw_content="Agent writes need durable proof.",
            revision=3,
            metadata={},
        )
    )
    get_idempotency = AsyncMock(side_effect=lambda _session, *, record: (record, True))
    save_idempotency = AsyncMock(side_effect=lambda _session, *, record: record)
    kwargs = {
        "title": "Use receipts",
        "content": "Agent writes need durable proof.",
        "kind": "decision",
        "domain": "sibyl",
        "project": "project-a",
        "tags": ["memory"],
        "related_to": None,
        "metadata": None,
        "idempotency_key": "remember-1",
    }

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.add", add),
        patch("sibyl.mcp_tools.policy.validate_relationship_targets_for_caller", AsyncMock()),
        patch("sibyl_core.services.surreal_content.remember_raw_memory", remember_raw),
        patch(
            "sibyl_core.tools.core.explore",
            AsyncMock(return_value=SimpleNamespace(entities=[])),
        ),
        patch(
            "sibyl.persistence.content_runtime.reserve_api_idempotency_record",
            get_idempotency,
        ),
        patch(
            "sibyl.persistence.content_runtime.complete_api_idempotency_record",
            save_idempotency,
        ),
    ):
        result = await _remember_mcp_memory(**kwargs)

    assert result["mutation_receipt"] == {
        "operation_id": "remember-1",
        "applied": True,
        "revision": 3,
        "affected_records": ["raw_captures:raw_123"],
        "idempotency_key": "remember-1",
        "replayed": False,
    }
    assert save_idempotency.await_count == 1
    saved_record = save_idempotency.await_args.kwargs["record"]
    # What a server without `memory_scope` recorded for this call, so that a
    # retry after an upgrade still finds its answer.
    assert saved_record.request_hash == idempotency_request_hash(
        {
            **{name: value for name, value in kwargs.items() if name != "idempotency_key"},
            "retrieval_keys": None,
            "task_ids": None,
            "active_task": True,
            "spans": None,
            "atomic": False,
            "probes": None,
            "expires": None,
        }
    )
    add.reset_mock()
    remember_raw.reset_mock()

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch(
            "sibyl.persistence.content_runtime.reserve_api_idempotency_record",
            AsyncMock(return_value=(saved_record, False)),
        ),
        patch("sibyl_core.tools.core.add", add),
        patch("sibyl.mcp_tools.policy.validate_relationship_targets_for_caller", AsyncMock()),
        patch("sibyl_core.services.surreal_content.remember_raw_memory", remember_raw),
    ):
        replayed = await _remember_mcp_memory(**kwargs)

    assert replayed["mutation_receipt"]["replayed"] is True
    add.assert_not_awaited()
    remember_raw.assert_not_awaited()


async def test_authorize_mcp_memory_write_returns_policy_reason(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])

    decision = await _authorize_mcp_memory_write(
        ctx=ctx,
        write=True,
        memory_scope="project",
        scope_key="project-a",
        surface="mcp_remember",
    )

    assert decision.allowed
    assert decision.reason == "same_scope_write_allowed"
    assert decision.policy_context is not None
    assert decision.policy_context.actor_user_id == ctx.user_id
    assert decision.policy_context.organization_id == ctx.org_id
    assert decision.policy_context.accessible_projects == frozenset({"project-a"})
    assert decision.policy_context.memory_space == "project"
    assert decision.policy_context.scope_key == "project-a"
    assert decision.policy_context.source_surface == "mcp_remember"


async def test_authorize_mcp_memory_write_denies_unverified_project(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])

    with pytest.raises(ValueError, match="unverified_membership"):
        await _authorize_mcp_memory_write(
            ctx=ctx,
            write=True,
            memory_scope="project",
            scope_key="project-b",
            surface="mcp_remember",
        )


async def test_authorize_mcp_memory_write_allows_matching_api_key_memory_space(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id=str(uuid4()),
        scopes=["mcp"],
        api_key_memory_scope_keys=[api_key_memory_scope_key("project", "project-a")],
    )

    decision = await _authorize_mcp_memory_write(
        ctx=ctx,
        write=True,
        memory_scope="project",
        scope_key="project-a",
        surface="mcp_remember",
    )

    assert decision.allowed
    assert decision.reason == "same_scope_write_allowed"


async def test_authorize_mcp_memory_write_denies_api_key_memory_space_mismatch(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-b"})
    )
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id=str(uuid4()),
        scopes=["mcp"],
        api_key_memory_scope_keys=[api_key_memory_scope_key("project", "project-a")],
    )

    with pytest.raises(ValueError, match="api_key_memory_space_denied"):
        await _authorize_mcp_memory_write(
            ctx=ctx,
            write=True,
            memory_scope="project",
            scope_key="project-b",
            surface="mcp_remember",
        )


@pytest.mark.asyncio
async def test_authorize_mcp_team_correction_resolves_team_scope_from_ids() -> None:
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id=str(uuid4()),
        scopes=["mcp"],
        org_role="member",
    )
    memory = SimpleNamespace(
        id="raw-1",
        memory_scope=MemoryScope.TEAM,
        principal_id=ctx.user_id,
        scope_key="team-a",
    )
    resolve_teams = AsyncMock(return_value={"team-a"})

    with (
        patch("sibyl.mcp_tools.management.get_raw_memory", AsyncMock(return_value=memory)),
        patch("sibyl.mcp_tools.management.resolve_accessible_team_scope_keys", resolve_teams),
    ):
        decision = await _authorize_mcp_manage_action(
            ctx=ctx,
            action="correct_memory",
            entity_id="raw-1",
        )

    assert decision is not None
    assert decision.allowed
    assert decision.reason == "same_scope_write_allowed"
    resolve_teams.assert_awaited_once_with(
        user_id=ctx.user_id,
        org_id=ctx.org_id,
        scopes=ctx.scopes,
    )


def test_mcp_policy_context_preserves_delegated_identity() -> None:
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id=str(uuid4()),
        scopes=["mcp"],
        delegated_authority="agent:nova",
        agent_id="nova",
    )

    policy_context = ctx.to_memory_policy_context(
        memory_space="delegated",
        scope_key="agent:nova",
        accessible_delegations={"agent:nova"},
        source_surface="mcp_context",
    )

    assert policy_context.actor_user_id == ctx.user_id
    assert policy_context.delegated_authority == "agent:nova"
    assert policy_context.agent_id == "nova"
    assert policy_context.accessible_delegations == frozenset({"agent:nova"})
    assert policy_context.source_surface == "mcp_context"


@pytest.mark.asyncio
async def test_add_mcp_entity_scopes_project_metadata(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    add = AsyncMock(return_value={"success": True, "id": "task_123"})
    metadata = {"source": "test"}

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.add", add),
        patch("sibyl.mcp_tools.policy.validate_relationship_targets_for_caller", AsyncMock()),
        patch("sibyl.mcp_tools.policy.validate_named_work", AsyncMock()) as named_work,
    ):
        result = await _add_mcp_entity(
            title="Wire MCP add policy",
            content="MCP add writes must verify project membership.",
            entity_type="task",
            category="memory",
            languages=None,
            tags=["policy"],
            related_to=["plan_1"],
            metadata=metadata,
            project="project-a",
            priority="high",
            assignees=["nova"],
            due_date=None,
            technologies=["python"],
            depends_on=["task_1"],
            repository_url=None,
        )

    assert named_work.await_args.kwargs["depends_on"] == ["task_1"]
    assert metadata == {"source": "test"}
    assert result == {
        "success": True,
        "id": "task_123",
        "policy_reason": "same_scope_write_allowed",
    }
    add.assert_awaited_once_with(
        title="Wire MCP add policy",
        content="MCP add writes must verify project membership.",
        entity_type="task",
        category="memory",
        languages=None,
        tags=["policy"],
        related_to=["plan_1"],
        metadata={
            "source": "test",
            "organization_id": ctx.org_id,
            "created_by": ctx.user_id,
        },
        project="project-a",
        priority="high",
        assignees=["nova"],
        due_date=None,
        technologies=["python"],
        depends_on=["task_1"],
        repository_url=None,
        check_conflicts=True,
        skip_conflicts=False,
        conflict_threshold=0.85,
        # A task is addressed by its project, so it carries no memory scope;
        # the owner channels still reach the choke point as authorized values.
        memory_scope=None,
        scope_key="project-a",
        principal_id=ctx.user_id,
        accessible_projects={"project-a"},
        allowed_memory_scope_keys=None,
        accessible_teams=frozenset(),
        accessible_delegations=frozenset(),
        may_change=ANY,
        scope_from_default=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("epic", "refusal"),
    [
        (KeyError("epic-1"), "Epic not found: epic-1"),
        (("task", "project-a"), "Entity epic-1 is not an epic"),
        (("epic", "project-b"), "Epic epic-1 belongs to another project"),
        (("epic", "project-hidden"), "Epic not found: epic-1"),
        (("task", "project-hidden"), "Epic not found: epic-1"),
        (("epic", "project-a"), None),
    ],
)
async def test_add_mcp_entity_checks_the_epic_a_task_names(
    monkeypatch, epic: KeyError | tuple[str, str], refusal: str | None
) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    stored = (
        AsyncMock(side_effect=epic)
        if isinstance(epic, KeyError)
        else AsyncMock(
            return_value=Entity(
                id="epic-1",
                name="Payments",
                entity_type=EntityType(epic[0]),
                metadata={"project_id": epic[1]},
            )
        )
    )
    runtime = SimpleNamespace(entity_manager=SimpleNamespace(get=stored))
    add = AsyncMock(return_value={"success": True, "id": "task_123"})
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])

    async def add_task() -> dict[str, Any]:
        return await _add_mcp_entity(
            title="Retry the payment",
            content="Retry once, then alert.",
            entity_type="task",
            category=None,
            languages=None,
            tags=None,
            related_to=None,
            metadata={"epic_id": "epic-1"},
            project="project-a",
            priority=None,
            assignees=None,
            due_date=None,
            technologies=None,
            depends_on=None,
            repository_url=None,
        )

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects",
            AsyncMock(return_value={"project-a", "project-b"}),
        ),
        patch(
            "sibyl_core.services.graph.get_surreal_graph_runtime", AsyncMock(return_value=runtime)
        ),
        patch("sibyl_core.tools.core.add", add),
    ):
        if refusal is None:
            assert (await add_task())["success"] is True
        else:
            with pytest.raises(ValueError, match=refusal):
                await add_task()

    assert add.await_count == (1 if refusal is None else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("accessible", [None, set(), {"project-a"}])
async def test_add_mcp_entity_creates_project_record_for_projects(
    accessible: set[str] | None,
) -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    add = AsyncMock(return_value={"success": True, "id": "project_123"})

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value=accessible)
        ),
        patch("sibyl_core.tools.core.add", add),
        patch("sibyl.mcp_tools.memory.create_project_record", AsyncMock()) as create_project,
    ):
        result = await _add_mcp_entity(
            title="Sibyl",
            content="Memory runtime",
            entity_type="project",
            category=None,
            languages=None,
            tags=None,
            related_to=None,
            metadata=None,
            project=None,
            priority=None,
            assignees=None,
            due_date=None,
            technologies=None,
            depends_on=None,
            repository_url="https://github.com/hyperb1iss/sibyl",
        )

    assert result["success"] is True
    assert result["id"] == "project_123"
    assert add.await_args.kwargs["sync"] is True
    create_project.assert_awaited_once_with(
        organization_id=UUID(ctx.org_id),
        owner_user_id=UUID(ctx.user_id),
        graph_project_id="project_123",
        name="Sibyl",
        description="Memory runtime",
    )


@pytest.mark.asyncio
async def test_add_mcp_entity_leaves_a_task_note_to_the_action_that_checks_the_task() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    add = AsyncMock(return_value={"success": True, "id": "note_1"})

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch("sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value=None)),
        patch("sibyl_core.tools.core.add", add),
        pytest.raises(ToolRefusedError, match="add_note"),
    ):
        await _add_mcp_entity(
            title="Root cause",
            content="The lock was never released.",
            entity_type="Note",
            category=None,
            languages=None,
            tags=None,
            related_to=None,
            metadata={"task_id": "task_theirs"},
            project=None,
            priority=None,
            assignees=None,
            due_date=None,
            technologies=None,
            depends_on=None,
            repository_url=None,
        )

    add.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entity_type", "key_projects"), [("decision", None), ("project", ["project-a"])]
)
async def test_add_mcp_entity_requires_project_for_restricted_credentials(
    entity_type: str, key_projects: list[str] | None
) -> None:
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id=str(uuid4()),
        scopes=["mcp"],
        api_key_project_ids=key_projects,
    )
    add = AsyncMock()

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.add", add),
        pytest.raises(ValueError, match="Project is required"),
    ):
        await _add_mcp_entity(
            title="Unscoped add",
            content="Restricted credentials should not create org-wide graph memory.",
            entity_type=entity_type,
            category=None,
            languages=None,
            tags=None,
            related_to=None,
            metadata=None,
            project=None,
            priority=None,
            assignees=None,
            due_date=None,
            technologies=None,
            depends_on=None,
            repository_url=None,
        )

    add.assert_not_awaited()


@pytest.mark.asyncio
async def test_add_mcp_entity_clamps_conflict_threshold_floor_for_mcp_callers(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    add = AsyncMock(return_value={"success": True, "id": "task_123"})

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.add", add),
    ):
        await _add_mcp_entity(
            title="Probe threshold floor",
            content="Threshold should not be weakenable by remote callers.",
            entity_type="task",
            category=None,
            languages=None,
            tags=None,
            related_to=None,
            metadata=None,
            project="project-a",
            priority=None,
            assignees=None,
            due_date=None,
            technologies=None,
            depends_on=None,
            repository_url=None,
            conflict_threshold=-1.0,
        )

    assert add.await_args.kwargs["conflict_threshold"] == 0.85


@pytest.mark.asyncio
async def test_add_mcp_entity_denies_missing_actor_with_policy_reason() -> None:
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id=None,
        scopes=["mcp"],
        api_key_project_ids=["project-a"],
    )
    add = AsyncMock()

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch("sibyl_core.tools.core.add", add),
        pytest.raises(ValueError, match="principal_mismatch"),
    ):
        await _add_mcp_entity(
            title="Actorless add",
            content="Writes need actor context.",
            entity_type="decision",
            category=None,
            languages=None,
            tags=None,
            related_to=None,
            metadata=None,
            project="project-a",
            priority=None,
            assignees=None,
            due_date=None,
            technologies=None,
            depends_on=None,
            repository_url=None,
        )

    add.assert_not_awaited()


@pytest.mark.asyncio
async def test_manage_mcp_complete_task_routes_through_workflow_service(monkeypatch) -> None:
    """H8 regression guard: an MCP complete_task now goes through the shared
    workflow service (lock + broadcast + project-activity) and enqueues the
    learning jobs, instead of the old broadcast-less core manage() body."""
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    from sibyl.services.work_item_workflow import WorkItemAction, WorkItemTransition
    from sibyl_core.models.entities import EntityType

    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    manage = AsyncMock()
    entity_manager = SimpleNamespace(
        get=AsyncMock(
            return_value=Entity(
                id="task-1",
                name="Ship it",
                entity_type=EntityType.TASK,
                metadata={"project_id": "project-a"},
            )
        )
    )
    runtime = SimpleNamespace(entity_manager=entity_manager)
    transition_result = WorkItemTransition(
        action=WorkItemAction.COMPLETE_TASK,
        item_id="task-1",
        entity_type=EntityType.TASK,
        status="done",
        name="Ship it",
        revision=2,
        fields={"learnings": "MCP task learning needs policy context."},
        task_data={"id": "task-1", "title": "Ship it"},
    )
    transition = AsyncMock(return_value=transition_result)
    episode_enqueue = AsyncMock(return_value="episode-job")
    procedure_enqueue = AsyncMock(return_value="procedure-job")
    data = {
        "learnings": "MCP task learning needs policy context.",
        "expected_revision": 1,
        "idempotency_key": "mcp-complete-1",
    }
    get_idempotency = AsyncMock(side_effect=lambda _session, *, record: (record, True))
    save_idempotency = AsyncMock(side_effect=lambda _session, *, record: record)

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch(
            "sibyl_core.services.graph.get_surreal_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.services.work_item_workflow.transition_work_item", transition),
        patch("sibyl.jobs.queue.enqueue_create_learning_episode", episode_enqueue),
        patch("sibyl.jobs.queue.enqueue_create_learning_procedure", procedure_enqueue),
        patch(
            "sibyl.persistence.content_runtime.reserve_api_idempotency_record",
            get_idempotency,
        ),
        patch(
            "sibyl.persistence.content_runtime.complete_api_idempotency_record",
            save_idempotency,
        ),
        patch("sibyl_core.tools.manage.manage", manage),
    ):
        result = await _manage_mcp_action(
            action="complete_task",
            entity_id="task-1",
            data=data,
        )

    # The work-item service owns the lock + broadcast + project-activity, so the
    # old core manage() transition body is never reached on this path.
    manage.assert_not_awaited()
    transition.assert_awaited_once()
    assert transition.await_args.args[0] == ctx.org_id
    assert transition.await_args.args[1] == "task-1"
    assert transition.await_args.args[2] == WorkItemAction.COMPLETE_TASK
    assert transition.await_args.kwargs["expected_revision"] == 1
    # The completion is credited to the authenticated caller.
    assert transition.await_args.kwargs["actor_id"] == ctx.user_id

    # Learning jobs are enqueued with the policy context the authz step resolved.
    expected_policy = {
        "actor_user_id": ctx.user_id,
        "organization_id": ctx.org_id,
        "organization_role": None,
        "is_global_admin": False,
        "accessible_projects": ["project-a"],
        "accessible_teams": [],
        "accessible_delegations": [],
        "delegated_authority": None,
        "agent_id": None,
        "project_id": "project-a",
        "memory_space": "project",
        "scope_key": "project-a",
        "source_surface": "mcp_manage",
    }
    episode_enqueue.assert_awaited_once_with(
        {"id": "task-1", "title": "Ship it"}, ctx.org_id, policy_context=expected_policy
    )
    procedure_enqueue.assert_awaited_once_with(
        {"id": "task-1", "title": "Ship it"}, ctx.org_id, policy_context=expected_policy
    )

    assert result["success"] is True
    assert result["action"] == "complete_task"
    assert result["policy_reason"] == "same_scope_write_allowed"
    assert result["data"]["status"] == "done"
    assert result["data"]["learning_episode_job_id"] == "episode-job"
    assert result["data"]["learning_procedure_job_id"] == "procedure-job"
    receipt = result["data"]["mutation_receipt"]
    assert receipt == {
        "operation_id": "mcp-complete-1",
        "applied": True,
        "revision": 2,
        "affected_records": ["entity:task-1"],
        "idempotency_key": "mcp-complete-1",
        "replayed": False,
    }
    # A client that has only tools can do nothing with the address of a REST route.
    assert "deprecation" not in result["data"]

    noted, saved_record = [call.kwargs["record"] for call in save_idempotency.await_args_list]
    assert noted.response_body["transition"]["revision"] == 2
    transition.reset_mock()

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch(
            "sibyl.mcp_tools.management._authorize_mcp_manage_action", AsyncMock(return_value=None)
        ),
        patch(
            "sibyl.persistence.content_runtime.reserve_api_idempotency_record",
            AsyncMock(return_value=(saved_record, False)),
        ),
        patch("sibyl.services.work_item_workflow.transition_work_item", transition),
    ):
        replayed = await _manage_mcp_action(
            action="complete_task",
            entity_id="task-1",
            data=data,
        )

    transition.assert_not_awaited()
    assert replayed["data"]["mutation_receipt"]["replayed"] is True
    episode_enqueue.assert_awaited_once()
    procedure_enqueue.assert_awaited_once()


@pytest.mark.asyncio
async def test_manage_memory_correction_returns_audited_receipt(monkeypatch) -> None:
    monkeypatch.setattr(
        "sibyl.mcp_tools.context.get_writable_projects", AsyncMock(return_value=set())
    )
    monkeypatch.setattr(
        "sibyl.mcp_tools.context.get_maintained_projects", AsyncMock(return_value=set())
    )
    ctx = McpContext(org_id="org-1", user_id="user-1", scopes=["mcp"])
    memory = SimpleNamespace(
        id="raw-1",
        memory_scope=MemoryScope.PROJECT,
        principal_id="user-1",
        scope_key="project-a",
        project_id="project-a",
    )
    preview = MemoryCorrectionPreview(
        allowed=True,
        source_id="raw-1",
        action="mark_wrong",
        reason="Incorrect",
        audit_action="memory.correction.mark_wrong",
        affected_source_ids=["raw-1"],
        affected_derived_ids=["decision-1"],
        target_lifecycle_state="contested",
        target_lifecycle_flags=[],
        reversible=True,
        recall_impact={},
        synthesis_impact={},
    )
    result = MemoryCorrectionResult(
        applied=True,
        preview=preview,
        updated_memory=SimpleNamespace(revision=2),
    )

    with (
        patch("sibyl.mcp_tools.management.get_raw_memory", AsyncMock(return_value=memory)),
        patch(
            "sibyl_core.services.memory.apply_memory_correction",
            AsyncMock(return_value=result),
        ) as apply_correction,
        patch("sibyl.mcp_tools.management.log_memory_audit_event", AsyncMock()) as audit,
    ):
        response = await _manage_memory_correction(
            ctx=ctx,
            entity_id="raw-1",
            data={
                "action": "mark_wrong",
                "reason": "Incorrect",
                "expected_revision": 1,
                "idempotency_key": "correct-1",
            },
            accessible_projects=None,
            policy_decision=None,
        )

    assert response["success"] is True
    assert response["data"]["mutation_receipt"] == {
        "operation_id": "correct-1",
        "applied": True,
        "revision": 2,
        "affected_records": ["raw_captures:raw-1"],
        "idempotency_key": "correct-1",
        "replayed": False,
    }
    apply_correction.assert_awaited_once_with(
        organization_id="org-1",
        source_id="raw-1",
        principal_id="user-1",
        action="mark_wrong",
        reason="Incorrect",
        accessible_projects={"project-a"},
        accessible_teams=None,
        writable_projects=set(),
        maintained_projects=set(),
        replacement_source_id=None,
        duplicate_of_source_id=None,
        revised_content=None,
        expected_revision=1,
        allowed_memory_scope_keys=None,
    )
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["action"] == "memory.correction.mark_wrong"
    assert "Incorrect" not in str(audit.await_args.kwargs)


@pytest.mark.asyncio
async def test_manage_mcp_complete_task_records_cited_memories(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    from sibyl.services.work_item_workflow import WorkItemAction, WorkItemTransition
    from sibyl_core.models.entities import EntityType

    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    manage = AsyncMock()
    entity_manager = SimpleNamespace(
        get=AsyncMock(
            return_value=Entity(
                id="task-1",
                name="Ship it",
                entity_type=EntityType.TASK,
                metadata={"project_id": "project-a"},
            )
        )
    )
    runtime = SimpleNamespace(entity_manager=entity_manager)
    transition_result = WorkItemTransition(
        action=WorkItemAction.COMPLETE_TASK,
        item_id="task-1",
        entity_type=EntityType.TASK,
        status="done",
        name="Ship it",
        task_data={"id": "task-1", "title": "Ship it", "project_id": "project-a"},
    )
    transition = AsyncMock(return_value=transition_result)
    record_citations = AsyncMock(
        return_value={"cited_count": 2, "coverage_complete": True, "stamped_count": 2}
    )

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch(
            "sibyl_core.services.graph.get_surreal_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.services.work_item_workflow.transition_work_item", transition),
        patch("sibyl_core.tools.usage_citation.record_cited_item_usages", record_citations),
        patch("sibyl_core.tools.manage.manage", manage),
    ):
        result = await _manage_mcp_action(
            action="complete_task",
            entity_id="task-1",
            data={"cited_ids": ["decision-1", "raw_memory:raw-1"]},
        )

    manage.assert_not_awaited()
    record_citations.assert_awaited_once_with(
        ["decision-1", "raw_memory:raw-1"],
        organization_id=ctx.org_id,
        principal_id=ctx.user_id,
        project_id="project-a",
        source_surface="mcp_manage_complete_task",
        accessible_projects={"project-a"},
        accessible_teams=frozenset(),
        accessible_delegations=frozenset(),
        allowed_memory_scope_keys=None,
        request_metadata={
            "action": "complete_task",
            "has_learnings": False,
            "task_id": "task-1",
        },
    )
    assert result["data"]["citation_usage"]["stamped_count"] == 2


@pytest.mark.asyncio
async def test_manage_workflow_transition_errors_return_structured_response() -> None:
    """H8 parity on the failure path: a missing or locked work item over the MCP
    transition path returns a structured success=False, not a raw exception (the
    old core manage() wrapped everything in except Exception; the unified path
    must keep that contract)."""
    from sibyl.locks import LockAcquisitionError
    from sibyl.services.work_item_workflow import WorkItemAction

    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])

    async def _run(exc: Exception) -> dict:
        with patch(
            "sibyl.services.work_item_workflow.transition_work_item",
            AsyncMock(side_effect=exc),
        ):
            return await _manage_workflow_transition(
                ctx=ctx,
                action="start_task",
                work_item_action=WorkItemAction.START_TASK,
                entity_id="task-404",
                data={},
                policy_decision=None,
            )

    missing = await _run(KeyError("task-404"))
    assert missing["success"] is False
    assert "not found" in missing["message"].lower()

    locked = await _run(LockAcquisitionError("task-404", ctx.org_id))
    assert locked["success"] is False
    assert "locked" in locked["message"].lower()


@pytest.mark.asyncio
async def test_manage_mcp_project_analysis_uses_registered_read_grants(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"], org_role="owner")
    manage = AsyncMock(return_value={"success": True, "action": "prioritize"})

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.services.graph.get_surreal_graph_runtime", AsyncMock()) as runtime,
        patch("sibyl_core.tools.manage.manage", manage),
    ):
        result = await _manage_mcp_action(
            action="prioritize",
            entity_id="project-a",
            data=None,
        )

    assert result == {
        "success": True,
        "action": "prioritize",
        "policy_reason": "project_access_verified",
    }
    runtime.assert_not_awaited()
    manage.assert_awaited_once_with(
        action="prioritize",
        entity_id="project-a",
        data={
            "organization_id": ctx.org_id,
            "user_id": ctx.user_id,
            "author_name": "",
        },
        organization_id=ctx.org_id,
        principal_id=ctx.user_id,
        accessible_projects={"project-a"},
        accessible_teams=set(),
        accessible_delegations=set(),
        allowed_memory_scope_keys=None,
    )


@pytest.mark.asyncio
async def test_manage_mcp_action_denies_inaccessible_task_project(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    manage = AsyncMock()
    entity_manager = SimpleNamespace(
        get=AsyncMock(
            return_value=Entity(
                id="task-1",
                name="Ship it",
                entity_type=EntityType.TASK,
                metadata={"project_id": "project-b"},
            )
        )
    )
    runtime = SimpleNamespace(entity_manager=entity_manager)

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch(
            "sibyl_core.services.graph.get_surreal_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl_core.tools.manage.manage", manage),
        pytest.raises(ValueError, match=r"^Entity not found: task-1$"),
    ):
        await _manage_mcp_action(
            action="complete_task",
            entity_id="task-1",
            data={"learnings": "hidden"},
        )

    manage.assert_not_awaited()


@pytest.mark.asyncio
async def test_manage_mcp_action_denies_missing_actor_with_policy_reason() -> None:
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id=None,
        scopes=["mcp"],
        api_key_project_ids=["project-a"],
    )
    manage = AsyncMock()
    entity_manager = SimpleNamespace(
        get=AsyncMock(
            return_value=Entity(
                id="task-1",
                name="Ship it",
                entity_type=EntityType.TASK,
                metadata={"project_id": "project-a"},
            )
        )
    )
    runtime = SimpleNamespace(entity_manager=entity_manager)

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl_core.services.graph.get_surreal_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl_core.tools.manage.manage", manage),
        pytest.raises(ValueError, match="principal_mismatch"),
    ):
        await _manage_mcp_action(
            action="complete_task",
            entity_id="task-1",
            data={"learnings": "hidden"},
        )

    manage.assert_not_awaited()


@pytest.mark.asyncio
async def test_remember_mcp_memory_links_single_active_project_task(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    add = AsyncMock(return_value={"success": True, "id": "decision_123", "revision": 1})
    remember_raw = AsyncMock(
        return_value=SimpleNamespace(
            id="raw_123",
            source_id="mcp:remember:decision",
            raw_content="Remember writes should attach to the active task.",
            revision=1,
            metadata={},
        )
    )
    explore = AsyncMock(return_value=SimpleNamespace(entities=[SimpleNamespace(id="task_active")]))

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.add", add),
        patch("sibyl_core.services.surreal_content.remember_raw_memory", remember_raw),
        patch("sibyl_core.tools.core.explore", explore),
        patch("sibyl.mcp_tools.policy.validate_relationship_targets_for_caller", AsyncMock()),
    ):
        await _remember_mcp_memory(
            title="Use scoped memory",
            content="Remember writes should attach to the active task.",
            kind="decision",
            domain="sibyl",
            project="project-a",
            tags=None,
            related_to=["plan_1"],
            task_ids=["task_manual", "plan_1"],
            metadata=None,
        )

    add.assert_awaited_once()
    assert add.await_args.kwargs["related_to"] == ["plan_1", "task_manual", "task_active"]
    assert add.await_args.kwargs["metadata"]["raw_memory_id"] == "raw_123"
    assert remember_raw.await_args.kwargs["provenance"]["related_to"] == [
        "plan_1",
        "task_manual",
        "task_active",
    ]
    explore.assert_awaited_once_with(
        mode="list",
        types=["task"],
        project="project-a",
        status="doing",
        limit=2,
        organization_id=ctx.org_id,
        principal_id=ctx.user_id,
        accessible_projects={"project-a"},
        allowed_memory_scope_keys=None,
    )


@pytest.mark.asyncio
async def test_resolve_mcp_capture_links_skips_active_lookup_without_project() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])

    with patch("sibyl_core.tools.core.explore", AsyncMock()) as explore:
        links = await _resolve_mcp_capture_links(
            ctx=ctx,
            project=None,
            related_to=["plan_1"],
            task_ids=["task_1", "plan_1"],
            active_task=True,
            accessible_projects={"project-a"},
        )

    assert links == ["plan_1", "task_1"]
    explore.assert_not_awaited()


@pytest.mark.asyncio
async def test_resolve_mcp_capture_links_skips_ambiguous_active_tasks() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    explore = AsyncMock(
        return_value=SimpleNamespace(
            entities=[SimpleNamespace(id="task_one"), SimpleNamespace(id="task_two")]
        )
    )

    with patch("sibyl_core.tools.core.explore", explore):
        links = await _resolve_mcp_capture_links(
            ctx=ctx,
            project="project-a",
            related_to=["plan_1"],
            task_ids=None,
            active_task=True,
            accessible_projects={"project-a"},
        )

    assert links == ["plan_1"]


@pytest.mark.asyncio
async def test_resolve_mcp_capture_links_looks_up_the_active_task_as_the_caller() -> None:
    """Enforcing scope against no reader hides every scoped task.

    The lookup then returns nothing, which is indistinguishable from the
    project genuinely having no task in flight.
    """
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    explore = AsyncMock(return_value=SimpleNamespace(entities=[SimpleNamespace(id="task_one")]))

    with patch("sibyl_core.tools.core.explore", explore):
        links = await _resolve_mcp_capture_links(
            ctx=ctx,
            project="project-a",
            related_to=None,
            task_ids=None,
            active_task=True,
            accessible_projects={"project-a"},
        )

    assert links == ["task_one"]
    assert explore.await_args.kwargs["principal_id"] == ctx.user_id
    assert explore.await_args.kwargs["accessible_projects"] == {"project-a"}


@pytest.mark.asyncio
async def test_resolve_mcp_capture_links_falls_back_when_lookup_fails() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])

    with patch("sibyl_core.tools.core.explore", AsyncMock(side_effect=RuntimeError("boom"))):
        links = await _resolve_mcp_capture_links(
            ctx=ctx,
            project="project-a",
            related_to=["plan_1"],
            task_ids=["task_1"],
            active_task=True,
            accessible_projects={"project-a"},
        )

    assert links == ["plan_1", "task_1"]


@pytest.mark.asyncio
async def test_reflect_mcp_memory_links_single_active_task_when_persisting(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    monkeypatch.setattr(
        mcp_context_module, "get_maintained_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    pack = ReflectionPack(
        source_title="Planning",
        source_id="session_1",
        intent="build",
        domain="sibyl",
        project="project-a",
        candidates=[
            ReflectionCandidate(
                kind="decision",
                title="Decision: Use reflection",
                content="Reflect writes should attach to task context.",
                reason="captures a choice",
                confidence=0.87,
            )
        ],
        total_candidates=1,
    )
    reflect_memory = AsyncMock(return_value=pack)
    explore = AsyncMock(return_value=SimpleNamespace(entities=[SimpleNamespace(id="task_active")]))

    with (
        patch(
            "sibyl.mcp_tools.policy.get_project_default_memory_scope",
            AsyncMock(return_value=MemoryScope.PROJECT),
        ),
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.reflect_memory", reflect_memory),
        patch("sibyl.mcp_tools.policy.validate_relationship_targets_for_caller", AsyncMock()),
        patch("sibyl_core.tools.core.explore", explore),
        patch("sibyl.api.context_audit.log_memory_audit_event", AsyncMock()) as audit,
    ):
        result = await _reflect_mcp_memory(
            content="We decided to link reflection to active work.",
            source_title="Planning",
            intent="build",
            domain="sibyl",
            project="project-a",
            related_to=["plan_1"],
            task_ids=["task_manual", "plan_1"],
            persist=True,
        )

    assert result["source_title"] == "Planning"
    assert reflect_memory.await_args.kwargs["related_to"] == [
        "plan_1",
        "task_manual",
        "task_active",
    ]
    assert reflect_memory.await_args.kwargs["principal_id"] == ctx.user_id
    assert reflect_memory.await_args.kwargs["accessible_projects"] == {"project-a"}
    assert reflect_memory.await_args.kwargs["writable_projects"] == {"project-a"}
    assert reflect_memory.await_args.kwargs["maintained_projects"] == {"project-a"}
    assert reflect_memory.await_args.kwargs["memory_scope"] == "project"
    assert reflect_memory.await_args.kwargs["scope_key"] == "project-a"
    assert reflect_memory.await_args.kwargs["persist_review"] is False
    audit.assert_awaited_once()
    assert audit.await_args.kwargs["action"] == "memory.reflect"
    assert audit.await_args.kwargs["source_surface"] == "mcp_reflect"
    assert audit.await_args.kwargs["memory_scope"] == "project"
    assert audit.await_args.kwargs["scope_key"] == "project-a"
    assert audit.await_args.kwargs["source_ids"] == ["session_1"]
    assert audit.await_args.kwargs["derived_ids"] == []
    assert audit.await_args.kwargs["details"]["related_to_count"] == 3
    explore.assert_awaited_once()


@pytest.mark.asyncio
async def test_reflect_mcp_memory_records_cited_memories() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    pack = ReflectionPack(
        source_title="Planning",
        source_id="session_1",
        intent="build",
        domain="sibyl",
        project="project-a",
        candidates=[],
        total_candidates=0,
    )
    record_citations = AsyncMock(
        return_value={"cited_count": 2, "coverage_complete": True, "stamped_count": 2}
    )

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.reflect_memory", AsyncMock(return_value=pack)),
        patch(
            "sibyl_core.tools.core.explore", AsyncMock(return_value=SimpleNamespace(entities=[]))
        ),
        patch("sibyl.api.context_audit.log_memory_audit_event", AsyncMock()),
        patch("sibyl_core.tools.usage_citation.record_cited_item_usages", record_citations),
    ):
        result = await _reflect_mcp_memory(
            content="We cited the retrieved context.",
            project="project-a",
            cited_ids=["decision-1", "raw_memory:raw-1"],
        )

    record_citations.assert_awaited_once_with(
        ["decision-1", "raw_memory:raw-1"],
        organization_id=ctx.org_id,
        principal_id=ctx.user_id,
        project_id="project-a",
        source_surface="mcp_reflect",
        accessible_projects={"project-a"},
        accessible_teams=frozenset(),
        accessible_delegations=frozenset(),
        allowed_memory_scope_keys=None,
        request_metadata={
            "active_task": True,
            "intent": "general",
            "persist": False,
            "source_title": "Session reflection",
        },
    )
    assert result["citation_usage"]["stamped_count"] == 2


@pytest.mark.asyncio
async def test_reflect_mcp_memory_persist_enforces_api_key_memory_scope(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-b"})
    )
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id=str(uuid4()),
        scopes=["mcp"],
        api_key_memory_scope_keys=[api_key_memory_scope_key("project", "project-a")],
    )

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-b"})
        ),
        patch("sibyl_core.tools.core.reflect_memory", AsyncMock()) as reflect_memory,
        pytest.raises(ValueError, match="api_key_memory_space_denied"),
    ):
        await _reflect_mcp_memory(
            content="Denied",
            project="project-b",
            persist=True,
        )

    reflect_memory.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_mcp_context_uses_legacy_api_key_auth() -> None:
    raw = "sk_live_test_token"
    auth = SimpleNamespace(
        api_key_id=uuid4(),
        organization_id=uuid4(),
        user_id=uuid4(),
        scopes=["mcp"],
        project_ids=[uuid4()],
    )

    with (
        patch("sibyl.mcp_tools.context.get_access_token", return_value=SimpleNamespace(token=raw)),
        patch(
            "sibyl.mcp_tools.context.authenticate_api_key", AsyncMock(return_value=auth)
        ) as authenticate,
        patch(
            "sibyl.mcp_tools.context.resolve_auth_context",
            AsyncMock(
                side_effect=lambda *, claims: stub_auth_context(
                    user_id=claims["sub"], organization_id=claims["org"]
                )
            ),
        ) as resolve_role,
    ):
        result = await _get_mcp_context()

    assert result == McpContext(
        org_id=str(auth.organization_id),
        user_id=str(auth.user_id),
        scopes=["mcp"],
        api_key_id=str(auth.api_key_id),
        api_key_project_ids=[str(auth.project_ids[0])],
        org_role="member",
        is_api_key=True,
    )
    authenticate.assert_awaited_once_with(raw)
    resolve_role.assert_awaited_once_with(
        claims={"org": str(auth.organization_id), "sub": str(auth.user_id), "scopes": ["mcp"]}
    )


@pytest.mark.parametrize("role", ["owner", "admin", "member"])
@pytest.mark.asyncio
async def test_require_mcp_context_allows_current_writer_roles(role: str) -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), org_role=role)

    with patch("sibyl.mcp_tools.context.get_context", AsyncMock(return_value=ctx)):
        assert await _require_mcp_context(write=True) is ctx


@pytest.mark.parametrize("role", ["viewer", None])
@pytest.mark.asyncio
async def test_require_mcp_context_denies_non_writer_roles(role: str | None) -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), org_role=role)

    with (
        patch("sibyl.mcp_tools.context.get_context", AsyncMock(return_value=ctx)),
        pytest.raises(ValueError, match="organization_write_forbidden"),
    ):
        await _require_mcp_context(write=True)


@pytest.mark.parametrize(
    "target",
    [
        pytest.param(None, id="absent"),
        pytest.param(
            Entity(
                id="decision_hidden",
                name="Hidden",
                entity_type=EntityType.DECISION,
                metadata={"memory_scope": "private", "principal_id": "other-user"},
            ),
            id="hidden",
        ),
    ],
)
@pytest.mark.asyncio
async def test_remember_refuses_hidden_target_before_reservation_or_write(
    monkeypatch, target: object
) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id="current-user",
        scopes=["mcp"],
        org_role="member",
    )
    entity_manager = SimpleNamespace(get=AsyncMock(side_effect={"decision_hidden": target}.get))
    runtime = SimpleNamespace(entity_manager=entity_manager)
    reserve = AsyncMock()
    remember_raw = AsyncMock()
    add = AsyncMock()

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch(
            "sibyl_core.services.graph.get_surreal_graph_runtime",
            AsyncMock(return_value=runtime),
        ),
        patch("sibyl.mcp_tools.memory.reserve_idempotency_record", reserve),
        patch("sibyl_core.services.surreal_content.remember_raw_memory", remember_raw),
        patch("sibyl_core.tools.core.add", add),
        pytest.raises(ValueError, match="Related entity not found: decision_hidden"),
    ):
        await _remember_mcp_memory.__wrapped__(
            title="Cannot link hidden memory",
            content="The target check must happen before any durable effect.",
            kind="decision",
            domain="sibyl",
            project="project-a",
            tags=None,
            related_to=["decision_hidden"],
            active_task=False,
            idempotency_key="hidden-target-1",
        )

    entity_manager.get.assert_awaited_with("decision_hidden")
    reserve.assert_not_awaited()
    remember_raw.assert_not_awaited()
    add.assert_not_awaited()


@pytest.mark.asyncio
async def test_get_mcp_context_resolves_org_role_live_ignoring_stale_claim() -> None:
    org_id = str(uuid4())
    user_id = str(uuid4())
    raw = "jwt.with.stale.owner.claim"

    with (
        patch("sibyl.mcp_tools.context.get_access_token", return_value=SimpleNamespace(token=raw)),
        patch(
            "sibyl.auth.jwt.verify_access_token",
            return_value={
                "org": org_id,
                "sub": user_id,
                "scopes": ["mcp"],
                "org_role": "owner",
            },
        ),
        patch(
            "sibyl.mcp_tools.context.resolve_auth_context",
            AsyncMock(
                side_effect=lambda *, claims: stub_auth_context(
                    user_id=claims["sub"], organization_id=claims["org"]
                )
            ),
        ) as resolve_role,
    ):
        result = await _get_mcp_context()

    assert result is not None
    assert result.org_id == org_id
    assert result.user_id == user_id
    assert result.org_role == "member"
    resolve_role.assert_awaited_once_with(claims={"org": org_id, "sub": user_id, "scopes": ["mcp"]})


@pytest.mark.asyncio
async def test_get_mcp_context_drops_role_when_membership_revoked() -> None:
    org_id = str(uuid4())
    user_id = str(uuid4())
    raw = "jwt.with.stale.admin.claim"

    with (
        patch("sibyl.mcp_tools.context.get_access_token", return_value=SimpleNamespace(token=raw)),
        patch(
            "sibyl.auth.jwt.verify_access_token",
            return_value={
                "org": org_id,
                "sub": user_id,
                "scopes": ["mcp"],
                "org_role": "admin",
            },
        ),
        patch(
            "sibyl.mcp_tools.context.resolve_auth_context",
            AsyncMock(
                side_effect=lambda *, claims: stub_auth_context(
                    user_id=claims["sub"], organization_id=claims["org"], org_role=None
                )
            ),
        ) as resolve_role,
    ):
        result = await _get_mcp_context()

    assert result is None
    resolve_role.assert_awaited_once_with(claims={"org": org_id, "sub": user_id, "scopes": ["mcp"]})


@pytest.mark.asyncio
async def test_add_mcp_entity_scopes_a_projectless_add_to_the_caller() -> None:
    """A projectless add is authorized as private, so it has to be stored private.

    The graph row carries no scope column, so an unstamped row lands in the
    fail-open branch of the retrieval check and reads as organization-visible
    memory despite having been authorized as the caller's own.
    """
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    add = AsyncMock(return_value={"success": True, "id": "episode_123"})

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch("sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value=None)),
        patch("sibyl_core.tools.core.add", add),
    ):
        await _add_mcp_entity(
            title="Private learning",
            content="Only mine.",
            entity_type="episode",
            category=None,
            languages=None,
            tags=None,
            related_to=None,
            metadata={"principal_id": "victim", "scope_key": "victim"},
            project=None,
            priority=None,
            assignees=None,
            due_date=None,
            technologies=None,
            depends_on=None,
            repository_url=None,
        )

    metadata = add.await_args.kwargs["metadata"]
    assert metadata["memory_scope"] == "private"
    assert metadata["principal_id"] == ctx.user_id
    assert "scope_key" not in metadata


@pytest.mark.asyncio
async def test_add_mcp_entity_leaves_work_items_unscoped() -> None:
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    add = AsyncMock(return_value={"success": True, "id": "project_123"})

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch("sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value=None)),
        patch("sibyl_core.tools.core.add", add),
        patch("sibyl.mcp_tools.memory.create_project_record", AsyncMock()),
    ):
        await _add_mcp_entity(
            title="Sibyl",
            content="Memory runtime",
            entity_type="project",
            category=None,
            languages=None,
            tags=None,
            related_to=None,
            metadata=None,
            project=None,
            priority=None,
            assignees=None,
            due_date=None,
            technologies=None,
            depends_on=None,
            repository_url=None,
        )

    metadata = add.await_args.kwargs["metadata"]
    assert "memory_scope" not in metadata
    assert "principal_id" not in metadata


@pytest.mark.asyncio
async def test_add_mcp_entity_leaves_a_project_task_unscoped(monkeypatch) -> None:
    """A work item is addressed by project_id, not by a memory scope.

    Scoping it as well would hide it from the internal lookups that resolve a
    capture's active task, which carry project access but no reader identity.
    """
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    ctx = McpContext(org_id=str(uuid4()), user_id=str(uuid4()), scopes=["mcp"])
    add = AsyncMock(return_value={"success": True, "id": "task_123"})

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects", AsyncMock(return_value={"project-a"})
        ),
        patch("sibyl_core.tools.core.add", add),
    ):
        await _add_mcp_entity(
            title="Wire the lookup",
            content="Work item content.",
            entity_type="task",
            category=None,
            languages=None,
            tags=None,
            related_to=None,
            metadata={"principal_id": "victim", "scope_key": "project-victim"},
            project="project-a",
            priority=None,
            assignees=None,
            due_date=None,
            technologies=None,
            depends_on=None,
            repository_url=None,
        )

    metadata = add.await_args.kwargs["metadata"]
    assert "memory_scope" not in metadata
    assert "principal_id" not in metadata
    assert "scope_key" not in metadata


def _mcp_tool(name: str):
    from mcp.server import MCPServer

    from sibyl.mcp_tools.registration import register_tools

    mcp = MCPServer("scope-tests")
    register_tools(mcp)
    return mcp._tool_manager.get_tool(name).fn


@pytest.mark.asyncio
async def test_mcp_explore_authorizes_graph_navigation_as_the_caller() -> None:
    """Browsing the graph is a read, so it carries the reader's identity.

    Project membership alone does not authorize a private memory, and explore
    returns names, descriptions and the metadata bag.
    """
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id=str(uuid4()),
        scopes=["mcp"],
        api_key_memory_scope_keys=[api_key_memory_scope_key("project", "project-a")],
    )
    core_explore = AsyncMock(
        return_value=SimpleNamespace(mode="list", entities=[], total=0, filters={})
    )

    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects",
            AsyncMock(return_value={"project-a"}),
        ),
        patch("sibyl_core.tools.core.explore", core_explore),
    ):
        await _mcp_tool("explore")(mode="list", types=["decision"])

    kwargs = core_explore.await_args.kwargs
    assert kwargs["principal_id"] == ctx.user_id
    assert kwargs["allowed_memory_scope_keys"] == {api_key_memory_scope_key("project", "project-a")}


@pytest.mark.asyncio
async def test_manage_refuses_a_private_target_owned_by_another_principal(monkeypatch) -> None:
    """Project membership is not authorization to mutate a private row.

    Entity-targeted manage actions resolved only the target's project id and
    discarded its scope and owner, so every one of them authorized as a
    project write. A contributor on a shared project could complete, block or
    archive another principal's private task by id.
    """
    for grant in ("get_accessible_projects", "get_writable_projects"):
        monkeypatch.setattr(mcp_context_module, grant, AsyncMock(return_value={"project-shared"}))
    # Their role in the project is read from the account store, which is not here.
    monkeypatch.setattr(management_module, "_require_project_write", AsyncMock())
    bob = str(uuid4())
    ctx = McpContext(org_id=str(uuid4()), user_id=bob, scopes=["mcp"])

    def _target(memory_scope: str | None, owner: str | None) -> Entity:
        metadata: dict[str, str] = {"project_id": "project-shared"}
        if memory_scope:
            metadata["memory_scope"] = memory_scope
        if owner:
            metadata["principal_id"] = owner
        return Entity(
            id="task_target", entity_type=EntityType.TASK, name="Target", metadata=metadata
        )

    async def _decide(entity: Entity):
        runtime = SimpleNamespace(
            entity_manager=SimpleNamespace(get=AsyncMock(return_value=entity))
        )
        with patch(
            "sibyl_core.services.graph.get_surreal_graph_runtime",
            AsyncMock(return_value=runtime),
        ):
            return await _authorize_mcp_manage_action(
                ctx=ctx,
                action="complete_task",
                entity_id="task_target",
            )

    with pytest.raises(ValueError, match=r"^Entity not found: task_target$"):
        await _decide(_target("private", "alice"))

    own_private = await _decide(_target("private", bob))
    assert own_private.allowed is True

    # An ordinary work item is still addressed by its project.
    unscoped = await _decide(_target(None, None))
    assert unscoped.allowed is True


@pytest.mark.asyncio
async def test_manage_dispatch_does_not_mutate_a_foreign_private_target(monkeypatch) -> None:
    """Asserts the effect, not the refusal.

    This drives the dispatcher and asserts three effects: no workflow
    transition ran, no idempotency reservation was taken, and the owner is
    still able to act on their own row.
    """
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-shared"})
    )
    # Their role in the project is read from the account store, which is not here.
    monkeypatch.setattr(management_module, "_require_project_write", AsyncMock())
    bob = str(uuid4())
    transitions: list[str] = []
    reservations: list[str] = []

    def _target(memory_scope: str | None, owner: str | None) -> Entity:
        metadata: dict[str, str] = {"project_id": "project-shared"}
        if memory_scope:
            metadata["memory_scope"] = memory_scope
        if owner:
            metadata["principal_id"] = owner
        return Entity(
            id="task_target", entity_type=EntityType.TASK, name="Target", metadata=metadata
        )

    async def _spy_transition(**kwargs: Any) -> dict[str, Any]:
        transitions.append(str(kwargs.get("action")))
        return {"success": True}

    async def _spy_reserve(**kwargs: Any):
        reservations.append(str(kwargs.get("idempotency_key")))
        raise AssertionError("a refused action must not reserve idempotency")

    async def _dispatch(entity: Entity, user_id: str, *, idempotency_key: str | None = None) -> str:
        ctx = McpContext(org_id=str(uuid4()), user_id=user_id, scopes=["mcp"])
        runtime = SimpleNamespace(
            entity_manager=SimpleNamespace(get=AsyncMock(return_value=entity))
        )
        with (
            patch(
                "sibyl_core.services.graph.get_surreal_graph_runtime",
                AsyncMock(return_value=runtime),
            ),
            patch.object(mcp_context_module, "require_context", AsyncMock(return_value=ctx)),
            patch.object(
                mcp_context_module,
                "get_accessible_projects",
                AsyncMock(return_value={"project-shared"}),
            ),
            patch.object(management_module, "_manage_workflow_transition", _spy_transition),
            patch.object(management_module, "reserve_idempotency_record", _spy_reserve),
        ):
            try:
                await management_module._manage_mcp_action(
                    action="complete_task",
                    entity_id="task_target",
                    data={"idempotency_key": idempotency_key} if idempotency_key else {},
                )
            except ValueError as exc:
                return str(exc)
        return "executed"

    outcome = await _dispatch(_target("private", "alice"), bob, idempotency_key="key-1")
    assert outcome == "Entity not found: task_target"
    # The effect: nothing ran and nothing was reserved.
    assert transitions == []
    assert reservations == []

    # The owner is unaffected: the transition actually runs for them.
    transitions.clear()
    assert await _dispatch(_target("private", bob), bob) == "executed"
    assert transitions == ["complete_task"]

    # An ordinary work item is still addressed by its project.
    transitions.clear()
    assert await _dispatch(_target(None, None), bob) == "executed"
    assert transitions == ["complete_task"]


@pytest.mark.asyncio
async def test_remember_mcp_resolves_source_access_beyond_the_target_project(monkeypatch) -> None:
    monkeypatch.setattr(
        mcp_context_module, "get_writable_projects", AsyncMock(return_value={"project-a"})
    )
    grants = [api_key_memory_scope_key("project", "project-a")]
    ctx = McpContext(
        org_id=str(uuid4()),
        user_id=str(uuid4()),
        scopes=["mcp"],
        api_key_memory_scope_keys=grants,
    )
    remember = AsyncMock(
        return_value=SimpleNamespace(
            id="raw_123",
            source_id="mcp:remember:decision",
            raw_content="A note citing another project.",
            revision=3,
            metadata={
                "raw_source_ids": ["source-capture"],
                "source_bindings": {"source-capture": 2},
            },
        )
    )
    with (
        patch("sibyl.mcp_tools.context.require_context", AsyncMock(return_value=ctx)),
        patch(
            "sibyl.mcp_tools.context.get_accessible_projects",
            AsyncMock(return_value={"project-a", "source-project"}),
        ),
        patch(
            "sibyl.mcp_tools.memory.resolve_accessible_team_scope_keys",
            AsyncMock(return_value={"source-team"}),
        ) as teams,
        patch(
            "sibyl_core.tools.core.add", AsyncMock(return_value={"success": True, "id": "row"})
        ) as add,
        patch("sibyl_core.services.surreal_content.remember_raw_memory", remember),
        patch(
            "sibyl_core.tools.core.explore", AsyncMock(return_value=SimpleNamespace(entities=[]))
        ),
        patch("sibyl.mcp_tools.policy.validate_relationship_targets_for_caller", AsyncMock()),
    ):
        await _remember_mcp_memory(
            title="Derived memory",
            content="A note citing another project.",
            kind="decision",
            domain="sibyl",
            project="project-a",
            tags=None,
            related_to=None,
            metadata={"raw_source_ids": ["source-capture"]},
        )
    assert remember.await_args.kwargs["accessible_projects"] == {"project-a", "source-project"}
    assert remember.await_args.kwargs["accessible_teams"] == {"source-team"}
    assert remember.await_args.kwargs["allowed_memory_scope_keys"] == grants
    teams.assert_awaited_once_with(user_id=ctx.user_id, org_id=ctx.org_id, scopes=ctx.scopes)

    assert add.await_args.kwargs["capture_provenance"]["source_bindings"] == {
        "raw_123": 3,
        "source-capture": 2,
    }
