"""Project-only evidence for agents resuming work across sessions."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import AfterValidator, AnyHttpUrl, BaseModel, ConfigDict, StringConstraints

from sibyl.api.net_events import NetWakeups
from sibyl.api.routes import entity_contracts as contracts
from sibyl.api.stored_text import readable_body
from sibyl.auth.authorization import resolve_graph_project_id, verify_entity_project_access
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import get_auth_context, get_current_organization, require_org_role
from sibyl_core.auth import AuthOrganization, ProjectRole
from sibyl_core.services import continuity

router = APIRouter(
    prefix="/continuity",
    tags=["continuity"],
    dependencies=[Depends(require_org_role(*contracts.READ_ROLES))],
)
_WRITE = [Depends(require_org_role(*contracts.WRITE_ROLES)), Depends(readable_body)]
_changes = NetWakeups()
Principal = Annotated[AuthContext, Depends(get_auth_context)]
Organization = Annotated[AuthOrganization, Depends(get_current_organization)]
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=256)]
Description = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)
]


def _link(value: str) -> str:
    parsed = AnyHttpUrl(value)
    local = parsed.scheme == "http" and parsed.host in {"localhost", "127.0.0.1", "[::1]"}
    if not (parsed.scheme == "https" or local) or parsed.username or parsed.password:
        raise ValueError("Use an HTTPS link without credentials")
    if not value.isprintable() or any(char.isspace() for char in value):
        raise ValueError("Encode whitespace in links")
    return value


Source = Annotated[Description, AfterValidator(_link)]


class Target(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: Identifier
    subject: Identifier
    revision: Identifier


class Track(Target):
    source_url: Source
    expected_revision: Identifier | None = None


class Reason(Target):
    reason_id: Identifier
    why: Description
    until: Description
    beneficiary: Identifier


class Settlement(Target):
    reason_id: Identifier
    evidence_url: Source


class Attention(BaseModel):
    reason_id: str
    why: str
    until: str
    beneficiary: str
    created_by: str
    evidence_url: str | None = None
    settled_revision: str | None = None
    settled_version: int | None = None
    settled_by: str | None = None


class Brief(BaseModel):
    project_id: str
    subject: str
    revision: str
    version: int
    sources: list[str]
    reasons: list[Attention]


class SubjectPage(BaseModel):
    subjects: list[Brief]
    next_after: str | None


class Change(BaseModel):
    version: int
    brief: Brief | None


async def _authorize(ctx: AuthContext, reference: str, *, write: bool = False) -> tuple[str, str]:
    if not ctx.user_id:
        raise HTTPException(status_code=401, detail="Not authenticated")
    project_id = await resolve_graph_project_id(ctx, reference)
    allowed = ctx.api_key_project_ids
    if not project_id or (allowed is not None and project_id not in allowed):
        raise HTTPException(status_code=403, detail="api_key_project_denied")
    if ctx.api_key_memory_space_ids is not None:
        raise HTTPException(status_code=403, detail="memory_space_key_denied")
    await verify_entity_project_access(
        None,
        ctx,
        project_id,
        required_role=ProjectRole.CONTRIBUTOR if write else ProjectRole.VIEWER,
        require_existing_project=True,
    )
    return project_id, ctx.user_id


async def _brief(operation: Awaitable[dict[str, Any]]) -> Brief:
    try:
        return Brief.model_validate(await operation)
    except continuity.ContinuityNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except continuity.ContinuityConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def _publish(org: AuthOrganization, operation: Awaitable[dict[str, Any]]) -> Brief:
    result = await _brief(operation)
    _changes.notify(str(org.id), result.project_id, result.subject, committed=True)
    return result


@router.post("/subjects", dependencies=_WRITE)
async def track(request: Track, org: Organization, ctx: Principal) -> Brief:
    request.project_id, _ = await _authorize(ctx, request.project_id, write=True)
    return await _publish(org, continuity.track_subject(str(org.id), **request.model_dump()))


@router.post("/reasons", dependencies=_WRITE)
async def add_reason(request: Reason, org: Organization, ctx: Principal) -> Brief:
    request.project_id, actor = await _authorize(ctx, request.project_id, write=True)
    return await _publish(
        org, continuity.add_reason(str(org.id), **request.model_dump(), actor=actor)
    )


@router.post("/settle", dependencies=_WRITE)
async def settle(request: Settlement, org: Organization, ctx: Principal) -> Brief:
    request.project_id, actor = await _authorize(ctx, request.project_id, write=True)
    return await _publish(
        org, continuity.settle_reason(str(org.id), **request.model_dump(), actor=actor)
    )


@router.get("/brief")
async def brief(
    project_id: Identifier, subject: Identifier, org: Organization, ctx: Principal
) -> Brief:
    project_id, _ = await _authorize(ctx, project_id)
    return await _brief(continuity.brief(str(org.id), project_id, subject))


@router.get("/changes")
async def changes(
    request: Request,
    project_id: Identifier,
    subject: Identifier,
    org: Organization,
    ctx: Principal,
    after: Annotated[int, Query(ge=0)],
    reason_id: Identifier | None = None,
    wait: Annotated[float, Query(ge=0, le=25, allow_inf_nan=False)] = 20,
) -> Change:
    """Resume from a subject version, optionally waiting for one specific settlement."""
    project_id, _ = await _authorize(ctx, project_id)
    clock = asyncio.get_running_loop().time
    end = clock() + wait
    with _changes.watch(str(org.id), frozenset({project_id}), subject) as waiter:
        while True:
            current = await _brief(continuity.brief(str(org.id), project_id, subject))
            if after > current.version:
                raise HTTPException(status_code=409, detail="version_ahead_of_subject")
            if reason_id:
                reason = next(
                    (item for item in current.reasons if item.reason_id == reason_id), None
                )
                if reason is None:
                    raise HTTPException(status_code=404, detail="reason_not_found")
                matched = reason.settled_version is not None and reason.settled_version > after
            else:
                matched = True
            if matched and current.version > after:
                return Change(version=current.version, brief=current)
            now = clock()
            if now >= end:
                return Change(version=current.version, brief=None)
            await waiter.wait(waiter.recheck_in(now), end - now)
            # A long wait can outlive the session or a role grant. Revalidate the
            # original credentials without the middleware's per-request caches.
            fresh = await get_auth_context(Request({**request.scope, "state": {}}))
            if (
                fresh.user_id != ctx.user_id
                or fresh.organization is None
                or fresh.organization.id != org.id
                or fresh.org_role not in contracts.READ_ROLES
            ):
                raise HTTPException(status_code=403, detail="continuity_access_changed")
            await _authorize(fresh, project_id)


@router.get("/subjects")
async def subjects(
    project_id: Identifier,
    org: Organization,
    ctx: Principal,
    source_url: Source | None = None,
    after: Identifier | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> SubjectPage:
    project_id, _ = await _authorize(ctx, project_id)
    rows = await continuity.list_subjects(
        str(org.id), project_id, source_url, after=after or "", limit=limit + 1
    )
    return SubjectPage(
        subjects=[Brief.model_validate(row) for row in rows[:limit]],
        next_after=rows[limit - 1]["subject"] if len(rows) > limit else None,
    )
