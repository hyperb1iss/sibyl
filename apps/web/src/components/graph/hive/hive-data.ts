import { pluralKind } from '@/components/entities/kinds';
import type { GraphMap } from '@/lib/api/graph';

/**
 * Everything on the map, one array per column. A map holds tens of thousands
 * of cells, and columns go to the GPU and to a layout as they are.
 */
export interface HiveData {
  ids: string[];
  names: string[];
  kinds: string[];
  /** Index into `kinds`. */
  kind: Uint8Array;
  /** The last one stands for whatever has no project. */
  projects: Named[];
  /** Index into `projects`. */
  project: Uint16Array;
  /** The last one stands for whoever is not known. */
  people: Named[];
  /** Index into `people`. */
  person: Uint16Array;
  /** When each was saved, in milliseconds. */
  born: Float64Array;
  /** How often agents have recalled each. */
  recalled: Uint32Array;
  /** Pairs of indexes, flattened: from, to, from, to. */
  links: Uint32Array;
}

export interface Named {
  id: string;
  name: string;
}

export type Grouping = 'project' | 'kind' | 'person' | 'week';

export const NO_PROJECT: Named = { id: '', name: 'no project' };
export const UNKNOWN_PERSON: Named = { id: '', name: 'unknown' };

/** Reads the server's columns, giving a missing project or person a place of its own. */
export function hiveFrom(map: GraphMap): HiveData {
  const orLast = (column: number[], last: number) =>
    Uint16Array.from(column, index => (index < 0 ? last : index));
  return {
    ids: map.ids,
    names: map.names,
    kinds: map.kinds,
    kind: Uint8Array.from(map.kind),
    projects: [...map.projects, NO_PROJECT],
    project: orLast(map.project, map.projects.length),
    people: [...map.people, UNKNOWN_PERSON],
    person: orLast(map.person, map.people.length),
    born: Float64Array.from(map.born, seconds => seconds * 1000),
    recalled: Uint32Array.from(map.recalled),
    links: Uint32Array.from(map.links),
  };
}

/** The territories a grouping has, by the index its column holds. */
export function groupsNamed(data: HiveData, grouping: Exclude<Grouping, 'week'>): Named[] {
  if (grouping === 'project') return data.projects;
  if (grouping === 'person') return data.people;
  return data.kinds.map(kind => ({ id: kind, name: pluralKind(kind) }));
}

/** Who touches whom, as one flat list with an offset per cell. */
export interface Neighbors {
  start: Uint32Array;
  list: Uint32Array;
}

export function neighborsOf({ ids, links }: Pick<HiveData, 'ids' | 'links'>): Neighbors {
  const start = new Uint32Array(ids.length + 1);
  for (const end of links) start[end + 1]++;
  for (let index = 0; index < ids.length; index++) start[index + 1] += start[index];
  const next = start.slice();
  const list = new Uint32Array(links.length);
  for (let pair = 0; pair < links.length; pair += 2) {
    list[next[links[pair]]++] = links[pair + 1];
    list[next[links[pair + 1]]++] = links[pair];
  }
  return { start, list };
}
