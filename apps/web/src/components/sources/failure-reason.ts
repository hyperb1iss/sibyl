import { parseApiError } from '@/lib/api/errors';

/** Why a request failed, as a sentence. The API sends JSON; people get its message. */
export function failureReason(error: unknown): string {
  const reason =
    parseApiError(error)?.message ?? (error instanceof Error ? error.message : undefined);
  const text = reason?.trim();
  if (!text || text.startsWith('{') || text.startsWith('<')) return 'Something went wrong.';
  return /[.!?]$/.test(text) ? text : `${text}.`;
}
