'use client';

import Link from 'next/link';
import { useSearchParams } from 'next/navigation';
import { useEffect, useId, useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { countOf } from '@/components/home/home-format';
import { usePeople, useProjectNames } from '@/components/memory/use-people';
import { CodeResult } from '@/components/search/code-result';
import { DocResult } from '@/components/search/doc-result';
import { type FilterChange, SearchFilters } from '@/components/search/search-filters';
import {
  countFilters,
  MODE_FILTERS,
  noteFilters,
  parseSearchMode,
  SEARCH_MODES,
  searchHeadline,
} from '@/components/search/search-params';
import { SearchResultCard } from '@/components/search/search-result';
import { ResultsSkeleton } from '@/components/search/search-skeleton';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import { NavArrowDown, Search, X } from '@/components/ui/icons';
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs';
import type { StatsResponse } from '@/lib/api';
import { failureReason } from '@/lib/api/failure-reason';
import { useCodeExamples, useRAGHybridSearch, useSearch, useSources, useStats } from '@/lib/hooks';
import { useProjectContext } from '@/lib/project-context';

const TRY = 'min-h-11 text-left text-lg font-semibold underline underline-offset-4';

/** Writes to the address in place, so what is on screen can be reloaded or sent. */
function updateAddress(changes: FilterChange & { q?: string; mode?: string }) {
  const params = new URLSearchParams(window.location.search);
  for (const [key, value] of Object.entries(changes)) {
    params.delete(key);
    for (const item of [value ?? ''].flat()) if (item) params.append(key, item);
  }
  const search = params.toString();
  window.history.replaceState(null, '', search ? `/search?${search}` : '/search');
}

/** Results listed before the rest are a click away. */
const RESULTS_FIRST = 12;

export function SearchContent({ initialStats }: { initialStats?: StatsResponse }) {
  const params = useSearchParams();
  const { selectedProjects, isAll, scopeReady, clearProjects } = useProjectContext();
  const projectIds = isAll ? undefined : selectedProjects;
  const query = params.get('q')?.trim() ?? '';
  const mode = parseSearchMode(params.get('mode'));
  const filtersOn = countFilters(params, MODE_FILTERS[mode]);
  const inputRef = useRef<HTMLInputElement>(null);
  const resultsRef = useRef<HTMLUListElement>(null);
  const filtersId = useId();

  const [draft, setDraft] = useState(query);
  const [asked, setAsked] = useState(query);
  if (query !== asked) {
    setAsked(query);
    setDraft(query);
  }

  // Filters that are on show themselves until someone folds them away.
  const [filtersOpen, setFiltersOpen] = useState<boolean | null>(null);
  const showFilters = filtersOpen ?? filtersOn > 0;

  // The best few first. Asking something else folds the list again.
  const asking = params.toString();
  const [unfolded, setUnfolded] = useState<string | null>(null);
  const shown = unfolded === asking ? Number.POSITIVE_INFINITY : RESULTS_FIRST;

  const { data: stats } = useStats(initialStats);
  const { data: sourcesData } = useSources();
  const people = usePeople();
  const projectNames = useProjectNames();
  const sources = sourcesData?.entities ?? [];

  const canSearch = scopeReady && query.length > 0;
  const everything = useSearch(
    {
      query,
      project_ids: projectIds,
      limit: 50,
      include_documents: true,
      include_graph: true,
      include_raw_memory: true,
      ...noteFilters(params),
    },
    { enabled: canSearch && mode === 'all', keepPreviousResults: false }
  );
  const notes = useSearch(
    {
      query,
      project_ids: projectIds,
      types: ['raw_memory'],
      limit: 50,
      include_documents: false,
      include_graph: false,
      include_raw_memory: true,
      ...noteFilters(params),
    },
    { enabled: canSearch && mode === 'memory', keepPreviousResults: false }
  );
  const types = params.getAll('types');
  const memories = useSearch(
    {
      query,
      project_ids: projectIds,
      types: types.length > 0 ? types : undefined,
      status: params.get('status') || undefined,
      since: params.get('since') || undefined,
      limit: 50,
      include_documents: false,
      include_graph: true,
      include_raw_memory: false,
    },
    { enabled: canSearch && mode === 'knowledge', keepPreviousResults: false }
  );
  const wholePages = params.get('whole') === '1';
  const docs = useRAGHybridSearch(
    {
      query,
      source_id: params.get('source') || undefined,
      match_count: 20,
      return_mode: wholePages ? 'pages' : 'chunks',
      include_context: true,
    },
    { enabled: mode === 'docs' && query.length > 0 }
  );
  const code = useCodeExamples(
    {
      query,
      source_id: params.get('source') || undefined,
      language: params.get('language') || undefined,
      match_count: 20,
    },
    { enabled: mode === 'code' && query.length > 0 }
  );

  const inProjects = mode !== 'docs' && mode !== 'code';
  const found = mode === 'all' ? everything : mode === 'memory' ? notes : memories;
  const active = inProjects ? found : mode === 'docs' ? docs : code;
  const more = Math.max((found.data?.results.length ?? 0) - shown, 0);
  const waiting = active.isLoading || (inProjects && !scopeReady);
  const count = active.data?.total ?? 0;

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  const headline = !query
    ? stats?.total_entities
      ? `${stats.total_entities.toLocaleString('en-US')} things to look through.`
      : 'find anything.'
    : active.error
      ? 'the search failed.'
      : waiting
        ? 'looking.'
        : searchHeadline({ query, count, mode, wholePages });

  const everyonesDocs = "your organization's docs";
  const places = [
    inProjects && (isAll ? 'every project' : countOf(selectedProjects.length, 'project')),
    (!inProjects || found.data?.filters.document_scope === 'organization') && everyonesDocs,
  ].filter(Boolean);

  // The button goes away with the click, so focus moves to what took its place.
  const showRest = () => {
    flushSync(() => setUnfolded(asking));
    resultsRef.current?.children[RESULTS_FIRST]?.querySelector('a')?.focus();
  };
  const clearSearch = () => {
    setDraft('');
    updateAddress({ q: '' });
    inputRef.current?.focus();
  };
  const clearFilters = () =>
    updateAddress(Object.fromEntries(MODE_FILTERS[mode].map(key => [key, ''])));

  return (
    <div>
      <h1 aria-live="polite" className="text-display [overflow-wrap:anywhere]">
        {headline}
      </h1>
      <p className="mt-3 mb-7 text-lg text-sc-fg-muted">
        {query
          ? `Looked in ${places.join(' and ')}.`
          : `Ask in your own words. This looks in ${places.join(' and ')}.`}
      </p>

      <form
        onSubmit={event => {
          event.preventDefault();
          updateAddress({ q: draft.trim() });
        }}
      >
        <div className="flex gap-1">
          <div className="relative min-w-0 flex-1">
            <Search
              width={26}
              height={26}
              aria-hidden="true"
              className="pointer-events-none absolute top-1/2 left-5 -translate-y-1/2 max-sm:hidden"
            />
            <input
              ref={inputRef}
              type="text"
              enterKeyHint="search"
              aria-label="Search"
              placeholder="how do refunds work?"
              value={draft}
              onChange={event => setDraft(event.target.value)}
              className="min-h-17 w-full border-b-3 border-transparent bg-sc-bg-highlight pr-14 pl-5 text-xl placeholder:text-sc-fg-muted focus:border-sc-cyan focus:outline-none sm:pl-15 sm:text-2xl"
            />
            {draft && (
              <button
                type="button"
                aria-label="Clear the search"
                onClick={clearSearch}
                className="absolute inset-y-0 right-0 flex w-14 items-center justify-center hover:bg-sc-bg-surface"
              >
                <X width={22} height={22} />
              </button>
            )}
          </div>
          <Button type="submit" size="lg" disabled={!draft.trim()} className="max-sm:hidden">
            search
          </Button>
        </div>

        <div className="mt-1 mb-1 flex flex-wrap items-start gap-1">
          <Tabs
            value={mode}
            onValueChange={next => updateAddress({ mode: next === 'all' ? '' : next })}
            variant="pills"
            className="contents"
          >
            <TabsList className="flex-wrap max-sm:contents" aria-label="Where to look">
              {SEARCH_MODES.map(option => (
                <TabsTrigger
                  key={option.id}
                  value={option.id}
                  className="min-h-12 max-sm:grow max-sm:px-3!"
                >
                  {option.label}
                </TabsTrigger>
              ))}
            </TabsList>
          </Tabs>
          <button
            type="button"
            aria-expanded={showFilters}
            aria-controls={showFilters ? filtersId : undefined}
            onClick={() => setFiltersOpen(!showFilters)}
            className="flex min-h-12 items-center justify-center gap-2.5 bg-sc-bg-highlight px-4 font-semibold font-wide transition-colors duration-100 hover:bg-sc-bg-surface max-sm:grow sm:ml-auto"
          >
            filter
            {filtersOn > 0 && (
              <span className="min-w-7 bg-fill-magenta px-2 text-center font-extrabold text-fill-ink">
                {filtersOn}
                <span className="sr-only"> on</span>
              </span>
            )}
            <NavArrowDown
              aria-hidden="true"
              className={`size-5 transition-transform duration-100 ${showFilters ? 'rotate-180' : ''}`}
            />
          </button>
        </div>
        {showFilters && (
          <SearchFilters
            id={filtersId}
            mode={mode}
            params={params}
            kindCounts={stats?.entity_counts ?? {}}
            sources={sources}
            onChange={updateAddress}
          />
        )}
      </form>

      {query && (
        <div className="mt-8">
          {waiting ? (
            <ResultsSkeleton />
          ) : active.error ? (
            <ErrorState
              title="Sibyl could not look that up"
              message={`${failureReason(active.error)} Try again in a moment.`}
              action={<Button onClick={() => active.refetch()}>try again</Button>}
            />
          ) : count === 0 ? (
            <section aria-labelledby="try-heading">
              <h2 id="try-heading" className="text-title">
                {inProjects || sources.length > 0 ? 'try this' : 'Sibyl has no docs to read yet.'}
              </h2>
              <ul className="mt-3 flex flex-col items-start">
                {(inProjects || sources.length > 0) && (
                  <li className="flex min-h-11 items-center text-lg">
                    Use fewer words, or the ones your team would use.
                  </li>
                )}
                {filtersOn > 0 && (
                  <li>
                    <button type="button" onClick={clearFilters} className={TRY}>
                      turn off {filtersOn === 1 ? 'the filter' : `the ${filtersOn} filters`}
                    </button>
                  </li>
                )}
                {mode !== 'all' && (
                  <li>
                    <button
                      type="button"
                      onClick={() => updateAddress({ mode: '' })}
                      className={TRY}
                    >
                      look in everything
                    </button>
                  </li>
                )}
                {inProjects && !isAll && (
                  <li>
                    <button type="button" onClick={clearProjects} className={TRY}>
                      look in every project
                    </button>
                  </li>
                )}
                <li>
                  {inProjects ? (
                    <Link href="/entities" className={`${TRY} flex items-center`}>
                      browse all of it
                    </Link>
                  ) : (
                    <Link href="/sources" className={`${TRY} flex items-center`}>
                      {sources.length > 0 ? 'see what Sibyl has read' : 'add a folder of docs'}
                    </Link>
                  )}
                </li>
              </ul>
            </section>
          ) : (
            <ul ref={resultsRef} className="flex flex-col gap-1">
              {inProjects
                ? found.data?.results.slice(0, shown).map(result => (
                    <li key={result.id}>
                      <SearchResultCard
                        result={result}
                        author={people.get(String(result.metadata?.created_by))?.name}
                        project={projectNames.get(String(result.metadata?.project_id))}
                      />
                    </li>
                  ))
                : mode === 'docs'
                  ? docs.data?.results.map(result => (
                      <li key={'chunk_id' in result ? result.chunk_id : result.document_id}>
                        <DocResult result={result} />
                      </li>
                    ))
                  : code.data?.examples.map(result => (
                      <li key={result.chunk_id}>
                        <CodeResult result={result} />
                      </li>
                    ))}
              {inProjects && more > 0 && (
                <li>
                  <button
                    type="button"
                    onClick={showRest}
                    className="min-h-14 w-full bg-sc-bg-elevated px-4.5 text-left text-lg font-semibold -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
                  >
                    show {more} more
                  </button>
                </li>
              )}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
