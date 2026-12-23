import { describe, expect, it, vi } from 'vitest';
import { queryKeys } from './query-keys';
import { invalidateByEntityType } from './shared';

function refreshed(...args: [string, { deleted?: boolean }?]) {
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
});
