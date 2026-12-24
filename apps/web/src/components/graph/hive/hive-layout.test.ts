import { describe, expect, it } from 'vitest';
import { hiveFrom } from './hive-data';
import { many, mapOf } from './hive-fixtures';
import { arrange, ringsFor } from './hive-layout';

const kindRank = (kind: string) => ['task', 'decision', 'note'].indexOf(kind);
const team = hiveFrom(
  mapOf([
    ...many(420, 'task', 'Orders'),
    ...many(130, 'decision', 'Orders'),
    ...many(90, 'note', 'Billing'),
    ...many(5, 'task', 'Search'),
    ...many(12, 'note'),
  ])
);
const everything = team.ids.length;

describe('arrange', () => {
  it.each(['project', 'kind', 'person', 'week'] as const)(
    'gives everything a cell of its own by %s, and finds it again there',
    grouping => {
      const { x, y, home, at, territories } = arrange(team, grouping, { kindRank });
      const found = new Set(team.ids.map((_, index) => at(x[index], y[index])));
      expect(found.size).toBe(everything);
      expect(found).not.toContain(null);
      expect(Math.min(...home)).toBe(0);
      expect(territories.reduce((sum, { count }) => sum + count, 0)).toBe(everything);
    }
  );

  it('names a territory for each project, the biggest first, and one for the rest', () => {
    const { territories } = arrange(team, 'project', { kindRank });
    expect(territories.map(({ id, name, count }) => [id, name, count])).toEqual([
      ['project:Orders', 'Orders', 550],
      ['project:Billing', 'Billing', 90],
      ['', 'no project', 12],
      ['project:Search', 'Search', 5],
    ]);
  });

  it('keeps territories apart', () => {
    const { territories } = arrange(team, 'project', { kindRank });
    territories.forEach((a, index) => {
      for (const b of territories.slice(index + 1)) {
        // A hexagon reaches 0.87 of its corner radius along its flat sides.
        expect(Math.hypot(a.x - b.x, a.y - b.y)).toBeGreaterThan((a.outer + b.outer) * 0.86);
      }
    });
  });

  it('puts the newest at the edge', () => {
    const orders = hiveFrom(mapOf(many(400, 'task', 'Orders')));
    const { x, y } = arrange(orders, 'project', { kindRank });
    const reach = (index: number) => Math.hypot(x[index], y[index]);
    expect(reach(399)).toBeGreaterThan(reach(0));
  });

  it('is the same map every time', () => {
    const first = arrange(team, 'project', { kindRank });
    const second = arrange(team, 'project', { kindRank });
    expect(second.x).toEqual(first.x);
    expect(second.y).toEqual(first.y);
  });

  it('leaves out hidden kinds and closes the space they had', () => {
    const { shown, home, territories } = arrange(team, 'project', {
      kindRank,
      hidden: new Set(['task']),
    });
    team.kind.forEach((kind, index) => {
      const isTask = team.kinds[kind] === 'task';
      expect(shown[index]).toBe(isTask ? 0 : 1);
      expect(home[index] === -1).toBe(isTask);
    });
    expect(territories.map(({ name }) => name)).toEqual(['Orders', 'Billing', 'no project']);
  });

  it('has nothing to say about an empty map', () => {
    const { territories, at } = arrange(hiveFrom(mapOf([])), 'project', { kindRank });
    expect(territories).toEqual([]);
    expect(at(0, 0)).toBeNull();
  });
});

describe('ringsFor', () => {
  it('has room for every count, with a hole for a name once there is space', () => {
    for (const count of [1, 7, 36, 37, 300, 9000]) {
      const { first, last } = ringsFor(count);
      const upTo = (ring: number) => (ring < 0 ? 0 : 1 + 3 * ring * (ring + 1));
      expect(upTo(last) - upTo(first - 1)).toBeGreaterThanOrEqual(count);
      expect(first > 0).toBe(count >= 37);
    }
  });
});
