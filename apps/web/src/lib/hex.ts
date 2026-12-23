/*
 * Geometry for a project drawn as a hexagon with one ring per memory: each
 * ring is a slightly smaller, slightly turned hexagon inside the last, so its
 * six sides read as facets.
 */

/** Center of a hexagon in a honeycomb, in radii. */
export interface HexCell {
  x: number;
  y: number;
}

/** Corner-to-corner points of the pointy-top hexagon, turned by `turn` radians. */
export function hexCorners(radius: number, turn = 0): [number, number][] {
  return Array.from({ length: 6 }, (_, corner) => {
    const angle = -Math.PI / 2 + (corner * Math.PI) / 3 + turn;
    return [radius * Math.cos(angle), radius * Math.sin(angle)];
  });
}

export function toPoints(corners: [number, number][]): string {
  return corners.map(([x, y]) => `${x.toFixed(2)},${y.toFixed(2)}`).join(' ');
}

/** How much of the radius the rings leave open for the name in the middle. */
export const HEX_HOLE = 0.56;

/** `count` rings from the rim to the hole; each holds the points of its six facets. */
export function hexRings(radius: number, count: number): string[][] {
  if (count < 1) return [];
  // Each ring's corners slide the same fraction along the sides of the ring
  // outside it, chosen so the last one ends at the hole.
  const shrink = HEX_HOLE ** (1 / count);
  const gap = 4 * (1 - shrink * shrink);
  const slide = gap >= 1 ? 0.5 : (1 - Math.sqrt(1 - gap)) / 2;
  const scale = Math.sqrt(1 - slide + slide * slide);
  const turn = Math.atan2(slide * Math.sin(Math.PI / 3), 1 - slide / 2);

  return Array.from({ length: count }, (_, ring) => {
    const outer = hexCorners(radius * scale ** ring, ring * turn);
    const inner = hexCorners(radius * scale ** (ring + 1), (ring + 1) * turn);
    return outer.map((corner, side) => {
      const next = (side + 1) % 6;
      return toPoints([corner, outer[next], inner[next], inner[side]]);
    });
  });
}

const HONEYCOMB_ROWS: number[][] = [[], [1], [2], [2, 1], [2, 2], [2, 3], [3, 3], [2, 3, 2]];

/** The most hexagons `honeycomb` can place. */
export const HONEYCOMB_MAX = HONEYCOMB_ROWS.length - 1;

/** Centers for up to `HONEYCOMB_MAX` touching hexagons, in radii, around the origin. */
export function honeycomb(count: number): HexCell[] {
  const rows = HONEYCOMB_ROWS[Math.min(count, HONEYCOMB_MAX)];
  // Rows of the same length would sit square on each other; a quarter step
  // either way settles them into the gaps.
  const level = rows.length === 2 && rows[0] === rows[1];
  return rows.flatMap((length, row) =>
    Array.from({ length }, (_, column) => ({
      x: (column - (length - 1) / 2 + (level ? row / 2 - 0.25 : 0)) * Math.sqrt(3),
      y: (row - (rows.length - 1) / 2) * 1.5,
    }))
  );
}
