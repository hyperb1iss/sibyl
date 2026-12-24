import { describe, expect, it } from 'vitest';
import { cellColors, type KindPaint, takesPaper } from './hive-colors';
import { hiveFrom, neighborsOf } from './hive-data';
import { FIRST_DAY, mapOf } from './hive-fixtures';
import { momentAt, timelineOf } from './hive-time';

const data = hiveFrom(
  mapOf([
    { name: 'plan', kind: 'task', project: 'Orders', person: 'Ada', day: 0, links: ['choice'] },
    { name: 'choice', kind: 'decision', project: 'Orders', day: 40, recalled: 12 },
    { name: 'loose', kind: 'topic', person: 'Lin', day: 100, links: ['choice'] },
  ])
);

describe('hiveFrom', () => {
  it('gives a missing project or person a place of its own', () => {
    expect([...data.project].map(index => data.projects[index].name)).toEqual([
      'Orders',
      'Orders',
      'no project',
    ]);
    expect([...data.person].map(index => data.people[index].name)).toEqual([
      'Ada',
      'unknown',
      'Lin',
    ]);
  });

  it('reads dates as the moments they are', () => {
    expect(data.born[0]).toBe(FIRST_DAY * 1000);
  });
});

describe('neighborsOf', () => {
  it('lists a link from both of its ends', () => {
    const { start, list } = neighborsOf(data);
    const of = (index: number) => [...list.subarray(start[index], start[index + 1])].sort();
    expect([of(0), of(1), of(2)]).toEqual([[1], [0, 2], [1]]);
  });
});

describe('timelineOf', () => {
  it('starts on the first day and ends with everything on the map', () => {
    const timeline = timelineOf(data.born, Uint8Array.of(1, 1, 1));
    expect(momentAt(timeline, data.born, 0)).toEqual({ count: 1, date: data.born[0] });
    expect(momentAt(timeline, data.born, 1)).toEqual({ count: 3, date: data.born[2] });
  });

  it('counts only what is on the map', () => {
    const timeline = timelineOf(data.born, Uint8Array.of(1, 1, 0));
    expect(momentAt(timeline, data.born, 1)).toEqual({ count: 2, date: data.born[1] });
  });
});

describe('cellColors', () => {
  const grey: KindPaint = { bright: [1, 1, 1], shade: [0, 0, 0], icon: null };
  const levels = (light: 'newest' | 'recalled') => {
    const colors = cellColors(data, [grey, grey, grey], light);
    return [colors[0], colors[4], colors[8]];
  };

  it('is brightest for the newest, or for what agents recall most', () => {
    const [plan, choice, loose] = levels('newest');
    expect(plan).toBeLessThan(choice);
    expect(choice).toBeLessThan(loose);
    const byUse = levels('recalled');
    expect(byUse[1]).toBeGreaterThan(byUse[0]);
    expect(byUse[0]).toBe(byUse[2]);
  });

  it('puts light words on dark cells and dark words on bright ones', () => {
    const colors = Uint8Array.of(20, 20, 60, 0, 240, 250, 140, 0);
    expect(takesPaper(colors, 0)).toBe(true);
    expect(takesPaper(colors, 1)).toBe(false);
  });
});
