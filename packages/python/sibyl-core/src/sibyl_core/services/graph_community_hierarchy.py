"""Hierarchical and level-of-detail community graph traversal."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from sibyl_core.models.entities import Entity, Relationship
from sibyl_core.services.graph_community_detection import _detect_communities_from_graph
from sibyl_core.services.graph_community_models import (
    GRAPH_RESOLUTION_DETAIL,
    GRAPH_RESOLUTION_OVERVIEW,
    CommunityConfig,
    GraphSnapshot,
    HierarchicalGraphData,
    OverviewLevel,
)
from sibyl_core.services.graph_community_selection import (
    _NOISE_RELATIONSHIP_TYPES,
    DETECTION_MAX_ENTITIES,
    DETECTION_MAX_RELATIONSHIPS,
    _build_cluster_detail_graph_from_snapshot,
    _build_overview_graph_from_snapshot,
    _connection_counts,
    _focused_entity_ids,
    _lod_cache_key,
    _snapshot_to_networkx,
)
from sibyl_core.services.graph_community_snapshot import (
    BoundedTTLCache,
    _get_visible_graph_snapshot,
    _reader_cache_key,
    _ReaderCacheKey,
    _snapshot_fingerprint,
)
from sibyl_core.services.graph_compute import compute_rows, graph_build, off_loop

log = structlog.get_logger()

HIERARCHICAL_CACHE_TTL = timedelta(minutes=5)
HIERARCHICAL_CACHE_SIZE = 128
HIERARCHICAL_CACHE: BoundedTTLCache[
    tuple[str, _ReaderCacheKey],
    tuple[datetime, str, dict[str, str], list[dict[str, Any]]],
] = BoundedTTLCache(maxsize=HIERARCHICAL_CACHE_SIZE, ttl=HIERARCHICAL_CACHE_TTL)
GRAPH_LOD_CACHE_TTL = timedelta(minutes=2)
GRAPH_LOD_CACHE_SIZE = 256
GRAPH_LOD_CACHE: BoundedTTLCache[tuple[Any, ...], tuple[datetime, str, HierarchicalGraphData]] = (
    BoundedTTLCache(maxsize=GRAPH_LOD_CACHE_SIZE, ttl=GRAPH_LOD_CACHE_TTL)
)


@graph_build
async def get_hierarchical_graph(
    client: Any,
    organization_id: str,
    project_ids: list[str] | None = None,
    entity_types: list[str] | None = None,
    max_nodes: int = 1000,
    max_edges: int = 5000,
    resolution: str = GRAPH_RESOLUTION_DETAIL,
    cluster_id: str | None = None,
    *,
    principal_id: str | None = None,
    accessible_projects: set[str] | None = None,
    allowed_memory_scope_keys: set[str] | None = None,
    accessible_teams: set[str] | None = None,
    accessible_delegations: set[str] | None = None,
) -> HierarchicalGraphData:
    """Get graph data with cluster assignments for rich visualization.

    Returns actual nodes and edges (not aggregated bubbles) with each node
    assigned to a cluster based on Louvain community detection.

    Args:
        client: Graph client.
        organization_id: Organization UUID.
        project_ids: Optional list of project IDs to filter by.
        entity_types: Optional list of entity types to filter by.
        max_nodes: Maximum nodes to return (will sample if exceeded).
        max_edges: Maximum edges to return.
        principal_id: Reader the graph is authorized as.
        accessible_projects: Graph project IDs the reader is a member of.

    Returns:
        HierarchicalGraphData with nodes, edges, and cluster metadata.
    """
    log.info(
        "get_hierarchical_graph_start",
        org_id=organization_id,
        max_nodes=max_nodes,
        projects=project_ids,
        types=entity_types,
        resolution=resolution,
        cluster_id=cluster_id,
    )

    cache_key = _lod_cache_key(
        organization_id=organization_id,
        project_ids=project_ids,
        entity_types=entity_types,
        resolution=resolution,
        cluster_id=cluster_id,
        max_nodes=max_nodes,
        max_edges=max_edges,
        principal_id=principal_id,
        accessible_projects=accessible_projects,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
    )
    # Load the whole graph (within analytic caps) for detection and selection.
    # max_nodes/max_edges are render budgets applied later, never here — capping
    # the snapshot is what produced the disconnected starfield.
    snapshot = await _get_visible_graph_snapshot(
        client,
        organization_id,
        principal_id=principal_id,
        accessible_projects=accessible_projects,
        allowed_memory_scope_keys=allowed_memory_scope_keys,
        accessible_teams=accessible_teams,
        accessible_delegations=accessible_delegations,
        max_entities=DETECTION_MAX_ENTITIES,
        max_relationships=DETECTION_MAX_RELATIONSHIPS,
    )
    # A built reader snapshot already carries its fingerprint.
    fingerprint = snapshot.fingerprint or await off_loop(_snapshot_fingerprint, snapshot)
    cached_lod = GRAPH_LOD_CACHE.get(cache_key)
    if cached_lod is not None:
        cached_at, cached_fingerprint, data = cached_lod
        if (
            cached_fingerprint == fingerprint
            and datetime.now(UTC) - cached_at < GRAPH_LOD_CACHE_TTL
        ):
            log.info(
                "graph_lod_cache_hit",
                org_id=organization_id,
                resolution=resolution,
                cluster_id=cluster_id,
            )
            return data

    entities = snapshot.entities
    rows = len(entities) + len(snapshot.relationships)
    relationships, total_node_count, total_edge_count = await compute_rows(
        rows, _structural_totals, snapshot, project_ids=project_ids, entity_types=entity_types
    )
    log.info(
        "graph_totals_queried",
        total_nodes=total_node_count,
        total_edges=total_edge_count,
        filtered_by_projects=bool(project_ids),
    )

    # Check cache for community detection (expensive operation). Detection runs
    # on the reader's visible subgraph, so its key carries the reader too.
    community_cache_key = (
        organization_id,
        _reader_cache_key(
            principal_id,
            accessible_projects,
            allowed_memory_scope_keys,
            accessible_teams,
            accessible_delegations,
        ),
    )
    node_to_cluster: dict[str, str] = {}
    clusters_meta: list[dict[str, Any]] = []

    if community_cache_key in HIERARCHICAL_CACHE:
        cached_at, cached_fingerprint, cached_clusters, cached_meta = HIERARCHICAL_CACHE[
            community_cache_key
        ]
        if (
            cached_fingerprint == fingerprint
            and datetime.now(UTC) - cached_at < HIERARCHICAL_CACHE_TTL
        ):
            log.info("hierarchical_cache_hit", org_id=organization_id)
            node_to_cluster = cached_clusters
            clusters_meta = cached_meta
        else:
            log.debug("hierarchical_cache_expired", org_id=organization_id)

    # Run community detection if not cached
    if not node_to_cluster:
        try:
            detected = await compute_rows(rows, _detect_clusters, entities, relationships)
            if detected:
                for community in detected:
                    for member_id in community.member_ids:
                        node_to_cluster[member_id] = community.id
                clusters_meta = [
                    {"id": c.id, "member_count": c.member_count, "level": c.level} for c in detected
                ]
                log.info(
                    "community_detection_success",
                    clusters=len(detected),
                    assigned_nodes=len(node_to_cluster),
                )
                # Cache the result
                HIERARCHICAL_CACHE[community_cache_key] = (
                    datetime.now(UTC),
                    fingerprint,
                    node_to_cluster,
                    clusters_meta,
                )
            else:
                log.warning("community_detection_empty", msg="no communities detected")
        except ImportError:
            log.warning("networkx_not_available", msg="community detection unavailable")
        except Exception as e:
            log.warning("community_detection_failed", error=str(e))

    data = await compute_rows(
        rows,
        _render_levels,
        entities,
        relationships,
        node_to_cluster,
        clusters_meta,
        resolution=resolution,
        cluster_id=cluster_id,
        project_ids=project_ids,
        entity_types=entity_types,
        max_nodes=max_nodes,
        max_edges=max_edges,
    )

    if (project_ids or entity_types) and total_node_count == 0 and data.displayed_nodes > 0:
        total_node_count = data.displayed_nodes
    if (project_ids or entity_types) and total_edge_count == 0 and data.displayed_edges > 0:
        total_edge_count = data.displayed_edges

    data.total_nodes = total_node_count
    data.total_edges = total_edge_count
    # Land on the project/task/memory node graph; the domain map is an opt-in lens.
    data.recommended_resolution = GRAPH_RESOLUTION_DETAIL

    log.info(
        "get_hierarchical_graph_complete",
        total_nodes=data.total_nodes,
        total_edges=data.total_edges,
        displayed_nodes=data.displayed_nodes,
        displayed_edges=data.displayed_edges,
        clusters=len(data.clusters),
        resolution=data.resolution,
        cluster_id=cluster_id,
    )

    GRAPH_LOD_CACHE[cache_key] = (datetime.now(UTC), fingerprint, data)
    return data


def _structural_totals(
    snapshot: GraphSnapshot,
    *,
    project_ids: list[str] | None,
    entity_types: list[str] | None,
) -> tuple[list[Relationship], int, int]:
    """The structural edges, and the focused node and edge totals they span."""
    # Build from structural edges only — drop the MENTIONS hairball so projects
    # and their tasks/memory are the visible structure. Totals reflect this
    # focused graph, not the raw edge count.
    relationships = [
        relationship
        for relationship in snapshot.relationships
        if relationship.relationship_type not in _NOISE_RELATIONSHIP_TYPES
    ]
    totals_focused = _focused_entity_ids(
        snapshot.entities,
        relationships,
        project_ids=project_ids,
        entity_types=entity_types,
    )
    degrees = _connection_counts(snapshot.entities, relationships, project_ids=project_ids)
    total_node_count = sum(1 for entity_id in totals_focused if degrees[entity_id] > 0)
    total_edge_count = sum(
        1
        for relationship in relationships
        if relationship.source_id in totals_focused and relationship.target_id in totals_focused
    )
    return relationships, total_node_count, total_edge_count


def _detect_clusters(entities: list[Entity], relationships: list[Relationship]):
    return _detect_communities_from_graph(
        _snapshot_to_networkx(entities, relationships),
        config=CommunityConfig(
            resolutions=[1.0], min_community_size=2, max_levels=1, store_in_graph=False
        ),
    )


def _render_levels(
    entities: list[Entity],
    relationships: list[Relationship],
    node_to_cluster: dict[str, str],
    clusters_meta: list[dict[str, Any]],
    *,
    resolution: str,
    cluster_id: str | None,
    project_ids: list[str] | None,
    entity_types: list[str] | None,
    max_nodes: int,
    max_edges: int,
) -> HierarchicalGraphData:
    if resolution == GRAPH_RESOLUTION_OVERVIEW:
        return _build_overview_graph_from_snapshot(
            entities,
            relationships,
            node_to_cluster,
            clusters_meta,
            project_ids=project_ids,
            entity_types=entity_types,
            max_nodes=max_nodes,
            max_edges=max_edges,
        )
    data = _build_cluster_detail_graph_from_snapshot(
        entities,
        relationships,
        node_to_cluster,
        clusters_meta,
        cluster_id=cluster_id,
        project_ids=project_ids,
        entity_types=entity_types,
        max_nodes=max_nodes,
        max_edges=max_edges,
    )
    # Semantic zoom composes the domain map with this sample. Built here
    # from the same snapshot and clustering, the two levels share cluster
    # ids by construction; fetched separately they can straddle a cache
    # refresh and describe two different runs.
    if cluster_id is None:
        overview = _build_overview_graph_from_snapshot(
            entities,
            relationships,
            node_to_cluster,
            clusters_meta,
            project_ids=project_ids,
            entity_types=entity_types,
            max_nodes=max_nodes,
            max_edges=max_edges,
        )
        data.overview = OverviewLevel(
            nodes=overview.nodes,
            edges=overview.edges,
            clusters=overview.clusters,
        )
    return data
