"""Raw memory remember, recall, audit, and citation routes."""

from __future__ import annotations

import asyncio
import time
from functools import partial
from typing import Any

import structlog
from fastapi import APIRouter, Depends, HTTPException, Query, Request

from sibyl.api.errors import outcome_label, title_taken
from sibyl.api.idempotency import (
    id_to_save_under,
    mutation_receipt,
    release_refused_request,
    replay_idempotent_response,
    save_idempotent_response,
    serialize_idempotent_request,
    took_over,
)
from sibyl.api.raw_capture_events import publish_raw_capture_changed
from sibyl.api.routes import (
    entity_policy,
    memory_auth,
    memory_serialization as serialization,
)
from sibyl.api.schemas import (
    MemoryAuditListResponse,
    MemoryCitationRequest,
    MemoryCitationResponse,
    RawMemoryRecallRequest,
    RawMemoryRecallResponse,
    RawMemoryRememberRequest,
    RawMemoryResponse,
)
from sibyl.api.stored_text import readable_body
from sibyl.auth.authorization import may_change_row, verify_entity_project_access
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import (
    get_auth_context,
    get_current_organization,
    require_org_role,
    require_unbound_credential,
)
from sibyl.persistence.auth_runtime import (
    list_memory_audit_events,
)
from sibyl.services.recall_limits import (
    RecallConcurrencyLimitExceededError,
    recall_concurrency_slot,
)
from sibyl_core.auth import AuthOrganization, OrganizationRole, ProjectRole
from sibyl_core.auth.memory_policy import (
    DefaultWriteScope,
    MemoryPolicyAction,
)
from sibyl_core.errors import EntityExistsError, SharedEntryError
from sibyl_core.models.entities import Entity
from sibyl_core.observability import elapsed_ms, telemetry_registry
from sibyl_core.retrieval._search_lifecycle import without_replaced_texts
from sibyl_core.services.memory_expiry import expiry_of_save
from sibyl_core.services.memory_source_validation import SourceReadAuthority
from sibyl_core.services.surreal_content import (
    AGENT_DIARY_CAPTURE_SURFACE,
    RawMemoryRecallResult,
    get_raw_memory,
    recall_raw_memory_with_sources as recall_raw_memory,
    remember_raw_memory,
)
from sibyl_core.tools.add import (
    SCOPES_NOBODY_NAMES,
    refuse_narrower_scope,
    row_a_save_edits,
    scope_of_save,
)

log = structlog.get_logger()

_READ_ROLES = (
    OrganizationRole.OWNER,
    OrganizationRole.ADMIN,
    OrganizationRole.MEMBER,
    OrganizationRole.VIEWER,
)
_WRITE_ROLES = (
    OrganizationRole.OWNER,
    OrganizationRole.ADMIN,
    OrganizationRole.MEMBER,
)
_ADMIN_ROLES = (OrganizationRole.OWNER, OrganizationRole.ADMIN)
_ARCHIVEABLE_REFLECTION_EXCEPTION_REASONS = frozenset(
    {
        "duplicate_candidate",
        "stale_candidate",
    }
)


router = APIRouter(prefix="/memory", tags=["memory"])


async def _capture_expiry(
    request: RawMemoryRememberRequest, edited: Entity | None, *, organization_id: str
) -> dict[str, Any]:
    expires_at = await expiry_of_save(
        edited,
        organization_id=organization_id,
        expires_in=request.expires_in,
        expires_at=request.expires_at,
    )
    return {} if expires_at is None else {"expires_at": expires_at}


def _entry_saved_next(request: RawMemoryRememberRequest) -> tuple[str, str | None] | None:
    """The kind and category of the entry that the caller saves after this text, if any.

    `sibyl remember` stores its text first and the entry after that, under the
    same title. Every release says so in the same way: the kind is in the
    metadata, and the entry's links are in the provenance, even when there are
    none. Text that gets no entry, as with `--raw`, comes without links. The
    capture surface says nothing, because it could be chosen up to 1.6. A copy
    that `sibyl migrate to-team` makes repeats all of this, and names itself.
    """
    kind = request.metadata.get("remember_kind")
    if (
        request.diary
        or "related_to" not in request.provenance
        or "migration" in request.provenance
        or not isinstance(kind, str)
    ):
        return None
    category = request.metadata.get("domain")
    return kind, category if isinstance(category, str) else None


async def _with_the_readers_of_its_entry(
    request: RawMemoryRememberRequest,
    default: DefaultWriteScope | None,
    saved_next: tuple[str, str | None] | None,
    *,
    http_request: Request,
    organization_id: str,
    ctx: AuthContext,
) -> tuple[RawMemoryRememberRequest, str | None, Entity | None]:
    """The request with the scope that its text and the entry after it both get.

    Saving a title again edits the entry that has it. So a save that names no
    scope, which is one with a ``default``, takes the scope of that entry. A
    save that the entry would refuse is refused here, before its text is stored.
    The entry comes along, if the save edits one.
    """
    if saved_next is None:
        return request, default.reason if default else None, None
    kind, category = saved_next
    project = memory_auth.capture_project_hint(request)
    readers = await entity_policy.reader_scope(ctx)
    runtime = await entity_policy.get_entity_graph_runtime(organization_id)
    related = request.provenance["related_to"]
    try:
        await entity_policy.validate_related_to_targets_for_write(
            ctx=ctx,
            organization_id=organization_id,
            entity_manager=runtime.entity_manager,
            related_to=related if isinstance(related, list) else None,
            scope=readers,
        )
    except HTTPException:
        await release_refused_request(http_request)
        raise
    try:
        row = await row_a_save_edits(
            runtime,
            organization_id=organization_id,
            title=request.title,
            entity_type=kind,
            category=category,
            metadata=request.metadata,
            project=project,
            principal_id=ctx.user_id,
            reader=readers,
            may_change=partial(may_change_row, ctx),
            refuse_taken=True,
        )
        if default is None:
            refuse_narrower_scope(
                row,
                memory_scope=request.memory_scope,
                scope_key=request.scope_key,
                project=project,
            )
            return request, None, row
        landed = scope_of_save(row, default, project=project)
        if landed.memory_scope in SCOPES_NOBODY_NAMES:
            # The entry's request will name this scope, and would be refused for it.
            refuse_narrower_scope(row, memory_scope="private", scope_key=None, project=project)
    except EntityExistsError as exc:
        await release_refused_request(http_request)
        shared = str(exc) if isinstance(exc, SharedEntryError) else None
        raise title_taken(kind, shared=shared) from exc
    scope = {"memory_scope": landed.memory_scope.value, "scope_key": landed.scope_key}
    return request.model_copy(update=scope), landed.reason, row


@router.post(
    "/raw",
    response_model=RawMemoryResponse,
    dependencies=[Depends(require_org_role(*_WRITE_ROLES)), Depends(readable_body)],
)
@serialize_idempotent_request
async def remember_raw(
    request: RawMemoryRememberRequest,
    http_request: Request = memory_auth.REQUEST_AUTO_INJECT_SENTINEL,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
    replay_interrupted: bool = Query(
        default=True, description="Allow re-execution when an earlier receipt is incomplete"
    ),
) -> RawMemoryResponse:
    """Store verbatim memory before extraction or graph reflection."""
    principal_id = ctx.user_id
    if not principal_id:
        raise HTTPException(status_code=401, detail="Not authenticated")

    started_at = time.perf_counter()
    try:
        capture_surface = AGENT_DIARY_CAPTURE_SURFACE if request.diary else request.capture_surface
        source_id = request.source_id or f"{capture_surface}:manual"
        # Replay matches on the body the caller sent, so a retry after the
        # project's default changed still finds its first response.
        request_body = request.model_dump(mode="json")
        default: DefaultWriteScope | None = None
        if request.memory_scope is None and request.scope_key:
            # The default decides the key along with the scope, so a key on
            # its own would be silently replaced; refuse it instead.
            raise HTTPException(status_code=422, detail="scope_key requires memory_scope")
        if request.memory_scope is None:
            default = await memory_auth.resolve_capture_default_scope(
                ctx=ctx,
                project_id=None if request.diary else memory_auth.capture_project_hint(request),
            )
            request = request.model_copy(
                update={
                    "memory_scope": default.memory_scope.value,
                    "scope_key": default.scope_key,
                }
            )
        memory_auth.refuse_project_scope_key_mismatch(
            memory_scope=request.memory_scope,
            scope_key=request.scope_key,
            project_id=memory_auth.capture_project_hint(request),
        )
        memory_auth.validate_diary_request(
            diary=request.diary,
            agent_id=request.agent_id,
            memory_scope=request.memory_scope,
        )
        # An entry takes a contributor to its project, so its text does as well.
        # Otherwise the text would stay behind when the entry is refused.
        saved_next = _entry_saved_next(request)
        await memory_auth.authorize_project_filter(
            ctx=ctx,
            project_id=memory_auth.capture_project_hint(request)
            if saved_next
            else request.project_id,
            required_project_role=ProjectRole.CONTRIBUTOR,
            surface="raw_remember",
            memory_scope=request.memory_scope,
            scope_key=request.scope_key,
            policy_action="write",
            request=http_request,
        )
        write_decision = await memory_auth.authorize_memory_capture(
            ctx=ctx,
            memory_scope=request.memory_scope,
            scope_key=request.scope_key,
            surface="raw_remember",
            request=http_request,
            project_id=request.project_id,
        )
        idempotency_payload = {"body": request_body}
        if replay_interrupted is False:
            idempotency_payload["query"] = {"replay_interrupted": False}
        replayed = await replay_idempotent_response(
            http_request,
            organization_id=org.id,
            principal_id=principal_id,
            method="POST",
            path="/memory/raw",
            payload=idempotency_payload,
            response_model=RawMemoryResponse,
            content_session=None,
            replay_interrupted=replay_interrupted is not False,
        )
        if replayed is not None:
            telemetry_registry().record_memory_operation(
                operation="remember_raw",
                status="ok",
                duration_ms=elapsed_ms(started_at),
                result_count=1,
            )
            return replayed
        request, scope_resolution, edited = await _with_the_readers_of_its_entry(
            request,
            default,
            saved_next,
            http_request=http_request,
            organization_id=str(org.id),
            ctx=ctx,
        )
        metadata = memory_auth.diary_metadata(
            metadata=request.metadata,
            diary=request.diary,
            agent_id=request.agent_id,
            project_id=request.project_id,
        )
        source_context: dict[str, Any] = {}
        if metadata.get("raw_source_ids"):
            projects, teams = await asyncio.gather(
                memory_auth.list_accessible_project_graph_ids(ctx),
                memory_auth.list_accessible_team_scope_keys(ctx),
            )
            source_context = {
                "accessible_projects": projects,
                "accessible_teams": teams,
                "allowed_memory_scope_keys": ctx.api_key_memory_scope_keys,
            }
        memory_id = id_to_save_under(http_request, "memory")
        earlier = (
            await get_raw_memory(organization_id=str(org.id), memory_id=memory_id)
            if took_over(http_request)
            else None
        )
        memory = earlier or await remember_raw_memory(
            memory_id=memory_id,
            organization_id=str(org.id),
            principal_id=principal_id,
            source_id=source_id,
            raw_content=request.raw_content,
            title=request.title,
            memory_scope=request.memory_scope,
            scope_key=request.scope_key,
            tags=request.tags,
            metadata=metadata,
            provenance=request.provenance,
            capture_surface=capture_surface,
            **source_context,
            **await _capture_expiry(request, edited, organization_id=str(org.id)),
        )
        await memory_auth.log_memory_audit(
            action="memory.remember",
            ctx=ctx,
            request=http_request,
            memory_scope=memory.memory_scope.value,
            scope_key=memory.scope_key,
            project_id=request.project_id,
            derived_ids=[memory.id],
            policy_allowed=write_decision.allowed,
            policy_reason=write_decision.reason,
            details={
                "agent_id": request.agent_id,
                "diary": request.diary,
                "scope_resolution": scope_resolution,
                "tag_count": len(request.tags),
            },
        )
        await publish_raw_capture_changed(
            organization_id=memory.organization_id,
            raw_memory_ids=[memory.id],
        )
        response = serialization.raw_memory_response(
            memory,
            policy_reason=write_decision.reason,
            scope_resolution=scope_resolution,
            receipt=mutation_receipt(
                http_request,
                applied=True,
                revision=memory.revision,
                affected_records=[f"raw_captures:{memory.id}"],
            ),
        )
        await save_idempotent_response(
            http_request,
            organization_id=org.id,
            principal_id=principal_id,
            method="POST",
            path="/memory/raw",
            payload=idempotency_payload,
            response=response,
            status_code=200,
            content_session=None,
            repeatable=replay_interrupted is not False,
        )
        telemetry_registry().record_memory_operation(
            operation="remember_raw",
            status="ok",
            duration_ms=elapsed_ms(started_at),
            result_count=1,
        )
        return response
    except ValueError as e:
        telemetry_registry().record_memory_operation(
            operation="remember_raw",
            status="refused",
            duration_ms=elapsed_ms(started_at),
        )
        raise HTTPException(status_code=400, detail=str(e)) from e
    except HTTPException as exc:
        telemetry_registry().record_memory_operation(
            operation="remember_raw",
            status=outcome_label(exc),
            duration_ms=elapsed_ms(started_at),
        )
        raise
    except Exception as e:
        telemetry_registry().record_memory_operation(
            operation="remember_raw",
            status="error",
            duration_ms=elapsed_ms(started_at),
        )
        log.exception("remember_raw_memory_failed", error=str(e))
        raise HTTPException(status_code=500, detail="Failed to remember raw memory.") from e


@router.post(
    "/raw/recall",
    response_model=RawMemoryRecallResponse,
    dependencies=[Depends(require_org_role(*_READ_ROLES))],
)
async def recall_raw(
    request: RawMemoryRecallRequest,
    http_request: Request = memory_auth.REQUEST_AUTO_INJECT_SENTINEL,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
) -> RawMemoryRecallResponse:
    """Recall verbatim memories through scoped retrieval."""
    principal_id = ctx.user_id
    if not principal_id:
        raise HTTPException(status_code=401, detail="Not authenticated")

    started_at = time.perf_counter()
    try:
        memory_auth.validate_diary_request(
            diary=request.diary,
            agent_id=request.agent_id,
            memory_scope=request.memory_scope,
        )
        read_decision = await memory_auth.authorize_memory_policy(
            ctx=ctx,
            action=MemoryPolicyAction.READ,
            memory_scope=request.memory_scope,
            scope_key=request.scope_key,
            surface="raw_recall",
            request=http_request,
            agent_id=request.agent_id,
            project_id=request.project_id,
        )
        await memory_auth.authorize_project_filter(
            ctx=ctx,
            project_id=request.project_id,
            required_project_role=ProjectRole.VIEWER,
            surface="raw_recall",
            memory_scope=request.memory_scope,
            scope_key=request.scope_key,
            policy_action="read",
            request=http_request,
        )
        async with recall_concurrency_slot(
            organization_id=str(org.id),
            user_id=principal_id,
            organization_role=ctx.org_role,
        ):
            recall_kwargs: dict[str, Any] = {}
            if request.participants:
                recall_kwargs["participants"] = request.participants
            if request.labels:
                recall_kwargs["labels"] = request.labels
            if request.thread_id:
                recall_kwargs["thread_id"] = request.thread_id
            if request.occurred_after:
                recall_kwargs["occurred_after"] = request.occurred_after
            if request.occurred_before:
                recall_kwargs["occurred_before"] = request.occurred_before
            if request.as_of:
                recall_kwargs["as_of"] = request.as_of
            policy_context = read_decision.policy_context
            source_projects = policy_context.accessible_projects if policy_context else None
            source_teams = policy_context.accessible_teams if policy_context else None
            if source_projects is None and source_teams is None:
                source_projects, source_teams = await asyncio.gather(
                    memory_auth.list_accessible_project_graph_ids(ctx),
                    memory_auth.list_accessible_team_scope_keys(ctx),
                )
            elif source_projects is None:
                source_projects = await memory_auth.list_accessible_project_graph_ids(ctx)
            elif source_teams is None:
                source_teams = await memory_auth.list_accessible_team_scope_keys(ctx)
            recall_result = await recall_raw_memory(
                organization_id=str(org.id),
                principal_id=principal_id,
                query=request.query,
                source_authority=SourceReadAuthority(
                    principal_id=principal_id,
                    projects=frozenset(source_projects or ()),
                    teams=frozenset(source_teams or ()),
                    scope_keys=None
                    if ctx.api_key_memory_scope_keys is None
                    else frozenset(ctx.api_key_memory_scope_keys),
                ),
                memory_scope=request.memory_scope,
                scope_key=request.scope_key,
                agent_id=request.agent_id,
                project_id=request.project_id,
                limit=request.limit,
                **recall_kwargs,
            )
            if isinstance(recall_result, RawMemoryRecallResult):
                memories = list(recall_result.memories)
                source_failures = [failure.as_metadata() for failure in recall_result.failures]
            else:
                memories = recall_result
                source_failures = []
            # What was known at an earlier time had not been replaced by then.
            if request.as_of is None:
                memories, failure = await without_replaced_texts(
                    memories,
                    organization_id=str(org.id),
                    reader=entity_policy.reader_of(ctx, set(source_projects or ())),
                )
                if failure:
                    source_failures.append(failure.as_metadata())
        await memory_auth.log_memory_audit(
            action="memory.recall",
            ctx=ctx,
            request=http_request,
            memory_scope=request.memory_scope,
            scope_key=request.scope_key,
            project_id=request.project_id,
            source_surface="raw_recall",
            derived_ids=[memory.id for memory in memories],
            policy_allowed=read_decision.allowed,
            policy_reason=read_decision.reason,
            details=memory_auth.raw_recall_audit_details(request, result_count=len(memories)),
        )
        response = RawMemoryRecallResponse(
            query=request.query,
            limit=request.limit,
            memories=[
                serialization.raw_memory_response(memory, policy_reason=read_decision.reason)
                for memory in memories
            ],
            policy_reason=read_decision.reason,
            source_degraded=bool(source_failures),
            source_failure_count=len(source_failures),
            source_failures=source_failures,
        )
        telemetry_registry().record_memory_operation(
            operation="recall_raw",
            status="ok",
            duration_ms=elapsed_ms(started_at),
            result_count=len(response.memories),
        )
        return response
    except ValueError as e:
        telemetry_registry().record_memory_operation(
            operation="recall_raw",
            status="refused",
            duration_ms=elapsed_ms(started_at),
        )
        raise HTTPException(status_code=400, detail=str(e)) from e
    except RecallConcurrencyLimitExceededError as e:
        telemetry_registry().record_memory_operation(
            operation="recall_raw",
            status="rate_limited",
            duration_ms=elapsed_ms(started_at),
        )
        raise HTTPException(
            status_code=429,
            detail={
                "error": "recall_concurrency_limit_exceeded",
                "max_concurrent": e.max_concurrent,
            },
        ) from e
    except HTTPException as exc:
        telemetry_registry().record_memory_operation(
            operation="recall_raw",
            status=outcome_label(exc),
            duration_ms=elapsed_ms(started_at),
        )
        raise
    except Exception as e:
        telemetry_registry().record_memory_operation(
            operation="recall_raw",
            status="error",
            duration_ms=elapsed_ms(started_at),
        )
        log.exception("recall_raw_memory_failed", error=str(e))
        raise HTTPException(status_code=500, detail="Failed to recall raw memory.") from e


@router.get(
    "/audit",
    response_model=MemoryAuditListResponse,
    dependencies=[
        Depends(require_org_role(*_ADMIN_ROLES)),
        Depends(require_unbound_credential("Reading the audit log")),
    ],
)
async def list_memory_audit(
    org: AuthOrganization = Depends(get_current_organization),
    action: str | None = Query(default=None, description="Filter by audit action"),
    actor_user_id: str | None = Query(default=None, description="Filter by actor user ID"),
    source_id: str | None = Query(default=None, description="Filter by source ID"),
    derived_id: str | None = Query(default=None, description="Filter by derived ID"),
    memory_scope: str | None = Query(default=None, description="Filter by memory scope"),
    project_id: str | None = Query(default=None, description="Filter by project ID"),
    policy_allowed: bool | None = Query(default=None, description="Filter by policy state"),
    limit: int = Query(default=50, ge=1, le=200, description="Maximum audit events"),
) -> MemoryAuditListResponse:
    """List memory audit events for owner/admin inspection."""
    memory_auth.validate_memory_audit_action(action)
    rows = await list_memory_audit_events(
        organization_id=org.id,
        user_id=actor_user_id,
        action=action,
        source_id=source_id,
        derived_id=derived_id,
        memory_scope=memory_scope,
        project_id=project_id,
        policy_allowed=policy_allowed,
        limit=limit,
    )
    return MemoryAuditListResponse(
        events=[serialization.audit_event_response(row) for row in rows],
        limit=limit,
    )


@router.post(
    "/cite",
    response_model=MemoryCitationResponse,
    dependencies=[Depends(require_org_role(*_WRITE_ROLES))],
)
async def cite_memory(
    request: MemoryCitationRequest,
    http_request: Request = memory_auth.REQUEST_AUTO_INJECT_SENTINEL,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
) -> MemoryCitationResponse:
    """Record memories that materially informed or misled an answer or action."""
    from sibyl_core.tools.usage_citation import record_cited_item_usages

    principal_id = ctx.user_id
    if not principal_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    if request.project_id:
        await verify_entity_project_access(
            None,
            ctx,
            request.project_id,
            required_role=ProjectRole.VIEWER,
        )

    usage = await record_cited_item_usages(
        request.cited_ids,
        organization_id=str(org.id),
        principal_id=principal_id,
        project_id=request.project_id,
        source_surface=request.source_surface,
        accessible_projects=await memory_auth.list_accessible_project_graph_ids(ctx),
        accessible_teams=ctx.accessible_teams,
        accessible_delegations=ctx.accessible_delegations,
        allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
        request_metadata={
            "route": "memory_cite",
            "metadata": request.metadata,
        },
        misled=request.misled,
    )
    audit_action = "memory.misled" if request.misled else "memory.cite"
    policy_reason = "misled_recorded" if request.misled else "citation_recorded"
    await memory_auth.log_memory_audit(
        action=audit_action,
        ctx=ctx,
        request=http_request,
        memory_scope="project" if request.project_id else None,
        scope_key=request.project_id,
        policy_allowed=True,
        policy_reason=policy_reason,
        project_id=request.project_id,
        source_ids=request.cited_ids,
        details={"usage": usage, "misled": request.misled},
    )
    return MemoryCitationResponse(cited_ids=request.cited_ids, usage=usage)
