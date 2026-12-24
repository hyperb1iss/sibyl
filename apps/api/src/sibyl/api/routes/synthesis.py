"""Source-grounded synthesis endpoints."""

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request

from sibyl.api.idempotency import (
    replay_idempotent_response,
    save_idempotent_response,
    serialize_idempotent_request,
)
from sibyl.api.routes import memory_auth
from sibyl.api.schemas import (
    SynthesisDraftRequest,
    SynthesisDraftResponse,
    SynthesisHandbookResponse,
    SynthesisPlanRequest,
    SynthesisPlanResponse,
)
from sibyl.api.stored_text import readable_body
from sibyl.auth.authorization import ProjectAuthorizationError, verify_entity_project_access
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import get_auth_context, get_current_organization, require_org_role
from sibyl.auth.errors import ProjectAccessDeniedError
from sibyl.persistence.auth_runtime import list_accessible_project_graph_ids
from sibyl_core.auth import AuthOrganization, OrganizationRole, ProjectRole
from sibyl_core.auth.memory_policy import authorize_memory_write
from sibyl_core.models.synthesis import SynthesisRequest, SynthesisRun, SynthesisSectionRequest
from sibyl_core.services import synthesis as synthesis_service
from sibyl_core.services.handbook import handbook_synthesis_request, render_handbook_markdown
from sibyl_core.services.observed_sources import load_authorized_source_snapshot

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

router = APIRouter(
    prefix="/synthesis",
    tags=["synthesis"],
    dependencies=[Depends(require_org_role(*_READ_ROLES))],
)


async def _resolve_accessible_synthesis_projects(
    *,
    ctx: AuthContext,
    project: str | None,
) -> set[str] | None:
    if project:
        await verify_entity_project_access(
            None,
            ctx,
            project,
            required_role=ProjectRole.VIEWER,
            require_existing_project=True,
        )
        return {str(project)}
    accessible_projects = await list_accessible_project_graph_ids(ctx)
    return {str(project_id) for project_id in accessible_projects or set()}


def _core_synthesis_request(request: SynthesisPlanRequest) -> SynthesisRequest:
    return SynthesisRequest(
        goal=request.goal,
        output_type=request.output_type,
        audience=request.audience,
        depth=request.depth,
        seed_query=request.seed_query,
        project=request.project,
        domain=request.domain,
        entity_ids=list(request.entity_ids),
        decision_ids=list(request.decision_ids),
        task_ids=list(request.task_ids),
        artifact_ids=list(request.artifact_ids),
        required_sections=[
            SynthesisSectionRequest(
                title=section.title,
                prompt=section.prompt,
                required_source_ids=list(section.required_source_ids),
            )
            for section in request.required_sections
        ],
        constraints=list(request.constraints),
        max_sections=request.max_sections,
        include_neighborhoods=request.include_neighborhoods,
    )


async def _planned_materialized_run(
    core_request: SynthesisRequest,
    *,
    org: AuthOrganization,
    ctx: AuthContext,
) -> tuple[SynthesisRun, set[str] | None]:
    accessible_projects = await _resolve_accessible_synthesis_projects(
        ctx=ctx,
        project=core_request.project,
    )
    run = await synthesis_service.plan_synthesis(
        core_request,
        organization_id=str(org.id),
        principal_id=ctx.user_id,
        allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
        accessible_projects=accessible_projects,
        search_fn=synthesis_service.default_search,
        related_fn=synthesis_service.default_related_sources,
    )
    run = await synthesis_service.materialize_synthesis_section_packs(
        run,
        organization_id=str(org.id),
        principal_id=ctx.user_id,
        accessible_projects=accessible_projects,
        allowed_memory_scope_keys=ctx.api_key_memory_scope_keys,
        context_fn=synthesis_service.default_context_pack,
        source_loader=load_authorized_source_snapshot,
    )
    return run, accessible_projects


async def _authorize_synthesis_artifact_write(
    *,
    request: SynthesisDraftRequest,
    ctx: AuthContext,
) -> str | None:
    if getattr(ctx, "org_role", None) not in _WRITE_ROLES:
        raise HTTPException(status_code=403, detail="insufficient_org_role")
    scope_key = request.scope_key
    accessible_projects: set[str] | None = None
    if request.memory_scope == "project":
        scope_key = scope_key or request.project
        if not scope_key:
            raise HTTPException(status_code=400, detail="missing_scope_key")
        await verify_entity_project_access(
            None,
            ctx,
            scope_key,
            required_role=ProjectRole.CONTRIBUTOR,
            require_existing_project=True,
        )
        accessible_projects = {scope_key}
    decision = authorize_memory_write(
        principal_id=ctx.user_id,
        memory_scope=request.memory_scope,
        scope_key=scope_key,
        accessible_projects=accessible_projects,
    )
    if not decision.allowed:
        status_code = 400 if decision.reason == "missing_scope_key" else 403
        raise HTTPException(status_code=status_code, detail=decision.reason)
    return scope_key


@router.post("/plan", response_model=SynthesisPlanResponse)
async def plan_synthesis_route(
    request: SynthesisPlanRequest,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
) -> SynthesisPlanResponse:
    """Create a deterministic source-aware synthesis outline."""
    try:
        run, _ = await _planned_materialized_run(_core_synthesis_request(request), org=org, ctx=ctx)
        return SynthesisPlanResponse.model_validate(synthesis_service.synthesis_run_to_dict(run))
    except (ProjectAccessDeniedError, ProjectAuthorizationError):
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        log.exception("synthesis_plan_failed", goal=request.goal, error=str(exc))
        raise HTTPException(
            status_code=500,
            detail="Synthesis planning failed. Please try again.",
        ) from exc


@router.get("/handbook", response_model=SynthesisHandbookResponse)
async def handbook_synthesis_route(
    project: str,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
) -> SynthesisHandbookResponse:
    """Compose the distilled handbook for one project.

    Composed per request rather than stored. The whole pipeline is
    deterministic search and rendering with no model call, so recomputing is
    cheap and the result cannot go stale against the graph it describes --
    which removes the regeneration triggers and staleness bookkeeping a cached
    copy would need.
    """
    try:
        core_request = handbook_synthesis_request(project_id=project)
        run, _ = await _planned_materialized_run(core_request, org=org, ctx=ctx)
        verification = synthesis_service.verify_synthesis_run(run)
        markdown = render_handbook_markdown(run, verification)
        source_ids = list(
            dict.fromkeys(source_id for pack in run.source_packs for source_id in pack.source_ids)
        )
        return SynthesisHandbookResponse.model_validate(
            {
                "project": project,
                "run_id": run.run_id,
                "markdown": markdown,
                "source_ids": source_ids,
                "verification": synthesis_service.synthesis_verification_to_dict(verification),
            }
        )
    except (ProjectAccessDeniedError, ProjectAuthorizationError):
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        log.exception("synthesis_handbook_failed", project=project, error=str(exc))
        raise HTTPException(
            status_code=500,
            detail="Handbook composition failed. Please try again.",
        ) from exc


@router.post("/draft", response_model=SynthesisDraftResponse, dependencies=[Depends(readable_body)])
@serialize_idempotent_request
async def draft_synthesis_route(
    request: SynthesisDraftRequest,
    http_request: Request = memory_auth.REQUEST_AUTO_INJECT_SENTINEL,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
) -> SynthesisDraftResponse:
    """Draft and verify a source-grounded synthesis artifact."""
    try:
        scope_key: str | None = None
        receipt = {
            "organization_id": org.id,
            "principal_id": str(ctx.user_id),
            "method": "POST",
            "path": "/synthesis/draft",
            "payload": request.model_dump(mode="json"),
            "content_session": None,
        }
        if request.remember:
            scope_key = await _authorize_synthesis_artifact_write(request=request, ctx=ctx)
            replayed = await replay_idempotent_response(
                http_request, response_model=SynthesisDraftResponse, **receipt
            )
            if replayed is not None:
                return replayed
        run, _ = await _planned_materialized_run(_core_synthesis_request(request), org=org, ctx=ctx)
        artifact = synthesis_service.draft_synthesis_artifact(
            run,
            output_format=request.output_format,
        )
        run = synthesis_service.apply_synthesis_verification(run)
        if request.remember:
            artifact = await synthesis_service.remember_synthesis_artifact(
                artifact,
                run,
                organization_id=str(org.id),
                principal_id=ctx.user_id,
                memory_scope=request.memory_scope,
                scope_key=scope_key,
                tags=request.tags,
                remember_fn=synthesis_service.default_remember_artifact,
            )
        payload = synthesis_service.synthesis_run_to_dict(run)
        payload["artifact"] = synthesis_service.synthesis_artifact_to_dict(artifact)
        response = SynthesisDraftResponse.model_validate(payload)
        if request.remember:
            await save_idempotent_response(
                http_request, response=response, status_code=200, repeatable=False, **receipt
            )
        return response
    except (ProjectAccessDeniedError, ProjectAuthorizationError):
        raise
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        log.exception("synthesis_draft_failed", goal=request.goal, error=str(exc))
        raise HTTPException(
            status_code=500,
            detail="Synthesis drafting failed. Please try again.",
        ) from exc
