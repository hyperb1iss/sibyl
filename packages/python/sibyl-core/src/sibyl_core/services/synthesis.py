"""Deterministic source-aware synthesis planning."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import asdict, replace
from typing import Any, Protocol

from sibyl_core.errors import ValidationError
from sibyl_core.memory_pipeline.observations import SourceIdentity, SourceKind
from sibyl_core.memory_pipeline.source_lifecycle import public_memory_metadata
from sibyl_core.models.context import ContextIntent, ContextLayer, ContextPack
from sibyl_core.models.synthesis import (
    SynthesisArtifact,
    SynthesisArtifactFormat,
    SynthesisGap,
    SynthesisOutline,
    SynthesisOutlineSection,
    SynthesisOutputType,
    SynthesisRequest,
    SynthesisRun,
    SynthesisRunStatus,
    SynthesisSectionRequest,
    SynthesisSourcePack,
    SynthesisSourceReference,
    SynthesisVerification,
    SynthesisVerificationStatus,
)
from sibyl_core.services.memory_source_validation import SourceReadAuthority
from sibyl_core.services.observed_sources import SourceSnapshot
from sibyl_core.services.source_observations import GraphSourceSnapshot, SourceUnavailableError
from sibyl_core.services.source_state_store import RawSourceSnapshot
from sibyl_core.tools.responses import ExploreResponse, SearchResponse, SearchResult

SynthesisSearchFn = Callable[..., Awaitable[SearchResponse]]
SynthesisRelatedFn = Callable[..., Awaitable[list[SynthesisSourceReference]]]
SynthesisRememberFn = Callable[..., Awaitable[Any]]
SynthesisSourceLoader = Callable[..., Awaitable[SourceSnapshot]]


class SynthesisContextFn(Protocol):
    """Builds the pack that a section cites from.

    ``allowed_memory_scope_keys`` is what the caller's key is held to, and None is
    a caller without such limits. It has no default, so that no call leaves it out
    by accident.
    """

    def __call__(
        self, *, allowed_memory_scope_keys: set[str] | None, **kwargs: Any
    ) -> Awaitable[ContextPack]: ...


SECTION_TEMPLATES: dict[SynthesisOutputType, list[tuple[str, str]]] = {
    SynthesisOutputType.DOCUMENTATION: [
        ("Overview", "Summarize the supported system shape and purpose."),
        ("Key Decisions", "Capture source-backed architectural choices and rationale."),
        ("Implementation Notes", "List relevant implementation details and contracts."),
        ("Risks And Gaps", "Call out unsupported claims, unknowns, and missing sources."),
    ],
    SynthesisOutputType.REPORT: [
        ("Executive Summary", "Summarize the source-backed findings."),
        ("Evidence", "Organize the strongest supporting sources."),
        ("Risks And Gaps", "Identify missing, weak, or stale source coverage."),
    ],
    SynthesisOutputType.BRIEFING: [
        ("Situation", "Describe the current state from available sources."),
        ("Signals", "List important source-backed signals and decisions."),
        ("Next Actions", "Identify supported follow-up work."),
    ],
    SynthesisOutputType.ROADMAP: [
        ("Current State", "Describe what is already supported by the source graph."),
        ("Completed Work", "Summarize completed source-backed decisions and tasks."),
        ("Next Milestones", "Plan the next milestones from tasks, decisions, and artifacts."),
        ("Risks And Open Questions", "List unsupported claims and source gaps."),
    ],
    SynthesisOutputType.RELEASE_NOTES: [
        ("Highlights", "Summarize source-backed user-facing changes."),
        ("Behavior Changes", "List changed behavior with supporting sources."),
        ("Verification", "Collect test, audit, and gate evidence."),
        ("Known Gaps", "Disclose unsupported or incomplete release claims."),
    ],
    SynthesisOutputType.AUDIT_PACKET: [
        ("Scope", "Define the audited surface from available sources."),
        ("Findings", "List source-backed findings and evidence."),
        ("Evidence", "Collect source IDs, tasks, decisions, and artifacts."),
        ("Gaps And Risks", "Identify missing evidence and unsupported sections."),
    ],
    SynthesisOutputType.HANDBOOK: [
        ("Orientation", "Describe what this project is, what it is for, and its shape."),
        ("Decisions In Force", "Capture the decisions currently governing how work is done."),
        ("Current Work", "Summarize what is active, blocked, or queued next."),
        ("Gotchas", "Surface error patterns, traps, and hard-won caveats."),
        ("Key Artifacts", "Point at the documents, procedures, and references worth opening."),
    ],
    SynthesisOutputType.CUSTOM: [
        ("Overview", "Summarize the requested synthesis from available sources."),
        ("Evidence", "Organize source-backed details."),
        ("Gaps", "List unsupported claims and missing sources."),
    ],
}

SECTION_SOURCE_HINTS: dict[str, tuple[str, ...]] = {
    "artifact": ("artifact", "document", "procedure", "source"),
    "completed": ("task", "procedure", "artifact"),
    "current": ("task", "decision", "artifact", "raw_memory"),
    "decision": ("decision",),
    "evidence": ("artifact", "document", "source", "claim", "procedure"),
    "gap": ("task", "claim", "decision", "artifact"),
    "gotcha": ("error_pattern", "claim", "rule", "procedure"),
    "highlight": ("artifact", "task", "decision"),
    "implementation": ("procedure", "task", "artifact", "document"),
    "milestone": ("task", "plan", "epic"),
    "orientation": ("project", "domain", "plan"),
    "risk": ("claim", "task", "decision", "artifact"),
    "verification": ("claim", "rule", "procedure", "artifact"),
}
TOKEN_STOPWORDS = {
    "and",
    "are",
    "from",
    "into",
    "needs",
    "plan",
    "the",
    "this",
    "with",
}
SOURCE_ABSENCE_GAP_REASONS = {
    "no_source_supports_requested_section",
    "no_materialized_sources",
    "no_citable_sources",
}
CORRECTED_LIFECYCLE_STATES = {
    "contested",
    "superseded",
}
# Capture surfaces whose records are themselves synthesis or reflection
# output. Search and neighborhood expansion must never select them: a
# handbook citing a prior handbook compounds its own summarization loss on
# every regeneration, which is the self-feeding loop the write-path integrity
# gate exists to catch. Sources the caller names explicitly stay eligible,
# because synthesizing FROM a chosen prior artifact is a deliberate request.
SELF_FEEDING_CAPTURE_SURFACES = frozenset(
    {
        "reflection",
        "reflection_candidate",
        "reflection_source",
        "synthesis_artifact",
    }
)
MAX_EXPLICIT_NEIGHBORHOOD_IDS = 100


def remembered_artifact_source_id(artifact_id: str) -> str:
    """The source id a remembered artifact is stored under.

    Derived rather than spelled out twice: the writer and the exemption that
    has to recognize its output would otherwise be free to drift apart, and the
    symptom would be a caller's own artifact id silently matching nothing.
    """
    return f"{artifact_id}:generated"


async def default_search(**kwargs: Any) -> SearchResponse:
    from sibyl_core.tools.search import search

    kwargs.setdefault("record_exposure", False)
    return await search(**kwargs)


async def default_related_sources(
    *,
    entity_id: str,
    organization_id: str,
    principal_id: str | None,
    allowed_memory_scope_keys: set[str] | None,
    accessible_projects: set[str] | None = None,
    limit: int = 5,
) -> list[SynthesisSourceReference]:
    from sibyl_core.tools.explore import explore

    response = await explore(
        mode="related",
        entity_id=entity_id,
        organization_id=organization_id,
        principal_id=principal_id,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
        accessible_projects=accessible_projects,
        limit=limit,
    )
    return _sources_from_explore(response)


async def default_context_pack(
    *, allowed_memory_scope_keys: set[str] | None, **kwargs: Any
) -> ContextPack:
    from sibyl_core.tools.context import compile_context

    kwargs.setdefault("record_exposure", False)
    return await compile_context(allowed_memory_scope_keys=allowed_memory_scope_keys, **kwargs)


async def default_remember_artifact(**kwargs: Any) -> Any:
    from sibyl_core.services.surreal_content import remember_raw_memory

    return await remember_raw_memory(**kwargs)


def _sources_from_explore(response: ExploreResponse) -> list[SynthesisSourceReference]:
    sources: list[SynthesisSourceReference] = []
    for entity in response.entities:
        metadata = dict(getattr(entity, "metadata", {}) or {})
        relation = getattr(entity, "relationship", None)
        if direction := getattr(entity, "direction", None):
            metadata["direction"] = direction
        if distance := getattr(entity, "distance", None):
            metadata["distance"] = distance
        sources.append(
            SynthesisSourceReference(
                id=str(entity.id),
                type=str(entity.type),
                name=str(entity.name),
                # A neighbour arrives without its body, and its description is
                # index text, so there is nothing here to preview. Materialization
                # replaces these sources with context-pack items that carry content.
                content_preview="",
                score=0.5,
                origin="neighborhood",
                relation=str(relation) if relation else None,
                metadata=metadata,
            )
        )
    return sources


def _compact_text(value: str, max_chars: int = 320) -> str:
    compact = " ".join(value.strip().split())
    if len(compact) <= max_chars:
        return compact
    cutoff = compact.rfind(" ", 0, max_chars + 1)
    if cutoff < max_chars // 2:
        cutoff = max_chars
    return compact[:cutoff].rstrip() + "..."


def _tokens(value: str) -> set[str]:
    return {
        token
        for token in re.findall(r"[a-z0-9][a-z0-9_-]+", value.lower())
        if len(token) > 2 and token not in TOKEN_STOPWORDS
    }


def _slug(value: str, *, fallback: str) -> str:
    slug = "-".join(re.findall(r"[a-z0-9]+", value.lower()))
    return slug or fallback


def _query_for(request: SynthesisRequest) -> str:
    parts = [request.seed_query or request.goal, request.domain or ""]
    return " ".join(" ".join(part.strip().split()) for part in parts if part).strip()


def _source_type_from_id(source_id: str, fallback: str) -> str:
    prefix = source_id.split(":", 1)[0].split("_", 1)[0].lower()
    if prefix and prefix != source_id.lower():
        return prefix
    return fallback


def _explicit_source(source_id: str, fallback_type: str, origin: str) -> SynthesisSourceReference:
    source_type = _source_type_from_id(source_id, fallback_type)
    return SynthesisSourceReference(
        id=source_id,
        type=source_type,
        name=source_id,
        score=1.0,
        origin=origin,
        metadata={"explicit": True},
    )


def _source_from_result(result: SearchResult, origin: str) -> SynthesisSourceReference:
    metadata = dict(result.metadata or {})
    source = result.source or metadata.get("source_id") or result.id
    metadata.setdefault("source_id", source)
    return SynthesisSourceReference(
        id=result.id,
        type=result.type,
        name=result.name,
        content_preview=_compact_text(result.content),
        score=float(result.score),
        source=str(source) if source is not None else None,
        origin=origin,
        metadata=metadata,
    )


def _dedupe_sources(
    sources: Iterable[SynthesisSourceReference],
) -> list[SynthesisSourceReference]:
    seen: set[str] = set()
    deduped: list[SynthesisSourceReference] = []
    for source in sources:
        if source.id in seen:
            continue
        seen.add(source.id)
        deduped.append(source)
    return deduped


def _is_self_feeding_metadata(metadata: Mapping[str, Any] | None) -> bool:
    """Whether a candidate source is this pipeline's own prior output.

    Keyed on metadata rather than on a source reference so the same rule can run
    at plan time and again over raw context-pack items at materialize time,
    which is the stage whose packs actually reach the renderer.
    """
    metadata = metadata or {}
    capture_surface = str(metadata.get("capture_surface") or "").strip().lower()
    if capture_surface in SELF_FEEDING_CAPTURE_SURFACES:
        return True
    return str(metadata.get("capture_mode") or "").strip().lower() == "synthesis"


def _is_self_feeding_source(source: SynthesisSourceReference) -> bool:
    return _is_self_feeding_metadata(source.metadata)


def _requested_artifact_identities(request: SynthesisRequest) -> frozenset[str]:
    """Every way of naming an artifact the caller asked to build on.

    Only ``artifact_ids`` counts. The exemption exists so that synthesizing FROM
    a chosen prior artifact stays possible, which is a statement about artifacts
    and nothing else, and the other three lists hold ids that show up as the
    lineage of derived rows. Letting them exempt anything meant naming a task
    could whitelist an unrelated reflection whose ``source_id`` happened to be
    that task.

    An artifact answers to two names. ``remember_synthesis_artifact`` stores it
    under a generated source id, so a caller holding the id the synthesis run
    returned would otherwise match nothing at all; both forms are accepted, and
    ``synthesis_artifact_id`` on the row itself is the direct one.
    """
    identities = frozenset(str(artifact_id) for artifact_id in request.artifact_ids if artifact_id)
    return identities | frozenset(
        remembered_artifact_source_id(artifact_id) for artifact_id in identities
    )


def _is_requested_artifact(
    metadata: Mapping[str, Any],
    *,
    source_id: str,
    item_id: str,
    requested: frozenset[str],
) -> bool:
    if not requested:
        return False
    artifact_id = str(metadata.get("synthesis_artifact_id") or "")
    return bool(
        (artifact_id and artifact_id in requested)
        or (source_id and source_id in requested)
        or (item_id and item_id in requested)
    )


def _without_self_feeding_sources(
    sources: Iterable[SynthesisSourceReference],
) -> list[SynthesisSourceReference]:
    return [source for source in sources if not _is_self_feeding_source(source)]


async def _search_sources(
    *,
    query: str,
    organization_id: str,
    principal_id: str | None,
    allowed_memory_scope_keys: set[str] | None,
    project: str | None,
    domain: str | None,
    accessible_projects: set[str] | None,
    search_fn: SynthesisSearchFn,
) -> list[SynthesisSourceReference]:
    # SECTION_SOURCE_HINTS steers sections toward claim, rule, procedure, and
    # error_pattern sources, none of which any bucket fetched, so those hints
    # could only ever fire on neighborhood expansion.
    specs: list[tuple[list[str], str, int]] = [
        (["decision"], "decision", 6),
        (["task", "epic", "plan"], "task", 8),
        (["artifact", "document", "source", "config_file"], "artifact", 8),
        (["claim", "rule", "procedure", "error_pattern"], "claim", 6),
    ]
    sources: list[SynthesisSourceReference] = []
    for types, origin, limit in specs:
        response = await search_fn(
            query=query,
            types=types,
            category=domain,
            project=project,
            accessible_projects=accessible_projects,
            organization_id=organization_id,
            principal_id=principal_id,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
            limit=limit,
            include_content=True,
        )
        sources.extend(_source_from_result(result, origin) for result in response.results)
    return sources


async def _neighborhood_sources(
    *,
    entity_ids: list[str],
    organization_id: str,
    principal_id: str | None,
    allowed_memory_scope_keys: set[str] | None,
    accessible_projects: set[str] | None,
    related_fn: SynthesisRelatedFn,
) -> list[SynthesisSourceReference]:
    sources: list[SynthesisSourceReference] = []
    for entity_id in entity_ids:
        related = await related_fn(
            entity_id=entity_id,
            organization_id=organization_id,
            principal_id=principal_id,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
            accessible_projects=accessible_projects,
            limit=5,
        )
        sources.extend(related)
    return sources


def _section_requests(request: SynthesisRequest) -> list[SynthesisSectionRequest]:
    if request.required_sections:
        return request.required_sections[: max(1, min(request.max_sections, 12))]
    template = SECTION_TEMPLATES[request.output_type]
    max_sections = max(1, min(request.max_sections, len(template), 12))
    return [
        SynthesisSectionRequest(title=title, prompt=prompt)
        for title, prompt in template[:max_sections]
    ]


def _source_search_text(source: SynthesisSourceReference) -> str:
    metadata_text = " ".join(str(value) for value in source.metadata.values() if value is not None)
    return " ".join(
        [
            source.id,
            source.type,
            source.name,
            source.content_preview,
            source.source or "",
            source.origin,
            source.relation or "",
            metadata_text,
        ]
    )


def _section_source_score(
    *,
    section: SynthesisSectionRequest,
    source: SynthesisSourceReference,
    base_query: str,
) -> float:
    section_text = " ".join([section.title, section.prompt or "", base_query])
    section_tokens = _tokens(section_text)
    source_tokens = _tokens(_source_search_text(source))
    overlap = len(section_tokens & source_tokens)
    hint_bonus = 0.0
    normalized_title = section.title.lower()
    for title_token, source_types in SECTION_SOURCE_HINTS.items():
        if title_token in normalized_title and source.type in source_types:
            hint_bonus += 4.0
    explicit_bonus = 4.0 if source.id in section.required_source_ids else 0.0
    if source.metadata.get("explicit"):
        explicit_bonus += 1.5
    return overlap + hint_bonus + explicit_bonus + source.score


def _select_section_sources(
    *,
    section: SynthesisSectionRequest,
    sources: list[SynthesisSourceReference],
    base_query: str,
    fallback_when_generated: bool,
) -> list[SynthesisSourceReference]:
    by_id = {source.id: source for source in sources}
    required_sources = [
        by_id[source_id] for source_id in section.required_source_ids if source_id in by_id
    ]
    scored = [
        (
            _section_source_score(section=section, source=source, base_query=base_query),
            index,
            source,
        )
        for index, source in enumerate(sources)
        if source.id not in section.required_source_ids
    ]
    matched = [
        source
        for score, _, source in sorted(scored, key=lambda item: (-item[0], item[1], item[2].id))
        if score > source.score
    ][:4]
    if not matched and fallback_when_generated and sources:
        matched = sources[: min(3, len(sources))]
    return _dedupe_sources([*required_sources, *matched])


def _gap_for_section(
    *,
    section_id: str,
    section: SynthesisSectionRequest,
    base_query: str,
) -> SynthesisGap:
    return SynthesisGap(
        section_id=section_id,
        title=section.title,
        reason="no_source_supports_requested_section",
        query=" ".join([section.title, section.prompt or "", base_query]).strip(),
    )


def _run_id(request: SynthesisRequest) -> str:
    payload = repr(asdict(request)).encode()
    digest = hashlib.sha256(payload).hexdigest()[:16]
    return f"synthesis:{digest}"


def _metadata_unresolved_claims(metadata: dict[str, Any]) -> list[str]:
    value = metadata.get("unresolved_claims")
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    if metadata.get("supported") is False:
        return [str(metadata.get("claim") or "unsupported_claim")]
    return []


def _context_item_is_redacted(
    metadata: dict[str, Any],
    lifecycle_state: str | None,
    lifecycle_flags: list[str],
) -> bool:
    return (
        bool(metadata.get("redacted"))
        or lifecycle_state == "redacted"
        or "redacted" in lifecycle_flags
    )


def _context_item_is_hidden(lifecycle_state: str | None, lifecycle_flags: list[str]) -> bool:
    return lifecycle_state in {"archived", "deleted", "hidden"} or bool(
        {"hidden", "sensitive"}.intersection(lifecycle_flags)
    )


def _context_item_correction_reason(
    metadata: dict[str, Any],
    lifecycle_state: str | None,
) -> str | None:
    if lifecycle_state in CORRECTED_LIFECYCLE_STATES:
        return f"lifecycle_{lifecycle_state}"
    if metadata.get("superseded_by_source_id"):
        return "superseded_by_source_id"
    if metadata.get("duplicate_of_source_id"):
        return "duplicate_of_source_id"
    return None


def _context_item_allowed_for_render(
    *,
    metadata: dict[str, Any],
    project_id: str | None,
    principal_id: str | None,
    accessible_projects: set[str] | None,
    allowed_memory_scope_keys: set[str] | None,
) -> bool:
    """Whether a synthesized section may render this item.

    This decided the audience itself, which made it another copy of the read
    rule with its own answers for a scope_key falling back to the project and
    for an unscoped row. It asks the shared rule now.
    """
    from sibyl_core.auth.memory_policy import (
        memory_metadata_read_allowed,
        private_scope_granted_for,
    )

    return memory_metadata_read_allowed(
        metadata,
        principal_id=principal_id,
        row_author_id=str(metadata.get("created_by") or "") or None,
        project_id=project_id,
        accessible_projects=accessible_projects,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
        private_scope_granted=private_scope_granted_for(
            allowed_memory_scope_keys, principal_id=principal_id
        ),
        row_project_id=str(metadata.get("project_id") or project_id or "") or None,
    )


async def materialize_synthesis_section_packs(
    run: SynthesisRun,
    *,
    organization_id: str,
    principal_id: str | None,
    allowed_memory_scope_keys: set[str] | None,
    accessible_projects: set[str] | None = None,
    context_fn: SynthesisContextFn = default_context_pack,
    source_loader: SynthesisSourceLoader | None = None,
) -> SynthesisRun:
    """Populate section packs with policy-filtered context-pack sources.

    A required source is reported missing here and not by the plan: the plan
    picks candidates by ID alone, and only these packs hold what a section
    really has to cite.
    """

    from sibyl_core.tools.context import (
        context_item_freshness,
        context_item_lifecycle_flags,
        context_item_lifecycle_state,
        context_item_project_id,
        context_item_source_id,
    )

    authority = SourceReadAuthority(
        principal_id=principal_id or "",
        projects=frozenset(accessible_projects or ()),
        scope_keys=None
        if allowed_memory_scope_keys is None
        else frozenset(allowed_memory_scope_keys),
    )
    requested_artifacts = _requested_artifact_identities(run.request)
    materialized_packs: list[SynthesisSourcePack] = []
    outline_sections: list[SynthesisOutlineSection] = []
    materialization_gaps: list[SynthesisGap] = []
    for section in run.outline.sections:
        pack = await context_fn(
            goal=section.source_query,
            intent=ContextIntent.RESEARCH,
            layer=ContextLayer.RECALL,
            domain=run.request.domain,
            project=run.request.project,
            accessible_projects=accessible_projects,
            principal_id=principal_id,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
            organization_id=organization_id,
            limit=8,
            include_related=True,
            related_limit=3,
        )
        sources: list[SynthesisSourceReference] = []
        # Every ID a caller may know a kept source by.
        found_ids: set[str] = set()
        freshness: dict[str, str | None] = {}
        unresolved_claims: list[str] = []
        hidden_count = 0
        redaction_count = 0
        correction_count = 0
        correction_reasons: dict[str, int] = {}
        seen_source_ids: set[str] = set()
        for item in pack.items:
            source_id = context_item_source_id(item)
            item_ids = {item.id, source_id}
            lifecycle_state = context_item_lifecycle_state(item)
            lifecycle_flags = context_item_lifecycle_flags(item)
            metadata = dict(item.metadata)
            project_id = context_item_project_id(item)
            # The plan-stage filter runs over sources this stage then replaces
            # wholesale, so without the same rule here a remembered handbook
            # comes back through the context pack and becomes a source of its
            # own successor. Counted as hidden: from the artifact's side it is
            # a candidate the pack refused to render. Sources the caller named
            # are exempt on both stages, because synthesizing FROM a chosen
            # prior artifact is a deliberate request rather than recursion.
            requested = _is_requested_artifact(
                metadata,
                source_id=source_id,
                item_id=item.id,
                requested=requested_artifacts,
            )
            if not requested and _is_self_feeding_metadata(metadata):
                hidden_count += 1
                continue
            if _context_item_is_hidden(
                lifecycle_state,
                lifecycle_flags,
            ) or not _context_item_allowed_for_render(
                metadata=metadata,
                project_id=project_id,
                principal_id=principal_id,
                accessible_projects=accessible_projects,
                allowed_memory_scope_keys=allowed_memory_scope_keys,
            ):
                hidden_count += 1
                continue
            if correction_reason := _context_item_correction_reason(metadata, lifecycle_state):
                correction_count += 1
                correction_reasons[correction_reason] = (
                    correction_reasons.get(correction_reason, 0) + 1
                )
                continue
            redacted = _context_item_is_redacted(
                metadata,
                lifecycle_state,
                lifecycle_flags,
            )
            if redacted:
                redaction_count += 1
            kind = SourceKind.RAW_CAPTURE if item.type == "raw_memory" else SourceKind.GRAPH_ENTITY
            canonical_id = (
                item.id.removeprefix("raw_memory:") if kind is SourceKind.RAW_CAPTURE else item.id
            )
            identity = SourceIdentity(organization_id, kind, canonical_id)
            if source_loader is not None:
                source_id = f"{kind.value}:{canonical_id}"
            if source_id in seen_source_ids:
                continue
            seen_source_ids.add(source_id)
            item_freshness = context_item_freshness(item)
            freshness[source_id] = item_freshness
            unresolved_claims.extend(_metadata_unresolved_claims(metadata))
            source_metadata = {
                "facet": item.facet.value,
                "freshness": item_freshness,
                "project_id": project_id,
                "reason": item.reason,
            }
            if not redacted:
                source_metadata = {
                    **public_memory_metadata(metadata),
                    **source_metadata,
                }
            observation = None
            source_name = item.name
            source_content = item.content
            if source_loader is not None and not redacted:
                try:
                    snapshot = await source_loader(
                        identity, authority, organization_id=organization_id
                    )
                except SourceUnavailableError:
                    hidden_count += 1
                    continue
                observation = snapshot.observation
                if observation.source != identity or not observation.durable:
                    raise SourceUnavailableError()
                if isinstance(snapshot, RawSourceSnapshot):
                    from sibyl_core.services.memory_derivations import raw_derivation_current

                    if not await raw_derivation_current(
                        snapshot.memory, authority, ancestors=frozenset({identity})
                    ):
                        hidden_count += 1
                        continue
                    source_name = snapshot.memory.title or "Untitled raw memory"
                    source_content = snapshot.memory.raw_content
                elif isinstance(snapshot, GraphSourceSnapshot):
                    from sibyl_core.services.graph_derivations import graph_derivation_current

                    if not await graph_derivation_current(
                        snapshot.entity, ancestors=frozenset({identity})
                    ):
                        hidden_count += 1
                        continue
                    source_name = snapshot.entity.name
                    source_content = snapshot.entity.content or snapshot.entity.description
            sources.append(
                SynthesisSourceReference(
                    id=source_id,
                    type=item.type,
                    name=source_name,
                    content_preview="" if redacted else _compact_text(source_content),
                    observation=observation,
                    score=item.score,
                    source=item.source,
                    origin="context_pack",
                    metadata=source_metadata,
                )
            )
            found_ids |= item_ids | {canonical_id, source_id}

        missing_required = [
            required_id
            for required_id in section.required_source_ids
            if required_id not in found_ids
        ]
        if missing_required:
            materialization_gaps.append(
                SynthesisGap(
                    section_id=section.section_id,
                    title=section.title,
                    reason="required_source_ids_not_found",
                    query=section.source_query,
                    missing_source_ids=missing_required,
                )
            )
        if not sources:
            materialization_gaps.append(
                SynthesisGap(
                    section_id=section.section_id,
                    title=section.title,
                    reason="no_materialized_sources",
                    query=section.source_query,
                )
            )
        source_ids = [source.id for source in sources]
        section_gaps = [
            *section.gaps,
            *[gap for gap in materialization_gaps if gap.section_id == section.section_id],
        ]
        outline_sections.append(replace(section, source_ids=source_ids, gaps=section_gaps))
        materialized_packs.append(
            SynthesisSourcePack(
                section_id=section.section_id,
                title=section.title,
                query=section.source_query,
                source_ids=source_ids,
                sources=sources,
                hidden_count=hidden_count,
                redaction_count=redaction_count,
                correction_count=correction_count,
                correction_reasons=correction_reasons,
                freshness=freshness,
                unresolved_claims=list(dict.fromkeys(unresolved_claims)),
            )
        )

    gaps = [*run.verification.gaps, *materialization_gaps]
    verification = SynthesisVerification(
        status=(SynthesisVerificationStatus.GAPS if gaps else run.verification.status),
        source_count=len(
            {source_id for pack in materialized_packs for source_id in pack.source_ids}
        ),
        gap_count=len(gaps),
        gaps=gaps,
    )
    return replace(
        run,
        outline=replace(run.outline, sections=outline_sections),
        source_packs=materialized_packs,
        source_authority=authority if source_loader is not None else None,
        verification=verification,
    )


def _source_citation(source_id: str) -> str:
    return f"[{source_id}]"


def _verification_gap(
    *,
    pack: SynthesisSourcePack,
    reason: str,
    query: str,
) -> SynthesisGap:
    return SynthesisGap(
        section_id=pack.section_id,
        title=pack.title,
        reason=reason,
        query=query,
    )


def _dedupe_gaps(gaps: Iterable[SynthesisGap]) -> list[SynthesisGap]:
    seen: set[tuple[str, str, str]] = set()
    deduped: list[SynthesisGap] = []
    for gap in gaps:
        key = (gap.section_id, gap.reason, gap.query)
        if key in seen:
            continue
        seen.add(key)
        deduped.append(gap)
    return deduped


def verify_synthesis_run(run: SynthesisRun) -> SynthesisVerification:
    sourceful_sections = {pack.section_id for pack in run.source_packs if pack.source_ids}
    gaps: list[SynthesisGap] = [
        gap
        for gap in run.verification.gaps
        if not (gap.section_id in sourceful_sections and gap.reason in SOURCE_ABSENCE_GAP_REASONS)
    ]
    for pack in run.source_packs:
        if not pack.source_ids:
            gaps.append(
                _verification_gap(
                    pack=pack,
                    reason="no_citable_sources",
                    query=pack.query,
                )
            )
            continue
        missing_freshness = [
            source_id for source_id in pack.source_ids if not pack.freshness.get(source_id)
        ]
        if missing_freshness:
            gaps.append(
                _verification_gap(
                    pack=pack,
                    reason="missing_freshness_metadata",
                    query=", ".join(missing_freshness),
                )
            )
        for claim in pack.unresolved_claims:
            gaps.append(
                _verification_gap(
                    pack=pack,
                    reason="unresolved_claim",
                    query=claim,
                )
            )

    source_ids = {source_id for pack in run.source_packs for source_id in pack.source_ids}
    deduped_gaps = _dedupe_gaps(gaps)
    return SynthesisVerification(
        status=(
            SynthesisVerificationStatus.GAPS if deduped_gaps else SynthesisVerificationStatus.PASS
        ),
        source_count=len(source_ids),
        gap_count=len(deduped_gaps),
        gaps=deduped_gaps,
    )


def apply_synthesis_verification(run: SynthesisRun) -> SynthesisRun:
    verification = verify_synthesis_run(run)
    return replace(
        run,
        status=(
            SynthesisRunStatus.VERIFIED
            if verification.status is SynthesisVerificationStatus.PASS
            else run.status
        ),
        verification=verification,
    )


def _source_to_json(source: SynthesisSourceReference, pack: SynthesisSourcePack) -> dict[str, Any]:
    return {
        "id": source.id,
        "type": source.type,
        "name": source.name,
        "content_preview": source.content_preview,
        "score": source.score,
        "source": source.source,
        "origin": source.origin,
        "relation": source.relation,
        "freshness": pack.freshness.get(source.id),
        "metadata": dict(source.metadata),
    }


def _section_to_json(pack: SynthesisSourcePack) -> dict[str, Any]:
    return {
        "section_id": pack.section_id,
        "title": pack.title,
        "query": pack.query,
        "source_ids": list(pack.source_ids),
        "sources": [_source_to_json(source, pack) for source in pack.sources],
        "hidden_count": pack.hidden_count,
        "redaction_count": pack.redaction_count,
        "correction_count": pack.correction_count,
        "correction_reasons": dict(pack.correction_reasons),
        "freshness": dict(pack.freshness),
        "unresolved_claims": list(pack.unresolved_claims),
    }


def _artifact_json_payload(
    run: SynthesisRun,
    verification: SynthesisVerification,
) -> dict[str, Any]:
    return {
        "run_id": run.run_id,
        "title": run.outline.title,
        "output_type": run.outline.output_type.value,
        "audience": run.outline.audience,
        "sections": [_section_to_json(pack) for pack in run.source_packs],
        "verification": asdict(verification),
    }


def _source_markdown(source: SynthesisSourceReference) -> str:
    citation = _source_citation(source.id)
    if not source.content_preview:
        return f"- {source.name} {citation}"
    return f"- {source.name}: {source.content_preview} {citation}"


def _section_markdown(pack: SynthesisSourcePack) -> list[str]:
    lines = [f"## {pack.title}", ""]
    if pack.sources:
        lines.extend(_source_markdown(source) for source in pack.sources)
    else:
        lines.append("_No citable sources were available for this section._")
    lines.append("")
    if pack.source_ids:
        cited_sources = ", ".join(f"`{source_id}`" for source_id in pack.source_ids)
        lines.append(f"Sources: {cited_sources}")
    if pack.hidden_count:
        lines.append(f"Hidden context omitted: {pack.hidden_count}")
    if pack.redaction_count:
        lines.append(f"Redacted source previews: {pack.redaction_count}")
    if pack.correction_count:
        correction_reasons = ", ".join(
            f"`{reason}`={count}" for reason, count in sorted(pack.correction_reasons.items())
        )
        lines.append(
            f"Corrected sources omitted: {pack.correction_count}"
            + (f" ({correction_reasons})" if correction_reasons else "")
        )
    if pack.freshness:
        freshness = ", ".join(
            f"`{source_id}`={value or 'unknown'}"
            for source_id, value in sorted(pack.freshness.items())
        )
        lines.append(f"Freshness: {freshness}")
    if pack.unresolved_claims:
        lines.append("Unresolved claims:")
        lines.extend(f"- {claim}" for claim in pack.unresolved_claims)
    return lines


def render_synthesis_markdown(
    run: SynthesisRun,
    verification: SynthesisVerification | None = None,
) -> str:
    current_verification = verification or verify_synthesis_run(run)
    lines = [
        f"# {run.outline.title}",
        "",
        f"Run: `{run.run_id}`",
        f"Output type: `{run.outline.output_type.value}`",
    ]
    if run.outline.audience:
        lines.append(f"Audience: {run.outline.audience}")
    lines.extend(
        [
            f"Verification: `{current_verification.status.value}`",
            "",
        ]
    )
    for pack in run.source_packs:
        lines.extend(_section_markdown(pack))
        lines.append("")
    if current_verification.gaps:
        lines.extend(["## Verification Gaps", ""])
        for gap in current_verification.gaps:
            lines.append(f"- {gap.title}: {gap.reason} ({gap.query})")
    return "\n".join(lines).rstrip() + "\n"


def draft_synthesis_artifact(
    run: SynthesisRun,
    *,
    output_format: SynthesisArtifactFormat = SynthesisArtifactFormat.MARKDOWN,
) -> SynthesisArtifact:
    verification = verify_synthesis_run(run)
    markdown = render_synthesis_markdown(run, verification)
    json_payload = _artifact_json_payload(run, verification)
    generated_text_hash = hashlib.sha256(markdown.encode()).hexdigest()
    source_ids = list(
        dict.fromkeys(source_id for pack in run.source_packs for source_id in pack.source_ids)
    )
    section_source_ids = {pack.section_id: list(pack.source_ids) for pack in run.source_packs}
    artifact_id = f"artifact:{run.run_id.split(':', 1)[-1]}:{generated_text_hash[:12]}"
    return SynthesisArtifact(
        artifact_id=artifact_id,
        format=output_format,
        title=run.outline.title,
        markdown=markdown,
        json_payload=json_payload,
        source_ids=source_ids,
        section_source_ids=section_source_ids,
        generated_text_hash=generated_text_hash,
        verification=verification,
    )


async def remember_synthesis_artifact(
    artifact: SynthesisArtifact,
    run: SynthesisRun,
    *,
    organization_id: str,
    principal_id: str,
    memory_scope: str = "private",
    scope_key: str | None = None,
    tags: list[str] | None = None,
    remember_fn: SynthesisRememberFn = default_remember_artifact,
) -> SynthesisArtifact:
    if not principal_id:
        raise ValueError("principal_id is required")
    from sibyl_core.services.memory_derivations import validate_observations

    authority = run.source_authority
    sources = [source for pack in run.source_packs for source in pack.sources]
    if (
        authority is None
        or authority.principal_id != principal_id
        or not sources
        or any(source.observation is None for source in sources)
    ):
        raise SourceUnavailableError()
    observations = [source.observation for source in sources if source.observation is not None]
    if not await validate_observations(observations, authority, organization_id=organization_id):
        raise SourceUnavailableError()
    content = (
        artifact.markdown
        if artifact.format is SynthesisArtifactFormat.MARKDOWN
        else json.dumps(artifact.json_payload, indent=2, sort_keys=True)
    )
    source_id = remembered_artifact_source_id(artifact.artifact_id)
    # The document is read back once it is stored. The caller was allowed to write
    # in its scope, which can be another one than those that the run read.
    own_scope = {scope_key} if scope_key else set()
    memory = await remember_fn(
        organization_id=organization_id,
        principal_id=principal_id,
        source_id=source_id,
        raw_content=content,
        title=artifact.title,
        memory_scope=memory_scope,
        scope_key=scope_key,
        tags=list(dict.fromkeys(["synthesis", run.request.output_type.value, *(tags or [])])),
        metadata={
            "capture_mode": "synthesis",
            "capture_surface": "synthesis_artifact",
            "remember_kind": "artifact",
            "synthesis_run_id": run.run_id,
            "synthesis_artifact_id": artifact.artifact_id,
            "generated_text_hash": artifact.generated_text_hash,
            "output_type": run.request.output_type.value,
            "audience": run.request.audience,
            "source_ids": list(artifact.source_ids),
            "section_source_ids": dict(artifact.section_source_ids),
            "verification": asdict(artifact.verification),
            "unresolved_claims": [
                claim for pack in run.source_packs for claim in pack.unresolved_claims
            ],
        },
        provenance={
            "synthesis_run_id": run.run_id,
            "source_ids": list(artifact.source_ids),
            "section_source_ids": dict(artifact.section_source_ids),
        },
        capture_surface="synthesis_artifact",
        entity_type="artifact",
        source_observations=observations,
        accessible_projects=authority.projects
        | (own_scope if memory_scope == "project" else set()),
        accessible_teams=authority.teams | (own_scope if memory_scope == "team" else set()),
        accessible_delegations=authority.delegations,
        allowed_memory_scope_keys=authority.scope_keys,
    )
    return replace(
        artifact,
        remembered_memory_id=str(getattr(memory, "id", "")) or None,
        remembered_source_id=str(getattr(memory, "source_id", "")) or None,
    )


async def plan_synthesis(
    request: SynthesisRequest,
    *,
    organization_id: str,
    principal_id: str | None,
    allowed_memory_scope_keys: set[str] | None,
    accessible_projects: set[str] | None = None,
    search_fn: SynthesisSearchFn = default_search,
    related_fn: SynthesisRelatedFn = default_related_sources,
) -> SynthesisRun:
    goal = " ".join(request.goal.strip().split())
    if not goal:
        raise ValidationError("goal is required")
    if not organization_id:
        raise ValueError("organization_id is required")

    request = SynthesisRequest(
        goal=goal,
        output_type=request.output_type,
        audience=request.audience,
        depth=request.depth,
        seed_query=request.seed_query,
        project=request.project,
        domain=request.domain,
        entity_ids=list(dict.fromkeys(request.entity_ids)),
        decision_ids=list(dict.fromkeys(request.decision_ids)),
        task_ids=list(dict.fromkeys(request.task_ids)),
        artifact_ids=list(dict.fromkeys(request.artifact_ids)),
        required_sections=request.required_sections,
        constraints=list(request.constraints),
        max_sections=request.max_sections,
        include_neighborhoods=request.include_neighborhoods,
    )
    base_query = _query_for(request)
    explicit_sources = [
        *[_explicit_source(source_id, "entity", "entity") for source_id in request.entity_ids],
        *[
            _explicit_source(source_id, "decision", "decision")
            for source_id in request.decision_ids
        ],
        *[_explicit_source(source_id, "task", "task") for source_id in request.task_ids],
        *[
            _explicit_source(source_id, "artifact", "artifact")
            for source_id in request.artifact_ids
        ],
    ]
    explicit_sources = _dedupe_sources(explicit_sources)[:MAX_EXPLICIT_NEIGHBORHOOD_IDS]
    searched_sources = _without_self_feeding_sources(
        await _search_sources(
            query=base_query,
            organization_id=organization_id,
            principal_id=principal_id,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
            project=request.project,
            domain=request.domain,
            accessible_projects=accessible_projects,
            search_fn=search_fn,
        )
    )
    neighborhood_sources = _without_self_feeding_sources(
        await _neighborhood_sources(
            entity_ids=[source.id for source in explicit_sources],
            organization_id=organization_id,
            principal_id=principal_id,
            allowed_memory_scope_keys=allowed_memory_scope_keys,
            accessible_projects=accessible_projects,
            related_fn=related_fn,
        )
        if request.include_neighborhoods and explicit_sources
        else []
    )
    sources = _dedupe_sources([*explicit_sources, *searched_sources, *neighborhood_sources])

    section_inputs = _section_requests(request)
    generated_outline = not request.required_sections
    outline_sections: list[SynthesisOutlineSection] = []
    source_packs: list[SynthesisSourcePack] = []
    gaps: list[SynthesisGap] = []
    for index, section in enumerate(section_inputs, start=1):
        section_id = f"section:{index:02d}-{_slug(section.title, fallback='section')}"
        selected_sources = _select_section_sources(
            section=section,
            sources=sources,
            base_query=base_query,
            fallback_when_generated=generated_outline,
        )
        section_gaps: list[SynthesisGap] = []
        if not selected_sources:
            section_gaps.append(
                _gap_for_section(section_id=section_id, section=section, base_query=base_query)
            )
        gaps.extend(section_gaps)
        source_ids = [source.id for source in selected_sources]
        source_query = " ".join([section.title, section.prompt or "", base_query]).strip()
        outline_sections.append(
            SynthesisOutlineSection(
                section_id=section_id,
                title=section.title,
                prompt=section.prompt or f"Draft {section.title} from cited sources.",
                source_query=source_query,
                source_ids=source_ids,
                gaps=section_gaps,
                required_source_ids=list(section.required_source_ids),
            )
        )
        source_packs.append(
            SynthesisSourcePack(
                section_id=section_id,
                title=section.title,
                query=source_query,
                source_ids=source_ids,
                sources=selected_sources,
            )
        )

    outline = SynthesisOutline(
        title=goal,
        output_type=request.output_type,
        audience=request.audience,
        sections=outline_sections,
    )
    verification = SynthesisVerification(
        status=(SynthesisVerificationStatus.GAPS if gaps else SynthesisVerificationStatus.PENDING),
        source_count=len({source.id for source in sources}),
        gap_count=len(gaps),
        gaps=gaps,
    )
    return SynthesisRun(
        run_id=_run_id(request),
        status=SynthesisRunStatus.PLANNED,
        request=request,
        outline=outline,
        source_packs=source_packs,
        verification=verification,
    )


def synthesis_run_to_dict(run: SynthesisRun) -> dict[str, Any]:
    payload = asdict(run)
    payload.pop("source_authority", None)
    for pack in payload["source_packs"]:
        for source in pack["sources"]:
            source.pop("observation", None)
    return payload


def synthesis_artifact_to_dict(artifact: SynthesisArtifact) -> dict[str, Any]:
    return asdict(artifact)


def synthesis_verification_to_dict(verification: SynthesisVerification) -> dict[str, Any]:
    return asdict(verification)


__all__ = [
    "SynthesisContextFn",
    "SynthesisRelatedFn",
    "SynthesisRememberFn",
    "SynthesisSearchFn",
    "apply_synthesis_verification",
    "default_context_pack",
    "default_related_sources",
    "default_remember_artifact",
    "default_search",
    "draft_synthesis_artifact",
    "materialize_synthesis_section_packs",
    "plan_synthesis",
    "remember_synthesis_artifact",
    "render_synthesis_markdown",
    "synthesis_artifact_to_dict",
    "synthesis_run_to_dict",
    "synthesis_verification_to_dict",
    "verify_synthesis_run",
]
