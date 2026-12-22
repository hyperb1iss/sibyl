"""Existing-entity lookup using embedding similarity.

Finds the graph entity an incoming one repeats, so a write can link to it
instead of adding a copy. Read-only: it never changes the graph.
"""

from __future__ import annotations

import inspect
import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import structlog

from sibyl_core.backends.surreal.knn import knn_overfetch_pool, knn_search_effort
from sibyl_core.config import settings
from sibyl_core.embeddings.provenance import (
    is_unverified_embedding_metadata,
    vector_space_predicate,
)
from sibyl_core.models.entities import Entity
from sibyl_core.services.graph import normalize_records

log = structlog.get_logger()


@dataclass
class DedupConfig:
    """Configuration for entity deduplication.

    Attributes:
        similarity_threshold: Minimum cosine similarity to consider duplicates (0.0-1.0).
        batch_size: Nearest rows considered per incoming entity, clamped to 2 through 100.
        same_type_only: Only compare entities of the same type.
        min_name_overlap: Minimum Jaccard similarity of names (extra filter).
        scope_metadata_keys: Metadata fields that must match exactly when resolving
            incoming entities against existing graph rows.
    """

    similarity_threshold: float = 0.95
    batch_size: int = 100
    same_type_only: bool = True
    min_name_overlap: float = 0.3
    scope_metadata_keys: tuple[str, ...] = ()


@dataclass
class DuplicatePair:
    """A pair of entities identified as potential duplicates.

    Attributes:
        entity1_id: ID of first entity.
        entity2_id: ID of second entity.
        similarity: Cosine similarity score.
        entity1_name: Name of first entity (for display).
        entity2_name: Name of second entity (for display).
        entity_type: Type of the entities.
    """

    entity1_id: str
    entity2_id: str
    similarity: float
    entity1_name: str = ""
    entity2_name: str = ""
    entity_type: str = ""


def cosine_similarity(vec1: list[float], vec2: list[float]) -> float:
    """Calculate cosine similarity between two vectors.

    Args:
        vec1: First vector.
        vec2: Second vector.

    Returns:
        Cosine similarity (-1.0 to 1.0, typically 0.0 to 1.0 for embeddings).
    """
    if len(vec1) != len(vec2):
        return 0.0

    if not vec1 or not vec2:
        return 0.0

    dot_product = sum(a * b for a, b in zip(vec1, vec2, strict=True))
    norm1 = math.sqrt(sum(a * a for a in vec1))
    norm2 = math.sqrt(sum(b * b for b in vec2))

    if norm1 == 0 or norm2 == 0:
        return 0.0

    return dot_product / (norm1 * norm2)


def jaccard_similarity(s1: str, s2: str) -> float:
    """Calculate Jaccard similarity between two strings (word-level).

    Args:
        s1: First string.
        s2: Second string.

    Returns:
        Jaccard similarity (0.0 to 1.0).
    """
    words1 = set(s1.lower().split())
    words2 = set(s2.lower().split())

    if not words1 and not words2:
        return 1.0
    if not words1 or not words2:
        return 0.0

    intersection = len(words1 & words2)
    union = len(words1 | words2)

    return intersection / union if union > 0 else 0.0


# A seed whose vector predates stamping is compared only with other unstamped
# vectors; an unknown origin never meets a vector of a known model.
_UNSTAMPED = object()


# How many times the candidate limit the unfiltered candidate walk goes deep
# (see ``_hnsw_candidate_statement``).
_POOL_OVERFETCH = 2


def _hnsw_candidate_statement(
    walked: Sequence[str],
    filters: Sequence[str],
    *,
    walk_filters: bool,
    seed_column: str,
    bracket: str,
    embedding_param: str,
    limit_param: str,
) -> str:
    """One seed's walked rows at or above ``$threshold``, nearest first, each with ``admitted``.

    SurrealDB 4 walks the vector index until ``k`` rows pass the WHERE and
    reads a full row at every step. A predicate few rows pass, a rare entity
    type or one memory's scope, keeps it walking: 2 s a seed over 14,000
    vectors for a type with 30 rows. So the walk tests only ``walked``, which
    nearly every row passes, and the ``filters`` are evaluated on the rows it
    returns, as ``admitted``.

    The walk is approximate, and how far it explores grows with its depth.
    The filtered walk went deep exactly when its filters were selective, so
    an unfiltered walk of only the candidate limit could miss a near
    neighbour the filtered one reached. The caller therefore walks
    ``_POOL_OVERFETCH`` times the candidate limit and keeps the nearest
    admitted rows up to that limit.

    The statement returns every walked row at or above the threshold,
    admitted or not, up to the pool's depth, and that count decides whether
    the result can be trusted. Fewer rows than the depth means the pool's
    farthest members are below the threshold: every row at or above it that
    the walk reached is in the result, whatever its type or scope, so the
    nearest admitted rows are the ones the filtered walk returns. A pool
    that comes back full at or above the threshold says nothing about the
    rows past it, which may include admitted ones; the caller reads that
    seed again with ``walk_filters``, which is the filtered walk at the
    candidate limit and admits every row it returns.
    """
    in_walk = " AND ".join([*walked, *(filters if walk_filters else ())])
    admitted = "true" if walk_filters or not filters else "(" + " AND ".join(filters) + ")"
    seed = "seed_id, " if seed_column else ""
    return f"""
        SELECT {seed}uuid, name, entity_type, score, created_at, admitted
        FROM (
            SELECT {seed_column}uuid, name, entity_type, created_at,
                   attributes.embedding_metadata AS embedding_space,
                   {admitted} AS admitted,
                   (1 - vector::distance::knn()) AS score
            FROM entity WITH INDEX idx_entity_embedding
            WHERE {in_walk}
              AND name_embedding {bracket} ${embedding_param}
        )
        WHERE score >= $threshold
        ORDER BY score DESC, created_at DESC, uuid DESC
        LIMIT ${limit_param};
        """


def _admitted(rows: Sequence[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """The nearest ``limit`` rows the filters admit, from rows that arrive nearest first.

    Only a row the statement marked ``admitted`` counts. A row without the
    mark comes from a statement that tests its filters in the walk.
    """
    return [row for row in rows if row.get("admitted", True) is True][:limit]


def _float_list(value: object) -> list[float]:
    if not isinstance(value, list):
        return []
    out: list[float] = []
    for item in value:
        if isinstance(item, int | float):
            out.append(float(item))
    return out


def _dedup_candidate_from_row(row: dict[str, object]) -> tuple[str, str, str, float] | None:
    entity_id = str(row.get("uuid") or "")
    entity_type = str(row.get("entity_type") or "")
    if not entity_id or not entity_type:
        return None
    score = row.get("score")
    if not isinstance(score, int | float):
        return None
    return entity_id, str(row.get("name") or ""), entity_type, float(score)


def _append_scope_constraint_clauses(
    clauses: list[str],
    params: dict[str, Any],
    scope_constraints: dict[str, object | None] | None,
    *,
    param_prefix: str,
) -> None:
    if not scope_constraints:
        return
    for key, value in scope_constraints.items():
        field = f"attributes.{key}"
        if value is None:
            clauses.append(f"{field} = NONE")
            continue
        param_name = f"{param_prefix}_{key}"
        clauses.append(f"{field} = ${param_name}")
        params[param_name] = value


@dataclass
class EntityDeduplicator:
    """Matches incoming entities to the graph entities they repeat.

    Uses embedding similarity, with optional name overlap filtering.

    Usage:
        dedup = EntityDeduplicator(client, entity_manager)
        matches = await dedup.resolve_existing_entities(incoming)
        for entity_id, pair in matches.items():
            print(f"{entity_id} is already stored as {pair.entity2_id}")
    """

    client: Any
    entity_manager: Any
    config: DedupConfig = field(default_factory=DedupConfig)

    def _require_group_id(self) -> str:
        """Require org scope for multi-tenant dedup queries."""
        group_id = getattr(self.entity_manager, "_group_id", None)
        if not group_id:
            raise ValueError("group_id is required for dedup operations")
        return str(group_id)

    async def resolve_existing_entities(
        self,
        entities: Sequence[Entity],
        *,
        threshold: float | None = None,
    ) -> dict[str, DuplicatePair]:
        execute_query = getattr(self.client, "execute_query", None)
        if not callable(execute_query) or not inspect.iscoroutinefunction(execute_query):
            return {}
        execute_query_raw = getattr(self.client, "execute_query_raw", None)
        if not callable(execute_query_raw) or not inspect.iscoroutinefunction(execute_query_raw):
            execute_query_raw = None

        seeds: list[tuple[str, str, str, list[float]]] = []
        seed_spaces: dict[str, object] = {}
        scope_constraints: dict[str, dict[str, object | None]] = {}
        for entity in entities:
            embedding = _float_list(entity.embedding)
            space = (entity.metadata or {}).get("embedding_metadata")
            if is_unverified_embedding_metadata(space):
                # A vector of unknown origin has no space to compare in.
                continue
            if entity.id and embedding:
                seeds.append((entity.id, entity.name, entity.entity_type.value, embedding))
                seed_spaces[entity.id] = space if space is not None else _UNSTAMPED
                if self.config.scope_metadata_keys:
                    metadata = entity.metadata if isinstance(entity.metadata, dict) else {}
                    scope_constraints[entity.id] = {
                        key: metadata.get(key) for key in self.config.scope_metadata_keys
                    }
        if not seeds:
            return {}

        try:
            pairs = await self._find_hnsw_candidates_for_seeds(
                seeds,
                group_id=self._require_group_id(),
                threshold=threshold or self.config.similarity_threshold,
                seen_pairs=set(),
                execute_query=execute_query,
                execute_query_raw=execute_query_raw,
                scope_constraints=scope_constraints,
                seed_spaces=seed_spaces,
            )
        except Exception as exc:
            log.warning(
                "resolve_existing_entities_hnsw_failed",
                error_type=type(exc).__name__,
            )
            return {}

        best_by_entity_id: dict[str, DuplicatePair] = {}
        for pair in sorted(pairs, key=lambda item: item.similarity, reverse=True):
            best_by_entity_id.setdefault(pair.entity1_id, pair)
        return best_by_entity_id

    async def _find_hnsw_candidates_for_seeds(
        self,
        seeds: Sequence[tuple[str, str, str, list[float]]],
        *,
        group_id: str,
        threshold: float,
        seen_pairs: set[tuple[str, str]],
        execute_query: Any,
        execute_query_raw: Any | None = None,
        scope_constraints: dict[str, dict[str, object | None]] | None = None,
        seed_spaces: dict[str, object] | None = None,
    ) -> list[DuplicatePair]:
        if not seeds:
            return []

        candidate_limit = max(2, min(self.config.batch_size, 100))
        if execute_query_raw is None and len(seeds) > 1:
            pairs: list[DuplicatePair] = []
            for seed in seeds:
                pairs.extend(
                    await self._find_hnsw_candidates_for_seed(
                        seed,
                        group_id=group_id,
                        threshold=threshold,
                        candidate_limit=candidate_limit,
                        seen_pairs=seen_pairs,
                        execute_query=execute_query,
                        scope_constraints=(scope_constraints or {}).get(seed[0]),
                        seed_space=(seed_spaces or {}).get(seed[0]),
                    )
                )
            return pairs

        # One result bucket per seed id. Callers pass each entity once; an id
        # given twice is read once, at its first position, as its last entry.
        unique: dict[str, tuple[str, str, str, list[float]]] = {}
        for seed in seeds:
            unique[seed[0]] = seed
        seeds = list(unique.values())
        pool = knn_overfetch_pool(candidate_limit, _POOL_OVERFETCH)

        def filtered(seed_id: str) -> bool:
            return self._filters_candidates((scope_constraints or {}).get(seed_id))

        async def read(
            batch: Sequence[tuple[str, str, str, list[float]]], *, walk_filters: bool
        ) -> dict[str, list[dict[str, Any]]]:
            statements: list[str] = []
            params: dict[str, Any] = {
                "group_id": group_id,
                "threshold": threshold,
            }
            for index, (seed_id, _seed_name, seed_type, seed_embedding) in enumerate(batch):
                seed_id_param = f"seed_id_{index}"
                seed_embedding_param = f"seed_embedding_{index}"
                limit_param = f"limit_{index}"
                walked, filters = self._candidate_clauses(
                    params,
                    seed_id_param=seed_id_param,
                    seed_type_param=f"seed_type_{index}",
                    scope=(scope_constraints or {}).get(seed_id),
                    scope_prefix=f"scope_{index}",
                    space=(seed_spaces or {}).get(seed_id),
                    space_param=f"seed_space_{index}",
                )
                # Without filters the walk is the filtered walk already.
                depth = candidate_limit if walk_filters or not filters else pool
                depth_knn_effort = knn_search_effort(depth, settings.graph_knn_ef)
                params[seed_id_param] = seed_id
                params[f"seed_type_{index}"] = seed_type
                params[seed_embedding_param] = seed_embedding
                params[limit_param] = depth
                statements.append(
                    _hnsw_candidate_statement(
                        walked,
                        filters,
                        walk_filters=walk_filters,
                        seed_column=f"${seed_id_param} AS seed_id, ",
                        bracket=f"<|{depth}, {depth_knn_effort}|>",
                        embedding_param=seed_embedding_param,
                        limit_param=limit_param,
                    )
                )
            found: dict[str, list[dict[str, Any]]] = {}
            for row in normalize_records(
                await (execute_query_raw or execute_query)(
                    "\n".join(statements),
                    **params,
                    _query_label="dedup.candidates.batch",
                )
            ):
                found.setdefault(str(row.get("seed_id") or ""), []).append(row)
            return found

        found = await read(seeds, walk_filters=False)
        # A pool that came back full at or above the threshold may have cut
        # off admitted rows; those seeds take the filtered walk (see
        # ``_hnsw_candidate_statement``).
        full = [seed for seed in seeds if filtered(seed[0]) and len(found.get(seed[0], ())) >= pool]
        if full:
            reread = await read(full, walk_filters=True)
            for seed in full:
                found[seed[0]] = reread.get(seed[0], [])

        pairs: list[DuplicatePair] = []
        for seed_id, seed_name, seed_type, _seed_embedding in seeds:
            for row in _admitted(found.get(seed_id, ()), candidate_limit):
                candidate = _dedup_candidate_from_row(row)
                if candidate is None:
                    continue
                candidate_id, candidate_name, candidate_type, similarity = candidate
                pair = self._candidate_pair(
                    seed_id=seed_id,
                    seed_name=seed_name,
                    seed_type=seed_type,
                    candidate_id=candidate_id,
                    candidate_name=candidate_name,
                    candidate_type=candidate_type,
                    similarity=similarity,
                    seen_pairs=seen_pairs,
                )
                if pair is not None:
                    pairs.append(pair)
        return pairs

    def _filters_candidates(
        self,
        scope: dict[str, object | None] | None,
    ) -> bool:
        """Whether a seed has candidate predicates that are kept out of the HNSW walk."""
        return bool(self.config.same_type_only or scope)

    def _candidate_clauses(
        self,
        params: dict[str, Any],
        *,
        seed_id_param: str,
        seed_type_param: str,
        scope: dict[str, object | None] | None,
        scope_prefix: str,
        space: object | None,
        space_param: str,
    ) -> tuple[list[str], list[str]]:
        """A seed's candidate predicates: those the HNSW walk tests, and the filters.

        The vector space stays in the walk, so candidates from another model
        nearer the seed cannot crowd out the ones in its own space. Type and
        scope are filters (see ``_hnsw_candidate_statement``).
        """
        walked = [
            "group_id = $group_id",
            f"uuid != ${seed_id_param}",
            "name_embedding != NONE",
        ]
        filters: list[str] = []
        if self.config.same_type_only:
            filters.append(f"entity_type = ${seed_type_param}")
        _append_scope_constraint_clauses(filters, params, scope, param_prefix=scope_prefix)
        if space is _UNSTAMPED:
            walked.append("attributes.embedding_metadata = NONE")
        elif space is not None:
            params[space_param] = space
            walked.append(vector_space_predicate("attributes.embedding_metadata", space_param))
        return walked, filters

    async def _find_hnsw_candidates_for_seed(
        self,
        seed: tuple[str, str, str, list[float]],
        *,
        group_id: str,
        threshold: float,
        candidate_limit: int,
        seen_pairs: set[tuple[str, str]],
        execute_query: Any,
        scope_constraints: dict[str, object | None] | None = None,
        seed_space: object | None = None,
    ) -> list[DuplicatePair]:
        seed_id, seed_name, seed_type, seed_embedding = seed
        params: dict[str, Any] = {
            "group_id": group_id,
            "seed_id": seed_id,
            "seed_embedding": seed_embedding,
            "threshold": threshold,
        }
        if self.config.same_type_only:
            params["seed_type"] = seed_type
        walked, filters = self._candidate_clauses(
            params,
            seed_id_param="seed_id",
            seed_type_param="seed_type",
            scope=scope_constraints,
            scope_prefix="scope",
            space=seed_space,
            space_param="seed_space",
        )
        pool = knn_overfetch_pool(candidate_limit, _POOL_OVERFETCH)

        async def read(*, walk_filters: bool) -> list[dict[str, Any]]:
            # Without filters the walk is the filtered walk already.
            depth = candidate_limit if walk_filters or not filters else pool
            depth_knn_effort = knn_search_effort(depth, settings.graph_knn_ef)
            return normalize_records(
                await execute_query(
                    _hnsw_candidate_statement(
                        walked,
                        filters,
                        walk_filters=walk_filters,
                        seed_column="",
                        bracket=f"<|{depth}, {depth_knn_effort}|>",
                        embedding_param="seed_embedding",
                        limit_param="limit",
                    ),
                    **params,
                    limit=depth,
                    _query_label="dedup.candidates",
                )
            )

        rows = await read(walk_filters=False)
        # A pool that came back full at or above the threshold may have cut
        # off admitted rows (see ``_hnsw_candidate_statement``).
        if filters and len(rows) >= pool:
            rows = await read(walk_filters=True)

        pairs: list[DuplicatePair] = []
        for row in _admitted(rows, candidate_limit):
            candidate = _dedup_candidate_from_row(row)
            if candidate is None:
                continue
            candidate_id, candidate_name, candidate_type, similarity = candidate
            pair = self._candidate_pair(
                seed_id=seed_id,
                seed_name=seed_name,
                seed_type=seed_type,
                candidate_id=candidate_id,
                candidate_name=candidate_name,
                candidate_type=candidate_type,
                similarity=similarity,
                seen_pairs=seen_pairs,
            )
            if pair is not None:
                pairs.append(pair)
        return pairs

    def _candidate_pair(
        self,
        *,
        seed_id: str,
        seed_name: str,
        seed_type: str,
        candidate_id: str,
        candidate_name: str,
        candidate_type: str,
        similarity: float,
        seen_pairs: set[tuple[str, str]],
    ) -> DuplicatePair | None:
        first_id, second_id = sorted((seed_id, candidate_id))
        pair_key = (first_id, second_id)
        if pair_key in seen_pairs:
            return None
        seen_pairs.add(pair_key)

        if self.config.same_type_only and seed_type != candidate_type:
            return None
        if self.config.min_name_overlap > 0:
            name_sim = jaccard_similarity(seed_name, candidate_name)
            if name_sim < self.config.min_name_overlap:
                return None

        return DuplicatePair(
            entity1_id=seed_id,
            entity2_id=candidate_id,
            similarity=similarity,
            entity1_name=seed_name,
            entity2_name=candidate_name,
            entity_type=seed_type,
        )
