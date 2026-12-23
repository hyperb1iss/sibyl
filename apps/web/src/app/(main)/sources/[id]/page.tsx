'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { use, useState } from 'react';
import { ROUTE_CONFIG, useSetBreadcrumb } from '@/components/layout/breadcrumb';
import { Disclosure, Facts } from '@/components/memory/disclosure';
import { RelativeTime } from '@/components/net/net-primitives';
import { BLOCK_ACTION } from '@/components/sources/block-action';
import { CrawlBar } from '@/components/sources/crawl-bar';
import { failureReason } from '@/components/sources/failure-reason';
import { LimitsDialog } from '@/components/sources/limits-dialog';
import { deleteWarning } from '@/components/sources/source-row';
import {
  isFolder,
  pagePath,
  pagesIn,
  readAction,
  SOURCE_STATES,
  sourcePlace,
  sourceState,
} from '@/components/sources/source-words';
import { SourceDetailSkeleton } from '@/components/sources/sources-skeleton';
import { useSourceActions } from '@/components/sources/use-source-actions';
import { Button } from '@/components/ui/button';
import { ConfirmDialog } from '@/components/ui/confirm-dialog';
import { ErrorState } from '@/components/ui/empty-state';
import { ExternalLink } from '@/components/ui/icons';
import { useAllCrawlProgress, useSource, useSourcePages } from '@/lib/hooks';

const PAGES_AT_A_TIME = 50;

interface SourceDetailPageProps {
  params: Promise<{ id: string }>;
}

export default function SourceDetailPage({ params }: SourceDetailPageProps) {
  const { id } = use(params);
  const router = useRouter();
  const [limit, setLimit] = useState(PAGES_AT_A_TIME);
  const { data: source, error } = useSource(id);
  const { data: pageList, isFetching, error: pagesError, refetch } = useSourcePages(id, { limit });
  const progress = useAllCrawlProgress().get(id);
  const actions = useSourceActions();
  const [limitsOpen, setLimitsOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);

  useSetBreadcrumb([
    { label: ROUTE_CONFIG[''].label, href: '/' },
    { label: ROUTE_CONFIG.sources.label, href: '/sources' },
    { label: source?.name || 'Loading…', isName: Boolean(source?.name) },
  ]);

  if (error) {
    return (
      <ErrorState
        title="That source did not load"
        message={failureReason(error)}
        action={
          <Link href="/sources" className="font-semibold underline underline-offset-4">
            see every source
          </Link>
        }
      />
    );
  }
  if (!source) return <SourceDetailSkeleton label="Loading the source" />;

  const folder = isFolder(source.source_type);
  const noun = folder ? 'files' : 'pages';
  const state = sourceState(source.crawl_status, source.document_count, actions.started.has(id));
  const { label, fill } = SOURCE_STATES[state];
  const pages = pageList?.pages ?? [];
  const total = pageList?.total ?? source.document_count;

  return (
    <div className="flex flex-col gap-1">
      <header className={`flex flex-col gap-5 px-[clamp(1.375rem,3vw,2.75rem)] pt-7 pb-8 ${fill}`}>
        <p className="text-lg">
          <span className="font-bold">{label}</span>
          {source.last_crawled_at && state !== 'reading' && (
            <>
              {', '}
              <RelativeTime iso={source.last_crawled_at} />
            </>
          )}
        </p>
        <h1 className="text-[clamp(2.375rem,4.3vw,3.875rem)] leading-[0.98] break-words">
          {source.name}
        </h1>
        {source.description && (
          <p className="max-w-[26em] text-2xl leading-snug font-medium">{source.description}</p>
        )}
        {folder ? (
          <p className="text-lg break-words">{sourcePlace(source.url)}</p>
        ) : (
          <a
            href={source.url}
            target="_blank"
            rel="noopener noreferrer"
            className="flex min-h-11 w-fit max-w-full items-center gap-2 text-lg font-semibold underline underline-offset-4"
          >
            <span className="truncate">{sourcePlace(source.url)}</span>
            <ExternalLink width={18} height={18} aria-label="opens in a new tab" />
          </a>
        )}
        {source.last_error && state !== 'reading' && (
          <p className="max-w-[42em] font-semibold">{source.last_error}</p>
        )}
        <div className="mt-2 flex flex-wrap gap-1">
          {state === 'reading' ? (
            <button
              type="button"
              onClick={() => actions.stop(id, source.name)}
              className={BLOCK_ACTION}
            >
              stop reading
            </button>
          ) : (
            <button
              type="button"
              onClick={() => actions.read(id, source.name, source.crawl_depth)}
              className={BLOCK_ACTION}
            >
              {readAction(source.document_count, folder, state)}
            </button>
          )}
          {!folder && (
            <button type="button" onClick={() => setLimitsOpen(true)} className={BLOCK_ACTION}>
              what to read
            </button>
          )}
        </div>
      </header>

      {state === 'reading' && (
        <div className="bg-sc-bg-elevated px-[clamp(1.375rem,3vw,2.75rem)] py-5 text-lg">
          <CrawlBar progress={progress} folder={folder} name={source.name} />
        </div>
      )}

      <section aria-labelledby="pages-heading" className="mt-9">
        <h2 id="pages-heading" className="mb-4 text-title">
          {total > 0 ? pagesIn(total, folder) : pagesError ? noun : `no ${noun} yet`}
        </h2>
        {pagesError && !pageList ? (
          <div className="flex flex-col items-start gap-4 bg-sc-bg-elevated px-5.5 py-8">
            <p className="text-lg">The list didn't load. {failureReason(pagesError)}</p>
            <Button variant="secondary" onClick={() => refetch()} loading={isFetching}>
              try again
            </Button>
          </div>
        ) : !pageList ? (
          <div
            role="status"
            aria-label="Loading pages"
            className="h-20 animate-pulse bg-sc-bg-elevated"
          />
        ) : pages.length === 0 ? (
          <p className="bg-sc-bg-elevated px-5.5 py-8 text-lg">
            {state === 'reading'
              ? 'They show up here as Sibyl reads them.'
              : `Every ${folder ? 'file' : 'page'} Sibyl reads shows up here, and any agent can look things up in it.`}
          </p>
        ) : (
          <ul className="flex flex-col gap-1">
            {pages.map(page => (
              <li
                key={page.id}
                className="relative flex items-stretch bg-sc-bg-elevated transition-colors duration-100 hover:bg-sc-bg-surface"
              >
                <div className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-8 gap-y-1 px-5.5 py-4">
                  <div className="min-w-0 flex-[3_1_18rem]">
                    <h3 className="text-xl leading-snug font-semibold font-wide [overflow-wrap:anywhere]">
                      <Link
                        href={`/sources/${id}/documents/${page.id}`}
                        className="after:absolute after:inset-0"
                      >
                        {page.title}
                      </Link>
                    </h3>
                    <p className="truncate text-sc-fg-muted">{pagePath(page.url)}</p>
                  </div>
                  <p className="flex-[1_1_9rem] text-sc-fg-muted">
                    {page.word_count.toLocaleString('en-US')} words
                    {page.has_code && ', with code'}
                  </p>
                </div>
                {!folder && (
                  <a
                    href={page.url}
                    target="_blank"
                    rel="noopener noreferrer"
                    aria-label={`Open ${page.title} on its site in a new tab`}
                    className="relative z-10 flex w-14 shrink-0 items-center justify-center -outline-offset-3 hover:bg-sc-bg-highlight"
                  >
                    <ExternalLink width={20} height={20} />
                  </a>
                )}
              </li>
            ))}
          </ul>
        )}
        {pages.length < total && pages.length > 0 && (
          <button
            type="button"
            disabled={isFetching}
            onClick={() => setLimit(shown => shown + PAGES_AT_A_TIME)}
            className="mt-1 min-h-14 w-full bg-sc-bg-highlight text-lg font-semibold transition-colors duration-100 hover:bg-sc-bg-surface disabled:opacity-60"
          >
            show {Math.min(PAGES_AT_A_TIME, total - pages.length)} more
          </button>
        )}
      </section>

      <div className="mt-9">
        <Disclosure label="details">
          <Facts
            rows={[
              { label: 'added', value: <RelativeTime iso={source.created_at} /> },
              { label: 'links deep', value: folder ? null : source.crawl_depth },
              { label: 'only pages like', value: source.include_patterns.join(', '), mono: true },
              { label: 'skips pages like', value: source.exclude_patterns.join(', '), mono: true },
              { label: 'pieces in search', value: source.chunk_count.toLocaleString('en-US') },
              { label: 'ID', value: source.id, mono: true },
            ]}
          />
          <div className="mt-6 flex flex-wrap gap-1">
            <button
              type="button"
              onClick={() => actions.recount(id, source.name)}
              className="min-h-11 bg-sc-bg-highlight px-4.5 font-semibold transition-colors duration-100 hover:bg-sc-bg-surface"
            >
              count the {folder ? 'files' : 'pages'} again
            </button>
            <button
              type="button"
              onClick={() => setDeleting(true)}
              className="min-h-11 bg-sc-bg-highlight px-4.5 font-semibold text-sc-red transition-colors duration-100 hover:bg-fill-red hover:text-fill-ink"
            >
              delete this source
            </button>
          </div>
        </Disclosure>
      </div>

      <LimitsDialog source={source} open={limitsOpen} onOpenChange={setLimitsOpen} />
      <ConfirmDialog
        open={deleting}
        onOpenChange={setDeleting}
        title={`Delete ${source.name}?`}
        description={deleteWarning(source.document_count, folder)}
        confirmLabel="Delete"
        variant="danger"
        loading={actions.removing}
        onConfirm={async () => {
          const gone = await actions.remove(id, source.name);
          setDeleting(false);
          if (gone) router.push('/sources');
        }}
      />
    </div>
  );
}
