import { describe, expect, it } from 'vitest';

import { headlineFor, summaryFor } from './home-format';

const work = (over: Partial<Parameters<typeof headlineFor>[0]> = {}) => ({
  todo: 0,
  doing: 0,
  blocked: 0,
  review: 0,
  ...over,
});

describe('headlineFor', () => {
  it('leads with whatever most needs a person', () => {
    expect(headlineFor(work({ blocked: 1, review: 3, doing: 4 }))).toBe('one thing is stuck.');
    expect(headlineFor(work({ blocked: 14 }))).toBe('14 things are stuck.');
    expect(headlineFor(work({ review: 3, doing: 4 }))).toBe('three things to review.');
    expect(headlineFor(work({ doing: 1, todo: 5 }))).toBe('one thing moving.');
    expect(headlineFor(work({ todo: 5 }))).toBe('five things up next.');
    expect(headlineFor(work())).toBe('all clear.');
  });
});

describe('summaryFor', () => {
  it('adds what the headline left out', () => {
    expect(summaryFor(work({ blocked: 1, review: 3, doing: 4 }), { count: 39, more: false })).toBe(
      'Four tasks are moving and three are waiting for review. Your team saved 39 memories in the last day.'
    );
  });

  it('does not repeat the headline', () => {
    expect(summaryFor(work({ doing: 4 }), null)).toBe('');
    expect(summaryFor(work({ review: 2, doing: 1 }), null)).toBe('One task is moving.');
  });

  it('says so when the count is only a floor', () => {
    expect(summaryFor(work(), { count: 100, more: true })).toBe(
      'Your team saved more than 100 memories in the last day.'
    );
    expect(summaryFor(work(), { count: 0, more: false })).toBe('');
  });
});
