import { countOf } from '@/components/home/home-format';
import type { MemoryScope } from '@/lib/api';

export type SearchMode = 'all' | 'knowledge' | 'memory' | 'docs' | 'code';

export const SEARCH_MODES: { id: SearchMode; label: string }[] = [
  { id: 'all', label: 'everything' },
  { id: 'knowledge', label: 'memory' },
  { id: 'memory', label: 'raw notes' },
  { id: 'docs', label: 'docs' },
  { id: 'code', label: 'code' },
];

export function parseSearchMode(value: string | null): SearchMode {
  return SEARCH_MODES.find(mode => mode.id === value)?.id ?? 'all';
}

export type FilterKey =
  | 'people'
  | 'labels'
  | 'after'
  | 'before'
  | 'scope'
  | 'scope_key'
  | 'from'
  | 'thread'
  | 'types'
  | 'status'
  | 'since'
  | 'source'
  | 'whole'
  | 'language';

/** The filters only someone holding an ID can use. */
export const ID_FILTERS: readonly FilterKey[] = ['from', 'thread', 'scope_key'];

const NOTE_FILTERS: readonly FilterKey[] = [
  'people',
  'labels',
  'after',
  'before',
  'scope',
  ...ID_FILTERS,
];

/** The address keeps the filters, so a search can be sent to someone as it is. */
export const MODE_FILTERS: Record<SearchMode, readonly FilterKey[]> = {
  all: NOTE_FILTERS,
  memory: NOTE_FILTERS,
  knowledge: ['types', 'status', 'since'],
  docs: ['source', 'whole'],
  code: ['source', 'language'],
};

export function countFilters(params: URLSearchParams, keys: readonly FilterKey[]): number {
  return keys.reduce((count, key) => count + params.getAll(key).filter(Boolean).length, 0);
}

function list(value: string | null): string[] | undefined {
  const parts = (value ?? '')
    .split(',')
    .map(part => part.trim())
    .filter(Boolean);
  return parts.length > 0 ? parts : undefined;
}

/** What the search API takes to narrow raw notes. */
export function noteFilters(params: URLSearchParams) {
  const after = params.get('after');
  const before = params.get('before');
  return {
    source_id: params.get('from')?.trim() || undefined,
    memory_scope: (params.get('scope') || 'private') as MemoryScope,
    scope_key: params.get('scope_key')?.trim() || undefined,
    participants: list(params.get('people')),
    labels: list(params.get('labels')),
    thread_id: params.get('thread')?.trim() || undefined,
    occurred_after: after ? `${after}T00:00:00Z` : undefined,
    occurred_before: before ? `${before}T23:59:59Z` : undefined,
  };
}

const LONGEST_QUOTE = 32;

/** "24 things about refund." */
export function searchHeadline({
  query,
  count,
  mode,
  wholePages,
}: {
  query: string;
  count: number;
  mode: SearchMode;
  wholePages: boolean;
}): string {
  const noun =
    mode === 'code'
      ? 'code example'
      : mode === 'docs'
        ? wholePages
          ? 'page'
          : 'passage'
        : 'thing';
  const quoted = query.length <= LONGEST_QUOTE;
  if (count === 0) return quoted ? `nothing about ${query}.` : 'nothing like that.';
  return quoted ? `${countOf(count, noun)} about ${query}.` : `${countOf(count, noun)} found.`;
}

export function daysAgo(days: number): string {
  const date = new Date();
  date.setDate(date.getDate() - days);
  return date.toISOString().slice(0, 10);
}
