import { countWord } from '@/components/home/home-format';

/** The line at the top of the raw notes: how many there are, or how many are left. */
export function captureHeadline({
  total,
  more,
  shown,
}: {
  total: number | undefined;
  /** The list stops at the newest ones, so the total is only what it reached. */
  more: boolean;
  /** How many the filters let through, when there are any. */
  shown: number | undefined;
}): string {
  if (shown !== undefined) return shown === 0 ? 'nothing found.' : `${shown} found.`;
  if (total === undefined) return 'raw notes.';
  if (more) return `${total}+ raw notes.`;
  return `${countWord(total)} raw note${total === 1 ? '' : 's'}.`;
}
