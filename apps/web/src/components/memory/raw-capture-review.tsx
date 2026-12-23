'use client';

import { usePathname, useSearchParams } from 'next/navigation';
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useCaptureMemory } from '@/components/layout/capture-memory-context';
import { RelativeTime } from '@/components/net/net-primitives';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import { Input } from '@/components/ui/input';
import type { RawCaptureSummary } from '@/lib/api/memory';
import { getEntityColorVar, getEntityFill } from '@/lib/constants/entities';
import { useRawCapture, useRawCaptures } from '@/lib/hooks/memory';
import { CaptureArticle } from './capture-article';
import {
  type CaptureFilterState,
  CaptureFilters,
  type LinkFilter,
  type StateFilter,
} from './capture-filters';
import { captureHeadline } from './capture-headline';
import { CapturesSkeleton } from './captures-skeleton';
import { captureKind, captureLabel, utcTime } from './memory-words';
import { usePeople, useProjectNames } from './use-people';

const MAX_CAPTURE_RESULTS = 200;
const PAGER =
  'min-h-14 flex-1 bg-sc-bg-elevated px-5.5 text-lg font-semibold transition-colors duration-100 enabled:hover:bg-sc-bg-surface disabled:text-sc-fg-subtle';

function linkFilterFrom(value: string | null): LinkFilter {
  return value === 'linked' || value === 'unlinked' ? value : 'all';
}

function stateFilterFrom(value: string | null): StateFilter {
  return value === 'pending' || value === 'deferred' || value === 'archived' ? value : 'all';
}

function matchesWords(capture: RawCaptureSummary, query: string): boolean {
  if (!query) return true;
  return [
    capture.title,
    capture.entity_type,
    captureLabel(capture),
    capture.entity_id ?? '',
    capture.tags.join(' '),
    JSON.stringify(capture.metadata),
  ].some(text => text.toLowerCase().includes(query));
}

function CaptureRow({
  capture,
  selected,
  href,
  onOpen,
}: {
  capture: RawCaptureSummary;
  selected: boolean;
  href: string;
  onOpen: () => void;
}) {
  const kind = captureKind(capture);
  return (
    <a
      id={`capture-${capture.id}`}
      href={href}
      aria-current={selected || undefined}
      onClick={event => {
        // Leave new tabs and windows to the browser.
        if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        onOpen();
      }}
      className={`flex min-h-20 items-center gap-4.5 px-5 py-3 -outline-offset-3 transition-colors duration-100 ${
        selected
          ? `${getEntityFill(kind)} max-lg:bg-sc-bg-elevated max-lg:text-sc-fg-primary`
          : 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
      }`}
    >
      <span
        aria-hidden="true"
        className={`hex w-6 shrink-0 ${selected ? 'lg:bg-fill-ink!' : ''}`}
        style={{ backgroundColor: getEntityColorVar(kind) }}
      />
      <span className="min-w-0">
        <span className="line-clamp-2 text-lg leading-tight font-semibold font-wide text-pretty break-words">
          {capture.title}
        </span>
        <span
          className={`mt-0.5 block text-[0.9375rem] ${selected ? 'max-lg:text-sc-fg-muted' : 'text-sc-fg-muted'}`}
        >
          {captureLabel(capture)}, <RelativeTime iso={utcTime(capture.created_at)} />
          {capture.review_state === 'archived' && ', archived'}
          {capture.review_state === 'deferred' && ', put off'}
        </span>
      </span>
    </a>
  );
}

/** Every raw note that came in: a list on the left, the exact words on the right. */
export function RawCaptureReview() {
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const { openCaptureMemory } = useCaptureMemory();
  const filtersId = useId();
  const people = usePeople();
  const projectNames = useProjectNames();

  const [words, setWords] = useState('');
  const [surface, setSurface] = useState('all');
  const [kind, setKind] = useState('all');
  const link = linkFilterFrom(searchParams.get('link'));
  const state = stateFilterFrom(searchParams.get('review'));
  const activeFilters = [link, state, surface, kind].filter(value => value !== 'all').length;
  const [filtersOpen, setFiltersOpen] = useState(activeFilters > 0);

  // The choices to filter by come from the whole list, so picking one does not
  // make the others disappear.
  const everything = useRawCaptures({ limit: MAX_CAPTURE_RESULTS });
  const { data, isLoading, error } = useRawCaptures({
    limit: MAX_CAPTURE_RESULTS,
    ...(kind === 'all' ? {} : { entity_type: kind }),
    ...(surface === 'all' ? {} : { capture_surface: surface }),
  });

  const allCaptures = everything.data?.captures;
  const surfaces = useMemo(
    () =>
      [...new Set((allCaptures ?? []).map(capture => capture.capture_surface))]
        .filter((value): value is string => Boolean(value))
        .sort(),
    [allCaptures]
  );
  const kinds = useMemo(
    () => [...new Set((allCaptures ?? []).map(capture => capture.entity_type))].sort(),
    [allCaptures]
  );

  const captures = data?.captures;
  const query = words.trim().toLowerCase();
  const shown = useMemo(
    () =>
      (captures ?? []).filter(
        capture =>
          (link === 'all' || (link === 'linked') === Boolean(capture.entity_id)) &&
          (state === 'all' || capture.review_state === state) &&
          matchesWords(capture, query)
      ),
    [captures, link, state, query]
  );
  const narrowed = activeFilters > 0 || query !== '';

  const pickedId = searchParams.get('id');
  const pickedIsShown = shown.some(({ id }) => id === pickedId);
  // A link can point at a note older than the list reaches. That one opens on
  // its own; one the filters hide gives way to the first they let through.
  const pickedIsHidden =
    !pickedIsShown &&
    [...(captures ?? []), ...(allCaptures ?? [])].some(({ id }) => id === pickedId);
  const selectedId = pickedId && !pickedIsHidden ? pickedId : (shown[0]?.id ?? '');
  const position = shown.findIndex(({ id }) => id === selectedId);

  const { data: capture, error: openError } = useRawCapture(selectedId, {
    enabled: Boolean(selectedId),
  });

  const hrefWith = useCallback(
    (changes: Record<string, string | null>) => {
      const params = new URLSearchParams(searchParams);
      for (const [key, value] of Object.entries(changes)) {
        if (value) params.set(key, value);
        else params.delete(key);
      }
      const next = params.toString();
      return next ? `${pathname}?${next}` : pathname;
    },
    [pathname, searchParams]
  );
  const open = (id: string | null) => window.history.pushState(null, '', hrefWith({ id }));

  useEffect(() => {
    if (pickedIsHidden && captures) {
      window.history.replaceState(null, '', hrefWith({ id: shown[0]?.id ?? null }));
    }
  }, [captures, hrefWith, pickedIsHidden, shown]);

  const changeFilters = (changes: Partial<CaptureFilterState>) => {
    if (changes.surface !== undefined) setSurface(changes.surface);
    if (changes.kind !== undefined) setKind(changes.kind);
    if (changes.link !== undefined || changes.state !== undefined) {
      const nextLink = changes.link ?? link;
      const nextState = changes.state ?? state;
      window.history.replaceState(
        null,
        '',
        hrefWith({
          link: nextLink === 'all' ? null : nextLink,
          review: nextState === 'all' ? null : nextState,
        })
      );
    }
  };
  const clearFilters = () => {
    setWords('');
    changeFilters({ link: 'all', state: 'all', surface: 'all', kind: 'all' });
  };

  const pageRef = useRef<HTMLDivElement>(null);
  const articleRef = useRef<HTMLDivElement>(null);
  const lastPicked = useRef(pickedId);
  // Opening a note starts at its top. Where the list and the note take turns
  // on screen, going back returns to the row it was opened from.
  useEffect(() => {
    if (lastPicked.current === pickedId) return;
    const from = lastPicked.current;
    lastPicked.current = pickedId;
    articleRef.current?.scrollTo?.({ top: 0 });
    if (window.matchMedia?.('(min-width: 1024px)').matches) return;
    if (pickedId) pageRef.current?.scrollIntoView?.();
    else document.getElementById(`capture-${from}`)?.scrollIntoView?.({ block: 'center' });
  }, [pickedId]);

  if (error) return <ErrorState title="Couldn't load the notes" message={error.message} />;
  if (isLoading && !captures) return <CapturesSkeleton />;

  if (allCaptures?.length === 0 && !pickedId) {
    return (
      <div className="bg-sc-bg-elevated px-6.5 py-12">
        <h1 className="text-title">no raw notes yet.</h1>
        <p className="mt-2 max-w-[34em] text-lg text-sc-fg-muted">
          When you or an agent saves something, the exact words land here before Sibyl turns them
          into memories.
        </p>
        <Button className="mt-5" onClick={() => openCaptureMemory('memory')}>
          save a memory
        </Button>
      </div>
    );
  }

  return (
    <div ref={pageRef}>
      <div className={pickedId ? 'hidden lg:block' : ''}>
        <div className="mb-8 flex flex-wrap items-end justify-between gap-x-10 gap-y-5">
          <div>
            <h1 className="text-display">
              {captureHeadline({
                total: allCaptures?.length,
                more: everything.data?.has_more ?? false,
                shown: narrowed ? shown.length : undefined,
              })}
            </h1>
            <p className="mt-4 max-w-[36em] text-lg text-sc-fg-muted">
              A raw note is exactly what someone or something said, before Sibyl turns it into
              memories. None of them need you: look when you want to.
            </p>
          </div>
          <div className="flex w-full items-stretch gap-1 md:w-auto">
            <div className="min-w-0 flex-1 md:w-72 md:flex-none">
              <Input
                type="search"
                value={words}
                onChange={event => setWords(event.target.value)}
                placeholder="find a note"
                aria-label="Find a note"
                className="min-h-13 text-lg"
              />
            </div>
            <button
              type="button"
              aria-expanded={filtersOpen}
              aria-controls={filtersId}
              onClick={() => setFiltersOpen(value => !value)}
              className={`px-4.5 text-lg font-semibold transition-colors duration-100 ${
                activeFilters > 0
                  ? 'bg-fill-magenta text-fill-ink hover:bg-fill-magenta-bright'
                  : 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
              }`}
            >
              {activeFilters > 0 ? `filter (${activeFilters})` : 'filter'}
            </button>
          </div>
        </div>
        {filtersOpen && (
          <CaptureFilters
            id={filtersId}
            filters={{ link, state, surface, kind }}
            surfaces={surfaces}
            kinds={kinds}
            onChange={changeFilters}
          />
        )}
      </div>

      <div className="flex items-start gap-1">
        <nav
          aria-label="Raw notes"
          className={`min-w-0 flex-[1_1_0] flex-col gap-1 ${pickedId ? 'hidden lg:flex' : 'flex'}`}
        >
          {shown.map(item => (
            <CaptureRow
              key={item.id}
              capture={item}
              selected={item.id === selectedId}
              href={hrefWith({ id: item.id })}
              onOpen={() => open(item.id)}
            />
          ))}
          {shown.length === 0 && (
            <div className="bg-sc-bg-elevated px-5.5 py-8">
              <p className="text-2xl font-bold font-wide">nothing matches that.</p>
              <Button variant="secondary" className="mt-4" onClick={clearFilters}>
                show every note
              </Button>
            </div>
          )}
          {data?.has_more && (
            <p className="bg-sc-bg-elevated px-5.5 py-4 text-sc-fg-muted">
              These are the newest {MAX_CAPTURE_RESULTS}. Ask an agent to recall anything older.
            </p>
          )}
        </nav>

        <div
          ref={articleRef}
          className={`min-w-0 flex-[1.7_1_0] lg:sticky lg:top-0 lg:max-h-dvh lg:min-h-120 lg:overflow-y-auto ${
            pickedId ? '' : 'hidden lg:block'
          }`}
        >
          {pickedId && (
            <button
              type="button"
              onClick={() => open(null)}
              className="mb-1 flex min-h-13 w-full items-center bg-sc-bg-elevated px-5 text-lg font-semibold lg:hidden"
            >
              all notes
            </button>
          )}
          {capture && capture.id === selectedId ? (
            <CaptureArticle
              key={capture.id}
              capture={capture}
              authorName={people.get(capture.created_by_user_id ?? '')?.name}
              projectName={projectNames.get(capture.project_id ?? '')}
            />
          ) : (
            <div className="flex min-h-80 items-center bg-sc-bg-elevated px-6.5 py-12 text-lg text-sc-fg-muted">
              {openError
                ? "That note isn't here any more."
                : selectedId
                  ? 'opening it…'
                  : 'pick a note to read it.'}
            </div>
          )}
          {position >= 0 && shown.length > 1 && (
            <div className="mt-1 flex gap-1">
              <button
                type="button"
                className={PAGER}
                disabled={position === 0}
                onClick={() => open(shown[position - 1].id)}
              >
                newer
              </button>
              <button
                type="button"
                className={PAGER}
                disabled={position === shown.length - 1}
                onClick={() => open(shown[position + 1].id)}
              >
                older
              </button>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
