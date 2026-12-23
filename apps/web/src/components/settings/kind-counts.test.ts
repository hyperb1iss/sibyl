import { describe, expect, it } from 'vitest';
import { kindCounts } from './kind-counts';

describe('kindCounts', () => {
  it('leads with the most common kind and leaves out empty ones', () => {
    expect(kindCounts({ pattern: 7, task: 21, rule: 0 }).map(kind => kind.label)).toEqual([
      'tasks',
      'patterns',
    ]);
  });

  it('adds up kinds that read the same on screen', () => {
    expect(kindCounts({ source: 2, knowledge_source: 3 })).toEqual([
      { type: 'source', label: 'sources', count: 5 },
    ]);
  });

  it.each([
    [{ plan: 1 }, 'plan'],
    [{ error_pattern: 12 }, 'gotchas'],
    [{ person: 2 }, 'people'],
    [{ community: 2 }, 'communities'],
    [{ claim: 6 }, 'facts'],
  ])('names %o', (counts, label) => {
    expect(kindCounts(counts)[0].label).toBe(label);
  });
});
