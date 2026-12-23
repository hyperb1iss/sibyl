import { describe, expect, it } from 'vitest';

import { HONEYCOMB_MAX, hexRings, honeycomb } from './hex';

const parse = (points: string) => points.split(' ').map(pair => pair.split(',').map(Number));

describe('honeycomb', () => {
  it('packs every count without overlap, each hexagon touching another', () => {
    for (let count = 2; count <= HONEYCOMB_MAX; count++) {
      const cells = honeycomb(count);
      expect(cells).toHaveLength(count);
      for (const [index, cell] of cells.entries()) {
        const gaps = cells
          .filter((_, other) => other !== index)
          .map(other => Math.hypot(cell.x - other.x, cell.y - other.y));
        // Neighbors sit two apothems apart: the square root of three.
        expect(Math.min(...gaps)).toBeCloseTo(Math.sqrt(3), 5);
      }
    }
  });

  it('places no more than it has room for', () => {
    expect(honeycomb(0)).toEqual([]);
    expect(honeycomb(40)).toHaveLength(HONEYCOMB_MAX);
  });
});

describe('hexRings', () => {
  it('draws one ring of six facets per memory, from the rim to the hole', () => {
    for (const count of [1, 3, 9, 16]) {
      const rings = hexRings(100, count);
      expect(rings).toHaveLength(count);
      expect(rings.every(ring => ring.length === 6)).toBe(true);
      const [rim] = parse(rings[0][0]);
      const hole = parse(rings[count - 1][0])[3];
      expect(Math.hypot(rim[0], rim[1])).toBeCloseTo(100, 1);
      // Fewer rings than it takes to reach the hole leave it wider, never smaller.
      expect(Math.hypot(hole[0], hole[1])).toBeGreaterThan(44.9);
    }
  });

  it('draws nothing for a project with no memories', () => {
    expect(hexRings(100, 0)).toEqual([]);
  });
});
