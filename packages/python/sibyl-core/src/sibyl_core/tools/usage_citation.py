"""Citation accounting for memory usage feedback."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Any
from uuid import UUID

import structlog

from sibyl_core.services.graph_read_availability import rows_for_reader
from sibyl_core.services.graph_runtime import get_surreal_graph_runtime
from sibyl_core.services.graph_visibility import ReaderScope
from sibyl_core.services.memory_policy import _authorize_share_source_read
from sibyl_core.services.surreal_content import (
    get_raw_memory,
    get_shared_surreal_content_client,
)
from sibyl_core.services.usage import (
    MemoryUsageEvent,
    MemoryUsageItemKind,
    MemoryUsageSignal,
    MemoryUsageStamp,
    record_memory_usage,
)

log = structlog.get_logger()

_RAW_MEMORY_PREFIX = "raw_memory:"
_RAW_CAPTURE_PREFIX = "raw_capture:"
_UNSUPPORTED_PREFIXES = ("document:", "doc:")


@dataclass(frozen=True, slots=True)
class _CitationTarget:
    cited_id: str
    item_kind: MemoryUsageItemKind
    item_id: str


@dataclass(frozen=True, slots=True)
class _CitationExclusion:
    cited_id: str
    reason: str
    detail: str | None = None


async def record_cited_item_usages(
    cited_ids: Sequence[str] | str | None,
    *,
    organization_id: str | None,
    principal_id: str | None,
    project_id: str | None,
    source_surface: str,
    accessible_projects: Iterable[str] | None,
    accessible_teams: Iterable[str] | None,
    accessible_delegations: Iterable[str] | None,
    allowed_memory_scope_keys: Iterable[str] | None,
    request_metadata: Mapping[str, object] | None = None,
    misled: bool = False,
) -> dict[str, object]:
    """Record positive citation or negative misleading usage feedback.

    A row the reader may not read is left alone and reported as a missing one:
    the receipt is returned to the reader, and a count ranks the row for others.
    """

    normalized_ids = normalize_cited_ids(cited_ids)
    signal_type = MemoryUsageSignal.MISLED if misled else MemoryUsageSignal.CITATION
    session_key, message_key = _usage_keys(
        source_surface=source_surface,
        organization_id=organization_id,
        principal_id=principal_id,
        project_id=project_id,
        cited_ids=normalized_ids,
        request_metadata=request_metadata,
    )
    targets: list[_CitationTarget] = []
    exclusions: list[_CitationExclusion] = []
    for cited_id in normalized_ids:
        target = _target_from_cited_id(cited_id)
        if isinstance(target, _CitationExclusion):
            exclusions.append(target)
        else:
            targets.append(target)

    if targets and not organization_id:
        exclusions.extend(
            _CitationExclusion(target.cited_id, "missing_organization_id") for target in targets
        )
        targets = []

    projects = set(accessible_projects or ())
    teams = set(accessible_teams or ())
    delegations = set(accessible_delegations or ())
    grants = None if allowed_memory_scope_keys is None else set(allowed_memory_scope_keys)

    async def by_what_it_names(target: _CitationTarget) -> _CitationTarget:
        """`remember` returns a memory's ID bare. A task made over REST has such an ID too."""
        if target.item_kind is not MemoryUsageItemKind.GRAPH_ENTITY or not _is_uuid(target.item_id):
            return target
        memory = await get_raw_memory(
            organization_id=str(organization_id), memory_id=target.item_id
        )
        return replace(target, item_kind=MemoryUsageItemKind.RAW_CAPTURE) if memory else target

    async def raw_readable(target: _CitationTarget) -> bool:
        memory = await get_raw_memory(
            organization_id=str(organization_id), memory_id=target.item_id
        )
        return (
            memory is not None
            and _authorize_share_source_read(
                memory=memory,
                principal_id=principal_id,
                accessible_projects=projects,
                accessible_teams=teams,
                accessible_delegations=delegations,
                allowed_memory_scope_keys=grants,
            ).allowed
        )

    reader = ReaderScope(
        user_id=principal_id,
        accessible_projects=projects,
        memory_grants=grants,
        accessible_teams=teams,
        accessible_delegations=delegations,
    )

    stamped_targets: set[tuple[MemoryUsageItemKind, str]] = set()
    failed_cited_ids: set[str] = set()
    if targets:
        try:
            content_client = await get_shared_surreal_content_client()
            targets = [await by_what_it_names(target) for target in targets]
        except Exception as exc:
            log.warning(
                "usage_citation_recording_failed",
                source_surface=source_surface,
                error_type=type(exc).__name__,
            )
            failed_cited_ids.update(
                _exclude_failed_targets(
                    targets,
                    exclusions=exclusions,
                    error_type=type(exc).__name__,
                )
            )
        else:
            raw_targets = [
                target for target in targets if target.item_kind == MemoryUsageItemKind.RAW_CAPTURE
            ]
            graph_targets = [
                target for target in targets if target.item_kind == MemoryUsageItemKind.GRAPH_ENTITY
            ]
            if raw_targets:
                try:
                    stamped_targets.update(
                        await _record_target_citations(
                            content_client,
                            [target for target in raw_targets if await raw_readable(target)],
                            organization_id=str(organization_id),
                            principal_id=principal_id,
                            project_id=project_id,
                            source_surface=source_surface,
                            session_key=session_key,
                            message_key=message_key,
                            signal_type=signal_type,
                        )
                    )
                except Exception as exc:
                    log.warning(
                        "usage_citation_recording_failed",
                        source_surface=source_surface,
                        item_kind=MemoryUsageItemKind.RAW_CAPTURE.value,
                        error_type=type(exc).__name__,
                    )
                    failed_cited_ids.update(
                        _exclude_failed_targets(
                            raw_targets,
                            exclusions=exclusions,
                            error_type=type(exc).__name__,
                        )
                    )
            if graph_targets:
                try:
                    runtime = await get_surreal_graph_runtime(str(organization_id))
                    rows = await runtime.entity_manager.get_many(
                        [target.item_id for target in graph_targets]
                    )
                    readable = await rows_for_reader(
                        str(organization_id), rows, reader, graph_client=runtime.client
                    )
                    readable_ids = {row.id for row in readable}
                    stamped_targets.update(
                        await _record_target_citations(
                            content_client,
                            [target for target in graph_targets if target.item_id in readable_ids],
                            organization_id=str(organization_id),
                            principal_id=principal_id,
                            project_id=project_id,
                            source_surface=source_surface,
                            session_key=session_key,
                            message_key=message_key,
                            signal_type=signal_type,
                            graph_client=runtime.client,
                        )
                    )
                except Exception as exc:
                    log.warning(
                        "usage_citation_recording_failed",
                        source_surface=source_surface,
                        item_kind=MemoryUsageItemKind.GRAPH_ENTITY.value,
                        error_type=type(exc).__name__,
                    )
                    failed_cited_ids.update(
                        _exclude_failed_targets(
                            graph_targets,
                            exclusions=exclusions,
                            error_type=type(exc).__name__,
                        )
                    )

    for target in targets:
        if target.cited_id in failed_cited_ids:
            continue
        if (target.item_kind, target.item_id) in stamped_targets:
            continue
        exclusions.append(_CitationExclusion(target.cited_id, "stamp_target_missing"))

    excluded = [
        {
            "cited_id": exclusion.cited_id,
            "reason": exclusion.reason,
            **({"detail": exclusion.detail} if exclusion.detail else {}),
        }
        for exclusion in exclusions
    ]
    stamped_count = sum(
        1
        for target in targets
        if target.cited_id not in failed_cited_ids
        and (target.item_kind, target.item_id) in stamped_targets
    )
    cited_count = len(normalized_ids)
    return {
        "source_surface": source_surface,
        "signal_type": signal_type.value,
        "session_key": session_key,
        "message_key": message_key,
        "cited_count": cited_count,
        "stamped_count": stamped_count,
        "excluded_count": len(excluded),
        "coverage_count": stamped_count + len(excluded),
        "coverage_complete": stamped_count + len(excluded) == cited_count,
        "exclusions": excluded,
    }


async def _record_target_citations(
    content_client: Any,
    targets: Sequence[_CitationTarget],
    *,
    organization_id: str,
    principal_id: str | None,
    project_id: str | None,
    source_surface: str,
    session_key: str,
    message_key: str,
    signal_type: MemoryUsageSignal,
    graph_client: Any | None = None,
) -> set[tuple[MemoryUsageItemKind, str]]:
    if not targets:
        return set()
    result = await record_memory_usage(
        content_client,
        [
            MemoryUsageEvent(
                organization_id=organization_id,
                session_key=session_key,
                message_key=message_key,
                source_surface=source_surface,
                item_kind=target.item_kind,
                item_id=target.item_id,
                signal_type=signal_type,
                principal_id=principal_id,
                project_id=project_id,
                metadata={
                    "cited_id": target.cited_id,
                    "signal_type": signal_type.value,
                    "source_surface": source_surface,
                },
            )
            for target in targets
        ],
        graph_client=graph_client,
    )
    return {
        (stamp.item_kind, stamp.item_id)
        for stamp in result.stamps
        if _usage_stamp_applied(stamp, signal_type)
    }


def _is_uuid(item_id: str) -> bool:
    try:
        return str(UUID(item_id)) == item_id.lower()
    except ValueError:
        return False


def _target_from_cited_id(cited_id: str) -> _CitationTarget | _CitationExclusion:
    if not cited_id:
        return _CitationExclusion(cited_id, "missing_item_id")
    normalized = cited_id.strip()
    lowered = normalized.lower()
    if any(lowered.startswith(prefix) for prefix in _UNSUPPORTED_PREFIXES):
        return _CitationExclusion(normalized, "unsupported_item_kind")
    if lowered.startswith(_RAW_MEMORY_PREFIX) or lowered.startswith(_RAW_CAPTURE_PREFIX):
        item_id = normalized.split(":", 1)[1]
        if not item_id:
            return _CitationExclusion(normalized, "missing_item_id")
        return _CitationTarget(
            cited_id=normalized,
            item_kind=MemoryUsageItemKind.RAW_CAPTURE,
            item_id=item_id,
        )
    return _CitationTarget(
        cited_id=normalized,
        item_kind=MemoryUsageItemKind.GRAPH_ENTITY,
        item_id=normalized,
    )


def _exclude_failed_targets(
    targets: Sequence[_CitationTarget],
    *,
    exclusions: list[_CitationExclusion],
    error_type: str,
) -> set[str]:
    failed_cited_ids: set[str] = set()
    for target in targets:
        failed_cited_ids.add(target.cited_id)
        exclusions.append(_CitationExclusion(target.cited_id, "recording_failed", error_type))
    return failed_cited_ids


def normalize_cited_ids(cited_ids: Sequence[str] | str | None) -> list[str]:
    if cited_ids is None:
        return []
    if isinstance(cited_ids, str):
        return _dedupe_ids(cited_ids.split(","))
    return _dedupe_ids(cited_ids)


def _dedupe_ids(cited_ids: Iterable[object]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for cited_id in cited_ids:
        normalized = str(cited_id or "").strip()
        if not normalized or normalized in seen:
            continue
        deduped.append(normalized)
        seen.add(normalized)
    return deduped


def _usage_keys(
    *,
    source_surface: str,
    organization_id: str | None,
    principal_id: str | None,
    project_id: str | None,
    cited_ids: Sequence[str],
    request_metadata: Mapping[str, object] | None,
) -> tuple[str, str]:
    payload = {
        "cited_ids": list(cited_ids),
        "organization_id": organization_id,
        "principal_id": principal_id,
        "project_id": project_id,
        "request": dict(request_metadata or {}),
        "source_surface": source_surface,
    }
    digest = sha256(json.dumps(payload, default=str, sort_keys=True).encode("utf-8")).hexdigest()[
        :24
    ]
    return (f"{source_surface}:{digest}", f"{source_surface}:citation:{digest}")


def _usage_stamp_applied(stamp: MemoryUsageStamp, signal_type: MemoryUsageSignal) -> bool:
    if signal_type is MemoryUsageSignal.MISLED:
        return stamp.misled_count > 0
    return stamp.last_used_at is not None or stamp.citation_count > 0


__all__ = ["normalize_cited_ids", "record_cited_item_usages"]
