import { describe, expect, it } from 'vitest';
import type { EpicSummary } from '@/lib/api/work-items';
import { countsFromTasks, epicItem, epicsHeadline, progressWords, sortEpics } from './epic-state';

const epic = (name: string, metadata: EpicSummary['metadata']) =>
  epicItem({ id: name, type: 'epic', name, description: '', metadata });

const checkout = epic('Faster checkout', {
  status: 'planning',
  priority: 'medium',
  total_tasks: 4,
  completed_tasks: 1,
  blocked_tasks: 1,
  updated_at: '2026-12-01T00:00:00Z',
});
const search = epic('Better search', {
  status: 'planning',
  priority: 'critical',
  total_tasks: 2,
  completed_tasks: 2,
  updated_at: '2026-12-20T00:00:00Z',
});
const audit = epic('Audit trail', { status: 'in_progress' });
const attic = epic('Old portal', { status: 'archived', total_tasks: 3, blocked_tasks: 3 });

describe('epicItem', () => {
  it('believes the tasks over the status someone set', () => {
    expect(checkout.status).toBe('blocked');
    expect(search.status).toBe('completed');
  });

  it('falls back to the stored status while there are no tasks', () => {
    expect(audit.status).toBe('in_progress');
    expect(epic('Nothing said', {}).status).toBe('planning');
  });

  it('leaves an archived epic archived, whatever its tasks say', () => {
    expect(attic.status).toBe('archived');
  });

  it('counts tasks nobody has started as still to do', () => {
    expect(checkout.counts).toMatchObject({ done: 1, blocked: 1, todo: 2 });
    expect(progressWords(checkout)).toBe('one of four done');
  });

  it('agrees with the epic page, which counts the tasks themselves', () => {
    const tasks = ['done', 'blocked', 'todo', 'backlog'].map(status => ({ metadata: { status } }));
    expect(countsFromTasks('planning', tasks).status).toBe(checkout.status);
  });
});

describe('sortEpics', () => {
  const names = (sort: Parameters<typeof sortEpics>[1]) =>
    sortEpics([checkout, search, audit], sort).map(item => item.epic.name);

  it('opens on what is moving, with finished epics last', () => {
    expect(names('pressing')).toEqual(['Audit trail', 'Faster checkout', 'Better search']);
  });

  it('orders by change, urgency, progress and name', () => {
    expect(names('updated_desc')).toEqual(['Better search', 'Faster checkout', 'Audit trail']);
    expect(names('priority')[0]).toBe('Better search');
    expect(names('progress')).toEqual(['Better search', 'Faster checkout', 'Audit trail']);
    expect(names('name_desc')).toEqual(['Faster checkout', 'Better search', 'Audit trail']);
  });
});

describe('epicsHeadline', () => {
  it('leads with what is moving, then with what is waiting', () => {
    expect(epicsHeadline([checkout, search, audit])).toBe('one epic is moving.');
    expect(epicsHeadline([checkout, search])).toBe('one epic is waiting.');
    expect(epicsHeadline([search, audit])).toBe('one epic is moving.');
    expect(epicsHeadline([search])).toBe('every epic is done.');
  });
});
