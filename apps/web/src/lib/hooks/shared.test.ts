import { describe, expect, it, vi } from 'vitest';
import { queryKeys } from './query-keys';
import { invalidateByEntityType } from './shared';

function refreshed(...args: [string, { deleted?: boolean; includeStats?: boolean }?]) {
  const invalidate = vi.fn();
  invalidateByEntityType(invalidate, args[0], 'x', args[1]);
  return invalidate.mock.calls.map(([key]) => key);
}

describe('invalidateByEntityType', () => {
  it('refreshes epics when a task or an epic changes', () => {
    expect(refreshed('task')).toContainEqual(queryKeys.epics.all);
    expect(refreshed('epic')).toContainEqual(queryKeys.epics.all);
  });

  it("refreshes everything a project held once it's deleted, and only then", () => {
    const held = [
      queryKeys.tasks.all,
      queryKeys.epics.all,
      queryKeys.entities.all,
      queryKeys.graph.all,
    ];
    expect(refreshed('project', { deleted: true })).toEqual(expect.arrayContaining(held));
    for (const key of held) expect(refreshed('project')).not.toContainEqual(key);
  });

  it.each(['project', 'task', 'epic', 'decision'])('puts a new %s on the map', type => {
    expect(refreshed(type, { includeStats: true })).toContainEqual(queryKeys.graph.all);
  });

  it('leaves the map alone when a task only changes', () => {
    expect(refreshed('task')).not.toContainEqual(queryKeys.graph.all);
  });

  it.each(['project', 'task', 'epic', 'source', 'decision'])(
    'refreshes an open %s, which reads the entity itself',
    type => {
      const covered = refreshed(type).some(key =>
        queryKeys.entities.detail('x').every((part, i) => i >= key.length || part === key[i])
      );
      expect(covered).toBe(true);
    }
  );
});
