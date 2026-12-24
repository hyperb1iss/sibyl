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
