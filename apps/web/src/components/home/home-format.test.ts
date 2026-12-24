import { describe, expect, it } from 'vitest';

import { allDone, headlineFor, savedToday } from './home-format';

const work = (over: Partial<Parameters<typeof headlineFor>[0]> = {}) => ({
  todo: 0,
  doing: 0,
  blocked: 0,
  review: 0,
  ...over,
});

describe('headlineFor', () => {
  it('leads with what got done this week', () => {
    expect(headlineFor(work({ blocked: 14, doing: 4 }), 213)).toBe('213 done this week.');
    expect(headlineFor(work(), 1)).toBe('one done this week.');
  });

  it('leads with what is under way when nothing is finished yet, or nobody can say', () => {
    for (const finished of [0, null]) {
      expect(headlineFor(work({ blocked: 1, review: 3, doing: 4 }), finished)).toBe(
        'four things moving.'
      );
      expect(headlineFor(work({ blocked: 1, review: 3 }), finished)).toBe(
        'three things to look at.'
      );
      expect(headlineFor(work({ blocked: 1, todo: 5 }), finished)).toBe('five things up next.');
    }
  });

  it('never calls blocked work all clear', () => {
    expect(headlineFor(work({ blocked: 2 }), null)).toBe('two things waiting.');
    expect(headlineFor(work(), null)).toBe('all clear.');
  });
});

describe('allDone', () => {
  it('reads right for one task and for many', () => {
    expect(allDone(1)).toBe('its one task is done');
    expect(allDone(6)).toBe('all six done');
  });
});

describe('savedToday', () => {
  const none = { captures: 0, tasks_created: 0, tasks_completed: 0 };
  const saved = (decisions: number, other = 0) => ({
    counts: {
      ...none,
      captures: 50,
      tasks_completed: 9,
      decisions,
      notes: 0,
      procedures: 0,
      other,
    },
  });

  it('leaves out captures and tasks, and calls nothing a memory that may be a project', () => {
    expect(savedToday([saved(30, 7), saved(2)])).toBe('39 saved today');
    expect(savedToday([saved(0, 1)])).toBe('one saved today');
    expect(savedToday([saved(0)])).toBeNull();
  });
});
