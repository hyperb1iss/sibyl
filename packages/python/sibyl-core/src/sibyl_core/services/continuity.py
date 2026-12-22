"""Project-scoped subjects, source links and independent reasons for attention."""

from __future__ import annotations

import json
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from sibyl_core.services import content_client


class ContinuityConflict(Exception):
    """The caller must read the current brief before changing it."""


class ContinuityNotFound(Exception):
    """The subject or reason does not exist in this project."""


_LOOKUP = """
SELECT * FROM continuity_subjects
WHERE organization_id = $organization_id AND project_id = $project_id AND subject = $subject
LIMIT 1
"""

_TRACK = """
IF $current = NONE {
    IF $expected_revision != NONE { RETURN {error: 'subject_not_found'}; };
    LET $key = type::record(string::concat('continuity_subjects:', string::replace($uuid, '-', '')));
    RETURN (CREATE $key SET uuid = $uuid, organization_id = $organization_id,
        project_id = $project_id, subject = $subject, revision = $revision,
        sources = [$source_url], reasons = [], prior_revisions = [], version = 1,
        updated_at = time::now() RETURN AFTER);
};
IF $current.revision = $revision AND $current.sources CONTAINS $source_url {
    RETURN $current;
};
IF $current.revision != $revision AND
    ($current.revision != $expected_revision OR $current.prior_revisions CONTAINS $revision) {
    RETURN {error: 'stale_revision'};
};
LET $prior = IF $current.revision = $revision { $current.prior_revisions }
    ELSE { array::append($current.prior_revisions, $current.revision) };
RETURN (UPDATE $current.id SET sources = array::add(sources, $source_url),
    revision = $revision, prior_revisions = $prior,
    version += 1, updated_at = time::now() RETURN AFTER);
"""

_REASON = """
IF $current = NONE { RETURN {error: 'subject_not_found'}; };
IF $current.revision != $revision { RETURN {error: 'stale_revision'}; };
LET $found = $current.reasons[WHERE reason_id = $reason_id][0];
"""

_ADD = (
    _REASON
    + """
IF $found != NONE {
    IF $found.why != $reason.why OR $found.until != $reason.until
        OR $found.beneficiary != $reason.beneficiary {
        RETURN {error: 'reason_id_conflict'};
    };
    RETURN $current;
};
RETURN (UPDATE $current.id SET reasons = array::append(reasons, $reason),
    version += 1, updated_at = time::now() RETURN AFTER);
"""
)

_SETTLE = (
    _REASON
    + """
IF $found = NONE { RETURN {error: 'reason_not_found'}; };
IF $found.settled_revision != NONE {
    IF $found.settled_revision = $revision AND $found.evidence_url = $evidence_url {
        RETURN $current;
    };
    RETURN {error: 'reason_already_settled'};
};
RETURN (UPDATE $current.id SET
    reasons[WHERE reason_id = $reason_id].settled_revision = $revision,
    reasons[WHERE reason_id = $reason_id].settled_version = $current.version + 1,
    reasons[WHERE reason_id = $reason_id].evidence_url = $evidence_url,
    reasons[WHERE reason_id = $reason_id].settled_by = $actor,
    version += 1, updated_at = time::now() RETURN AFTER);
"""
)


async def _subject(
    organization_id: str, project_id: str, subject: str, operation: str, **params: Any
) -> dict[str, Any]:
    statement = f"RETURN {{ LET $current = ({_LOOKUP})[0]; {operation} }};"
    async with content_client.surreal_content_client() as client:
        rows = await content_client.select_many(
            client,
            statement,
            organization_id=organization_id,
            project_id=project_id,
            subject=subject,
            **params,
        )
    if not rows:
        raise ContinuityNotFound("subject_not_found")
    row = rows[0]
    if error := row.get("error"):
        if error in {"subject_not_found", "reason_not_found"}:
            raise ContinuityNotFound(error)
        raise ContinuityConflict(error)
    return row


async def track_subject(
    organization_id: str,
    project_id: str,
    subject: str,
    revision: str,
    source_url: str,
    expected_revision: str | None = None,
) -> dict[str, Any]:
    identity = json.dumps([organization_id, project_id, subject], separators=(",", ":"))
    return await _subject(
        organization_id,
        project_id,
        subject,
        _TRACK,
        uuid=str(uuid5(NAMESPACE_URL, identity)),
        revision=revision,
        source_url=source_url,
        expected_revision=expected_revision,
    )


async def add_reason(
    organization_id: str,
    project_id: str,
    subject: str,
    revision: str,
    reason_id: str,
    why: str,
    until: str,
    beneficiary: str,
    actor: str,
) -> dict[str, Any]:
    return await _subject(
        organization_id,
        project_id,
        subject,
        _ADD,
        revision=revision,
        reason_id=reason_id,
        reason={
            "reason_id": reason_id,
            "why": why,
            "until": until,
            "beneficiary": beneficiary,
            "created_by": actor,
        },
    )


async def settle_reason(
    organization_id: str,
    project_id: str,
    subject: str,
    revision: str,
    reason_id: str,
    evidence_url: str,
    actor: str,
) -> dict[str, Any]:
    return await _subject(
        organization_id,
        project_id,
        subject,
        _SETTLE,
        revision=revision,
        reason_id=reason_id,
        evidence_url=evidence_url,
        actor=actor,
    )


async def brief(organization_id: str, project_id: str, subject: str) -> dict[str, Any]:
    return await _subject(organization_id, project_id, subject, "RETURN $current;")


async def list_subjects(
    organization_id: str,
    project_id: str,
    source_url: str | None = None,
    *,
    after: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    async with content_client.surreal_content_client() as client:
        return await content_client.select_many(
            client,
            """SELECT * FROM continuity_subjects
            WHERE organization_id = $organization_id AND project_id = $project_id
                AND subject > $after AND ($source_url = NONE OR sources CONTAINS $source_url)
            ORDER BY subject ASC LIMIT $limit;""",
            organization_id=organization_id,
            project_id=project_id,
            source_url=source_url,
            after=after,
            limit=limit,
        )
