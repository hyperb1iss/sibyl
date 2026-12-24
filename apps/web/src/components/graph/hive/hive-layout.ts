import { type Grouping, groupsNamed, type HiveData, type Named } from './hive-data';

/*
 * Where every cell goes. There is no simulation: a layout is worked out once,
 * from sizes and dates, so a map looks the same each time it opens.
 *
 * Cells are flat-top hexagons with corner radius 1 on one shared lattice.
 * That makes a ring of cells a pointy-top hexagon, the shape of the logo.
 */

const SQRT3 = Math.sqrt(3);
/** Axial steps around a ring, starting from its top corner. */
const STEPS = [
  [1, 0],
  [0, 1],
  [-1, 1],
  [-1, 0],
  [0, -1],
  [1, -1],
] as const;
/** How much of a territory's radius its name gets. */
const HOLE = 0.44;
/** Below this many cells there is no room for a hole. */
const SOLID = 37;
/** Empty rings between two territories. */
const MOAT = 2;
/** Turn from one ring to the next, as a share of a full turn. */
const TWIST = 0.0065;

export interface Territory {
  /** The project or person, the kind's name, or the day a week starts. */
  id: string;
  name: string;
  count: number;
  x: number;
  y: number;
  /** Reach from the middle, in cell radii. */
  outer: number;
  /** Reach of the hole the name sits in. */
  hole: number;
}

export interface Arrangement {
  grouping: Grouping;
  x: Float32Array;
  y: Float32Array;
  /** Whether a cell is on the map at all. */
  shown: Uint8Array;
  /** Which territory each cell is in, by position in `territories`. */
  home: Int32Array;
  territories: Territory[];
  bounds: { minX: number; minY: number; maxX: number; maxY: number };
  /** The cell at a point on the map. */
  at: (x: number, y: number) => number | null;
}

const toX = (q: number) => 1.5 * q;
const toY = (q: number, r: number) => SQRT3 * (r + q / 2);
const cellKey = (q: number, r: number) => (q + 32768) * 65536 + (r + 32768);
const distance = (q: number, r: number) => (Math.abs(q) + Math.abs(r) + Math.abs(q + r)) / 2;

/** The lattice cell under a point. */
export function cellAt(x: number, y: number): { q: number; r: number } {
  const q = x / 1.5;
  const r = y / SQRT3 - q / 2;
  let roundQ = Math.round(q);
  let roundR = Math.round(r);
  const roundS = Math.round(-q - r);
  const offQ = Math.abs(roundQ - q);
  const offR = Math.abs(roundR - r);
  const offS = Math.abs(roundS + q + r);
  if (offQ > offR && offQ > offS) roundQ = -roundR - roundS;
  else if (offR > offS) roundR = -roundQ - roundS;
  return { q: roundQ, r: roundR };
}

const ringSize = (ring: number) => (ring === 0 ? 1 : 6 * ring);

/** The first and last ring that hold `count` cells around a hole. */
export function ringsFor(count: number): { first: number; last: number } {
  for (let last = 0; ; last++) {
    const first = count < SOLID ? 0 : Math.max(1, Math.round(last * HOLE));
    let room = 0;
    for (let ring = first; ring <= last; ring++) room += ringSize(ring);
    if (room >= count) return { first, last };
  }
}

/** Cells of one ring in clockwise order from the top. */
function ringCells(ring: number): [number, number][] {
  if (ring === 0) return [[0, 0]];
  const cells: [number, number][] = [];
  let q = 0;
  let r = -ring;
  for (const [stepQ, stepR] of STEPS) {
    for (let step = 0; step < ring; step++) {
      cells.push([q, r]);
      q += stepQ;
      r += stepR;
    }
  }
  return cells;
}

/**
 * Splits members, oldest first, into rings from the hole outward, and gives
 * every ring one arc per kind. Arcs follow the mix of their time, smoothed over
 * the rings around them, so each kind reads as a band that widens and narrows.
 */
export function ringOrder(
  members: number[],
  kindOf: (index: number) => number,
  first: number,
  last: number
): number[][] {
  const total = members.length;
  const queues = new Map<number, { index: number; rank: number }[]>();
  members.forEach((index, rank) => {
    const kind = kindOf(index);
    const queue = queues.get(kind);
    if (queue) queue.push({ index, rank });
    else queues.set(kind, [{ index, rank }]);
  });
  const kinds = [...queues].sort(([left], [right]) => left - right);
  const taken = kinds.map(() => 0);
  const before = (queue: { rank: number }[], rank: number) => {
    let low = 0;
    let high = queue.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (queue[middle].rank < rank) low = middle + 1;
      else high = middle;
    }
    return low;
  };

  const rings: number[][] = [];
  let placed = 0;
  for (let ring = first; ring <= last; ring++) {
    const room = Math.min(ringSize(ring), total - placed);
    const end = placed + room;
    const reach = Math.min(total * 0.12, end, total - end);
    const wanted = kinds.map(([, queue], slot) => {
      let sum = 0;
      for (let sample = -4; sample <= 4; sample++) {
        sum += before(queue, end + (sample / 4) * reach);
      }
      return Math.max(0, Math.min(queue.length, sum / 9) - taken[slot]);
    });
    const share = wanted.map(Math.floor);
    let rest = room - share.reduce((sum, count) => sum + count, 0);
    const byRemainder = wanted
      .map((want, slot) => ({ slot, over: want - share[slot] }))
      .sort((a, b) => b.over - a.over);
    for (let turn = 0; rest !== 0; turn++) {
      const { slot } = byRemainder[turn % byRemainder.length];
      const left = kinds[slot][1].length - taken[slot] - share[slot];
      if (rest > 0 && left > 0) {
        share[slot]++;
        rest--;
      } else if (rest < 0 && share[slot] > 0) {
        share[slot]--;
        rest++;
      }
    }
    rings.push(
      kinds.flatMap(([, queue], slot) => {
        const from = taken[slot];
        taken[slot] += share[slot];
        return queue.slice(from, taken[slot]).map(item => item.index);
      })
    );
    placed = end;
  }
  return rings;
}

/** Side of a square of the map that remembers what stands on it, in cells. */
const PATCH = 12;

/** Which hexagons are near a cell, so that a new one is only held against those. */
class Neighborhood {
  private readonly patches = new Map<number, Spot[]>();

  add(spot: Spot) {
    const near = spot.reach + MOAT;
    for (let q = Math.floor((spot.q - near) / PATCH); q * PATCH <= spot.q + near; q++) {
      for (let r = Math.floor((spot.r - near) / PATCH); r * PATCH <= spot.r + near; r++) {
        const patch = this.patches.get(cellKey(q, r));
        if (patch) patch.push(spot);
        else this.patches.set(cellKey(q, r), [spot]);
      }
    }
  }

  /** Whatever a hexagon here would run into, if anything. */
  inTheWay(q: number, r: number, reach: number): Spot | null {
    for (let atQ = Math.floor((q - reach) / PATCH); atQ * PATCH <= q + reach; atQ++) {
      for (let atR = Math.floor((r - reach) / PATCH); atR * PATCH <= r + reach; atR++) {
        for (const other of this.patches.get(cellKey(atQ, atR)) ?? []) {
          if (distance(other.q - q, other.r - r) < other.reach + reach + MOAT) return other;
        }
      }
    }
    return null;
  }
}

interface Spot {
  q: number;
  r: number;
  reach: number;
}

/** Fits hexagons of the given reach against each other, biggest in the middle. */
export function pack(reaches: number[], aspect: number): Spot[] {
  const placed: Spot[] = [];
  const near = new Neighborhood();
  // One hexagon the same size as the last goes no closer in than that one did.
  let sameSize = { reach: -1, score: 0, spent: new Set<Spot>() };
  for (const reach of reaches) {
    if (reach !== sameSize.reach) sameSize = { reach, score: 0, spent: new Set() };
    let best: Spot & { score: number } = { q: 0, r: 0, reach, score: Number.POSITIVE_INFINITY };
    if (placed.length === 0) best.score = 0;
    for (const neighbor of placed) {
      if (sameSize.spent.has(neighbor)) continue;
      let hasRoom = false;
      for (const [stepQ, stepR] of ringCells(neighbor.reach + reach + MOAT)) {
        const q = neighbor.q + stepQ;
        const r = neighbor.r + stepR;
        const score = Math.hypot(toX(q) / aspect, toY(q, r));
        // Nothing nearer in has come free since the last one was placed.
        if (score < sameSize.score) continue;
        if (score >= best.score) {
          hasRoom = true;
          continue;
        }
        if (near.inTheWay(q, r, reach)) continue;
        hasRoom = true;
        best = { q, r, reach, score };
      }
      if (!hasRoom) sameSize.spent.add(neighbor);
    }
    sameSize.score = best.score;
    const spot = { q: best.q, r: best.r, reach };
    placed.push(spot);
    near.add(spot);
  }
  return placed;
}

const DAY = 24 * 60 * 60 * 1000;
const WEEK = 7 * DAY;
/** Counting days from 1970 starts on a Thursday, and weeks here start on Monday. */
const FIRST_MONDAY = 4 * DAY;

function groupsOf(data: HiveData, grouping: Grouping, shown: Uint8Array) {
  const keyOf = {
    project: (index: number) => data.project[index],
    kind: (index: number) => data.kind[index],
    person: (index: number) => data.person[index],
    week: (index: number) => Math.floor((data.born[index] - FIRST_MONDAY) / WEEK),
  }[grouping];
  const groups = new Map<number, number[]>();
  for (let index = 0; index < data.ids.length; index++) {
    if (!shown[index]) continue;
    const key = keyOf(index);
    const group = groups.get(key);
    if (group) group.push(index);
    else groups.set(key, [index]);
  }
  for (const group of groups.values()) group.sort((a, b) => data.born[a] - data.born[b]);
  return groups;
}

interface ArrangeOptions {
  /** Kinds left off the map. */
  hidden?: ReadonlySet<string>;
  /** Width over height of the space to fill. */
  aspect?: number;
  /** Order of kinds around a ring and up a column. */
  kindRank: (kind: string) => number;
}

export function arrange(
  data: HiveData,
  grouping: Grouping,
  { hidden, aspect = 1.6, kindRank }: ArrangeOptions
): Arrangement {
  const count = data.ids.length;
  const x = new Float32Array(count);
  const y = new Float32Array(count);
  const home = new Int32Array(count).fill(-1);
  const shown = new Uint8Array(count);
  const on = data.kinds.map(kind => (hidden?.has(kind) ? 0 : 1));
  const ranks = data.kinds.map(kindRank);
  for (let index = 0; index < count; index++) shown[index] = on[data.kind[index]];

  const cells = new Map<number, number>();
  const bounds = { minX: 0, minY: 0, maxX: 0, maxY: 0 };
  const place = (index: number, q: number, r: number, territory: number) => {
    x[index] = toX(q);
    y[index] = toY(q, r);
    home[index] = territory;
    cells.set(cellKey(q, r), index);
    bounds.minX = Math.min(bounds.minX, x[index]);
    bounds.maxX = Math.max(bounds.maxX, x[index]);
    bounds.minY = Math.min(bounds.minY, y[index]);
    bounds.maxY = Math.max(bounds.maxY, y[index]);
  };

  const groups = groupsOf(data, grouping, shown);
  const rankOf = (index: number) => ranks[data.kind[index]];
  const territories =
    grouping === 'week'
      ? placeWeeks(groups, rankOf, aspect, place)
      : placeRings(groups, rankOf, aspect, place, groupsNamed(data, grouping));

  return {
    grouping,
    x,
    y,
    shown,
    home,
    territories,
    bounds,
    at: (pointX, pointY) => {
      const { q, r } = cellAt(pointX, pointY);
      return cells.get(cellKey(q, r)) ?? null;
    },
  };
}

type Place = (index: number, q: number, r: number, territory: number) => void;

function placeRings(
  groups: Map<number, number[]>,
  rankOf: (index: number) => number,
  aspect: number,
  place: Place,
  names: Named[]
): Territory[] {
  const sorted = [...groups].sort(([, a], [, b]) => b.length - a.length);
  const rings = sorted.map(([, members]) => ringsFor(members.length));
  const centers = pack(
    rings.map(({ last }) => last),
    aspect
  );
  return sorted.map(([key, members], territory) => {
    const { first, last } = rings[territory];
    const center = centers[territory];
    ringOrder(members, rankOf, first, last).forEach((ring, step) => {
      const spots = ringCells(first + step);
      const turn = Math.round((first + step) * TWIST * spots.length);
      ring.forEach((index, slot) => {
        const [q, r] = spots[(slot + turn) % spots.length];
        place(index, center.q + q, center.r + r, territory);
      });
    });
    return {
      ...names[key],
      count: members.length,
      x: toX(center.q),
      y: toY(center.q, center.r),
      outer: (last + 0.5) * SQRT3,
      hole: first === 0 ? 0 : (first - 0.5) * SQRT3,
    };
  });
}

/** One column of cells per week, stacked by kind from the ground up. */
function placeWeeks(
  groups: Map<number, number[]>,
  rankOf: (index: number) => number,
  aspect: number,
  place: Place
): Territory[] {
  const weeks = [...groups].sort(([a], [b]) => a - b);
  if (weeks.length === 0) return [];
  const span = weeks[weeks.length - 1][0] - weeks[0][0] + 1;
  const tallest = Math.max(...weeks.map(([, members]) => members.length));
  // Width that makes the whole calendar as wide as the space it is in.
  const width = Math.max(2, Math.round(Math.sqrt((tallest * SQRT3 * aspect) / (span * 1.5))));
  const stride = width + Math.max(1, Math.round(width / 6));
  return weeks.map(([key, members], territory) => {
    const left = (key - weeks[0][0]) * stride - Math.floor((span * stride) / 2);
    const stacked = [...members].sort((a, b) => rankOf(a) - rankOf(b));
    stacked.forEach((index, slot) => {
      const q = left + (slot % width);
      // Every other column sits half a cell lower, so rows stay level.
      place(index, q, -Math.floor(slot / width) - Math.floor(q / 2), territory);
    });
    const day = new Date(key * WEEK + FIRST_MONDAY).toISOString().slice(0, 10);
    return {
      id: day,
      name: day,
      count: members.length,
      x: toX(left + (width - 1) / 2),
      y: 0,
      outer: ((members.length / width) * SQRT3) / 2,
      hole: 0,
    };
  });
}
