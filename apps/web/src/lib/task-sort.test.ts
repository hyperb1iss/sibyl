import { describe, expect, it } from 'vitest';

import type { TaskSummary } from '@/lib/api/work-items';
import { sortTasks } from './task-sort';

function task(id: string, metadata: Partial<TaskSummary['metadata']>): TaskSummary {
  return { id, type: 'task', name: id, description: '', metadata };
}

const ids = (tasks: TaskSummary[]) => tasks.map(({ id }) => id);

describe('sortTasks', () => {
  it('breaks ties in due date by priority, undated tasks last', () => {
    const tasks = [
      task('low', { priority: 'low' }),
      task('critical', { priority: 'critical' }),
      task('dated', { priority: 'someday', due_date: '2026-12-24' }),
      task('high', { priority: 'high' }),
    ];
    expect(ids(sortTasks(tasks, 'due_date'))).toEqual(['dated', 'critical', 'high', 'low']);
  });

  it('puts the most urgent first, then the soonest due', () => {
    const tasks = [
      task('later', { priority: 'high', due_date: '2026-12-30' }),
      task('unset', {}),
      task('sooner', { priority: 'high', due_date: '2026-12-24' }),
      task('critical', { priority: 'critical' }),
    ];
    expect(ids(sortTasks(tasks, 'priority'))).toEqual(['critical', 'sooner', 'later', 'unset']);
  });

  it('leaves the list it was given alone', () => {
    const tasks = [task('b', {}), task('a', {})];
    sortTasks(tasks, 'name');
    expect(ids(tasks)).toEqual(['b', 'a']);
  });
});
