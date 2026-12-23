import { describe, expect, it } from 'vitest';
import type { ProjectSummary, TaskSummary } from '@/lib/api/work-items';
import {
  type ProjectSort,
  projectItems,
  projectState,
  projectsHeadline,
  sortProjects,
} from './project-state';

const project = (id: string, status = 'active') =>
  ({ id, type: 'project', name: id, description: '', metadata: { status } }) as TaskSummary;

const summary = (id: string, counts: Partial<ProjectSummary>): ProjectSummary => {
  const base = { completed: 0, doing: 0, blocked: 0, review: 0, todo: 0, backlog: 0 };
  const filled = { ...base, critical: 0, high: 0, overdue: 0, ...counts };
  const total =
    filled.completed + filled.doing + filled.blocked + filled.review + filled.todo + filled.backlog;
  return { id, name: id, completion_rate: 0, total, ...filled };
};

const items = projectItems(
  ['quiet', 'busy', 'stuck', 'finished', 'empty']
    .map(id => project(id))
    .concat(project('attic', 'archived')),
  [
    summary('quiet', { todo: 2, backlog: 9 }),
    summary('busy', { doing: 3, review: 2, todo: 1, high: 4 }),
    summary('stuck', { blocked: 1, completed: 1 }),
    summary('finished', { completed: 6 }),
    summary('attic', { blocked: 8 }),
  ]
);

const order = (sort: ProjectSort) => sortProjects(items, sort).map(item => item.project.id);

describe('sortProjects', () => {
  it('opens on what is stuck, even when something else is busier', () => {
    expect(order('active')).toEqual(['stuck', 'busy', 'quiet', 'finished', 'empty', 'attic']);
  });

  it('keeps archived projects last whatever the order', () => {
    for (const sort of ['active', 'urgent', 'tasks', 'completion', 'name'] as const) {
      expect(order(sort).at(-1)).toBe('attic');
    }
  });

  it('sorts by urgency, size, progress and name', () => {
    expect(order('urgent')[0]).toBe('busy');
    expect(order('tasks')[0]).toBe('quiet');
    expect(order('completion').slice(0, 2)).toEqual(['finished', 'stuck']);
    expect(order('name').slice(0, 5)).toEqual(['busy', 'empty', 'finished', 'quiet', 'stuck']);
  });
});

describe('projectState', () => {
  it('says what most needs a person', () => {
    const states = Object.fromEntries(
      items.map(item => [item.project.id, projectState(item).label])
    );
    expect(states).toEqual({
      quiet: 'up next',
      busy: 'ready for review',
      stuck: 'stuck',
      finished: 'all done',
      empty: 'no tasks yet',
      attic: 'archived',
    });
  });
});

describe('projectsHeadline', () => {
  const headline = (...ids: string[]) =>
    projectsHeadline(items.filter(item => ids.includes(item.project.id)));

  it('leads with what is stuck, then with what is moving', () => {
    expect(headline('quiet', 'busy', 'stuck')).toBe('one of three is stuck.');
    expect(headline('stuck')).toBe("it's stuck.");
    expect(headline('quiet', 'busy')).toBe('five tasks moving.');
    expect(headline('quiet', 'finished')).toBe('all quiet.');
  });

  it('does not count archived work', () => {
    expect(headline('quiet', 'attic')).toBe('all quiet.');
  });
});
