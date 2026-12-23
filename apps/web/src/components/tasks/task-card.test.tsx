import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { TaskSummary } from '@/lib/api/work-items';
import { render, screen } from '@/test/utils';
import { TaskCard } from './task-card';

function show(due_date: string, status = 'todo') {
  const task = { id: 't', type: 'task', name: 'Ship it', description: '' };
  render(<TaskCard task={{ ...task, metadata: { status, due_date } } as TaskSummary} />);
}

describe('TaskCard due dates', () => {
  // West of London, where midnight UTC is still the day before.
  beforeEach(() => {
    vi.stubEnv('TZ', 'America/Los_Angeles');
    vi.useFakeTimers({ now: new Date('2026-12-23T20:00:00Z'), toFake: ['Date'] });
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllEnvs();
  });

  it.each([
    ['2026-12-22', '1 day late'],
    ['2026-12-23', 'due today'],
    ['2026-12-24', 'due tomorrow'],
    ['2026-12-28', 'due in 5 days'],
    ['2027-01-15', 'due Jan 15, 2027'],
  ])('reads %s as "%s"', (day, words) => {
    show(day);
    expect(screen.getByText(words)).toBeInTheDocument();
  });

  it('says nothing about the date of a finished task', () => {
    show('2026-12-22', 'done');
    expect(screen.queryByText(/late|due/)).toBeNull();
  });
});
