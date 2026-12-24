import { describe, expect, it } from 'vitest';
import { dayWords, mapWords, weekWords } from './graph-words';
import { NOTHING_IN_VIEW } from './hive/hive';
import { hiveFrom } from './hive/hive-data';
import { many, mapOf } from './hive/hive-fixtures';
import { arrange } from './hive/hive-layout';

const data = hiveFrom(
  mapOf([
    ...many(8, 'decision', 'Orders'),
    ...many(3, 'task', 'Billing'),
    ...many(2, 'task', 'Search'),
    ...many(2, 'task'),
  ])
);
const { territories } = arrange(data, 'project', { kindRank: () => 0 });
const territory = (name: string) => {
  const found = territories.find(each => each.name === name);
  if (!found) throw new Error(`no ${name}`);
  return found;
};
const say = (state: Partial<Parameters<typeof mapWords>[0]> = {}) => {
  const { headline, line } = mapWords({
    data,
    view: { ...NOTHING_IN_VIEW, data },
    grouping: 'project',
    shown: 15,
    term: '',
    projects: [],
    kinds: new Set(),
    matches: 0,
    ...state,
  });
  return line ? [headline, line] : [headline];
};

describe('mapWords', () => {
  it('counts what is on the map', () => {
    expect(say()).toEqual(['15 things.', 'three projects, one hive']);
    expect(say({ grouping: 'person' })).toEqual(['15 things.', 'by who saved them']);
  });

  it('names what is close by, and what it is tied to', () => {
    const focused = {
      territory: territory('Orders'),
      ties: [territory('no project'), territory('Billing'), territory('Search')],
    };
    expect(say({ view: { ...NOTHING_IN_VIEW, data, focused } })).toEqual([
      'Orders.',
      'eight things, tied most to Billing and Search',
    ]);
  });

  it('names the projects picked together, and says nothing of a single one', () => {
    const projects = ['project:Orders', 'project:Billing'];
    expect(say({ projects, matches: 11 })).toEqual(['eleven things.', 'in Orders and Billing']);
    expect(say({ projects, matches: 11, kinds: new Set(['decision', 'task']) })[1]).toBe(
      'decisions and tasks in Orders and Billing'
    );
    expect(say({ projects: ['project:Orders'] })).toEqual([
      '15 things.',
      'three projects, one hive',
    ]);
  });

  it('says how much a search or a picked kind comes to', () => {
    expect(say({ term: 'refund', matches: 1 })).toEqual(['one thing called refund.']);
    expect(say({ term: ' refund ', matches: 4, kinds: new Set(['decision']) })).toEqual([
      '4 decisions called refund.',
    ]);
    expect(say({ term: 'refund' })[0]).toBe('nothing called refund.');
    expect(say({ kinds: new Set(['decision']), matches: 8 })).toEqual(['8 decisions.']);
    expect(say({ kinds: new Set(['decision', 'task']), matches: 15 })).toEqual([
      '15 things.',
      'decisions and tasks',
    ]);
  });

  it('counts up through a replay', () => {
    const replay = { count: 6, date: data.born[5] };
    expect(say({ view: { ...NOTHING_IN_VIEW, data, replay } })[0]).toBe('six things.');
  });
});

describe('dates', () => {
  const now = Date.UTC(2026, 11, 23, 12);

  it('leaves out the year while it is this one', () => {
    expect(dayWords(Date.UTC(2026, 2, 8, 12), now, 'UTC')).toBe('march 8');
    expect(dayWords(Date.UTC(2025, 2, 8, 12), now, 'UTC')).toBe('march 8, 2025');
  });

  it('names a week by its first day, wherever the reader is', () => {
    expect(weekWords('2025-03-03')).toContain('week of march 3');
  });
});
