import type { HierarchicalEdge, HierarchicalNode } from '@/lib/api';
import type { Honeycomb } from './honeycomb';

export interface GraphNode extends HierarchicalNode {
  x?: number;
  y?: number;
  fx?: number;
  fy?: number;
  /** Solid fill for the node's kind. */
  fill?: string;
  /** Corner radius in graph units, from how connected the node is. */
  radius?: number;
  /** What an area holds, as cells. Only on aggregates. */
  honeycomb?: Honeycomb;
  /** The open area a member is drawn in, which for a hosted one is its host. */
  areaId?: string;
  degree?: number;
  isProject?: boolean;
  /** Is what the reader is looking for, or an area with some of it inside. */
  isSearchMatch?: boolean;
  zIndex?: number;
  /**
   * Where the member's domain bubble sat when it opened. A weak pull toward
   * it keeps an opened cluster inside its own territory instead of flinging
   * members across the map.
   */
  clusterAnchor?: { x: number; y: number; radius: number };
}

// d3-force mutates source/target from string IDs to node objects at runtime.
export interface GraphLink extends Omit<HierarchicalEdge, 'source' | 'target'> {
  source: string | number | GraphNode;
  target: string | number | GraphNode;
}

export interface GraphData {
  nodes: GraphNode[];
  links: GraphLink[];
  maxDegree: number;
  /** Matches anywhere in the graph, drawn or inside a closed area. */
  matchCount: number;
}

/** A node the camera should go to. The token makes a repeated request a new one. */
export interface GraphFocus {
  id: string;
  token: number;
}

export interface KnowledgeGraphRef {
  zoomIn: () => void;
  zoomOut: () => void;
  /** Fly to the zoom that shows a whole level. */
  zoomToLevel: (level: 'domains' | 'entities') => void;
  /** Fly to one area, close enough that it stays open. */
  flyToArea: (areaId: string) => void;
}
