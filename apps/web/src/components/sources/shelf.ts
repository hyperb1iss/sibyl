import type { SourceSummary } from '@/lib/api/sources';
import { isFolder, SOURCE_STATES, type SourceState, sourceState } from './source-words';

/** Which sources to list, and in what order. */
export interface Shelf {
  show: 'all' | 'sites' | 'folders' | SourceState;
  sort: 'newest' | 'name' | 'pages';
}

export const DEFAULT_SHELF: Shelf = { show: 'all', sort: 'newest' };

export const SHELF_SHOWS: { value: Shelf['show']; label: string }[] = [
  { value: 'all', label: 'all of them' },
  { value: 'sites', label: 'sites' },
  { value: 'folders', label: 'folders' },
  ...(Object.keys(SOURCE_STATES) as SourceState[]).map(state => ({
    value: state,
    label: SOURCE_STATES[state].label,
  })),
];

export const SHELF_SORTS: { value: Shelf['sort']; label: string }[] = [
  { value: 'newest', label: 'last read first' },
  { value: 'name', label: 'by name' },
  { value: 'pages', label: 'most pages first' },
];

function fits(source: SourceSummary, show: Shelf['show']): boolean {
  const folder = isFolder(source.metadata.source_type);
  if (show === 'all') return true;
  if (show === 'sites') return !folder;
  if (show === 'folders') return folder;
  const { source_type, crawl_status, document_count } = source.metadata;
  return sourceState(source_type, crawl_status, document_count) === show;
}

export function shelve(
  sources: SourceSummary[],
  { show, sort, find }: Shelf & { find: string }
): SourceSummary[] {
  const words = find.trim().toLowerCase();
  const readAt = (source: SourceSummary) => source.metadata.last_crawled || source.updated_at || '';

  return sources
    .filter(
      source =>
        fits(source, show) &&
        (!words ||
          [source.name, source.description, source.metadata.url].some(text =>
            text?.toLowerCase().includes(words)
          ))
    )
    .sort((a, b) => {
      if (sort === 'name') return a.name.localeCompare(b.name);
      if (sort === 'pages') {
        return (b.metadata.document_count ?? 0) - (a.metadata.document_count ?? 0);
      }
      return readAt(b).localeCompare(readAt(a));
    });
}
