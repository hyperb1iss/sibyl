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

export type OpenWork = Pick<TaskStatusDistribution, 'todo' | 'doing' | 'blocked' | 'review'>;

/** The one thing the page says first: whatever most needs a person. */
export function headlineFor(work: OpenWork): string {
  if (work.blocked > 0) return `${countOf(work.blocked, 'thing')} ${be(work.blocked)} stuck.`;
  if (work.review > 0) return `${countOf(work.review, 'thing')} to review.`;
  if (work.doing > 0) return `${countOf(work.doing, 'thing')} moving.`;
  if (work.todo > 0) return `${countOf(work.todo, 'thing')} up next.`;
  return 'all clear.';
}

/** What else is going on, leaving out whatever the headline already said. */
export function summaryFor(work: OpenWork, saved: { count: number; more: boolean } | null): string {
  const tasks: string[] = [];
  const moving = work.blocked > 0 || work.review > 0;
  if (moving && work.doing > 0)
    tasks.push(`${countOf(work.doing, 'task')} ${be(work.doing)} moving`);
  if (work.blocked > 0 && work.review > 0) {
    tasks.push(`${countWord(work.review)} ${be(work.review)} waiting for review`);
  }

  const sentences: string[] = [];
  if (tasks.length > 0) sentences.push(`${tasks.join(' and ')}.`);
  if (saved && saved.count > 0) {
    const amount = `${saved.more ? 'more than ' : ''}${
      saved.count === 1 ? 'one memory' : `${countWord(saved.count)} memories`
    }`;
    sentences.push(`your team saved ${amount} in the last day.`);
  }
  return sentences.map(capitalize).join(' ');
}

function be(count: number): string {
  return count === 1 ? 'is' : 'are';
}

function capitalize(sentence: string): string {
  return sentence.charAt(0).toUpperCase() + sentence.slice(1);
}
