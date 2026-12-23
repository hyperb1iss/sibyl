/** Past this many a honeycomb stops growing and shows proportions instead. */
const MAX_CELLS = 61;
const SQRT3 = Math.sqrt(3);
/** Axial steps around a ring of pointy-top hexagons. */
const STEPS = [
  [1, 0],
  [1, -1],
  [0, -1],
  [-1, 0],
  [-1, 1],
  [0, 1],
] as const;

export interface HoneycombCell {
  /** Centre, in multiples of a cell's corner radius. */
  x: number;
  y: number;
  type: string;
}

/** An area drawn as what it holds: one hexagon per memory, colored by kind. */
export interface Honeycomb {
  cells: HoneycombCell[];
  /** Distance from the middle to the farthest corner. */
  extent: number;
  /** How far below the middle it reaches. */
  bottom: number;
}

/** Centres of `count` touching hexagons, from the middle out. */
function spiral(count: number): Array<{ x: number; y: number }> {
  const centres: Array<{ x: number; y: number }> = [];
  const add = (q: number, r: number) =>
    centres.push({ x: SQRT3 * (q + r / 2), y: 1.5 * r }) >= count;
  if (count < 1 || add(0, 0)) return centres;
  for (let ring = 1; ; ring++) {
    let q = -ring;
    let r = ring;
    for (const [stepQ, stepR] of STEPS) {
      for (let step = 0; step < ring; step++) {
        if (add(q, r)) return centres;
        q += stepQ;
        r += stepR;
      }
    }
  }
}

/** Shares `cells` out by kind, biggest first, so that every cell is used once. */
function allocate(kinds: Record<string, number>, cells: number): string[] {
  const entries = Object.entries(kinds)
    .filter(([, count]) => count > 0)
    .sort(([a, left], [b, right]) => right - left || a.localeCompare(b));
  const total = entries.reduce((sum, [, count]) => sum + count, 0);
  if (total === 0) return Array.from({ length: cells }, () => 'unknown');

  const shares = entries.map(([type, count]) => {
    const exact = (count / total) * cells;
    return { type, cells: Math.floor(exact), rest: exact % 1 };
  });
  let left = cells - shares.reduce((sum, share) => sum + share.cells, 0);
  for (const share of [...shares].sort((a, b) => b.rest - a.rest)) {
    if (left <= 0) break;
    share.cells += 1;
    left -= 1;
  }
  return shares.flatMap(share => Array.from({ length: share.cells }, () => share.type));
}

export function buildHoneycomb(kinds: Record<string, number>, memberCount: number): Honeycomb {
  const count = Math.min(Math.max(memberCount, 1), MAX_CELLS);
  const centres = spiral(count);
  const types = allocate(kinds, count);

  // An unfinished ring leans to one side; the picture is centred on what is there.
  const xs = centres.map(centre => centre.x);
  const ys = centres.map(centre => centre.y);
  const midX = (Math.min(...xs) + Math.max(...xs)) / 2;
  const midY = (Math.min(...ys) + Math.max(...ys)) / 2;

  let extent = 1;
  const cells = centres.map((centre, index) => {
    const x = centre.x - midX;
    const y = centre.y - midY;
    extent = Math.max(extent, Math.hypot(x, y) + 1);
    return { x, y, type: types[index] };
  });
  return { cells, extent, bottom: (Math.max(...ys) - Math.min(...ys)) / 2 + 1 };
}
