"""Candidate materialization and authorization for native retrieval."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sibyl_core.auth.memory_policy import (
    memory_metadata_read_allowed,
    memory_row_names_audience,
)
from sibyl_core.embeddings.providers import EmbeddingMetadata
from sibyl_core.models.context import ContextFacet
from sibyl_core.models.entities import EntityType
from sibyl_core.retrieval._search_plan import (
    RetrievalPlan,
    RetrievalSignal,
    ScopeSpec,
    _explicit_project_denied,
)
from sibyl_core.retrieval.candidates import (
    UNTITLED_RAW_MEMORY,
    CandidateKind,
    CandidateScope,
    RetrievalCandidate,
)
from sibyl_core.services.graph_records import (
    _first_text,
    _relationship_metadata,
    entity_metadata_from_surreal_row,
)
from sibyl_core.services.surreal_content import MemoryScope, RawMemory

_GRAPH_EXPANSION_METADATA_KEYS = (
    "graph_expansion_depth",
    "graph_expansion_relationship",
    "graph_expansion_score",
    "graph_expansion_direction",
    "graph_expansion_community_id",
)
DRAWN_NAME_CATEGORY = "memory_projection"


def is_drawn_name(metadata: Mapping[str, Any]) -> bool:
    """Whether a row is a name that notes mention. It says which ones, and nothing of its own."""
    return metadata.get("category") == DRAWN_NAME_CATEGORY


def _candidate_from_node_record(
    row: Mapping[str, object],
    *,
    signal: RetrievalSignal,
    score: float,
    embedding_metadata: EmbeddingMetadata | None = None,
) -> RetrievalCandidate:
    source_revision = row.get("revision")
    # The gates judge a candidate by its metadata, so it is the one that the
    # entity reader makes of the row. Whoever can't open a row can't find it.
    stored = entity_metadata_from_surreal_row(row)
    stored.pop("record_id", None)
    entity_type = _entity_type_for_record(row, stored)
    content = _content_for_record(row, stored)
    project_id = _string_value(stored.get("project_id"))
    source = _string_value(
        row.get("source_id")
        or stored.get("source_id")
        or stored.get("source")
        or row.get("source_file")
        or stored.get("source_file")
        or row.get("uuid")
    )
    metadata = {
        **_selected_record_metadata(row),
        **stored,
        "entity_type": entity_type,
        "source_id": source,
        "retrieval_signals": [signal.value],
    }
    # As the entity reader picks the author. The bag can name a program there.
    if author := _first_text(row.get("created_by"), stored.get("created_by")):
        metadata["created_by"] = author
    if embedding_metadata is not None:
        metadata["embedding_metadata"] = embedding_metadata.to_dict()
    visibility = "project" if project_id else "organization"
    policy_reason = "project_access_verified" if project_id else "graph_projection_allowed"
    return RetrievalCandidate(
        id=str(row.get("uuid", "")),
        source_revision=source_revision
        if type(source_revision) is int and source_revision > 0
        else None,
        type=entity_type,
        name=str(row.get("name") or entity_type),
        content=content,
        score=score,
        source=source,
        metadata=metadata,
        project_id=project_id,
        created_at=_datetime_value(row.get("created_at")),
        policy_reason=policy_reason,
        visibility=visibility,
        kind=CandidateKind.NODE,
        retrieval_signals=(signal.value,),
        scope=CandidateScope(
            organization_id=_string_value(row.get("group_id")),
            project_id=project_id,
            visibility=visibility,
            policy_reason=policy_reason,
        ),
    )


def _candidate_from_episode_record(
    row: Mapping[str, object],
    *,
    signal: RetrievalSignal,
    score: float,
) -> RetrievalCandidate:
    source = _string_value(row.get("source_description")) or _string_value(row.get("uuid"))
    policy_reason = "graph_projection_allowed"
    visibility = "organization"
    metadata = {
        **_selected_record_metadata(row),
        "entity_type": "episode",
        "source_id": source,
        "retrieval_signals": [signal.value],
    }
    return RetrievalCandidate(
        id=str(row.get("uuid", "")),
        type="episode",
        name=str(row.get("name") or "Episode"),
        content=str(row.get("content") or ""),
        score=score,
        source=source,
        metadata=metadata,
        created_at=_datetime_value(row.get("created_at")),
        policy_reason=policy_reason,
        visibility=visibility,
        kind=CandidateKind.EPISODE,
        retrieval_signals=(signal.value,),
        scope=CandidateScope(
            organization_id=_string_value(row.get("group_id")),
            visibility=visibility,
            policy_reason=policy_reason,
        ),
    )


def _candidate_from_edge_record(
    row: Mapping[str, object],
    *,
    signal: RetrievalSignal,
    score: float,
    embedding_metadata: EmbeddingMetadata | None = None,
) -> RetrievalCandidate:
    stored = _relationship_metadata(row)
    source = _string_value(stored.get("source_id") or row.get("uuid"))
    metadata = {
        **stored,
        **_selected_edge_metadata(row),
        "entity_type": "claim",
        "relationship": _string_value(row.get("name")),
        "source_id": source,
        "source_node_uuid": _string_value(row.get("source_node_uuid")),
        "target_node_uuid": _string_value(row.get("target_node_uuid")),
        "retrieval_signals": [signal.value],
    }
    if embedding_metadata is not None:
        metadata["embedding_metadata"] = embedding_metadata.to_dict()
    policy_reason = "graph_projection_allowed"
    visibility = "organization"
    return RetrievalCandidate(
        id=str(row.get("uuid", "")),
        type="claim",
        name=str(row.get("name") or "Relationship"),
        content=str(row.get("fact") or ""),
        score=score,
        source=source,
        metadata=metadata,
        project_id=_string_value(metadata.get("project_id")),
        created_at=_datetime_value(row.get("created_at")),
        policy_reason=policy_reason,
        visibility=visibility,
        kind=CandidateKind.EDGE,
        retrieval_signals=(signal.value,),
        scope=CandidateScope(
            organization_id=_string_value(row.get("group_id")),
            project_id=_string_value(metadata.get("project_id")),
            visibility=visibility,
            policy_reason=policy_reason,
        ),
    )


def _entity_type_for_record(
    row: Mapping[str, object],
    attributes: Mapping[str, Any],
) -> str:
    for value in (
        row.get("entity_type"),
        attributes.get("entity_type"),
        *_labels_without_entity_record(row),
    ):
        if text := _string_value(value):
            return text.lower()
    return "artifact"


def _labels_without_entity_record(row: Mapping[str, object]) -> list[str]:
    labels = row.get("labels")
    if not isinstance(labels, list | tuple):
        return []
    return [str(label) for label in labels if str(label).lower() != "entity"]


def _content_for_record(
    row: Mapping[str, object],
    attributes: Mapping[str, Any],
) -> str:
    # For memory-shaped rows the description is a derived blurb: often
    # content[:500], and for passages one shared summary across every span of an
    # observation. Either way it cannot stand in for content, so the full-text
    # carriers are exhausted first. Tasks invert this and are resolved by the
    # active-work path in tools/context.py rather than here.
    for value in (
        row.get("content"),
        attributes.get("content"),
        attributes.get("description"),
        row.get("description"),
        row.get("summary"),
    ):
        if text := _string_value(value):
            return text
    return ""


def _selected_record_metadata(row: Mapping[str, object]) -> dict[str, object]:
    metadata: dict[str, object] = {}
    for key in (
        "status",
        "priority",
        "complexity",
        "feature",
        "tags",
        "retrieval_keys",
        "project_id",
        "epic_id",
        "task_id",
        "source_id",
        "source_ids",
        "confidence",
        "valid_at",
        "valid_from",
        "valid_to",
        "invalid_at",
        "created_by",
        "modified_by",
        "last_recalled_at",
        "last_used_at",
        "retrieval_count",
        "citation_count",
        "misled_count",
        *_GRAPH_EXPANSION_METADATA_KEYS,
    ):
        value = row.get(key)
        if value is not None:
            metadata[key] = value
    return metadata


def _selected_edge_metadata(row: Mapping[str, object]) -> dict[str, object]:
    metadata: dict[str, object] = {}
    for key in (
        "group_id",
        "project_id",
        "source_ids",
        "confidence",
        "valid_at",
        "valid_from",
        "valid_to",
        "invalid_at",
        "expired_at",
        "created_by",
        "modified_by",
        "episodes",
    ):
        value = row.get(key)
        if value is not None:
            metadata[key] = value
    return metadata


def _record_score(row: Mapping[str, object]) -> float:
    raw = row.get("score")
    if isinstance(raw, int | float):
        return float(raw)
    return 1.0


def _candidate_from_raw_memory(
    memory: RawMemory,
    scope: ScopeSpec,
) -> RetrievalCandidate:
    source = memory.source_id or memory.capture_surface
    project_id = (
        memory.metadata.get("project_id")
        or memory.project_id
        or (memory.scope_key if memory.memory_scope is MemoryScope.PROJECT else None)
    )
    metadata = {
        "source_id": source,
        "principal_id": memory.principal_id,
        "memory_scope": memory.memory_scope.value,
        "scope_key": memory.scope_key,
        "capture_surface": memory.capture_surface,
        "tags": list(memory.tags),
        **memory.metadata,
    }
    return RetrievalCandidate(
        id=f"raw_memory:{memory.id}",
        source_revision=memory.observed_revision,
        type="raw_memory",
        name=memory.title or UNTITLED_RAW_MEMORY,
        content=memory.raw_content,
        score=memory.score,
        source=source,
        metadata=metadata,
        result_origin="graph",
        project_id=str(project_id) if project_id is not None else None,
        created_at=memory.captured_at,
        policy_reason=scope.policy_reason,
        visibility=memory.memory_scope.value,
        kind=CandidateKind.RAW_MEMORY,
        retrieval_signals=(RetrievalSignal.RAW_LEXICAL.value,),
        scope=CandidateScope(
            project_id=str(project_id) if project_id is not None else None,
            memory_scope=memory.memory_scope.value,
            scope_key=memory.scope_key,
            principal_id=memory.principal_id,
            visibility=memory.memory_scope.value,
            policy_reason=scope.policy_reason,
        ),
    )


def _string_value(value: object) -> str | None:
    if value is None or value == "":
        return None
    return str(value)


def _datetime_value(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def _candidate_allowed(
    candidate: RetrievalCandidate,
    *,
    plan: RetrievalPlan,
    requested_types: set[str],
    facet: ContextFacet | None,
) -> bool:
    if requested_types and not _candidate_matches_types(candidate, requested_types, facet):
        return False
    if not _candidate_scope_allowed(candidate, plan):
        return False
    if _explicit_project_denied(plan) and candidate.type != "raw_memory":
        return False
    # Rows from the archived `episode` table carry no project or memory scope,
    # so a plan with project context has nothing to authorize them against. A
    # native episode is an entity row with the same scope fields as any other,
    # so the scope and project checks around this one govern it.
    if candidate.kind == CandidateKind.EPISODE and (
        plan.project or plan.accessible_projects is not None
    ):
        return False
    project_id = _candidate_project_id(candidate)
    if plan.project and project_id and project_id != plan.project:
        return False
    if candidate.type == "claim" and plan.accessible_projects is not None:
        endpoint_project_ids = {
            _string_value(candidate.metadata.get("source_node_project_id")),
            _string_value(candidate.metadata.get("target_node_project_id")),
        }
        endpoint_project_ids.discard(None)
        if endpoint_project_ids and not endpoint_project_ids.issubset(plan.accessible_projects):
            return False
    return not (
        plan.accessible_projects is not None
        and project_id is not None
        and project_id not in plan.accessible_projects
    )


def _candidate_project_id(candidate: RetrievalCandidate) -> str | None:
    """The project a candidate is read through.

    A project row is addressed by its own id, whatever project_id it carries,
    as memory_row_project_id reads it. Judged by an empty or foreign
    project_id, it reaches readers who hold no access to the project it names.
    """
    if candidate.type == EntityType.PROJECT.value:
        return candidate.id or None
    return candidate.project_id or None


def _candidate_scope_allowed(candidate: RetrievalCandidate, plan: RetrievalPlan) -> bool:
    metadata = candidate.metadata if isinstance(candidate.metadata, Mapping) else {}
    project_id = _candidate_project_id(candidate)
    if candidate.kind == CandidateKind.EDGE and not memory_row_names_audience(
        metadata, row_project_id=project_id
    ):
        # An edge records no writer, so one that names no audience is read by
        # whoever can read both its ends. The lifecycle gate loads the ends
        # and proves that before any edge is returned.
        return True
    return memory_metadata_read_allowed(
        metadata,
        row_project_id=project_id,
        row_author_id=_string_value(metadata.get("created_by")),
        principal_id=plan.scopes[0].principal_id if plan.scopes else None,
        project_id=plan.project,
        accessible_projects=plan.accessible_projects,
        accessible_teams=plan.accessible_teams,
        accessible_delegations=plan.accessible_delegations,
        allowed_memory_scope_keys=plan.allowed_memory_scope_keys,
        agent_id=next((scope.agent_id for scope in plan.scopes if scope.agent_id), None),
        # A private candidate is only authorized if a private scope survived
        # plan filtering; otherwise an API key without a private memory grant
        # could still read the principal's own private graph rows.
        private_scope_granted=any(
            scope.memory_scope is MemoryScope.PRIVATE for scope in plan.scopes
        ),
    )


def is_only_a_link(identity: str, metadata: Mapping[str, Any]) -> bool:
    """Whether this result is a link that Sibyl made, such as "mentions".

    A link is answered as a claim, but one with an ID like this says nothing that
    its two ends don't say. A context pack never shows it, so there it must not
    take the place of a memory either.
    """
    return bool(
        metadata.get("relationship")
        and metadata.get("source_node_uuid")
        and metadata.get("target_node_uuid")
        and str(metadata.get("source_id") or identity).startswith("rel_")
    )


def _candidate_matches_types(
    candidate: RetrievalCandidate,
    requested_types: set[str],
    facet: ContextFacet | None,
) -> bool:
    is_link = candidate.type == "claim" and candidate.metadata.get("relationship")
    if is_link and "relationship" in requested_types:
        return True
    if candidate.type in requested_types:
        return not is_only_a_link(candidate.id, candidate.metadata)
    return candidate.type == "raw_memory" and facet is ContextFacet.RECENT_MEMORY
