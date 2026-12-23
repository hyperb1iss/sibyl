import { countOf } from '@/components/home/home-format';
import { getEntityLabel } from '@/lib/constants/entities';

interface GraphSummary {
  nodes: number;
  edges: number;
  areas: number;
  searchTerm: string;
  types: readonly string[];
  matches: number;
  /** The map holds only part of the graph, so a search can miss what is not on it. */
  isSample?: boolean;
}

/** What the map says first: how much is on it, or what the search came to. */
export function graphHeadline({
  nodes,
  edges,
  areas,
  searchTerm,
  types,
  matches,
  isSample = false,
}: GraphSummary): string {
  const term = searchTerm.trim();
  if (term) {
    if (matches === 0) return `nothing called ${term}${isSample ? ' on this map' : ''}.`;
    return `${countOf(matches, 'thing')} called ${term}.`;
  }
  if (types.length > 0) {
    return `${countOf(matches, types.length === 1 ? getEntityLabel(types[0]) : 'thing')}.`;
  }
  if (areas > 1) return `${countOf(nodes, 'thing')} in ${countOf(areas, 'area')}.`;
  if (edges === 0) return `${countOf(nodes, 'thing')}, not connected yet.`;
  return `${countOf(nodes, 'thing')}, ${countOf(edges, 'connection')}.`;
}
