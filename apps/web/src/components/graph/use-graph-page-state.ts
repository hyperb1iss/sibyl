'use client';

import { useSearchParams } from 'next/navigation';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { GRAPH_DEFAULTS } from '@/lib/constants/graph';
import { useHierarchicalGraph, useProjects } from '@/lib/hooks';
import { useProjectContext } from '@/lib/project-context';
import { getRelatedEntities } from './graph-data';
import type { GraphFocus, GraphNode } from './graph-types';
import {
  buildSemanticGraphData,
  collectClusters,
  findMatches,
  type GraphQuery,
} from './semantic-graph';
import {
  type ClusterExtent,
  countCollapsedInView,
  resolveExpandedClusters,
  resolveSatelliteHosts,
  type Viewport,
  zoomBoundsFor,
  zoomLevelName,
} from './semantic-zoom';

const sameSet = (a: ReadonlySet<string>, b: ReadonlySet<string>) =>
  a.size === b.size && [...a].every(id => b.has(id));

/** Mirrors the open memory in the address, so the view can be linked and reloaded. */
function writeSelection(id: string | null) {
  const url = new URL(window.location.href);
  if ((url.searchParams.get('selected') ?? null) === id) return;
  if (id) url.searchParams.set('selected', id);
  else url.searchParams.delete('selected');
  window.history.replaceState(null, '', url);
}

export function useGraphPageState() {
  const requestedId = useSearchParams().get('selected');
  const { selectedProjects } = useProjectContext();
  const { data: projectsData } = useProjects();
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(requestedId);
  const selectedRef = useRef(selectedNodeId);
  // A memory to open its area for and bring into view. It waits until the map
  // has settled: an area opened before that has no place to bloom from.
  const [revealId, setRevealId] = useState<string | null>(requestedId);
  const [focus, setFocus] = useState<GraphFocus | null>(null);
  // The map that has reported a camera, by render key.
  const [settledKey, setSettledKey] = useState<string | null>(null);
  const [selectedCluster, setSelectedCluster] = useState<string | null>(null);
  // Bubble clusters currently showing their members. Zoom drives this set; a
  // reader who opens one by hand pins it so panning away does not shut it.
  const [expandedClusters, setExpandedClusters] = useState<ReadonlySet<string>>(
    () => new Set<string>()
  );
  // A ref, because the canvas can report a camera between a pin and the render
  // that carries it, and must not shut what was just opened.
  const pinnedRef = useRef<ReadonlySet<string>>(new Set<string>());
  // Open clusters whose satellite communities are out too: one stage past
  // expansion, so a domain blooms into its members before its long tail.
  const [satelliteHosts, setSatelliteHosts] = useState<ReadonlySet<string>>(
    () => new Set<string>()
  );
  // Closed bubbles inside the viewport, which is what separates "mixed" from
  // "every domain in view is open" in the level readout.
  const [collapsedInView, setCollapsedInView] = useState(0);
  const [searchTerm, setSearchTerm] = useState('');
  const [selectedTypes, setSelectedTypes] = useState<string[]>([]);
  const search = useMemo<GraphQuery>(
    () => ({ term: searchTerm.trim(), types: selectedTypes }),
    [searchTerm, selectedTypes]
  );
  const [includeShared, setIncludeShared] = useState(true);
  const [focusProjects, setFocusProjects] = useState(false);
  const previousSelectedProjectsRef = useRef<string[]>(selectedProjects);

  const sharedProject = useMemo(() => {
    const projects = projectsData?.entities ?? [];
    return projects.find(project => {
      const meta = project.metadata ?? {};
      const slug = typeof meta.slug === 'string' ? meta.slug : '';
      const name = (project.name || '').toLowerCase();
      return Boolean(meta.is_shared) || slug === '_shared' || name === 'shared';
    });
  }, [projectsData?.entities]);
  const sharedProjectId = sharedProject?.id;
  const sharedProjectLabel = sharedProject?.name || 'Shared';
  const hasProjectSelection = selectedProjects.length > 0;

  useEffect(() => {
    if (!hasProjectSelection && focusProjects) {
      setFocusProjects(false);
    }
  }, [focusProjects, hasProjectSelection]);

  useEffect(() => {
    const previous = previousSelectedProjectsRef.current;
    const changed =
      previous.length !== selectedProjects.length ||
      previous.some((projectId, index) => selectedProjects[index] !== projectId);

    if (changed && selectedProjects.length > 0) {
      setFocusProjects(true);
    }

    previousSelectedProjectsRef.current = selectedProjects;
  }, [selectedProjects]);

  const projectFilter = useMemo(() => {
    if (!focusProjects || selectedProjects.length === 0) return undefined;
    const ids = new Set(selectedProjects);
    if (includeShared && sharedProjectId) {
      ids.add(sharedProjectId);
    }
    return Array.from(ids);
  }, [focusProjects, selectedProjects, includeShared, sharedProjectId]);

  const mapParams = {
    max_nodes: GRAPH_DEFAULTS.SEMANTIC_MAX_NODES,
    max_edges: GRAPH_DEFAULTS.MAX_EDGES,
    projects: projectFilter,
    resolution: 'detail',
  } as const;
  const wholeQuery = useHierarchicalGraph(mapParams);
  const whole = wholeQuery.isPlaceholderData ? undefined : wholeQuery.data;
  // A big graph arrives as a sample. The rest of a kind is not in it, so
  // picking kinds asks for those, where a complete map only lights them up.
  const isSample = whole ? whole.total_nodes > whole.nodes.length : false;
  const asksForKinds = isSample && selectedTypes.length > 0;
  const kindsQuery = useHierarchicalGraph(
    { ...mapParams, types: selectedTypes },
    { enabled: asksForKinds }
  );
  const query = asksForKinds ? kindsQuery : wholeQuery;

  const projectKey = projectFilter?.join(',') || 'all';
  // Expansion deliberately stays out of the render key: remounting the canvas
  // on every level change would throw away the layout that makes a bloom read
  // as one continuous move.
  const graphRenderKey = asksForKinds ? `${projectKey}:${selectedTypes.join(',')}` : projectKey;

  const select = useCallback((id: string | null) => {
    selectedRef.current = id;
    setSelectedNodeId(id);
    writeSelection(id);
  }, []);

  const reveal = useCallback(
    (id: string) => {
      select(id);
      setRevealId(id);
    },
    [select]
  );

  // A link to another memory while the map is already open.
  useEffect(() => {
    if (requestedId === selectedRef.current) return;
    selectedRef.current = requestedId;
    setSelectedNodeId(requestedId);
    setRevealId(requestedId);
  }, [requestedId]);

  // One request carries both levels: the detail sample with every node's
  // cluster_id, and inside it the domain map built from the same community
  // run. Fetching the map separately let the two straddle a cache refresh
  // and describe different clusterings, which no client rule can reconcile.
  // The query keeps the previous filter's payload as placeholder data while
  // the next one loads. Rendering it under the new key would lay out and pin
  // the old map, and the new one would then inherit its positions and its
  // bubble counts, so a filter change shows the loading state instead.
  const data = query.isPlaceholderData ? undefined : query.data;
  const isLoading = query.isLoading || Boolean(query.isPlaceholderData);
  const graphError = query.error;
  const retry = query.refetch;
  const detailData = data;
  const hierarchySource = useMemo(() => {
    const overview = detailData?.overview;
    return {
      overview:
        detailData && overview
          ? {
              ...detailData,
              nodes: overview.nodes,
              edges: overview.edges,
              clusters: overview.clusters,
              resolution: 'overview' as const,
            }
          : undefined,
      detail: detailData,
    };
  }, [detailData]);
  const semanticClusters = useMemo(() => collectClusters(hierarchySource), [hierarchySource]);
  // The unit of expansion: bubbles with something behind them. A bubble whose
  // members never made the detail sample has nothing to open into, so it
  // stays a bubble at every zoom and stays out of the level readout.
  const expandableClusters = useMemo(
    () => semanticClusters.filter(cluster => cluster.hasBubble && cluster.loadedMembers > 0),
    [semanticClusters]
  );
  const zoomBounds = useMemo(() => zoomBoundsFor(expandableClusters), [expandableClusters]);

  // d3-force writes positions onto the node objects it is handed, so the same
  // object has to come back on every rebuild for the layout to persist.
  const nodeCacheRef = useRef<Map<string, GraphNode>>(new Map());
  const graphData = useMemo(
    () =>
      buildSemanticGraphData({
        source: hierarchySource,
        clusters: semanticClusters,
        expanded: expandedClusters,
        satellites: satelliteHosts,
        query: search,
        nodeCache: nodeCacheRef.current,
      }),
    [hierarchySource, semanticClusters, expandedClusters, satelliteHosts, search]
  );

  // Another set of projects is another world, so neither the cached layout nor what was open
  // in it describes the new one. The first world keeps what its link asked for.
  // Other kinds are the same world drawn again, so the open memory stays open.
  const drawnRef = useRef({ graphRenderKey, projectKey });
  useEffect(() => {
    const drawn = drawnRef.current;
    if (drawn.graphRenderKey === graphRenderKey) return;
    drawnRef.current = { graphRenderKey, projectKey };
    nodeCacheRef.current = new Map();
    if (drawn.projectKey !== projectKey) select(null);
    setRevealId(null);
    setSelectedCluster(null);
    setExpandedClusters(new Set());
    setSatelliteHosts(new Set());
    pinnedRef.current = new Set();
  }, [graphRenderKey, projectKey, select]);

  // Mirrors for the viewport handler, which runs on every zoom tick and must
  // read the current sets without queuing a state updater to get at them.
  const expandedRef = useRef(expandedClusters);
  const satellitesRef = useRef(satelliteHosts);
  useEffect(() => {
    expandedRef.current = expandedClusters;
    satellitesRef.current = satelliteHosts;
  }, [expandedClusters, satelliteHosts]);

  const handleViewportChange = useCallback(
    (zoom: number, viewport: Viewport | null) => {
      setSettledKey(graphRenderKey);
      const cache = nodeCacheRef.current;
      const extents: ClusterExtent[] = expandableClusters.map(cluster => {
        const bubble = cluster.nodeId ? cache.get(cluster.nodeId) : undefined;
        const extent: ClusterExtent = { id: cluster.id, memberCount: cluster.memberCount };
        if (bubble?.x !== undefined) extent.x = bubble.x;
        if (bubble?.y !== undefined) extent.y = bubble.y;
        return extent;
      });

      const previous = expandedRef.current;
      const next = resolveExpandedClusters({
        clusters: extents,
        zoom,
        viewport,
        previous,
        pinned: pinnedRef.current,
      });
      setCollapsedInView(countCollapsedInView(extents, next, viewport));
      const nextSatellites = resolveSatelliteHosts({
        clusters: extents,
        zoom,
        viewport,
        expanded: next,
        previous: satellitesRef.current,
        pinned: pinnedRef.current,
      });
      if (!sameSet(nextSatellites, satellitesRef.current)) {
        satellitesRef.current = nextSatellites;
        setSatelliteHosts(nextSatellites);
      }
      if (sameSet(next, previous)) return;
      expandedRef.current = next;
      setExpandedClusters(next);
    },
    [expandableClusters, graphRenderKey]
  );

  const expandedCount = useMemo(
    () => expandableClusters.filter(cluster => expandedClusters.has(cluster.id)).length,
    [expandableClusters, expandedClusters]
  );
  // The map is what appears first, so the readout starts there while the
  // responses are still in flight rather than on what an empty graph would
  // be called.
  const zoomLevel = useMemo(
    () =>
      isLoading || !data
        ? 'domains'
        : zoomLevelName(expandedCount, collapsedInView, expandableClusters.length),
    [isLoading, data, expandedCount, collapsedInView, expandableClusters.length]
  );

  const expandedClusterLabels = useMemo(() => {
    const labels = new Map<string, string>();
    for (const cluster of semanticClusters) {
      if (cluster.hasBubble && expandedClusters.has(cluster.id)) {
        labels.set(cluster.id, cluster.label);
      }
    }
    return labels;
  }, [semanticClusters, expandedClusters]);

  // Pins land on bubble clusters. Opening a tail cluster from the legend
  // means opening the domain it lives in.
  const pinCluster = useCallback(
    (clusterId: string) => {
      const cluster = semanticClusters.find(item => item.id === clusterId);
      const target = cluster?.host ?? clusterId;
      if (!expandableClusters.some(item => item.id === target)) return;
      pinnedRef.current = new Set(pinnedRef.current).add(target);
      setExpandedClusters(previous => {
        const next = new Set(previous);
        next.add(target);
        expandedRef.current = next;
        return next;
      });
      setSatelliteHosts(previous => {
        const next = new Set(previous);
        next.add(target);
        satellitesRef.current = next;
        return next;
      });
    },
    [semanticClusters, expandableClusters]
  );

  useEffect(() => {
    if (!revealId || settledKey !== graphRenderKey || !detailData) return;
    setRevealId(null);
    const node = detailData.nodes.find(item => item.id === revealId);
    if (!node) return;
    if (node.cluster_id) pinCluster(node.cluster_id);
    setFocus(previous => ({ id: node.id, token: (previous?.token ?? 0) + 1 }));
  }, [revealId, settledKey, graphRenderKey, detailData, pinCluster]);

  const handleNodeClick = useCallback(
    (node: GraphNode) => {
      if (node.aggregate) {
        const clusterId = node.cluster_id || node.id;
        select(null);
        setSelectedCluster(clusterId);
        pinCluster(clusterId);
        return;
      }
      select(selectedRef.current === node.id ? null : node.id);
    },
    [select, pinCluster]
  );

  // Goes through the matches one at a time, best connected first.
  const revealNextMatch = useCallback(() => {
    const matches = findMatches(detailData, search);
    if (matches.length === 0) return;
    const current = matches.indexOf(selectedRef.current ?? '');
    reveal(matches[(current + 1) % matches.length]);
  }, [detailData, search, reveal]);

  const handleClusterClick = useCallback(
    (clusterId: string | null) => {
      if (clusterId) {
        setSelectedCluster(clusterId);
        pinCluster(clusterId);
      } else {
        setSelectedCluster(null);
        pinnedRef.current = new Set();
        setExpandedClusters(new Set());
        setSatelliteHosts(new Set());
      }
    },
    [pinCluster]
  );

  const clearCluster = useCallback(() => {
    setSelectedCluster(null);
    pinnedRef.current = new Set();
  }, []);
  const closeNodeDetails = useCallback(() => select(null), [select]);

  const selectedNodeRelated = useMemo(
    () => getRelatedEntities(selectedNodeId, detailData),
    [detailData, selectedNodeId]
  );
  const selectedNode = useMemo(
    () => detailData?.nodes.find(node => node.id === selectedNodeId),
    [detailData, selectedNodeId]
  );
  // The closed area a selected memory is inside of, so the map can still say
  // where it is.
  const selectedHostId = useMemo(() => {
    const cluster = semanticClusters.find(item => item.id === selectedNode?.cluster_id);
    const host = cluster?.host ? semanticClusters.find(item => item.id === cluster.host) : cluster;
    return host?.nodeId ?? null;
  }, [semanticClusters, selectedNode]);

  const areas = useMemo(
    () =>
      semanticClusters
        .filter(cluster => cluster.hasBubble)
        .sort((a, b) => b.memberCount - a.memberCount),
    [semanticClusters]
  );

  const kinds = useMemo(() => {
    const counts = new Map<string, number>();
    for (const cluster of whole?.clusters ?? []) {
      for (const [type, count] of Object.entries(cluster.type_distribution ?? {})) {
        counts.set(type, (counts.get(type) ?? 0) + count);
      }
    }
    return [...counts]
      .map(([type, count]) => ({ type, count }))
      .sort((a, b) => b.count - a.count || a.type.localeCompare(b.type));
  }, [whole]);
  const matchCount = searchTerm.trim()
    ? graphData.matchCount
    : kinds.reduce((sum, { type, count }) => sum + (selectedTypes.includes(type) ? count : 0), 0);

  return {
    data,
    isLoading,
    graphError,
    retry,
    graphData,
    graphRenderKey,
    zoomLevel,
    zoomBounds,
    expandedClusters,
    satelliteHosts,
    expandedClusterLabels,
    semanticClusters,
    selectedNodeId,
    selectedInGraph: Boolean(selectedNode),
    selectedHostId,
    selectedCluster,
    selectedNodeRelated,
    focus,
    areas,
    kinds,
    isSample,
    matchCount,
    searchTerm,
    selectedTypes,
    includeShared,
    focusProjects,
    sharedProjectLabel,
    canToggleShared: Boolean(sharedProjectId && selectedProjects.length > 0 && focusProjects),
    canToggleFocus: hasProjectSelection,
    focusedProjectCount: selectedProjects.length,
    setSearchTerm,
    setSelectedTypes,
    setIncludeShared,
    setFocusProjects,
    handleViewportChange,
    handleNodeClick,
    handleClusterClick,
    clearCluster,
    closeNodeDetails,
    reveal,
    revealNextMatch,
  };
}
