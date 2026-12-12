"""Organization-scoped text snapshots. Only visibility can change after publication."""

from __future__ import annotations

from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel

from sibyl.persistence.surreal.content import surreal_content_client
from sibyl_core.services.content_client import select_one

Visibility = Literal["private", "org"]


class ArtifactSnapshot(BaseModel):
    artifact_id: UUID
    revision: int
    title: str
    visibility: Visibility
    sha256: str
    content: str
    author_id: UUID


class ArtifactConflictError(Exception):
    """A stale base revision or reuse of a key for a different request."""


async def read_artifact(
    *, organization_id: UUID, principal_id: UUID, artifact_id: UUID, revision: int
) -> ArtifactSnapshot | None:
    async with surreal_content_client() as client:
        row = await select_one(
            client,
            "SELECT * FROM artifact_revisions WHERE organization_id = $organization_id "
            "AND artifact_id = $artifact_id AND revision = $revision "
            "AND (author_id = $principal_id OR visibility = 'org') LIMIT 1;",
            organization_id=str(organization_id),
            principal_id=str(principal_id),
            artifact_id=str(artifact_id),
            revision=revision,
        )
    return ArtifactSnapshot.model_validate(row) if row else None


# The mutation and receipt commit in one statement. A replay reads the immutable
# text as its author and echoes the original audience without restoring access.
# The shared receipt table never gets a copy of the private title or content.
_WRITE = """
RETURN {
    IF $key != NONE {
        LET $prior = (SELECT request_hash, response_body FROM api_idempotency_records
            WHERE organization_id = $organization_id AND principal_id = $principal_id
            AND method = $method AND path = $path AND idempotency_key = $key LIMIT 1)[0];
        IF $prior != NONE {
            IF $prior.request_hash != $request_hash {
                RETURN { conflict: 'Idempotency-Key was already used for a different request' };
            };
            LET $receipt = $prior.response_body;
            RETURN (SELECT artifact_id, revision, title, content, sha256, author_id,
                    $receipt.visibility AS visibility FROM artifact_revisions
                WHERE organization_id = $organization_id AND author_id = $principal_id
                AND artifact_id = $receipt.artifact_id AND revision = $receipt.revision);
        };
    };
    LET $saved = IF $method = 'PATCH' {
        (UPDATE artifact_revisions SET visibility = $visibility
            WHERE organization_id = $organization_id AND author_id = $principal_id
            AND artifact_id = $artifact_id AND revision = $revision RETURN AFTER)[0]
    } ELSE {
        LET $head = (SELECT revision, author_id FROM artifact_revisions
            WHERE organization_id = $organization_id AND artifact_id = $artifact_id
            ORDER BY revision DESC LIMIT 1)[0];
        IF !$creating AND ($head = NONE OR $head.author_id != $principal_id) {
            RETURN [];
        };
        LET $base = $head.revision ?? 0;
        IF ($creating AND $base != 0) OR ($expected != NONE AND $base != $expected) {
            RETURN { conflict: 'Artifact revision has changed' };
        };
        LET $next = $base + 1;
        LET $target = type::record(string::concat('artifact_revisions:',
            crypto::sha256(type::string([$organization_id, $artifact_id, $next]))));
        (CREATE $target SET uuid = $uuid, organization_id = $organization_id,
            artifact_id = $artifact_id, revision = $next, author_id = $principal_id,
            title = $title, content = $content, sha256 = $digest, visibility = $visibility
            RETURN AFTER)[0]
    };
    IF $key != NONE AND $saved.artifact_id != NONE AND $saved.revision != NONE {
        LET $ledger = type::record(string::concat('api_idempotency_records:',
            crypto::sha256(type::string([$organization_id, $principal_id, $method, $path, $key]))));
        CREATE $ledger SET uuid = $receipt_id, organization_id = $organization_id,
            principal_id = $principal_id, idempotency_key = $key, method = $method,
            path = $path, request_hash = $request_hash, response_status_code = $status_code,
            response_body = { artifact_id: $saved.artifact_id, revision: $saved.revision,
                visibility: $saved.visibility } RETURN NONE;
    };
    RETURN $saved;
};
"""


async def write_artifact(
    *,
    organization_id: UUID,
    principal_id: UUID,
    artifact_id: UUID | None,
    visibility: Visibility,
    idempotency_key: str | None,
    request_hash: str,
    revision: int | None = None,
    title: str | None = None,
    content: str | None = None,
    expected_revision: int | None = None,
) -> ArtifactSnapshot | None:
    """Publish a new revision, or change only the audience of a named revision."""
    patch = revision is not None
    async with surreal_content_client() as client:
        row = await select_one(
            client,
            _WRITE,
            organization_id=str(organization_id),
            principal_id=str(principal_id),
            artifact_id=str(artifact_id or uuid4()),
            creating=artifact_id is None,
            uuid=str(uuid4()),
            revision=revision,
            expected=expected_revision,
            title=title,
            content=content,
            digest=sha256(content.encode("utf-8")).hexdigest() if content is not None else None,
            visibility=visibility,
            method="PATCH" if patch else "POST",
            path=f"/api/artifacts/{artifact_id}/{revision}" if patch else "/api/artifacts",
            status_code=200 if patch else 201,
            key=idempotency_key,
            request_hash=request_hash,
            receipt_id=str(uuid4()),
        )
    if row and "conflict" in row:
        raise ArtifactConflictError(row["conflict"])
    return ArtifactSnapshot.model_validate(row) if row else None
