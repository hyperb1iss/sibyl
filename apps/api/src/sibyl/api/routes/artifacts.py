"""Publish and read individual Markdown or plain-text snapshots by link."""

from __future__ import annotations

from typing import Annotated, Self
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from sibyl.api.idempotency import idempotency_key, idempotency_request_hash
from sibyl.api.routes.entity_contracts import READ_ROLES, WRITE_ROLES
from sibyl.api.stored_text import readable_body
from sibyl.auth.context import AuthContext
from sibyl.auth.dependencies import (
    get_auth_context,
    get_current_organization,
    require_org_role,
    require_unbound_credential,
)
from sibyl.persistence.surreal.artifacts import (
    ArtifactConflictError,
    ArtifactSnapshot,
    Visibility,
    read_artifact,
    write_artifact,
)
from sibyl_core.auth import AuthOrganization

router = APIRouter(
    prefix="/artifacts",
    tags=["artifacts"],
    dependencies=[
        Depends(require_org_role(*READ_ROLES)),
        Depends(require_unbound_credential("Accessing artifacts")),
    ],
)

Revision = Annotated[int, Path(ge=1, le=2**63 - 1)]


class ArtifactCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    content: str = Field(min_length=1)
    visibility: Visibility = "private"
    artifact_id: UUID | None = None
    expected_revision: int | None = Field(default=None, strict=True, ge=1, le=2**63 - 1)

    @model_validator(mode="after")
    def check_revision(self) -> Self:
        if self.expected_revision is not None and self.artifact_id is None:
            raise ValueError("expected_revision requires artifact_id")
        return self


class ArtifactVisibilityRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    visibility: Visibility


def _snapshot(response: Response, snapshot: ArtifactSnapshot | None) -> ArtifactSnapshot:
    if snapshot is None:
        raise HTTPException(status_code=404, detail="Artifact revision not found")
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return snapshot


@router.post(
    "",
    status_code=201,
    dependencies=[Depends(require_org_role(*WRITE_ROLES)), Depends(readable_body)],
)
async def publish_artifact(
    body: ArtifactCreateRequest,
    request: Request,
    response: Response,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
) -> ArtifactSnapshot:
    """Create revision 1 or append to an artifact you own. Each revision defaults to private."""
    try:
        snapshot = await write_artifact(
            organization_id=org.id,
            principal_id=ctx.user.id,
            idempotency_key=idempotency_key(request),
            request_hash=idempotency_request_hash(body.model_dump(mode="json")),
            artifact_id=body.artifact_id,
            expected_revision=body.expected_revision,
            title=body.title,
            content=body.content,
            visibility=body.visibility,
        )
    except ArtifactConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _snapshot(response, snapshot)


@router.get("/{artifact_id}/{revision}")
async def get_artifact(
    artifact_id: UUID,
    revision: Revision,
    response: Response,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
) -> ArtifactSnapshot:
    """Read a revision you authored or one shared with your organization."""
    snapshot = await read_artifact(
        organization_id=org.id,
        principal_id=ctx.user.id,
        artifact_id=artifact_id,
        revision=revision,
    )
    return _snapshot(response, snapshot)


@router.patch("/{artifact_id}/{revision}", dependencies=[Depends(require_org_role(*WRITE_ROLES))])
async def set_artifact_visibility(
    artifact_id: UUID,
    revision: Revision,
    body: ArtifactVisibilityRequest,
    request: Request,
    response: Response,
    org: AuthOrganization = Depends(get_current_organization),
    ctx: AuthContext = Depends(get_auth_context),
) -> ArtifactSnapshot:
    """Share or revoke access to this revision alone, as its author."""
    try:
        snapshot = await write_artifact(
            organization_id=org.id,
            principal_id=ctx.user.id,
            idempotency_key=idempotency_key(request),
            request_hash=idempotency_request_hash(body.model_dump(mode="json")),
            artifact_id=artifact_id,
            revision=revision,
            visibility=body.visibility,
        )
    except ArtifactConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return _snapshot(response, snapshot)
