"""Public community graph contracts.

Implementation lives in responsibility-specific modules. Private helpers stay
with their canonical owners so this facade remains an intentional public API.
"""

from sibyl_core.services.graph_community_detection import (
    detect_communities,
    detect_communities_louvain,
    export_to_networkx,
    link_hierarchy,
    partition_to_communities,
)
from sibyl_core.services.graph_community_hierarchy import (
    GRAPH_LOD_CACHE,
    GRAPH_LOD_CACHE_TTL,
    HIERARCHICAL_CACHE,
    HIERARCHICAL_CACHE_TTL,
    get_hierarchical_graph,
)
from sibyl_core.services.graph_community_models import (
    GRAPH_RESOLUTION_DETAIL,
    GRAPH_RESOLUTION_OVERVIEW,
    CommunityConfig,
    DetectedCommunity,
    GraphSnapshot,
    HierarchicalGraphData,
)
from sibyl_core.services.graph_community_selection import (
    DETECTION_MAX_ENTITIES,
    DETECTION_MAX_RELATIONSHIPS,
    OVERVIEW_MAX_CLUSTERS,
    OVERVIEW_NODE_THRESHOLD,
)
from sibyl_core.services.graph_community_snapshot import (
    GRAPH_SNAPSHOT_CACHE,
    GRAPH_SNAPSHOT_CACHE_TTL,
    GRAPH_SNAPSHOT_LOADS,
)

__all__ = [
    "DETECTION_MAX_ENTITIES",
    "DETECTION_MAX_RELATIONSHIPS",
    "GRAPH_LOD_CACHE",
    "GRAPH_LOD_CACHE_TTL",
    "GRAPH_RESOLUTION_DETAIL",
    "GRAPH_RESOLUTION_OVERVIEW",
    "GRAPH_SNAPSHOT_CACHE",
    "GRAPH_SNAPSHOT_CACHE_TTL",
    "GRAPH_SNAPSHOT_LOADS",
    "HIERARCHICAL_CACHE",
    "HIERARCHICAL_CACHE_TTL",
    "OVERVIEW_MAX_CLUSTERS",
    "OVERVIEW_NODE_THRESHOLD",
    "CommunityConfig",
    "DetectedCommunity",
    "GraphSnapshot",
    "HierarchicalGraphData",
    "detect_communities",
    "detect_communities_louvain",
    "export_to_networkx",
    "get_hierarchical_graph",
    "link_hierarchy",
    "partition_to_communities",
]
