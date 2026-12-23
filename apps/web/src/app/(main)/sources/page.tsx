'use client';

import { useMemo, useState } from 'react';
import { AddSourceDialog } from '@/components/sources/add-source-dialog';
import { AddSiteForm } from '@/components/sources/add-source-form';
import { failureReason } from '@/components/sources/failure-reason';
import {
  DEFAULT_SHELF,
  SHELF_SHOWS,
  SHELF_SORTS,
  type Shelf,
  shelve,
} from '@/components/sources/shelf';
import { SourceRow } from '@/components/sources/source-row';
import { sourcesHeadline } from '@/components/sources/source-words';
import { SourcesSkeleton } from '@/components/sources/sources-skeleton';
import { useSourceActions } from '@/components/sources/use-source-actions';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import { Search } from '@/components/ui/icons';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { useAllCrawlProgress, useSources } from '@/lib/hooks';
import { useClientPrefs } from '@/lib/storage';

/** Fewer than this and the whole list is in view, so there is nothing to find. */
const WORTH_SORTING = 5;

export default function SourcesPage() {
  const { data, isLoading, error, refetch } = useSources();
  const progress = useAllCrawlProgress();
  const actions = useSourceActions();
  const [adding, setAdding] = useState<'site' | 'folder' | null>(null);
  const [find, setFind] = useState('');
  const [prefs, setPrefs] = useClientPrefs<Shelf>({
    key: 'sources:shelf',
    defaultValue: DEFAULT_SHELF,
  });

  const sources = useMemo(() => data?.entities ?? [], [data]);
  const sortable = sources.length >= WORTH_SORTING;
  const shown = useMemo(
    () => shelve(sources, sortable ? { ...prefs, find } : { ...DEFAULT_SHELF, find: '' }),
    [sources, sortable, prefs, find]
  );

  if (error) {
    return (
      <div>
        <h1 className="text-display">sources</h1>
        <ErrorState
          title="The list of sources did not load"
          message={failureReason(error)}
          action={<Button onClick={() => refetch()}>try again</Button>}
        />
      </div>
    );
  }
  if (isLoading) return <SourcesSkeleton />;

  return (
    <div>
      <div className="mb-8 flex flex-col items-start justify-between gap-x-8 gap-y-5 md:flex-row md:items-end">
        <h1 className="text-display">{sourcesHeadline(sources)}</h1>
        {sources.length > 0 && (
          <Button size="lg" className="shrink-0" onClick={() => setAdding('site')}>
            add a source
          </Button>
        )}
      </div>

      {sources.length === 0 ? (
        <div className="max-w-3xl">
          <p className="mb-8 text-xl text-sc-fg-muted">
            Give Sibyl a docs site and it reads the pages. After that, any agent on your team can
            look things up in them.
          </p>
          <AddSiteForm onAdd={actions.add} />
          <button
            type="button"
            onClick={() => setAdding('folder')}
            className="mt-2 min-h-11 text-lg font-semibold underline underline-offset-4"
          >
            read a folder instead
          </button>
        </div>
      ) : (
        <>
          {sortable && (
            <div className="mb-1 grid grid-cols-2 gap-1 sm:grid-cols-[minmax(0,1fr)_11.5rem_11.5rem]">
              <div className="col-span-2 sm:col-span-1">
                <Input
                  icon={<Search width={20} height={20} />}
                  aria-label="Find a source"
                  placeholder="find a source"
                  value={find}
                  onChange={event => setFind(event.target.value)}
                  className="min-h-13 text-lg"
                />
              </div>
              <Select
                value={prefs.show}
                onValueChange={show => setPrefs(p => ({ ...p, show: show as Shelf['show'] }))}
              >
                <SelectTrigger aria-label="Show" className="min-h-13 min-w-0!">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {SHELF_SHOWS.map(option => (
                    <SelectItem key={option.value} value={option.value}>
                      {option.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Select
                value={prefs.sort}
                onValueChange={sort => setPrefs(p => ({ ...p, sort: sort as Shelf['sort'] }))}
              >
                <SelectTrigger aria-label="Sort" className="min-h-13 min-w-0!">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {SHELF_SORTS.map(option => (
                    <SelectItem key={option.value} value={option.value}>
                      {option.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}
          {shown.length > 0 ? (
            <ul className="flex flex-col gap-1">
              {shown.map(source => (
                <li key={source.id}>
                  <SourceRow
                    source={source}
                    started={actions.started.has(source.id)}
                    progress={progress.get(source.id)}
                    onRead={() => actions.read(source.id, source.name, source.metadata.crawl_depth)}
                    onStop={() => actions.stop(source.id, source.name)}
                    onRecount={() => actions.recount(source.id, source.name)}
                    onDelete={() => actions.remove(source.id, source.name)}
                  />
                </li>
              ))}
            </ul>
          ) : (
            <p className="bg-sc-bg-elevated px-5.5 py-8 text-lg">
              No source fits that.{' '}
              <button
                type="button"
                onClick={() => {
                  setFind('');
                  setPrefs(p => ({ ...p, show: 'all' }));
                }}
                className="font-semibold underline underline-offset-4"
              >
                show all {sources.length}
              </button>
            </p>
          )}
        </>
      )}

      <AddSourceDialog kind={adding} onKind={setAdding} onAdd={actions.add} />
    </div>
  );
}
