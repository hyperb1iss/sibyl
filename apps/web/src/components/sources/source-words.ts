import { countOf, countWord } from '@/components/home/home-format';
import { Book, BookOpen, Check, type IconComponent, Pause, X } from '@/components/ui/icons';
import type { CrawlStatus, SourceSummary, SourceType } from '@/lib/api/sources';
import type { CrawlProgressData } from '@/lib/hooks/sources';

export type SourceState = 'read' | 'reading' | 'waiting' | 'failed' | 'partial';

export const SOURCE_STATES: Record<
  SourceState,
  { label: string; icon: IconComponent; fill: string }
> = {
  read: { label: 'read', icon: Check, fill: 'bg-fill-green text-fill-ink' },
  reading: { label: 'reading', icon: BookOpen, fill: 'bg-fill-cyan text-fill-ink' },
  waiting: { label: 'not read yet', icon: Book, fill: 'bg-fill-slate text-fill-paper' },
  failed: { label: 'failed', icon: X, fill: 'bg-fill-red text-fill-ink' },
  partial: { label: 'partly read', icon: Pause, fill: 'bg-fill-yellow text-fill-ink' },
};

const STATE_OF: Record<CrawlStatus, SourceState> = {
  completed: 'read',
  in_progress: 'reading',
  pending: 'waiting',
  failed: 'failed',
  partial: 'partial',
};

export function sourceState(
  type: SourceType | undefined,
  status: CrawlStatus | undefined,
  pages = 0,
  started = false
): SourceState {
  if (started) return 'reading';
  let state = STATE_OF[status ?? 'pending'];
  // Nothing reads a website, whatever an old backup says about it.
  if (state === 'reading' && !isFolder(type)) state = 'waiting';
  // Version 1.11 put a source back to pending when its reading was stopped, with its pages.
  return state === 'waiting' && pages > 0 ? 'partial' : state;
}

/** Whether Sibyl can read it. Every other source is a website that version 1.11 or earlier read. */
export function isFolder(type: SourceType | undefined): boolean {
  return type === 'local';
}

const NOT_READ = 'Sibyl no longer reads websites.';

/** What to say about a source besides its state: why it failed, and that a site stays as it is. */
export function sourceNotes(type: SourceType, error: string | null): string[] {
  const notes = error ? [error] : [];
  if (isFolder(type) || error?.startsWith(NOT_READ)) return notes;
  return [...notes, `${NOT_READ} The pages of this one can still be read and searched.`];
}

/** Where a source is, the way a person would write it. */
export function sourcePlace(url: string): string {
  return url
    .replace(/^file:\/\//, '')
    .replace(/^https?:\/\/(www\.)?/, '')
    .replace(/(.)\/$/, '$1');
}

/** Where a page is on its site, readable where the address allows it. */
export function pagePath(url: string): string {
  if (!URL.canParse(url)) return url;
  const { pathname, search } = new URL(url);
  try {
    return decodeURI(pathname) + search;
  } catch {
    // An address can hold a "%" that encodes nothing readable, such as /caf%E9.
    return pathname + search;
  }
}

/** "120 pages", or files when it is a folder. */
export function pagesIn(count: number, folder: boolean): string {
  return countOf(count, folder ? 'file' : 'page');
}

/** "two sites, 340 pages." */
export function sourcesHeadline(sources: SourceSummary[]): string {
  if (sources.length === 0) return 'nothing to read yet.';
  const folders = sources.filter(source => isFolder(source.metadata.source_type)).length;
  const sites = sources.length - folders;
  const pages = sources.reduce((total, source) => total + (source.metadata.document_count ?? 0), 0);
  const places = [
    sites > 0 && countOf(sites, 'site'),
    folders > 0 && countOf(folders, 'folder'),
  ].filter(Boolean);
  return `${places.join(' and ')}, ${pagesIn(pages, sites === 0)}.`;
}

/** How reading a folder is going, as a sentence. */
export function readingProgress(progress: CrawlProgressData | undefined): string {
  const read = progress?.documents_stored ?? 0;
  if (read === 0) return 'Finding the first files.';

  const missed = progress?.errors ?? 0;
  const sentence = `${capitalize(countOf(read, 'file'))} so far.`;
  return missed > 0 ? `${sentence} ${capitalize(countWord(missed))} would not load.` : sentence;
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** What reading a folder does. Files that were read before are left alone. */
export function readAction(pages: number, state: SourceState): string {
  if (pages > 0) return 'find new files';
  return state === 'failed' ? 'try again' : 'read it';
}
