import { describe, expect, it } from 'vitest';
import type { ProjectSummary, TaskSummary } from '@/lib/api/work-items';
import {
  type ProjectSort,
  projectIconLabel,
  projectItems,
  projectLine,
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
  it('opens on the busiest', () => {
    expect(order('active')).toEqual(['busy', 'stuck', 'quiet', 'finished', 'empty', 'attic']);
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
  it('says what is moving, else what it waits for', () => {
    const states = Object.fromEntries(
      items.map(item => [item.project.id, projectState(item).label])
    );
    expect(states).toEqual({
      quiet: 'up next',
      busy: 'moving',
      stuck: 'waiting',
      finished: 'all done',
      empty: 'no tasks yet',
      attic: 'archived',
    });
  });
});

describe('projectLine', () => {
  it('says what is left, or that nothing is', () => {
    const lines = Object.fromEntries(items.map(item => [item.project.id, projectLine(item)]));
    expect(lines).toEqual({
      quiet: 'eleven to go',
      busy: 'six to go',
      stuck: 'one to go, one waiting',
      finished: 'all six done',
      empty: 'no tasks yet',
      attic: 'archived',
    });
  });

  it('does not call a single finished task all of them', () => {
    const [single] = projectItems([project('single')], [summary('single', { completed: 1 })]);
    expect(projectLine(single)).toBe('its one task is done');
  });
});

describe('projectIconLabel', () => {
  it('names the state only where the line does not', () => {
    const labels = Object.fromEntries(items.map(item => [item.project.id, projectIconLabel(item)]));
    expect(labels).toEqual({
      quiet: 'up next',
      busy: 'moving',
      stuck: undefined,
      finished: undefined,
      empty: undefined,
      attic: undefined,
    });
  });
});

describe('projectsHeadline', () => {
  const headline = (...ids: string[]) =>
    projectsHeadline(items.filter(item => ids.includes(item.project.id)));

  it('counts the projects somebody is working on or looking at', () => {
    expect(headline('quiet', 'busy', 'stuck')).toBe('one project moving.');
    expect(headline('quiet', 'finished')).toBe('all quiet.');
  });

  it('says waiting, not moving, when every active task is blocked', () => {
    expect(headline('quiet', 'stuck', 'finished')).toBe('one project waiting.');
  });

  it('does not count archived work', () => {
    expect(headline('quiet', 'attic')).toBe('all quiet.');
  });
});
