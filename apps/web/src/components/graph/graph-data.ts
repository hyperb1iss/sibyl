import type { HierarchicalGraphResponse, RelatedEntitySummary } from '@/lib/api';

/** Everything one memory is connected to, drawn on the map right now or not. */
export function getRelatedEntities(
  id: string | null,
  graph: Pick<HierarchicalGraphResponse, 'nodes' | 'edges'> | undefined
): RelatedEntitySummary[] {
  if (!id || !graph) return [];

  const nodesById = new Map(graph.nodes.map(node => [node.id, node]));
  const related = new Map<string, RelatedEntitySummary>();
  for (const { source, target, type } of graph.edges) {
    if (source !== id && target !== id) continue;
    const otherId: string = source === id ? target : source;
    const other = nodesById.get(otherId);
    if (!other || otherId === id || related.has(otherId)) continue;
    related.set(otherId, {
      id: otherId,
      name: other.label || other.name || otherId,
      entity_type: other.type,
      relationship: type,
      direction: source === id ? 'outgoing' : 'incoming',
    });
  }
  return [...related.values()];
}
