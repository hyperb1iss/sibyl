import { describe, expect, it } from 'vitest';
import { buildHoneycomb } from './honeycomb';

function countTypes(cells: Array<{ type: string }>): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const cell of cells) counts[cell.type] = (counts[cell.type] ?? 0) + 1;
  return counts;
}

describe('buildHoneycomb', () => {
  it('gives a small area one cell per memory', () => {
    const { cells } = buildHoneycomb({ task: 4, decision: 3, idea: 1 }, 8);

    expect(countTypes(cells)).toEqual({ task: 4, decision: 3, idea: 1 });
  });

  it('keeps cells touching and never stacks two on one spot', () => {
    const { cells } = buildHoneycomb({ task: 19 }, 19);

    for (const cell of cells) {
      const distances = cells
        .filter(other => other !== cell)
        .map(other => Math.hypot(other.x - cell.x, other.y - cell.y));
      expect(Math.min(...distances)).toBeCloseTo(Math.sqrt(3), 5);
    }
  });

  it('shows proportions once an area outgrows the picture', () => {
    const { cells } = buildHoneycomb({ task: 600, decision: 300 }, 900);

    expect(cells).toHaveLength(61);
    expect(countTypes(cells)).toEqual({ task: 41, decision: 20 });
  });

  it('fills every cell when the counts do not cover all members', () => {
    expect(buildHoneycomb({ task: 1 }, 7).cells.every(cell => cell.type === 'task')).toBe(true);
    expect(buildHoneycomb({}, 3).cells).toHaveLength(3);
  });

  it('reaches as far as its farthest corner', () => {
    expect(buildHoneycomb({ task: 1 }, 1).extent).toBe(1);
    expect(buildHoneycomb({ task: 7 }, 7).extent).toBeCloseTo(Math.sqrt(3) + 1, 5);
  });
});
