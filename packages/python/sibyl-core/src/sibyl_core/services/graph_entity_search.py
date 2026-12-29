"""Entity lookup and ranked search over the native graph."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from itertools import product
from typing import Any

import structlog

from sibyl_core.backends.surreal.fulltext import (
    build_fulltext_query,
    build_fulltext_terms,
    build_match_disjunction,
)
from sibyl_core.backends.surreal.in_clumps import clumped
from sibyl_core.backends.surreal.knn import knn_overfetch_pool, knn_search_effort
from sibyl_core.config import settings
from sibyl_core.embeddings.provenance import VECTOR_SPACE_FIELDS, vector_space_predicate
from sibyl_core.embeddings.providers import EmbeddingProvider
from sibyl_core.errors import EntityNotFoundError
from sibyl_core.models.entities import Entity, EntityType
from sibyl_core.query_anchors import (
    explicit_query_anchor_proximity_score,
    explicit_query_anchor_score,
    extract_explicit_anchor_phrases,
)
from sibyl_core.services.graph_client import SurrealGraphClient
from sibyl_core.services.graph_common import normalize_graph_records as normalize_records
from sibyl_core.services.graph_common import select_one as _select_one
from sibyl_core.services.graph_compute import compute_rows
from sibyl_core.services.graph_embeddings import (
    _embed_texts_with_timeout,
    _embedding_vector_from_batch,
)
from sibyl_core.services.graph_records import (
    _ENTITY_SEARCH_FIELDS,
    ENTITY_ROW_FIELDS_WITHOUT_VECTORS,
    _entity_from_row,
    entities_from_rows,
    entity_type_literal,
)
from sibyl_core.services.graph_row_filter import EVERY_ROW, RowFilter
from sibyl_core.services.graph_search import (
    bounded_similarity_score as _bounded_similarity_score,
)
from sibyl_core.services.graph_search import (
    merge_ranked_entity_results as _merge_ranked_entity_results,
)
from sibyl_core.services.graph_search import normalize_search_text as _normalize_search_text
from sibyl_core.services.graph_search import row_score as _row_score

log = structlog.get_logger()

_FULLTEXT_FIELDS = ("name", "summary", "description", "content")


# Vector lanes score only rows embedded in the query's vector space.
def _stamp_in_query_space(*, admit_unstamped: bool = False, scalar_parameters: bool = False) -> str:
    predicate = vector_space_predicate(
        "attributes.embedding_metadata", "embedding_metadata", admit_unstamped=admit_unstamped
    )
    if scalar_parameters:
        # Scalar bindings let the composite index constrain the whole space.
        for field in VECTOR_SPACE_FIELDS:
            predicate = predicate.replace(f"$embedding_metadata.{field}", f"$embedding_{field}")
    return predicate


def _build_explicit_anchor_search_query(query: str) -> str:
    phrases = extract_explicit_anchor_phrases(query)
    if len(phrases) < 2:
        return ""
    return build_fulltext_query(" ".join(token for phrase in phrases for token in phrase))


def _entity_explicit_anchor_score(query: str, entity: Entity) -> float:
    return explicit_query_anchor_score(query, _entity_anchor_text(entity))


def _entity_anchor_text(entity: Entity) -> str:
    return " ".join(
        part
        for part in (
            entity.name,
            entity.description,
            entity.content,
            str(entity.metadata.get("summary") or ""),
        )
        if part
    )


def _rescue_explicit_anchor_candidate(
    query: str,
    results: Sequence[tuple[Entity, float]],
    anchor_results: Sequence[tuple[Entity, float]],
    *,
    limit: int,
) -> list[tuple[Entity, float]]:
    result_limit = max(int(limit), 1)
    selected = list(results[:result_limit])
    selected_ids = {entity.id for entity, _score in selected}
    candidates = [
        (
            entity,
            score,
            rank,
            explicit_query_anchor_proximity_score(query, _entity_anchor_text(entity)),
        )
        for rank, (entity, score) in enumerate(anchor_results)
        if entity.id not in selected_ids and _entity_explicit_anchor_score(query, entity) >= 1.0
    ]
    if not candidates:
        return selected

    entity, score, _rank, _proximity = max(
        candidates,
        key=lambda item: (item[3], item[1], -item[2]),
    )
    rescue = (entity, score)
    if len(selected) < result_limit:
        selected.append(rescue)
    else:
        selected[-1] = rescue
    return selected


class _EntitySearchManager:
    def __init__(
        self,
        client: SurrealGraphClient,
        *,
        group_id: str,
        embedding_provider: EmbeddingProvider | None = None,
    ) -> None:
        self._client = client
        self._group_id = group_id
        self._embedding_provider = embedding_provider

    async def get(self, entity_id: str) -> Entity:
        row = await _select_one(
            self._client,
            """
            SELECT *
            FROM entity
            WHERE group_id = $group_id AND uuid = $uuid
            LIMIT 1;
            """,
            group_id=self._group_id,
            uuid=entity_id,
        )
        if row is None:
            raise EntityNotFoundError("Entity", entity_id)
        return _entity_from_row(row)

    # Readers that compare or render rows may skip the vector columns; the
    # read proofs never consult them and a 1024-float column dominates a row.
    supports_embedding_free_reads = True

    async def get_many(
        self, entity_ids: Sequence[str], *, include_embeddings: bool = True
    ) -> list[Entity]:
        rows = await self._get_many_rows(entity_ids, include_embeddings=include_embeddings)
        return await compute_rows(len(rows), entities_from_rows, rows)

    async def _get_many_rows(
        self, entity_ids: Sequence[str], *, include_embeddings: bool = True
    ) -> list[dict[str, Any]]:
        """Load scoped raw rows once, in unique requested order, preserving stored fields."""
        ordered_ids = list(dict.fromkeys(str(entity_id) for entity_id in entity_ids if entity_id))
        if not ordered_ids:
            return []
        fields = "*" if include_embeddings else ENTITY_ROW_FIELDS_WITHOUT_VECTORS
        # Past 32 values `uuid IN $list` is no longer index-served: the scan
        # decodes every full row (contents plus embeddings) and tests it
        # against the whole list. Clumps of 32, each its own client param,
        # stay on the unique index on every version; 4.0 scans for a clump
        # bound inside the statement. The group guard is applied to the
        # returned rows (uuid is unique table-wide).
        lookup, clumps = clumped(
            f"SELECT {fields} FROM entity WHERE uuid IN $uuids", "uuids", ordered_ids
        )
        rows = normalize_records(await self._client.execute_query(f"RETURN {lookup};", **clumps))
        rows_by_id = {
            str(row["uuid"]): row for row in rows if row.get("group_id") == self._group_id
        }
        return [rows_by_id[entity_id] for entity_id in ordered_ids if entity_id in rows_by_id]

    async def get_notes_for_task(self, task_id: str) -> list[Entity]:
        # Among several usable equalities the 3.x planner picks the type
        # index and walks every note; the hint keeps the lookup on the task
        # index (part of the base graph schema), which holds only this task's
        # notes. It returns every one: a caller that wants fewer has to drop
        # the notes its reader may not see before it counts.
        rows = normalize_records(
            await self._client.execute_query(
                """
                SELECT *
                FROM entity WITH INDEX idx_entity_task
                WHERE group_id = $group_id
                  AND entity_type = 'note'
                  AND task_id = $task_id
                ORDER BY created_at DESC, uuid DESC;
                """,
                group_id=self._group_id,
                task_id=task_id,
            )
        )
        return [_entity_from_row(row) for row in rows]

    async def search(
        self,
        *,
        query: str,
        entity_types: Sequence[EntityType] | None = None,
        limit: int = 10,
        knn_type_overfetch: int = 0,
        rows: RowFilter = EVERY_ROW,
    ) -> list[tuple[Entity, float]]:
        """The best matches among the rows that `rows` lets through.

        A caller that drops some of the answer passes what it drops them for.
        Otherwise rows that nobody gets can take every place in it.
        """
        search_query = build_fulltext_query(query)
        if not search_query:
            return []
        if entity_types and len(entity_types) == 1:
            try:
                presence = await self._client.execute_query(
                    """
                    SELECT uuid FROM entity
                    WHERE group_id = $group_id AND entity_type = $entity_type
                    LIMIT 1;
                    """,
                    group_id=self._group_id,
                    entity_type=entity_types[0].value,
                    _query_label="entity.search.type_presence",
                )
            except Exception as exc:
                log.warning("entity_type_presence_failed", error_type=type(exc).__name__)
            else:
                # Only the native client's successful empty row list proves absence.
                # Normalization also drops malformed responses, so do not use it here.
                # Keep this observation local: later searches must see newly inserted rows.
                if isinstance(presence, list) and not presence:
                    return []
        result_limit = max(int(limit), 1)
        anchor_search_query = _build_explicit_anchor_search_query(query)

        searches = [
            self._fulltext_search(
                query=query,
                search_query=search_query,
                entity_types=entity_types,
                limit=result_limit,
                rows=rows,
            ),
            self._vector_search(
                query=query,
                entity_types=entity_types,
                limit=result_limit,
                knn_type_overfetch=knn_type_overfetch,
                rows=rows,
            ),
        ]
        if anchor_search_query and anchor_search_query != search_query:
            searches.append(
                self._explicit_anchor_fulltext_search(
                    query=query,
                    search_query=anchor_search_query,
                    entity_types=entity_types,
                    limit=result_limit,
                    rows=rows,
                )
            )
        search_results = await asyncio.gather(*searches)
        fulltext_results, vector_results = search_results[:2]
        anchor_results = search_results[2] if len(search_results) > 2 else []

        results = _merge_ranked_entity_results(
            [
                (vector_results, 1.2),
                (fulltext_results, 1.0),
            ],
            limit=result_limit,
        )
        results = _rescue_explicit_anchor_candidate(
            query,
            results,
            anchor_results,
            limit=result_limit,
        )
        if not results:
            results = await self._fallback_text_search(
                query=query,
                entity_types=entity_types,
                limit=limit,
                rows=rows,
            )
        return results

    async def _fulltext_search(
        self,
        *,
        query: str,
        search_query: str,
        entity_types: Sequence[EntityType] | None,
        limit: int,
        rows: RowFilter = EVERY_ROW,
    ) -> list[tuple[Entity, float]]:
        """BM25 candidates over every fulltext field, one bounded query per field.

        A single four-field disjunction makes the engine score every matching
        row across all four indexes before LIMIT applies. Splitting it into one
        top-k statement per field, run concurrently, returns the same top-k:
        the merged score is the max across fields, so a row outside a field's
        top-k cannot enter the global top-k when that field already holds k
        rows with equal or greater score. The merge re-applies the statement
        order (score, created_at, uuid) descending before truncating.
        """
        terms = build_fulltext_terms(search_query)
        if not terms:
            return []
        type_values = [entity_type.value for entity_type in entity_types or ()]
        type_clause = "AND entity_type IN $entity_types" if type_values else ""
        matches = [
            match
            for match in (build_match_disjunction([field], terms) for field in _FULLTEXT_FIELDS)
            if match is not None
        ]
        field_rows = await asyncio.gather(
            *(
                self._client.execute_query(
                    "SELECT "
                    + _ENTITY_SEARCH_FIELDS
                    + f""",
                           {match.score_expr} AS score
                    FROM entity
                    WHERE group_id = $group_id
                    """
                    + type_clause
                    + f"""
                      AND {match.where_clause}
                      AND {rows.where}
                    ORDER BY score DESC, created_at DESC, uuid DESC
                    LIMIT $limit;
                    """,
                    group_id=self._group_id,
                    entity_types=type_values,
                    limit=limit,
                    _query_label="entity.search.fulltext",
                    **match.params,
                    **rows.params,
                )
                for match in matches
            )
        )
        best_by_uuid: dict[str, tuple[Entity, float]] = {}
        for found in field_rows:
            for row in normalize_records(found):
                entity = _entity_from_row(row)
                score = _row_score(row)
                current = best_by_uuid.get(entity.id)
                if current is None or score > current[1]:
                    best_by_uuid[entity.id] = (entity, score)
        ranked = sorted(
            best_by_uuid.values(),
            key=lambda item: (item[1], item[0].created_at, item[0].id),
            reverse=True,
        )[:limit]
        return [(entity, _bounded_similarity_score(query, entity)) for entity, _score in ranked]

    async def _explicit_anchor_fulltext_search(
        self,
        *,
        query: str,
        search_query: str,
        entity_types: Sequence[EntityType] | None,
        limit: int,
        rows: RowFilter = EVERY_ROW,
    ) -> list[tuple[Entity, float]]:
        type_values = [entity_type.value for entity_type in entity_types or ()]
        type_clause = "AND entity_type IN $entity_types" if type_values else ""
        found = normalize_records(
            await self._client.execute_query(
                "SELECT "
                + _ENTITY_SEARCH_FIELDS
                + """
                FROM entity
                WHERE group_id = $group_id
                """
                + type_clause
                + f"""
                  AND content @@ $search_query
                  AND {rows.where}
                ORDER BY created_at DESC, uuid DESC
                LIMIT $limit;
                """,
                group_id=self._group_id,
                search_query=search_query,
                entity_types=type_values,
                limit=limit,
                _query_label="entity.search.fulltext_explicit_anchors",
                **rows.params,
            )
        )
        return [
            (entity, _bounded_similarity_score(query, entity))
            for entity in (_entity_from_row(row) for row in found)
        ]

    @staticmethod
    def _typed_overfetch_vector_query(
        *,
        candidate_limit: int,
        overfetch: int,
        admit_unstamped: bool = False,
        rows: RowFilter = EVERY_ROW,
    ) -> str:
        # The inner query walks the HNSW index with only the group predicate;
        # the type filter applies to the materialized pool outside the bracket.
        pool = knn_overfetch_pool(candidate_limit, overfetch)
        overfetch_knn_effort = knn_search_effort(pool, settings.graph_knn_ef)
        return (
            "SELECT * FROM ("
            "SELECT " + _ENTITY_SEARCH_FIELDS + ", (1 - vector::distance::knn()) AS score"
            " FROM entity WITH INDEX idx_entity_embedding WHERE group_id = $group_id"
            f" AND {_stamp_in_query_space(admit_unstamped=admit_unstamped)}"
            f" AND name_embedding <|{pool}, {overfetch_knn_effort}|> $query_embedding"
            f") WHERE entity_type IN $entity_types AND {rows.where}"
            " ORDER BY score DESC, created_at DESC, uuid DESC"
            " LIMIT $limit;"
        )

    @staticmethod
    def _exact_vector_query(
        *, type_count: int, admit_unstamped: bool, rows: RowFilter = EVERY_ROW
    ) -> str:
        # Every branch binds the complete index key. Compatible stamp and
        # requested type partitions are disjoint, so LIMIT applies once.
        stamp_partitions = (
            tuple(product((False, True), repeat=len(VECTOR_SPACE_FIELDS)))
            if admit_unstamped
            else ((True,) * len(VECTOR_SPACE_FIELDS),)
        )
        type_partitions = range(type_count) if type_count else (None,)
        branches = [
            "("
            + (f"entity_type = $entity_type_{index} AND " if index is not None else "")
            + "group_id = $group_id AND "
            + " AND ".join(
                f"attributes.embedding_metadata.{field} = "
                + (f"$embedding_{field}" if stamped else "NONE")
                for field, stamped in zip(VECTOR_SPACE_FIELDS, present, strict=True)
            )
            + ")"
            for index in type_partitions
            for present in stamp_partitions
        ]
        # A balanced tree keeps all partitions below engine expression depth
        # limits even when every supported type admits all eight stamp shapes.
        while len(branches) > 1:
            branches = [
                f"({branches[index]} OR {branches[index + 1]})"
                if index + 1 < len(branches)
                else branches[index]
                for index in range(0, len(branches), 2)
            ]
        predicate = branches[0]
        return (
            "SELECT "
            + _ENTITY_SEARCH_FIELDS
            + f""",
                IF array::len(name_embedding ?? []) = $embedding_dimensions {{
                    vector::similarity::cosine(name_embedding, $query_embedding)
                }} ELSE {{ NONE }} AS score
            FROM {rows.source}
            WHERE {predicate}
                AND {rows.where}
                AND array::len(name_embedding ?? []) = $embedding_dimensions
            ORDER BY score DESC, created_at DESC, uuid DESC
            LIMIT $limit;
            """
        )

    async def _vector_search(
        self,
        *,
        query: str,
        entity_types: Sequence[EntityType] | None,
        limit: int,
        knn_type_overfetch: int = 0,
        rows: RowFilter = EVERY_ROW,
    ) -> list[tuple[Entity, float]]:
        if self._embedding_provider is None:
            return []
        from sibyl_core.backends.surreal.schema_embedding_states import (
            GRAPH_EMBEDDING_STATE_PLANE,
        )
        from sibyl_core.services.embedding_lane_readiness import vector_lane_readiness

        readiness = await vector_lane_readiness(
            plane=GRAPH_EMBEDDING_STATE_PLANE,
            organization_id=str(self._group_id),
            execute=self._client.execute_query,
            query_stamp=self._embedding_provider.metadata.to_dict(),
        )
        if not readiness.run:
            return []
        type_values = list(dict.fromkeys(entity_type.value for entity_type in entity_types or ()))
        type_clause = "AND entity_type IN $entity_types" if type_values else ""
        candidate_limit = min(max(int(limit) * 4, 32), 200)
        knn_effort = knn_search_effort(candidate_limit, settings.graph_knn_ef)
        try:
            embeddings = await _embed_texts_with_timeout(
                self._embedding_provider,
                [query],
                input_kind="query",
                operation="entity_vector_search",
                timeout_seconds=settings.graph_search_embedding_timeout_seconds,
            )
            query_embedding = _embedding_vector_from_batch(
                embeddings,
                self._embedding_provider.metadata.dimensions,
            )
            # Only vectors from the query's model are comparable with it; rows
            # still awaiting the embedding sweep stay reachable lexically.
            embedding_metadata = self._embedding_provider.metadata.to_dict()
            found: list[dict[str, Any]] = []
            if type_values and knn_type_overfetch > 0:
                found = normalize_records(
                    await self._client.execute_query(
                        self._typed_overfetch_vector_query(
                            candidate_limit=candidate_limit,
                            overfetch=knn_type_overfetch,
                            admit_unstamped=readiness.admit_unstamped,
                            rows=rows,
                        ),
                        group_id=self._group_id,
                        query_embedding=query_embedding,
                        entity_types=type_values,
                        limit=candidate_limit,
                        embedding_metadata=embedding_metadata,
                        _query_label="entity.search.vector.overfetch",
                        **rows.params,
                    )
                )
                if len(found) >= candidate_limit:
                    return [(_entity_from_row(row), _row_score(row)) for row in found]
                # Yield shortfall: the query embedding sits in a cluster the
                # requested types do not reach at this depth, so the exactness
                # argument no longer covers the tail. Fall through to the
                # classic typed form, then complete any remaining shortfall
                # over the eligible vector space.
                log.info(
                    "entity_vector_search_overfetch_fallback",
                    typed_yield=len(found),
                    candidate_limit=candidate_limit,
                )
            # The embedded engine finds nothing when a vector walk has an OR in its
            # condition, so there the rows are narrowed after the walk.
            embedded = getattr(self._client, "is_embedded", False)
            narrowed = "true" if embedded else rows.where
            found = normalize_records(
                await self._client.execute_query(
                    "SELECT *"
                    " FROM ("
                    "SELECT "
                    + _ENTITY_SEARCH_FIELDS
                    + """,
                               (1 - vector::distance::knn()) AS score
                        FROM entity WITH INDEX idx_entity_embedding
                        WHERE group_id = $group_id
                    """
                    + type_clause
                    + f"""
                          AND {_stamp_in_query_space(admit_unstamped=readiness.admit_unstamped)}
                          AND {narrowed}
                          AND name_embedding <|{candidate_limit}, {knn_effort}|> $query_embedding
                    )
                    WHERE {rows.where}
                    ORDER BY score DESC, created_at DESC, uuid DESC
                    LIMIT $limit;
                    """,
                    group_id=self._group_id,
                    query_embedding=query_embedding,
                    entity_types=type_values,
                    limit=candidate_limit,
                    embedding_metadata=embedding_metadata,
                    _query_label="entity.search.vector",
                    **rows.params,
                )
            )
            if len(found) < candidate_limit:
                # Filtered HNSW can exhaust its traversal before the eligible
                # rows. Score the whole eligible slice before limiting output,
                # unless the walk already returned every row of the requested
                # types: a type smaller than the candidate pool always falls
                # short, and the exact pass over it would only re-score rows
                # the walk has in hand.
                try:
                    if not await self._vector_walk_exhausted(type_values, len(found)):
                        found = normalize_records(
                            await self._client.execute_query(
                                self._exact_vector_query(
                                    type_count=len(type_values),
                                    admit_unstamped=readiness.admit_unstamped,
                                    rows=rows,
                                ),
                                group_id=self._group_id,
                                query_embedding=query_embedding,
                                **{
                                    f"entity_type_{i}": value for i, value in enumerate(type_values)
                                },
                                limit=candidate_limit,
                                **{
                                    f"embedding_{field}": embedding_metadata[field]
                                    for field in VECTOR_SPACE_FIELDS
                                },
                                _query_label="entity.search.vector.exact",
                                **rows.params,
                            )
                        )
                except Exception as exc:
                    log.warning(
                        "entity_vector_search_completion_failed",
                        error_type=type(exc).__name__,
                        ann_yield=len(found),
                        candidate_limit=candidate_limit,
                    )
        except Exception as exc:
            log.warning(
                "entity_vector_search_failed",
                error_type=type(exc).__name__,
            )
            return []

        return [(_entity_from_row(row), _row_score(row)) for row in found]

    async def _vector_walk_exhausted(self, type_values: Sequence[str], returned: int) -> bool:
        """Whether a filtered vector walk already returned every row it could.

        Counts the requested types through one IndexCountScan each (the whole
        table through a CountScan when untyped). An unanswered count reports
        False so the exact pass still runs.
        """
        # Literal types: a parameter-bound equality plans as an Aggregate over
        # an IndexScan of the type's rows, a literal as an IndexCountScan.
        statements = (
            [
                "SELECT count() AS total FROM entity "
                f"WHERE entity_type = {entity_type_literal(value)} GROUP ALL;"
                for value in type_values
            ]
            if type_values
            else ["SELECT count() AS total FROM entity GROUP ALL;"]
        )
        total = 0
        for statement in statements:
            counted = normalize_records(
                await self._client.execute_query(
                    statement, _query_label="entity.search.vector.type_total"
                )
            )
            if not counted:
                return False
            raw_total = counted[0].get("total")
            if not isinstance(raw_total, int | float):
                return False
            total += int(raw_total)
        return returned >= total

    async def _fallback_text_search(
        self,
        *,
        query: str,
        entity_types: Sequence[EntityType] | None = None,
        limit: int = 10,
        rows: RowFilter = EVERY_ROW,
    ) -> list[tuple[Entity, float]]:
        normalized_query = _normalize_search_text(query)
        if not normalized_query:
            return []

        type_values = [entity_type.value for entity_type in entity_types or ()]
        type_clause = "AND entity_type IN $entity_types" if type_values else ""
        candidate_limit = min(max(int(limit) * 8, 50), 500)
        found = normalize_records(
            await self._client.execute_query(
                "SELECT "
                + _ENTITY_SEARCH_FIELDS
                + """
                FROM entity
                WHERE group_id = $group_id
                """
                + type_clause
                + f"""
                AND {rows.where}
                ORDER BY created_at DESC, uuid DESC
                LIMIT $candidate_limit;
                """,
                group_id=self._group_id,
                entity_types=type_values,
                candidate_limit=candidate_limit,
                **rows.params,
            )
        )

        scored: list[tuple[Entity, float]] = []
        for row in found:
            entity = _entity_from_row(row)
            score = _bounded_similarity_score(query, entity)
            if score > 0:
                scored.append((entity, score))

        scored.sort(key=lambda item: (item[1], item[0].created_at, item[0].id), reverse=True)
        return scored[: max(int(limit), 1)]

    async def search_exact_name(
        self,
        query: str,
        *,
        entity_types: Sequence[EntityType] | None = None,
        limit: int = 10,
        rows: RowFilter = EVERY_ROW,
    ) -> list[tuple[Entity, float]]:
        type_values = [entity_type.value for entity_type in entity_types or ()]
        type_clause = "AND entity_type IN $entity_types" if type_values else ""
        # The name index (graph migration 37) turns this from a table scan
        # into a point lookup; the hint matters when a type filter is present,
        # since the planner otherwise prefers the broader type index.
        found = normalize_records(
            await self._client.execute_query(
                "SELECT "
                + _ENTITY_SEARCH_FIELDS
                + """
                FROM entity WITH INDEX idx_entity_name
                WHERE group_id = $group_id
                  AND name = $name_query
                """
                + type_clause
                + f"""
                  AND {rows.where}
                ORDER BY created_at DESC, uuid DESC
                LIMIT $limit;
                """,
                group_id=self._group_id,
                name_query=query,
                entity_types=type_values,
                limit=max(int(limit), 1),
                **rows.params,
            )
        )
        return [(_entity_from_row(row), 1.0) for row in found]
