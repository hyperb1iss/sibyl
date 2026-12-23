const DATE_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/;
const DAY_MS = 86_400_000;

/**
 * A due date as a day on the reader's own calendar. `new Date('2026-12-30')`
 * is midnight in London, which is still the 29th in California.
 */
export function parseDay(value: string): Date {
  const parts = DATE_ONLY.exec(value);
  const date = parts
    ? new Date(Number(parts[1]), Number(parts[2]) - 1, Number(parts[3]))
    : new Date(value);
  date.setHours(0, 0, 0, 0);
  return date;
}

/** The `YYYY-MM-DD` a date field reads and writes, in local time. */
export function toDayValue(date: Date): string {
  const pad = (part: number) => String(part).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

export function daysUntil(value: string, now = new Date()): number {
  const today = new Date(now);
  today.setHours(0, 0, 0, 0);
  return Math.round((parseDay(value).getTime() - today.getTime()) / DAY_MS);
}

/** "today", "tomorrow", "in 4 days", "2 days late", then the date itself. */
export function dayLabel(value: string, now = new Date()): string {
  const days = daysUntil(value, now);
  if (days === 0) return 'today';
  if (days === 1) return 'tomorrow';
  if (days === -1) return '1 day late';
  if (days < 0) return `${-days} days late`;
  if (days <= 7) return `in ${days} days`;
  const date = parseDay(value);
  return date.toLocaleDateString('en-US', {
    month: 'short',
    day: 'numeric',
    ...(date.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' }),
  });
}
