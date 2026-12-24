import type { TeamActivityCounts } from '@/lib/api/activity';
import type { TaskStatusDistribution } from '@/lib/api/work-items';

const WORDS = [
  'no',
  'one',
  'two',
  'three',
  'four',
  'five',
  'six',
  'seven',
  'eight',
  'nine',
  'ten',
  'eleven',
  'twelve',
];

/** Small counts as words, the rest as digits. */
export function countWord(count: number): string {
  return WORDS[count] ?? count.toLocaleString('en-US');
}

/** "one task", "three tasks", "1,204 tasks". */
export function countOf(count: number, noun: string): string {
  return `${countWord(count)} ${noun}${count === 1 ? '' : 's'}`;
}

/** "all six done", for a group of tasks with none left. */
export function allDone(total: number): string {
  return total === 1 ? 'its one task is done' : `all ${countWord(total)} done`;
}

export type OpenWork = Pick<TaskStatusDistribution, 'todo' | 'doing' | 'blocked' | 'review'>;

/**
 * The one thing the page says first: what the team got done, else what is
 * under way. What needs a person has its own place below, so a few blocked
 * tasks never speak for a week of finished ones.
 */
export function headlineFor(work: OpenWork, finished: number | null): string {
  if (finished) return `${countWord(finished)} done this week.`;
  if (work.doing > 0) return `${countOf(work.doing, 'thing')} moving.`;
  if (work.review > 0) return `${countOf(work.review, 'thing')} to look at.`;
  if (work.todo > 0) return `${countOf(work.todo, 'thing')} up next.`;
  if (work.blocked > 0) return `${countOf(work.blocked, 'thing')} waiting.`;
  return 'all clear.';
}

/**
 * "39 saved today", or null when there is nothing to say. `other` holds new
 * projects and epics too, so the line does not call them all memories. A
 * capture is raw material; what it becomes is counted on its own.
 */
export function savedToday(people: { counts: TeamActivityCounts }[]): string | null {
  const count = people.reduce(
    (total, { counts }) =>
      total + counts.decisions + counts.notes + counts.procedures + counts.other,
    0
  );
  return count === 0 ? null : `${countWord(count)} saved today`;
}
