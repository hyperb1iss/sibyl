import { describe, expect, it } from 'vitest';
import type { HierarchicalGraphResponse } from '@/lib/api';
import { getRelatedEntities } from './graph-data';

const graphResponse: HierarchicalGraphResponse = {
  nodes: [
    {
      id: 'alpha',
      name: 'Alpha',
      label: 'Alpha',
      type: 'project',
      color: '',
      summary: '',
      cluster_id: 'cluster-a',
    },
    {
      id: 'beta',
      name: 'Beta',
      label: 'Beta',
      type: 'task',
      color: '',
      summary: '',
      cluster_id: 'cluster-b',
    },
    {
      id: 'gamma',
      name: 'Gamma',
      label: 'Gamma',
      type: 'pattern',
      color: '',
      summary: '',
      cluster_id: 'cluster-a',
    },
    {
      id: 'delta',
      name: 'Delta',
      label: 'Delta',
      type: 'note',
      color: '',
      summary: '',
      cluster_id: 'cluster-c',
    },
  ],
  edges: [
    { source: 'alpha', target: 'beta', type: 'contains' },
    { source: 'beta', target: 'alpha', type: 'duplicate' },
    { source: 'alpha', target: 'gamma', type: 'relates_to' },
    { source: 'beta', target: 'delta', type: 'blocks' },
  ],
  clusters: [
    {
      id: 'cluster-a',
      member_count: 2,
      level: 0,
      type_distribution: { project: 1, pattern: 1 },
      dominant_type: 'project',
    },
    {
      id: 'cluster-b',
      member_count: 1,
      level: 0,
      type_distribution: { task: 1 },
      dominant_type: 'task',
    },
  ],
  cluster_edges: [],
  total_nodes: 4,
  total_edges: 3,
};

describe('getRelatedEntities', () => {
  it('names each neighbor once, with the direction of its first connection', () => {
    expect(getRelatedEntities('alpha', graphResponse)).toEqual([
      {
        id: 'beta',
        name: 'Beta',
        entity_type: 'task',
        relationship: 'contains',
        direction: 'outgoing',
      },
      {
        id: 'gamma',
        name: 'Gamma',
        entity_type: 'pattern',
        relationship: 'relates_to',
        direction: 'outgoing',
      },
    ]);
    expect(getRelatedEntities('delta', graphResponse)).toMatchObject([
      { id: 'beta', direction: 'incoming' },
    ]);
  });

  it('has nothing to say without a selection or a graph', () => {
    expect(getRelatedEntities(null, graphResponse)).toEqual([]);
    expect(getRelatedEntities('alpha', undefined)).toEqual([]);
  });
});
