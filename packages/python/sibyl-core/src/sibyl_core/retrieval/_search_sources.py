"""Native lexical and vector retrieval lanes."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, cast

import structlog

from sibyl_core.auth.memory_policy import METADATA_COPY_KEY, memory_scope_policy_key
from sibyl_core.backends.surreal.fulltext import (
    build_fulltext_terms,
    build_match_disjunction,
)
from sibyl_core.backends.surreal.in_clumps import IN_CLUMP, clumped
from sibyl_core.backends.surreal.knn import knn_overfetch_pool, knn_search_effort
from sibyl_core.config import core_config
from sibyl_core.embeddings.provenance import provider_error_fields, vector_space_predicate
from sibyl_core.embeddings.providers import EmbeddingMetadata, EmbeddingProvider
from sibyl_core.memory_pipeline.retrieval import CandidateSourceFailure, CandidateSourceResult
from sibyl_core.models.context import ContextFacet
from sibyl_core.models.entities import EntityType
from sibyl_core.retrieval._search_candidates import (
    DRAWN_NAME_CATEGORY,
    _candidate_from_edge_record,
    _candidate_from_episode_record,
    _candidate_from_node_record,
    _candidate_from_raw_memory,
    _content_for_record,
    _record_score,
    is_drawn_name,
)
from sibyl_core.retrieval._search_database import _execute_query_records
from sibyl_core.retrieval._search_plan import (
    RetrievalPlan,
    RetrievalSignal,
    SearchFilter,
)
from sibyl_core.retrieval.candidates import (
    CandidateKind,
    RetrievalCandidate,
    VectorCandidateFetch,
)
from sibyl_core.services.memory_source_validation import SourceReadAuthority
from sibyl_core.services.surreal_content import (
    MemoryScope,
    RawMemory,
    RawMemoryRecallResult,
    raw_memory_recallable,
)

type RawMemoryRecallFn = Callable[..., Awaitable[list[RawMemory] | RawMemoryRecallResult]]

EDGE_FULLTEXT_MATCH_HEADROOM = 8
EDGE_FULLTEXT_MIN_MATCH_LIMIT = 32
NODE_FULLTEXT_FIELDS = ("name", "summary", "description", "content")
# The columns the node lanes project: exactly what the candidate builder and
# the gates read, never the vector, and never the body. SELECT * shipped a
# 1024-float vector and the full content for every lane row, decoded on the
# event loop, when fusion needs neither: the body is fetched once for the rows
# that survive the cut (`_hydrate_candidate_bodies`).
NODE_CANDIDATE_FIELDS = (
    "uuid",
    "name",
    "entity_type",
    "labels",
    "attributes",
    "group_id",
    "project_id",
    # The scope gate reads this when the attribute bag lost its stamp.
    "memory_scope",
    "created_at",
    "revision",
    "summary",
    "description",
    "status",
    "priority",
    "complexity",
    "feature",
    "tags",
    "retrieval_keys",
    "retrieval_keys_normalized",
    "epic_id",
    "task_id",
    "created_by",
    "modified_by",
    "last_recalled_at",
    "last_used_at",
    "retrieval_count",
    "citation_count",
    "misled_count",
)
NODE_LANE_PROJECTION = ", ".join(NODE_CANDIDATE_FIELDS)
NODE_LANE_OMIT = "OMIT attributes.content"
NODE_BODY_PROJECTION = (
    "uuid, content, description, summary, "
    "attributes.content AS attribute_content, attributes.description AS attribute_description"
)
_DEFERRED_BODY_SIGNALS = frozenset(
    {
        RetrievalSignal.NODE_FULLTEXT.value,
        RetrievalSignal.EXACT_KEY.value,
        RetrievalSignal.NODE_VECTOR.value,
    }
)
_RAW_MEMORY_CONTEXT_TYPES = {"raw_memory", "session", "episode", "note"}
log = structlog.get_logger()


# Vector lanes score only rows embedded in the query's vector space. The
# predicate sits inside the HNSW bracket: applied after the read, rows from an
# older model nearer the query would fill the candidate pool mid-sweep and
# leave the lane empty. Once a plane is swept it matches every row, so the
# walk costs what the scope filter alone does.
def _stamp_in_query_space(*, admit_unstamped: bool = False) -> str:
    return vector_space_predicate(
        "attributes.embedding_metadata", "embedding_metadata", admit_unstamped=admit_unstamped
    )


@dataclass(frozen=True, slots=True)
class RawCandidateFetch:
    candidates: list[RetrievalCandidate]
    failures: tuple[CandidateSourceFailure, ...] = ()
    metadata: dict[str, object] = field(default_factory=dict)


def _candidate_list_or_empty(result: object) -> list[RetrievalCandidate]:
    if isinstance(result, BaseException) or not isinstance(result, list):
        return []
    return cast("list[RetrievalCandidate]", result)


def _candidate_source_result(
    source: str,
    result: object,
) -> CandidateSourceResult[RetrievalCandidate]:
    if isinstance(result, BaseException):
        log.warning(
            "retrieval_candidate_source_failed",
            source=source,
            error_type=type(result).__name__,
        )
        return CandidateSourceResult.failed(source, type(result).__name__)
    if not isinstance(result, list):
        log.warning(
            "retrieval_candidate_source_invalid",
            source=source,
            result_type=type(result).__name__,
        )
        return CandidateSourceResult.failed(source, f"invalid:{type(result).__name__}")
    return CandidateSourceResult.success(source, cast("list[RetrievalCandidate]", result))


def _candidate_source_metadata(
    sources: Sequence[CandidateSourceResult[RetrievalCandidate]],
    *,
    extra_failures: Sequence[CandidateSourceFailure] = (),
) -> dict[str, object]:
    failures = [source.failure for source in sources if source.failure is not None]
    failures.extend(extra_failures)
    metadata: dict[str, object] = {
        "candidate_source_degraded": bool(failures),
        "candidate_source_failure_count": len(failures),
    }
    if failures:
        metadata["candidate_source_failures"] = [failure.as_metadata() for failure in failures]
    return metadata


async def _empty_candidate_source() -> list[RetrievalCandidate]:
    return []


async def _recall_raw_candidates(
    *,
    plan: RetrievalPlan,
    facet: ContextFacet | None,
    requested_types: set[str],
    limit: int,
    recall_fn: RawMemoryRecallFn,
) -> RawCandidateFetch:
    if facet is not None and facet is not ContextFacet.RECENT_MEMORY:
        return RawCandidateFetch([])
    if requested_types and requested_types.isdisjoint(_RAW_MEMORY_CONTEXT_TYPES):
        return RawCandidateFetch([])

    candidates: list[RetrievalCandidate] = []
    failures: list[CandidateSourceFailure] = []
    seen_ids: set[str] = set()
    raw_recall_scopes = {
        MemoryScope.PRIVATE,
        MemoryScope.PROJECT,
        MemoryScope.TEAM,
        MemoryScope.DELEGATED,
    }
    raw_scopes = [scope for scope in plan.scopes if scope.memory_scope in raw_recall_scopes]
    recalled_by_scope = await asyncio.gather(
        *(
            recall_fn(
                organization_id=plan.organization_id,
                principal_id=scope.principal_id,
                query=plan.query,
                source_authority=SourceReadAuthority(
                    principal_id=scope.principal_id,
                    projects=frozenset(plan.accessible_projects or ()),
                    teams=frozenset(
                        item.scope_key
                        for item in plan.scopes
                        if item.memory_scope is MemoryScope.TEAM and item.scope_key
                    ),
                    delegations=frozenset(
                        item.scope_key
                        for item in plan.scopes
                        if item.memory_scope is MemoryScope.DELEGATED and item.scope_key
                    ),
                    scope_keys=frozenset(
                        memory_scope_policy_key(
                            item.memory_scope,
                            item.principal_id
                            if item.memory_scope is MemoryScope.PRIVATE
                            else item.scope_key,
                        )
                        for item in plan.scopes
                    ),
                ),
                memory_scope=scope.memory_scope.value,
                scope_key=scope.scope_key,
                agent_id=scope.agent_id,
                project_id=scope.project_id,
                limit=limit,
            )
            for scope in raw_scopes
        ),
        return_exceptions=True,
    )
    for scope, recalled in zip(raw_scopes, recalled_by_scope, strict=True):
        if isinstance(recalled, asyncio.CancelledError):
            raise recalled
        if isinstance(recalled, BaseException):
            log.warning(
                "raw_recall_scope_failed",
                error_type=type(recalled).__name__,
                memory_scope=scope.memory_scope.value,
                project_id=scope.project_id,
                scope_key=scope.scope_key,
            )
            failures.append(CandidateSourceFailure("raw_scope_recall", type(recalled).__name__))
            continue
        if isinstance(recalled, RawMemoryRecallResult):
            memories = list(recalled.memories)
            failures.extend(recalled.failures)
        else:
            memories = recalled
        for memory in memories:
            if not raw_memory_recallable(memory):
                continue
            if memory.id in seen_ids:
                continue
            seen_ids.add(memory.id)
            candidates.append(_candidate_from_raw_memory(memory, scope))
    raw_metadata: dict[str, object] = {
        "raw_recall_degraded": bool(failures),
        "raw_recall_failure_count": len(failures),
    }
    if failures:
        raw_metadata["raw_recall_failures"] = [failure.as_metadata() for failure in failures]
    return RawCandidateFetch(
        sorted(candidates, key=lambda candidate: candidate.score, reverse=True),
        failures=tuple(failures),
        metadata=raw_metadata,
    )


async def _filled_past_copies(
    found: list[RetrievalCandidate],
    *,
    limit: int,
    read_others: Callable[[], Awaitable[list[RetrievalCandidate]]],
) -> list[RetrievalCandidate]:
    """A node lane's rows, and one more for each copy of a name among them.

    Every project has a row of its own for a name that its notes mention. Over
    many projects a lane can hold one such name many times and little else, and
    a pack that shows each name once comes back short, without the memories that
    matched as well. The copies stay, for each has readers of its own. A lane
    without any, such as one over a single project, reads nothing more.
    """
    names = [found_row.name.casefold() for found_row in found if is_drawn_name(found_row.metadata)]
    copies = len(names) - len(set(names))
    if not copies or len(found) < limit:
        return found
    known = {found_row.id for found_row in found}
    others = [other for other in await read_others() if other.id not in known]
    return [*found, *others[:copies]]


async def _node_fulltext_candidates(
    *,
    client: Any,
    plan: RetrievalPlan,
    search_filter: SearchFilter,
    limit: int,
) -> list[RetrievalCandidate]:
    terms = build_fulltext_terms(plan.query)
    if not terms:
        return []
    result_limit = int(limit)
    if result_limit <= 0:
        return []
    filter_clauses, filter_params = _node_filter_clause(search_filter)
    field_rows = await asyncio.gather(
        *(
            _node_fulltext_field_rows(
                client=client,
                field=field,
                terms=terms,
                organization_id=plan.organization_id,
                filter_clauses=filter_clauses,
                filter_params=filter_params,
                limit=result_limit,
            )
            for field in NODE_FULLTEXT_FIELDS
        )
    )
    best_by_uuid: dict[str, RetrievalCandidate] = {}
    for rows in field_rows:
        for row in rows:
            candidate = _candidate_from_node_record(
                row,
                signal=RetrievalSignal.NODE_FULLTEXT,
                score=_record_score(row),
            )
            current = best_by_uuid.get(candidate.id)
            if current is None or candidate.score > current.score:
                best_by_uuid[candidate.id] = candidate
    found = sorted(
        best_by_uuid.values(),
        key=_node_fulltext_candidate_sort_key,
        reverse=True,
    )[:result_limit]
    return await _filled_past_copies(
        found,
        limit=result_limit,
        read_others=lambda: _node_fulltext_candidates(
            client=client,
            plan=plan,
            search_filter=replace(search_filter, drawn_names=False),
            limit=limit,
        ),
    )


async def _node_fulltext_field_rows(
    *,
    client: Any,
    field: str,
    terms: list[str],
    organization_id: str,
    filter_clauses: list[str],
    filter_params: Mapping[str, Any],
    limit: int,
) -> list[dict[str, Any]]:
    match = build_match_disjunction([field], terms)
    assert match is not None
    return await _execute_query_records(
        client,
        f"""
        SELECT {NODE_LANE_PROJECTION},
               {match.score_expr} AS score
        {NODE_LANE_OMIT}
        FROM entity
        WHERE """
        + _where_clause(["group_id = $group_id", *filter_clauses])
        + f"""
          AND {match.where_clause}
        ORDER BY score DESC, created_at DESC, uuid DESC
        LIMIT $limit;
        """,
        group_id=organization_id,
        limit=limit,
        **match.params,
        **filter_params,
    )


def _node_fulltext_candidate_sort_key(
    candidate: RetrievalCandidate,
) -> tuple[float, float, str]:
    created_at = (
        candidate.created_at.timestamp() if candidate.created_at is not None else float("-inf")
    )
    return candidate.score, created_at, candidate.id


async def _exact_key_candidates(
    *,
    client: Any,
    plan: RetrievalPlan,
    search_filter: SearchFilter,
    limit: int,
    probe_tokens: Sequence[str],
) -> list[RetrievalCandidate]:
    """Rows whose writer declared one of the query's identifier-shaped tokens.

    This is the one lane that can find a memory whose text never contains the
    query: the key is an assertion layered onto the content, not extracted from
    it. Everything is exact, so the lane cannot return a weakly relevant row and
    the precision problem that keeps BM25 out of fusion does not arise here.

    Inert by construction when the query carries no identifier: no probe tokens
    means no read at all, and the fused pool is exactly what it was before.
    """

    if not probe_tokens:
        return []
    row_limit = max(int(limit), 1)
    filter_clauses, filter_params = _node_filter_clause(search_filter)
    # ANYINSIDE, not CONTAINSANY. SurrealDB 4.0.1 serves CONTAINSANY, CONTAINS
    # and INSIDE from the element index on `retrieval_keys_normalized.*` with
    # two extra branches, `= NONE` and `= NULL`, and the NONE branch fetches
    # every row that declares no key in full: 1.7 s on 17,700 entities of
    # which 21 had keys. ANYINSIDE is not mapped to the index, so it runs as
    # one table scan that tests the keys before a row is decoded (about 100 ms
    # on the same table) and returns the same rows. The scan grows with the
    # table, so an index read comes back once the planner drops the branch.
    # NOINDEX keeps it that scan: the planner otherwise pushes the outer
    # `entity_type IN` down here and unions one index range per type, which
    # decodes every row of those types before testing a key. On 19,533
    # entities and 21 types that took five times as long for the same rows.
    rows = await _execute_query_records(
        client,
        f"""
        SELECT * FROM (
            SELECT {NODE_LANE_PROJECTION}
            {NODE_LANE_OMIT}
            FROM entity WITH NOINDEX
            WHERE retrieval_keys_normalized ANYINSIDE $probe_keys
        )
        WHERE """
        + _where_clause(["group_id = $group_id", *filter_clauses])
        + """
        ORDER BY created_at DESC, uuid DESC
        LIMIT $limit;
        """,
        group_id=plan.organization_id,
        probe_keys=list(probe_tokens),
        # Read one lane's worth of rows per probe, not one in total. The database
        # truncates by recency, and overlap is only computed here, so a single
        # lane-sized read lets newer single-match rows crowd out the older row
        # that answers every identifier in the query. Probes are capped, so this
        # is the same bounded breadth a read per probe would have had.
        limit=row_limit * len(probe_tokens),
        **filter_params,
    )

    probes = set(probe_tokens)
    scored: list[tuple[int, str, list[str], Mapping[str, object]]] = []
    for row in rows:
        matched = _matched_retrieval_keys(row, probes)
        if not matched:
            continue
        scored.append((len(matched), str(row.get("uuid") or ""), matched, row))
    # A row answering more of the query's identifiers is the better answer, so
    # overlap orders the lane. Counted here rather than in SurrealQL to keep the
    # read to one index lookup and no array functions.
    scored.sort(key=lambda item: (-item[0], item[1]))
    candidates: list[RetrievalCandidate] = []
    # Truncated after the overlap sort, so the lane hands fusion its best rows
    # rather than its newest ones.
    for _count, _uuid, matched, row in scored[:row_limit]:
        candidate = _candidate_from_node_record(
            row,
            signal=RetrievalSignal.EXACT_KEY,
            score=len(matched) / len(probes),
        )
        candidate.metadata["matched_retrieval_keys"] = matched
        candidates.append(candidate)
    return candidates


def _matched_retrieval_keys(
    row: Mapping[str, object],
    probes: set[str],
) -> list[str]:
    stored = row.get("retrieval_keys_normalized")
    if not isinstance(stored, list | tuple):
        return []
    return [str(key) for key in stored if str(key) in probes]


async def _episode_fulltext_candidates(
    *,
    client: Any,
    plan: RetrievalPlan,
    search_filter: SearchFilter,
    limit: int,
) -> list[RetrievalCandidate]:
    if search_filter.project_ids:
        return []
    match = build_match_disjunction(["content"], build_fulltext_terms(plan.query))
    if match is None:
        return []
    rows = await _execute_query_records(
        client,
        f"""
        SELECT *, {match.score_expr} AS score
        FROM episode
        WHERE group_id = $group_id
          AND {match.where_clause}
        ORDER BY score DESC, created_at DESC, uuid DESC
        LIMIT $limit;
        """,
        group_id=plan.organization_id,
        limit=max(int(limit), 1),
        **match.params,
    )
    return [
        _candidate_from_episode_record(
            row,
            signal=RetrievalSignal.EPISODE_FULLTEXT,
            score=_record_score(row),
        )
        for row in rows
    ]


async def _edge_fulltext_candidates(
    *,
    client: Any,
    plan: RetrievalPlan,
    search_filter: SearchFilter,
    limit: int,
) -> list[RetrievalCandidate]:
    match = build_match_disjunction(["fact"], build_fulltext_terms(plan.query))
    if match is None:
        return []
    result_limit = max(int(limit), 1)
    match_limit = max(result_limit * EDGE_FULLTEXT_MATCH_HEADROOM, EDGE_FULLTEXT_MIN_MATCH_LIMIT)
    match_clauses, match_params = _edge_match_filter_clause(search_filter)
    match_rows = await _execute_query_records(
        client,
        f"""
        SELECT uuid, created_at, {match.score_expr} AS score
        FROM relates_to
        WHERE """
        + _where_clause(["group_id = $group_id", *match_clauses])
        + f"""
          AND {match.where_clause}
        ORDER BY score DESC, created_at DESC, uuid DESC
        LIMIT $match_limit;
        """,
        group_id=plan.organization_id,
        match_limit=match_limit,
        **match.params,
        **match_params,
    )
    match_scores: dict[str, float] = {}
    for row in match_rows:
        uuid = str(row.get("uuid") or "")
        if uuid:
            match_scores[uuid] = _record_score(row)
    match_uuids = list(match_scores)
    if search_filter.edge_uuids:
        allowed_edge_uuids = set(search_filter.edge_uuids)
        match_uuids = [uuid for uuid in match_uuids if uuid in allowed_edge_uuids]
    if not match_uuids:
        return []

    hydrate_filter = SearchFilter(
        node_labels=search_filter.node_labels,
        project_ids=search_filter.project_ids,
        edge_types=search_filter.edge_types,
    )
    filter_clauses, filter_params = _edge_filter_clause(hydrate_filter)
    # The match list runs past 32 uuids, where neither planner serves `IN`
    # from the index; clumps of 32, each its own client param, stay on
    # idx_relates_uuid. uuid is unique, so no clump returns more rows than
    # it names and the union needs no LIMIT.
    hydrate, match_clumps = clumped(
        _edge_select()
        + " WHERE "
        + _where_clause(["uuid IN $match_uuids", "group_id = $group_id", *filter_clauses]),
        "match_uuids",
        match_uuids,
    )
    rows = await _execute_query_records(
        client,
        f"RETURN {hydrate};",
        group_id=plan.organization_id,
        **match_clumps,
        **filter_params,
    )
    rows_by_uuid = {str(row["uuid"]): row for row in rows if row.get("uuid")}
    candidates = [
        _candidate_from_edge_record(
            rows_by_uuid[uuid],
            signal=RetrievalSignal.EDGE_FULLTEXT,
            score=match_scores[uuid],
        )
        for uuid in match_uuids
        if uuid in rows_by_uuid
    ]
    return candidates[:result_limit]


async def _vector_candidate_sources(
    *,
    client: Any,
    plan: RetrievalPlan,
    search_filter: SearchFilter,
    embedding_provider: EmbeddingProvider | None,
) -> list[list[RetrievalCandidate]]:
    result = await _vector_candidate_sources_detailed(
        client=client,
        plan=plan,
        search_filter=search_filter,
        embedding_provider=embedding_provider,
    )
    return [result.node_candidates, result.edge_candidates]


async def _vector_candidate_sources_detailed(
    *,
    client: Any,
    plan: RetrievalPlan,
    search_filter: SearchFilter,
    embedding_provider: EmbeddingProvider | None,
) -> VectorCandidateFetch:
    vector_requested = (
        RetrievalSignal.NODE_VECTOR in plan.signals or RetrievalSignal.EDGE_VECTOR in plan.signals
    )
    empty = VectorCandidateFetch(
        node_candidates=[],
        edge_candidates=[],
        requested=vector_requested,
        attempted=False,
    )
    if embedding_provider is None:
        return empty
    if not vector_requested:
        return empty
    from sibyl_core.backends.surreal.schema_embedding_states import (
        GRAPH_EMBEDDING_STATE_PLANE,
    )
    from sibyl_core.services.embedding_lane_readiness import vector_lane_readiness

    readiness = await vector_lane_readiness(
        plane=GRAPH_EMBEDDING_STATE_PLANE,
        organization_id=plan.organization_id,
        execute=client.execute_query,
        query_stamp=embedding_provider.metadata.to_dict(),
    )
    if not readiness.run:
        # Almost no stored vector is in the query's model yet; the lexical
        # lanes carry the query until the sweep has converted enough.
        return VectorCandidateFetch(
            node_candidates=[],
            edge_candidates=[],
            requested=True,
            attempted=False,
            reason=f"vector_lane_{readiness.reason}",
        )
    try:
        embeddings = await embedding_provider.embed_texts([plan.query], input_kind="query")
    except Exception as exc:
        log.warning(
            "vector_embedding_failed",
            organization_id=plan.organization_id,
            query_length=len(plan.query),
            **provider_error_fields(exc),
        )
        return VectorCandidateFetch(
            node_candidates=[],
            edge_candidates=[],
            requested=True,
            attempted=True,
            failures=(f"embedding:{type(exc).__name__}",),
            reason="embedding_failed",
        )
    try:
        query_embedding = _query_embedding_from_batch(
            embeddings,
            dimensions=embedding_provider.metadata.dimensions,
        )
    except ValueError as exc:
        log.warning(
            "vector_embedding_invalid",
            organization_id=plan.organization_id,
            error=str(exc),
        )
        return VectorCandidateFetch(
            node_candidates=[],
            edge_candidates=[],
            requested=True,
            attempted=True,
            failures=("embedding:invalid",),
            reason="invalid_embedding",
        )
    node_candidates: list[RetrievalCandidate] = []
    edge_candidates: list[RetrievalCandidate] = []
    tasks: list[Awaitable[list[RetrievalCandidate]]] = []
    task_signals: list[RetrievalSignal] = []
    if RetrievalSignal.NODE_VECTOR in plan.signals:
        tasks.append(
            _node_vector_candidates(
                client=client,
                plan=plan,
                search_filter=search_filter,
                query_embedding=query_embedding,
                embedding_metadata=embedding_provider.metadata,
                limit=plan.candidate_limits.node_vector,
                admit_unstamped=readiness.admit_unstamped,
            )
        )
        task_signals.append(RetrievalSignal.NODE_VECTOR)
    if RetrievalSignal.EDGE_VECTOR in plan.signals:
        tasks.append(
            _edge_vector_candidates(
                client=client,
                plan=plan,
                search_filter=search_filter,
                query_embedding=query_embedding,
                embedding_metadata=embedding_provider.metadata,
                limit=plan.candidate_limits.edge_vector,
                admit_unstamped=readiness.admit_unstamped,
            )
        )
        task_signals.append(RetrievalSignal.EDGE_VECTOR)
    gathered = await asyncio.gather(*tasks, return_exceptions=True)
    failures: list[str] = []
    for signal, result in zip(task_signals, gathered, strict=True):
        if isinstance(result, BaseException):
            failures.append(f"{signal.value}:{type(result).__name__}")
            log.warning(
                "vector_query_failed",
                organization_id=plan.organization_id,
                signal=signal.value,
                error_type=type(result).__name__,
            )
            continue
        if signal is RetrievalSignal.NODE_VECTOR:
            node_candidates = _candidate_list_or_empty(result)
        else:
            edge_candidates = _candidate_list_or_empty(result)
    return VectorCandidateFetch(
        node_candidates=node_candidates,
        edge_candidates=edge_candidates,
        requested=True,
        attempted=True,
        failures=tuple(failures),
    )


async def _node_vector_candidates(
    *,
    client: Any,
    plan: RetrievalPlan,
    search_filter: SearchFilter,
    query_embedding: Sequence[float],
    embedding_metadata: EmbeddingMetadata,
    limit: int,
    admit_unstamped: bool = False,
) -> list[RetrievalCandidate]:
    if limit <= 0:
        return []
    found = await _nearest_nodes(
        client=client,
        plan=plan,
        search_filter=search_filter,
        query_embedding=query_embedding,
        embedding_metadata=embedding_metadata,
        limit=limit,
        admit_unstamped=admit_unstamped,
    )
    return await _filled_past_copies(
        found,
        limit=limit,
        read_others=lambda: _nearest_nodes(
            client=client,
            plan=plan,
            search_filter=replace(search_filter, drawn_names=False),
            query_embedding=query_embedding,
            embedding_metadata=embedding_metadata,
            limit=limit,
            admit_unstamped=admit_unstamped,
        ),
    )


async def _nearest_nodes(
    *,
    client: Any,
    plan: RetrievalPlan,
    search_filter: SearchFilter,
    query_embedding: Sequence[float],
    embedding_metadata: EmbeddingMetadata,
    limit: int,
    admit_unstamped: bool,
) -> list[RetrievalCandidate]:
    filter_clauses, filter_params = _node_filter_clause(search_filter)
    candidate_limit = max(int(limit), 1)
    knn_effort = knn_search_effort(candidate_limit, core_config.graph_knn_ef)
    overfetch = search_filter.knn_type_overfetch
    if search_filter.node_types and overfetch > 0:
        # A selective predicate beside the HNSW bracket forces the walk 10-15x
        # deeper regardless of syntax, so the arm walks an untyped pool and
        # filters types outside the bracket. A full head is exactly the typed
        # KNN head; a shortfall falls back to the classic form below.
        pool = knn_overfetch_pool(candidate_limit, overfetch)
        pool_knn_effort = knn_search_effort(pool, core_config.graph_knn_ef)
        overfetch_clauses = [
            clause for clause in filter_clauses if clause != "entity_type IN $node_types"
        ]
        rows = await _execute_query_records(
            client,
            f"""
            SELECT *
            FROM (
                SELECT {NODE_LANE_PROJECTION},
                       (1 - vector::distance::knn()) AS score
                {NODE_LANE_OMIT}
                FROM entity WITH INDEX idx_entity_embedding
                WHERE """
            + _where_clause(
                [
                    "group_id = $group_id",
                    _stamp_in_query_space(admit_unstamped=admit_unstamped),
                    *overfetch_clauses,
                ]
            )
            + f"""
                  AND name_embedding <|{pool}, {pool_knn_effort}|> $query_embedding
            )
            WHERE score >= $min_score AND entity_type IN $node_types
            ORDER BY score DESC, created_at DESC, uuid DESC
            LIMIT $limit;
            """,
            group_id=plan.organization_id,
            query_embedding=list(query_embedding),
            min_score=plan.vector_min_score,
            limit=candidate_limit,
            embedding_metadata=embedding_metadata.to_dict(),
            **filter_params,
        )
        if len(rows) >= candidate_limit:
            return [
                _candidate_from_node_record(
                    row,
                    signal=RetrievalSignal.NODE_VECTOR,
                    score=_record_score(row),
                    embedding_metadata=embedding_metadata,
                )
                for row in rows
            ]
    rows = await _execute_query_records(
        client,
        f"""
        SELECT *
        FROM (
            SELECT {NODE_LANE_PROJECTION},
                   (1 - vector::distance::knn()) AS score
            {NODE_LANE_OMIT}
            FROM entity WITH INDEX idx_entity_embedding
            WHERE """
        + _where_clause(
            [
                "group_id = $group_id",
                _stamp_in_query_space(admit_unstamped=admit_unstamped),
                *filter_clauses,
            ]
        )
        + f"""
              AND name_embedding <|{candidate_limit}, {knn_effort}|> $query_embedding
        )
        WHERE score >= $min_score
        ORDER BY score DESC, created_at DESC, uuid DESC
        LIMIT $limit;
        """,
        group_id=plan.organization_id,
        query_embedding=list(query_embedding),
        min_score=plan.vector_min_score,
        limit=candidate_limit,
        embedding_metadata=embedding_metadata.to_dict(),
        **filter_params,
    )
    return [
        _candidate_from_node_record(
            row,
            signal=RetrievalSignal.NODE_VECTOR,
            score=_record_score(row),
            embedding_metadata=embedding_metadata,
        )
        for row in rows
    ]


async def _edge_vector_candidates(
    *,
    client: Any,
    plan: RetrievalPlan,
    search_filter: SearchFilter,
    query_embedding: Sequence[float],
    embedding_metadata: EmbeddingMetadata,
    limit: int,
    admit_unstamped: bool = False,
) -> list[RetrievalCandidate]:
    if limit <= 0:
        return []
    filter_clauses, filter_params = _edge_filter_clause(search_filter)
    candidate_limit = max(int(limit), 1)
    if await _projects_small_enough_to_scan(client, search_filter):
        rows = await _execute_query_records(
            client,
            _edge_project_scan(
                _where_clause(
                    [
                        "group_id = $group_id",
                        "fact_embedding != NONE",
                        _stamp_in_query_space(admit_unstamped=admit_unstamped),
                        *_edge_filter_clause(replace(search_filter, project_ids=()))[0],
                    ]
                )
            ),
            group_id=plan.organization_id,
            query_embedding=list(query_embedding),
            min_score=plan.vector_min_score,
            limit=candidate_limit,
            embedding_metadata=embedding_metadata.to_dict(),
            **filter_params,
        )
        return [
            _candidate_from_edge_record(
                row,
                signal=RetrievalSignal.EDGE_VECTOR,
                score=_record_score(row),
                embedding_metadata=embedding_metadata,
            )
            for row in rows
        ]
    knn_effort = knn_search_effort(candidate_limit, core_config.graph_knn_ef)
    overfetch = search_filter.knn_type_overfetch
    if search_filter.edge_types and overfetch > 0:
        # Same HNSW planner trap as the node lane; the edge-type filter moves
        # outside the bracket and a shortfall falls back to the classic form.
        pool = knn_overfetch_pool(candidate_limit, overfetch)
        pool_knn_effort = knn_search_effort(pool, core_config.graph_knn_ef)
        overfetch_clauses = [clause for clause in filter_clauses if clause != "name IN $edge_types"]
        rows = await _execute_query_records(
            client,
            "SELECT * FROM ("
            + _edge_select(extra="(1 - vector::distance::knn()) AS score")
            + " WHERE "
            + _where_clause(
                [
                    "group_id = $group_id",
                    _stamp_in_query_space(admit_unstamped=admit_unstamped),
                    *overfetch_clauses,
                ]
            )
            + f"""
              AND fact_embedding <|{pool}, {pool_knn_effort}|> $query_embedding
            )
            WHERE score >= $min_score AND name IN $edge_types
            ORDER BY score DESC, created_at DESC, uuid DESC
            LIMIT $limit;
            """,
            group_id=plan.organization_id,
            query_embedding=list(query_embedding),
            min_score=plan.vector_min_score,
            limit=candidate_limit,
            embedding_metadata=embedding_metadata.to_dict(),
            **filter_params,
        )
        if len(rows) >= candidate_limit:
            return [
                _candidate_from_edge_record(
                    row,
                    signal=RetrievalSignal.EDGE_VECTOR,
                    score=_record_score(row),
                    embedding_metadata=embedding_metadata,
                )
                for row in rows
            ]
    rows = await _execute_query_records(
        client,
        "SELECT * FROM ("
        + _edge_select(extra="(1 - vector::distance::knn()) AS score")
        + " WHERE "
        + _where_clause(
            [
                "group_id = $group_id",
                _stamp_in_query_space(admit_unstamped=admit_unstamped),
                *filter_clauses,
            ]
        )
        + f"""
          AND fact_embedding <|{candidate_limit}, {knn_effort}|> $query_embedding
        )
        WHERE score >= $min_score
        ORDER BY score DESC, created_at DESC, uuid DESC
        LIMIT $limit;
        """,
        group_id=plan.organization_id,
        query_embedding=list(query_embedding),
        min_score=plan.vector_min_score,
        limit=candidate_limit,
        embedding_metadata=embedding_metadata.to_dict(),
        **filter_params,
    )
    return [
        _candidate_from_edge_record(
            row,
            signal=RetrievalSignal.EDGE_VECTOR,
            score=_record_score(row),
            embedding_metadata=embedding_metadata,
        )
        for row in rows
    ]


# A project filter beside the HNSW bracket makes SurrealDB 4.0 walk the vector
# graph until enough edges pass it, reading both endpoints of every edge it
# visits. For a project holding a small share of the graph that is the whole
# graph: 7.9 s for a 40-entity project among 22,000 edges. Below this many
# entities the lane reads the projects' own edges instead and scores each one
# exactly, which cost 0.2 to 0.5 s on that graph and returned the same rows in
# the same order. Above it the index is faster (0.1 to 0.2 s at 4,500
# entities, against 2.9 s for the scan), so larger projects keep the bracket.
EDGE_PROJECT_SCAN_ENTITY_LIMIT = 512


async def _projects_small_enough_to_scan(client: Any, search_filter: SearchFilter) -> bool:
    """Whether the filter's projects hold few enough entities to read their edges directly.

    The count is served by idx_entity_project alone. A list past one `IN`
    clump is not, and names enough of the graph that the bracket fills fast.
    Choosing is an optimization: a count that fails or reads as anything but
    a row count leaves the lane on the bracket it has always used.
    """
    if not search_filter.project_ids or len(search_filter.project_ids) > IN_CLUMP:
        return False
    try:
        rows = await _execute_query_records(
            client,
            "SELECT count() AS count FROM entity WHERE project_id IN $project_ids GROUP ALL;",
            project_ids=list(search_filter.project_ids),
        )
    except Exception as exc:
        log.warning("edge_project_count_failed", error_type=type(exc).__name__)
        return False
    # No entity in the projects comes back as no row at all.
    count = rows[0].get("count") if rows else 0
    return (
        isinstance(count, int)
        and not isinstance(count, bool)
        and 0 <= count <= EDGE_PROJECT_SCAN_ENTITY_LIMIT
    )


def _edge_project_scan(where: str) -> str:
    """Every edge of the projects, scored against the query vector, best first.

    The edges are the ones `_edge_filter_clause` admits for a project: those
    ending on an entity in it, by column or by attribute bag, reached through
    the entities' own links, and those stamped with it themselves. One
    statement reads the membership and the edges, so an entity that changes
    project takes its edges with it on the next search. Endpoint projects are
    read only for the rows that survive the cut.
    """
    return f"""
        SELECT * OMIT in, out FROM (
            SELECT *,
                   in.project_id AS source_node_project_id,
                   out.project_id AS target_node_project_id
            FROM (
                SELECT uuid, name, fact, group_id, episodes, attributes,
                       created_at, expired_at, valid_at, invalid_at,
                       source_id AS source_node_uuid,
                       target_id AS target_node_uuid,
                       in, out,
                       vector::similarity::cosine(fact_embedding, $query_embedding) AS score
                FROM array::distinct(array::concat(
                    array::flatten((
                        SELECT VALUE array::concat(->relates_to, <-relates_to) FROM entity
                        WHERE project_id IN $project_ids
                           OR attributes.project_id IN $project_ids
                    )),
                    (SELECT VALUE id FROM relates_to WHERE attributes.project_id IN $project_ids)
                ))
                WHERE {where}
            )
            WHERE score >= $min_score
            ORDER BY score DESC, created_at DESC, uuid DESC
            LIMIT $limit
        );
    """


async def _hydrate_candidate_bodies(
    *,
    client: Any,
    group_id: str,
    fused: list[tuple[RetrievalCandidate, float, dict[str, Any]]],
) -> list[tuple[RetrievalCandidate, float, dict[str, Any]]]:
    """Fetch the body once for the fused rows the node lanes proposed.

    The lanes project no body, so a fused row they found carries the
    description or summary the builder falls back to. One indexed read over
    the surviving ids restores exactly the content the builder would have
    chosen from the full row, before the coverage rerank reads it.
    """
    ids = list(
        dict.fromkeys(
            candidate.id
            for candidate, _score, fusion_metadata in fused
            if candidate.kind == CandidateKind.NODE
            and not _DEFERRED_BODY_SIGNALS.isdisjoint(fusion_metadata.get("sources") or ())
        )
    )
    if not ids:
        return fused
    rows = await _execute_query_records(
        client,
        f"SELECT {NODE_BODY_PROJECTION} FROM entity WHERE group_id = $group_id AND uuid IN $ids;",
        group_id=group_id,
        ids=ids,
    )
    bodies = {uuid: row for row in rows if (uuid := str(row.get("uuid") or ""))}
    hydrated: list[tuple[RetrievalCandidate, float, dict[str, Any]]] = []
    for candidate, score, fusion_metadata in fused:
        row = bodies.get(candidate.id) if candidate.id in ids else None
        if row is None:
            hydrated.append((candidate, score, fusion_metadata))
            continue
        attributes = {
            "content": row.get("attribute_content"),
            "description": row.get("attribute_description"),
        }
        content = _content_for_record(row, attributes)
        metadata = candidate.metadata
        if attributes["content"] is not None:
            metadata = {**metadata, "content": attributes["content"]}
        hydrated.append(
            (replace(candidate, content=content, metadata=metadata), score, fusion_metadata)
        )
    return hydrated


def _query_embedding_from_batch(
    embeddings: Sequence[Sequence[float]],
    *,
    dimensions: int,
) -> list[float]:
    if not embeddings:
        raise ValueError("embedding provider returned no vectors")
    embedding = [float(value) for value in embeddings[0]]
    if len(embedding) != dimensions:
        raise ValueError(
            f"embedding provider returned {len(embedding)} dimensions, expected {dimensions}"
        )
    return embedding


def _where_clause(clauses: Sequence[str]) -> str:
    active = [clause for clause in clauses if clause]
    return " AND ".join(active) if active else "true"


def _node_filter_clause(search_filter: SearchFilter) -> tuple[list[str], dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if search_filter.node_types:
        clauses.append("entity_type IN $node_types")
        params["node_types"] = list(search_filter.node_types)
    if search_filter.node_labels:
        clauses.append("labels CONTAINS $node_label")
        params["node_label"] = search_filter.node_labels[0]
    if search_filter.project_ids:
        project_clause, project_params = _node_project_clause(search_filter)
        clauses.append(project_clause)
        params.update(project_params)
    if not search_filter.drawn_names:
        clauses.append(f"attributes.category != '{DRAWN_NAME_CATEGORY}'")
    return clauses, params


# Plain comparisons only. On SurrealDB 3.2.4, `!field`, `??` and `?:` are not
# pushed into the scan and decode every row they test: on 5,000 rows they cost
# 2 to 27 times the same test written with `=` and `IN`, and turned a 12 ms
# expansion hydration into 336 ms. Absent and empty are spelled out instead,
# since the read rule treats NONE, NULL and '' alike.
_ABSENT = "[NONE, NULL]"
_BLANK = "[NONE, NULL, '']"
_KEYED_MEMORY_SCOPES = (
    MemoryScope.PROJECT.value,
    MemoryScope.TEAM.value,
    MemoryScope.DELEGATED.value,
)


def _row_scope_is(test: str) -> str:
    """The row's scope passes `test`: the bag's stamp, else the column."""
    return (
        f"(attributes.memory_scope {test}"
        f" OR (attributes.memory_scope IN {_ABSENT} AND memory_scope {test}))"
    )


def _node_project_clause(search_filter: SearchFilter) -> tuple[str, dict[str, Any]]:
    """Narrow a node lane to the plan's projects without losing project-less rows.

    A row addressed to a project, by its column, its bag, or a project row's own
    id, is read when the plan authorizes that project. A project-less row has no
    project to narrow by, so it is read when the read rule could admit it: the
    reader's own private row, a row they wrote that carries no scope, a row
    keyed to one of their projects, teams or delegations, a page kept for the
    whole organization, or a row from before Sibyl 1.3 that may name its readers
    in a copy of its metadata, which only the gate can read. Narrowing by
    project alone hid all of them from every reader holding a project, while a
    reader holding none got no narrowing and saw them.

    Everything else stays out of the pool, another member's private row above
    all, so it can neither take a lane slot from a readable row nor depend on
    the Python gate alone to stay hidden. The gate still decides; this clause
    only has to never drop a row it would admit.
    """
    params: dict[str, Any] = {"project_ids": list(search_filter.project_ids)}
    scopeless = f"attributes.memory_scope IN {_ABSENT} AND memory_scope IN {_ABSENT}"
    readable = [
        _row_scope_is(f"= '{MemoryScope.ORGANIZATION.value}'"),
        f"(attributes.{METADATA_COPY_KEY} NOT IN {_ABSENT} AND {scopeless})",
    ]
    if search_filter.projectless_owner:
        # An unscoped row belongs to its writer: the column, or the bag when the
        # column is empty, the same fallback Entity.created_by takes.
        readable.append(
            "((created_by = $projectless_owner"
            f" OR (created_by IN {_BLANK} AND attributes.created_by = $projectless_owner))"
            f" AND {scopeless})"
        )
        # A private row's owner is principal_id, or scope_key when that is
        # empty, the same fallback memory_metadata_read_allowed takes.
        private = _row_scope_is(f"= '{MemoryScope.PRIVATE.value}'")
        readable.append(
            "((attributes.principal_id = $projectless_owner"
            f" OR (attributes.principal_id IN {_BLANK}"
            f" AND attributes.scope_key = $projectless_owner)) AND {private})"
        )
        params["projectless_owner"] = search_filter.projectless_owner
    if search_filter.projectless_scope_keys:
        keyed = _row_scope_is("IN $keyed_memory_scopes")
        readable.append(f"(attributes.scope_key IN $projectless_scope_keys AND {keyed})")
        params["keyed_memory_scopes"] = list(_KEYED_MEMORY_SCOPES)
        params["projectless_scope_keys"] = list(search_filter.projectless_scope_keys)
    project_row = EntityType.PROJECT.value
    admitted = [
        "project_id IN $project_ids",
        "attributes.project_id IN $project_ids",
        f"(uuid IN $project_ids AND entity_type = '{project_row}')",
    ]
    admitted.append(
        f"(project_id IN {_BLANK} AND attributes.project_id IN {_BLANK}"
        f" AND entity_type != '{project_row}'"
        f" AND ({' OR '.join(readable)}))"
    )
    return f"({' OR '.join(admitted)})", params


def _edge_filter_clause(
    search_filter: SearchFilter,
    *,
    source_node_uuid: str | None = None,
    target_node_uuid: str | None = None,
) -> tuple[list[str], dict[str, Any]]:
    clauses: list[str] = []
    params: dict[str, Any] = {}
    if search_filter.edge_uuids:
        clauses.append("uuid IN $edge_uuids")
        params["edge_uuids"] = list(search_filter.edge_uuids)
    if search_filter.edge_types:
        clauses.append("name IN $edge_types")
        params["edge_types"] = list(search_filter.edge_types)
    if search_filter.node_labels:
        clauses.append("in.labels CONTAINS $node_label AND out.labels CONTAINS $node_label")
        params["node_label"] = search_filter.node_labels[0]
    if search_filter.project_ids:
        clauses.append(
            "("
            "attributes.project_id IN $project_ids "
            "OR in.project_id IN $project_ids "
            "OR in.attributes.project_id IN $project_ids "
            "OR out.project_id IN $project_ids "
            "OR out.attributes.project_id IN $project_ids"
            ")"
        )
        params["project_ids"] = list(search_filter.project_ids)
    if source_node_uuid is not None:
        clauses.append("source_id = $source_node_uuid")
        params["source_node_uuid"] = source_node_uuid
    if target_node_uuid is not None:
        clauses.append("target_id = $target_node_uuid")
        params["target_node_uuid"] = target_node_uuid
    return clauses, params


def _edge_match_filter_clause(
    search_filter: SearchFilter,
) -> tuple[list[str], dict[str, Any]]:
    return _edge_filter_clause(search_filter)


def _edge_select(extra: str | None = None) -> str:
    # The edge vector is never read by a candidate; the KNN bracket in the
    # vector lane is the only place it belongs in a lane statement.
    extra_select = f", {extra}" if extra else ""
    return f"""
        SELECT uuid, name, fact, group_id, episodes, attributes,
               created_at, expired_at, valid_at, invalid_at,
               source_id AS source_node_uuid,
               target_id AS target_node_uuid,
               in.project_id AS source_node_project_id,
               out.project_id AS target_node_project_id{extra_select}
        FROM relates_to
    """
