import { countOfKind, pluralKind } from './kinds';

interface BrowseView {
  kind: string | undefined;
  search: string;
  /** What the list below holds, once it is in. */
  found: { count: number; more: boolean } | undefined;
  /** How many there are in all, when that is known for this view. */
  total: number | undefined;
  /** How many projects the page is narrowed to; none means all of them. */
  projectCount: number;
}

/** The line at the top of browse: always something true about what is below it. */
export function browseHeadline({ kind, search, found, total, projectCount }: BrowseView): string {
  if (search) {
    if (!found) return 'looking.';
    if (found.count === 0) return found.more ? 'nothing on this page.' : 'nothing found.';
    if (found.more) return `${found.count}+ found.`;
    return `${found.count} found.`;
  }
  const noun = kind ? pluralKind(kind) : 'memories';
  if (projectCount > 0)
    return `${noun} in ${projectCount === 1 ? 'one project' : `${projectCount} projects`}.`;
  if (total === undefined) return `${noun}.`;
  if (kind) return `${countOfKind(kind, total)}.`;
  return `${total.toLocaleString('en-US')} ${total === 1 ? 'memory' : 'memories'}.`;
}
