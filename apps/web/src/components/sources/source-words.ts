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
  status: CrawlStatus | undefined,
  pages = 0,
  started = false
): SourceState {
  if (started) return 'reading';
  const state = STATE_OF[status ?? 'pending'];
  // Stopping a second read puts a source back to pending with its pages intact.
  return state === 'waiting' && pages > 0 ? 'partial' : state;
}

export function isFolder(type: SourceType | undefined): boolean {
  return type === 'local';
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

/** How a crawl is going, as a sentence, and how far along it is when that is known. */
export function crawlProgress(
  progress: CrawlProgressData | undefined,
  folder = false
): { sentence: string; percent: number | null } {
  const read = progress?.documents_stored ?? progress?.pages_crawled ?? 0;
  const noun = folder ? 'file' : 'page';
  if (!progress || read === 0) return { sentence: `Finding the first ${noun}s.`, percent: null };

  const missed = progress.errors ?? 0;
  const parts = [`${capitalize(countOf(read, noun))} so far.`];
  if (missed > 0) {
    parts.push(`${capitalize(countWord(missed))} would not load.`);
  }
  const percent = Number.isFinite(progress.percentage)
    ? Math.min(100, Math.max(0, progress.percentage))
    : null;
  return { sentence: parts.join(' '), percent };
}

function capitalize(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** The page being read right now, without the site in front. */
export function currentPage(progress: CrawlProgressData | undefined): string | null {
  const url = progress?.current_url;
  if (!url) return null;
  return URL.canParse(url) ? new URL(url).pathname : url;
}

/** What someone typed as a full web address, or null when it can't be one. */
export function siteAddress(typed: string): string | null {
  const text = typed.trim();
  if (!text || /\s/.test(text)) return null;
  const withScheme = /^[a-z][a-z\d+.-]*:\/\//i.test(text) ? text : `https://${text}`;
  if (!URL.canParse(withScheme)) return null;
  const url = new URL(withScheme);
  const reachable = url.hostname.includes('.') || url.hostname === 'localhost';
  return /^https?:$/.test(url.protocol) && reachable ? withScheme : null;
}

/** One pattern a line, blank lines dropped. */
export function patternLines(text: string): string[] {
  return text
    .split('\n')
    .map(line => line.trim())
    .filter(Boolean);
}

/** What starting a crawl does for this source. Pages already read are left alone. */
export function readAction(pages: number, folder: boolean, state: SourceState): string {
  if (pages > 0) return `find new ${folder ? 'files' : 'pages'}`;
  return state === 'failed' ? 'try again' : 'read it';
}
