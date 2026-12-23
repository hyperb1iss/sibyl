import { parseApiError } from './errors';

/** Why a request failed, as a sentence. The API sends JSON; people get its message. */
export function failureReason(error: unknown, otherwise = 'Something went wrong.'): string {
  const reason =
    parseApiError(error)?.message ?? (error instanceof Error ? error.message : undefined);
  const text = reason?.trim();
  if (!text || text.startsWith('{') || text.startsWith('<')) return otherwise;
  return /[.!?]$/.test(text) ? text : `${text}.`;
}
