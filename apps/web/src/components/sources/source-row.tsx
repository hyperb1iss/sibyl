'use client';

import Link from 'next/link';
import { useState } from 'react';
import { RelativeTime } from '@/components/net/net-primitives';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import type { SourceSummary } from '@/lib/api/sources';
import type { CrawlProgressData } from '@/lib/hooks/sources';
import { CrawlBar } from './crawl-bar';
import {
  isFolder,
  pagesIn,
  readAction,
  SOURCE_STATES,
  sourcePlace,
  sourceState,
} from './source-words';

interface SourceRowProps {
  source: SourceSummary;
  /** Someone started reading it, whether or not the server says so yet. */
  started: boolean;
  progress: CrawlProgressData | undefined;
  onRead: () => void;
  onStop: () => void;
  onRecount: () => void;
  onDelete: () => void;
}

const ACTION =
  'relative z-10 min-h-11 bg-sc-bg-highlight px-4.5 font-semibold font-wide transition-colors duration-100 hover:bg-sc-bg-dark';

/** One place Sibyl reads from. The row opens it; the buttons on it act on it. */
export function SourceRow({
  source,
  started,
  progress,
  onRead,
  onStop,
  onRecount,
  onDelete,
}: SourceRowProps) {
  const [confirming, setConfirming] = useState(false);
  const { metadata, name } = source;
  const folder = isFolder(metadata.source_type);
  const pages = metadata.document_count ?? 0;
  const state = sourceState(metadata.crawl_status, pages, started);
  const { label, fill } = SOURCE_STATES[state];
  const noun = folder ? 'files' : 'pages';
  const action = readAction(pages, folder, state);

  return (
    <article className="relative flex flex-col bg-sc-bg-elevated transition-colors duration-100 hover:bg-sc-bg-surface sm:flex-row">
      <span
        className={`shrink-0 px-4.5 py-1.5 text-lg leading-tight font-bold font-wide sm:w-32 sm:py-5 ${fill}`}
      >
        {label}
      </span>
      <div className="flex min-w-0 flex-1 flex-wrap items-start gap-x-8 gap-y-4 px-5.5 py-4.5">
        <div className="min-w-0 flex-[3_1_20rem]">
          <h2 className="text-2xl leading-snug font-semibold font-wide [overflow-wrap:anywhere]">
            <Link href={`/sources/${source.id}`} className="after:absolute after:inset-0">
              {name}
            </Link>
          </h2>
          <p className="mt-0.5 truncate text-sc-fg-muted">{sourcePlace(metadata.url ?? '')}</p>
          {source.description && <p className="mt-2 line-clamp-2">{source.description}</p>}
          {state === 'reading' && (
            <div className="mt-4">
              <CrawlBar progress={progress} folder={folder} name={name} />
            </div>
          )}
          {state === 'failed' && metadata.crawl_error && (
            <p className="mt-2 text-sc-red">{metadata.crawl_error}</p>
          )}
        </div>
        <div className="w-36 min-w-0 max-xl:empty:hidden">
          {pages > 0 && state !== 'reading' && (
            <p className="text-lg font-semibold">{pagesIn(pages, folder)}</p>
          )}
          {metadata.last_crawled && state !== 'reading' && (
            <p className="text-sc-fg-muted">
              read <RelativeTime iso={metadata.last_crawled} />
            </p>
          )}
        </div>
        <div className="flex gap-1 xl:w-64 xl:justify-end">
          {state === 'reading' ? (
            <button
              type="button"
              onClick={onStop}
              aria-label={`Stop reading ${name}`}
              className={ACTION}
            >
              stop
            </button>
          ) : (
            <button
              type="button"
              onClick={onRead}
              aria-label={`${action}: ${name}`}
              className={ACTION}
            >
              {action}
            </button>
          )}
          <DropdownMenu>
            <DropdownMenuTrigger aria-label={`More for ${name}`} className={ACTION}>
              more
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={onRecount} className="min-h-11">
                count {noun} again
              </DropdownMenuItem>
              <DropdownMenuItem
                destructive
                onSelect={() => setConfirming(true)}
                className="min-h-11"
              >
                delete
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>
      <ConfirmDialog
        open={confirming}
        onOpenChange={setConfirming}
        title={`Delete ${name}?`}
        description={deleteWarning(pages, folder)}
        confirmLabel="Delete"
        variant="danger"
        onConfirm={() => {
          setConfirming(false);
          onDelete();
        }}
      />
    </article>
  );
}

export function deleteWarning(pages: number, folder: boolean): string {
  if (pages === 0) return "Sibyl hasn't read anything from it yet.";
  return `Sibyl forgets the ${pagesIn(pages, folder)} it read there. You can add it again later.`;
}
