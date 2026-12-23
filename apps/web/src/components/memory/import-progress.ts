import type { SourceImportStatusResponse } from '@/lib/api/memory';

function amount(count: number): string {
  return count.toLocaleString('en-US');
}

/** The line at the top of an import: how much is in, and whether more is coming. */
export function importHeadline({ status, progress }: SourceImportStatusResponse): string {
  const count = progress.imported_count;
  switch (status) {
    case 'completed':
      return count === 0 ? 'nothing new in it.' : `all ${amount(count)} are in.`;
    case 'failed':
      return count === 0 ? "it didn't work." : `it stopped at ${amount(count)}.`;
    case 'canceled':
      return count === 0 ? 'called off.' : `called off at ${amount(count)}.`;
    default:
      return count === 0 ? 'starting.' : `${amount(count)} in so far.`;
  }
}

export interface ImportPart {
  key: string;
  count: number;
  words: string;
  fill: string;
}

/** Where every message or file read so far ended up. The server counts repeats among the skipped. */
export function importParts({ progress }: SourceImportStatusResponse): ImportPart[] {
  const repeats = progress.dedupe_count;
  return [
    { key: 'in', count: progress.imported_count, words: 'brought in', fill: 'bg-fill-green' },
    { key: 'repeats', count: repeats, words: 'already here', fill: 'bg-fill-slate' },
    {
      key: 'skipped',
      count: Math.max(progress.skipped_count - repeats, 0),
      words: 'left out',
      fill: 'bg-fill-yellow',
    },
    { key: 'errors', count: progress.error_count, words: 'failed', fill: 'bg-fill-red' },
  ].filter(({ count }) => count > 0);
}
