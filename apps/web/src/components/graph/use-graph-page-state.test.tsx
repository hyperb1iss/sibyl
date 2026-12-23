import { act, renderHook, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { HierarchicalGraphResponse } from '@/lib/api';

const mocks = vi.hoisted(() => ({
  useHierarchicalGraph: vi.fn(),
  useProjects: vi.fn(),
  useProjectContext: vi.fn(),
  searchParams: new URLSearchParams(),
}));

vi.mock('@/lib/hooks', () => ({
  useHierarchicalGraph: mocks.useHierarchicalGraph,
  useProjects: mocks.useProjects,
}));
vi.mock('next/navigation', () => ({ useSearchParams: () => mocks.searchParams }));
vi.mock('@/lib/project-context', () => ({
  useProjectContext: mocks.useProjectContext,
}));

import { useGraphPageState } from './use-graph-page-state';

const response: HierarchicalGraphResponse = {
  nodes: [
    {
      id: 'node-a',
      name: 'Node A',
      label: 'Node A',
      type: 'task',
      color: '',
      summary: '',
      cluster_id: 'cluster-a',
    },
  ],
  edges: [],
  clusters: [
    {
      id: 'cluster-a',
      member_count: 1,
      level: 0,
      type_distribution: { task: 1 },
      dominant_type: 'task',
    },
  ],
  cluster_edges: [],
  total_nodes: 1,
  total_edges: 0,
};

const overview: NonNullable<HierarchicalGraphResponse['overview']> = {
  nodes: [
    {
      id: 'cluster:cluster-a',
      name: 'Cluster A',
      label: 'Cluster A',
      type: 'cluster',
      color: '',
      summary: '',
      cluster_id: 'cluster-a',
      aggregate: true,
      member_count: 1,
    },
  ],
  edges: [],
  clusters: response.clusters,
};
const withOverview: HierarchicalGraphResponse = { ...response, overview };

describe('useGraphPageState', () => {
  beforeEach(() => {
    mocks.searchParams = new URLSearchParams();
    window.history.replaceState(null, '', '/graph');
    mocks.useProjectContext.mockReturnValue({ selectedProjects: ['project-a'] });
    mocks.useProjects.mockReturnValue({
      data: {
        entities: [
          { id: 'project-a', name: 'Project A', metadata: {} },
          { id: 'shared', name: 'Shared', metadata: { is_shared: true } },
        ],
      },
    });
    mocks.useHierarchicalGraph.mockReturnValue({
      data: withOverview,
      isLoading: false,
      error: null,
    });
  });

  it('keeps all projects as the default and adds shared only in explicit focus mode', async () => {
    const { result } = renderHook(() => useGraphPageState());

    expect(mocks.useHierarchicalGraph).toHaveBeenCalledWith(
      expect.objectContaining({ projects: undefined, resolution: 'detail' })
    );
    expect(mocks.useHierarchicalGraph).not.toHaveBeenCalledWith(
      expect.objectContaining({ resolution: 'overview' })
    );
    expect(result.current.focusProjects).toBe(false);

    act(() => result.current.setFocusProjects(true));
    await waitFor(() => {
      expect(mocks.useHierarchicalGraph).toHaveBeenCalledWith(
        expect.objectContaining({ projects: ['project-a', 'shared'], resolution: 'detail' })
      );
    });

    act(() => result.current.setIncludeShared(false));
    await waitFor(() => {
      expect(mocks.useHierarchicalGraph).toHaveBeenCalledWith(
        expect.objectContaining({ projects: ['project-a'], resolution: 'detail' })
      );
    });
  });

  it.each(['bubble', 'legend'])(
    'keeps unsampled domains visible when clicked through the %s',
    target => {
      mocks.useHierarchicalGraph.mockReturnValue({
        data: { ...withOverview, nodes: [] },
        isLoading: false,
        error: null,
      });
      const { result } = renderHook(() => useGraphPageState());

      act(() => {
        if (target === 'bubble') result.current.handleNodeClick(result.current.graphData.nodes[0]);
        else result.current.handleClusterClick('cluster-a');
      });
      act(() => result.current.handleViewportChange(10, null));

      expect(result.current.expandedClusters.size).toBe(0);
      expect(result.current.graphData.nodes.map(node => node.id)).toEqual(['cluster:cluster-a']);
    }
  );

  it('clears cluster and node focus when the projects on the map change', async () => {
    const { result } = renderHook(() => useGraphPageState());

    act(() => result.current.handleClusterClick('cluster-a'));
    await waitFor(() => expect(result.current.selectedCluster).toBe('cluster-a'));
    act(() => result.current.handleNodeClick(response.nodes[0]));
    expect(result.current.selectedNodeId).toBe('node-a');

    act(() => result.current.setFocusProjects(true));
    await waitFor(() => {
      expect(result.current.selectedCluster).toBeNull();
      expect(result.current.selectedNodeId).toBeNull();
    });
  });

  it('opens a cluster the reader clicks and keeps it open across zoom changes', async () => {
    const { result } = renderHook(() => useGraphPageState());

    act(() => result.current.handleClusterClick('cluster-a'));
    await waitFor(() => expect([...result.current.expandedClusters]).toContain('cluster-a'));

    // Zooming back out to the domain map leaves a pinned cluster open.
    act(() => result.current.handleViewportChange(0.2, null));
    expect([...result.current.expandedClusters]).toContain('cluster-a');

    act(() => result.current.clearCluster());
    act(() => result.current.handleViewportChange(0.2, null));
    await waitFor(() => expect(result.current.expandedClusters.size).toBe(0));
  });

  it('reports the level name from how many clusters are open', async () => {
    const { result } = renderHook(() => useGraphPageState());

    expect(result.current.zoomLevel).toBe('domains');

    act(() => result.current.handleClusterClick('cluster-a'));
    await waitFor(() => expect(result.current.zoomLevel).not.toBe('domains'));
  });

  it('shows the loading state instead of the previous filter payload', () => {
    mocks.useHierarchicalGraph.mockReturnValue({
      data: withOverview,
      isLoading: false,
      isPlaceholderData: true,
      error: null,
    });
    const { result } = renderHook(() => useGraphPageState());

    expect(result.current.isLoading).toBe(true);
    expect(result.current.graphData.nodes).toHaveLength(0);
  });

  it('derives the level jumps from the bubbles on the map', () => {
    const { result } = renderHook(() => useGraphPageState());

    expect(result.current.zoomBounds.entity).toBeGreaterThan(0);
    expect(result.current.zoomBounds.domainCap).toBeLessThan(result.current.zoomBounds.entity ?? 0);
  });

  it('opens a tail cluster by opening the domain that hosts it', async () => {
    mocks.useHierarchicalGraph.mockReturnValue({
      data: {
        ...withOverview,
        nodes: [
          ...response.nodes,
          { ...response.nodes[0], id: 'node-t', name: 'Tail', cluster_id: 'tail' },
        ],
        edges: [{ source: 'node-t', target: 'node-a', type: 'relates_to' }],
        clusters: [...response.clusters, { ...response.clusters[0], id: 'tail' }],
      },
      isLoading: false,
      error: null,
    });
    const { result } = renderHook(() => useGraphPageState());

    act(() => result.current.handleClusterClick('tail'));
    await waitFor(() => expect([...result.current.expandedClusters]).toEqual(['cluster-a']));
    expect([...result.current.satelliteHosts]).toEqual(['cluster-a']);
    expect(result.current.selectedCluster).toBe('tail');
    expect(result.current.graphData.nodes.map(node => node.id).sort()).toEqual([
      'node-a',
      'node-t',
    ]);
  });

  it('keeps the memory in hand and the layout when only the kinds change', async () => {
    const { result } = renderHook(() => useGraphPageState());
    const key = result.current.graphRenderKey;
    act(() => result.current.handleNodeClick(response.nodes[0]));

    act(() => result.current.setSelectedTypes(['decision']));

    expect(result.current.selectedNodeId).toBe('node-a');
    expect(result.current.graphRenderKey).toBe(key);
    expect(result.current.graphData.matchCount).toBe(0);
  });

  it('opens a linked memory once the map has settled', async () => {
    mocks.searchParams = new URLSearchParams('selected=node-a');
    const { result } = renderHook(() => useGraphPageState());

    // The panel can open at once; the map waits for a layout to open the area in.
    expect(result.current.selectedNodeId).toBe('node-a');
    expect(result.current.selectedHostId).toBe('cluster:cluster-a');
    expect(result.current.focus).toBeNull();
    expect(result.current.expandedClusters.size).toBe(0);

    act(() => result.current.handleViewportChange(1, null));
    await waitFor(() => expect(result.current.focus?.id).toBe('node-a'));
    expect([...result.current.expandedClusters]).toEqual(['cluster-a']);
    expect(result.current.graphData.nodes.map(node => node.id)).toEqual(['node-a']);
  });

  it('keeps a linked memory open when the map does not hold it', async () => {
    mocks.searchParams = new URLSearchParams('selected=elsewhere');
    const { result } = renderHook(() => useGraphPageState());

    act(() => result.current.handleViewportChange(1, null));

    expect(result.current.selectedNodeId).toBe('elsewhere');
    expect(result.current.selectedInGraph).toBe(false);
    expect(result.current.focus).toBeNull();
  });

  it('writes the open memory to the address and takes it out again', () => {
    window.history.replaceState(null, '', '/graph?projects=all');
    const { result } = renderHook(() => useGraphPageState());

    act(() => result.current.handleNodeClick(response.nodes[0]));
    expect(window.location.search).toBe('?projects=all&selected=node-a');

    act(() => result.current.closeNodeDetails());
    expect(window.location.search).toBe('?projects=all');
  });

  it('goes through the matches one at a time', () => {
    mocks.useHierarchicalGraph.mockReturnValue({
      data: {
        ...withOverview,
        nodes: [
          ...response.nodes,
          { ...response.nodes[0], id: 'node-b', name: 'Node B', label: 'Node B' },
        ],
      },
      isLoading: false,
      error: null,
    });
    const { result } = renderHook(() => useGraphPageState());

    act(() => result.current.setSearchTerm('node'));
    act(() => result.current.revealNextMatch());
    expect(result.current.selectedNodeId).toBe('node-a');
    act(() => result.current.revealNextMatch());
    expect(result.current.selectedNodeId).toBe('node-b');
    act(() => result.current.revealNextMatch());
    expect(result.current.selectedNodeId).toBe('node-a');
  });

  it('asks the server for a kind when the map holds only part of the graph', () => {
    const sample = {
      ...withOverview,
      total_nodes: 3000,
      clusters: [{ ...response.clusters[0], type_distribution: { task: 240, decision: 2760 } }],
    };
    const tasks = { ...sample, total_nodes: 240 };
    mocks.useHierarchicalGraph.mockImplementation(params => ({
      data: params.types?.length ? tasks : sample,
      isLoading: false,
      error: null,
    }));
    const { result } = renderHook(() => useGraphPageState());
    const wholeKey = result.current.graphRenderKey;
    act(() => result.current.handleNodeClick(response.nodes[0]));

    act(() => result.current.setSelectedTypes(['task']));

    expect(result.current.selectedNodeId).toBe('node-a');
    expect(mocks.useHierarchicalGraph).toHaveBeenLastCalledWith(
      expect.objectContaining({ types: ['task'] }),
      { enabled: true }
    );
    expect(result.current.data).toBe(tasks);
    expect(result.current.graphRenderKey).not.toBe(wholeKey);
    expect(result.current.matchCount).toBe(240);
    expect(result.current.kinds).toEqual([
      { type: 'decision', count: 2760 },
      { type: 'task', count: 240 },
    ]);
  });

  it('lights a kind up in place when the whole graph is on the map', () => {
    const { result } = renderHook(() => useGraphPageState());
    const wholeKey = result.current.graphRenderKey;

    act(() => result.current.setSelectedTypes(['task']));

    expect(mocks.useHierarchicalGraph).toHaveBeenLastCalledWith(expect.anything(), {
      enabled: false,
    });
    expect(result.current.graphRenderKey).toBe(wholeKey);
    expect(result.current.matchCount).toBe(1);
  });
});
