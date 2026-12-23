'use client';

import { useRouter, useSearchParams } from 'next/navigation';
import {
  useCallback,
  useEffect,
  useMemo,
  useOptimistic,
  useRef,
  useState,
  useTransition,
} from 'react';
import { browseHeadline } from '@/components/entities/browse-headline';
import { RowsSkeleton } from '@/components/entities/browse-skeleton';
import { KindFilter } from '@/components/entities/kind-filter';
import { pluralKind, splitKinds } from '@/components/entities/kinds';
import { MemoryRow } from '@/components/entities/memory-row';
import { useCaptureMemory } from '@/components/layout/capture-memory-context';
import { usePeople, useProjectNames } from '@/components/memory/use-people';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { EntityListResponse, EntitySortField, SortOrder, StatsResponse } from '@/lib/api';
import { failureReason } from '@/lib/api/failure-reason';
import { countMemories, getEntityLabel, isMemoryType } from '@/lib/constants/entities';
import { useEntities, useStats } from '@/lib/hooks';
import { useProjectFilters } from '@/lib/project-context';
import { readStorage, writeStorage } from '@/lib/storage';
import { BROWSE_PAGE_SIZE } from './browse-page-size';

interface EntitiesContentProps {
  initialEntities?: EntityListResponse;
  /** The projects those rows came from. The server can't see a choice this browser remembers. */
  initialProjectIds: string[];
  initialStats?: StatsResponse;
  typeFilter?: string;
  search: string;
  page: number;
  sortBy: EntitySortField;
  sortOrder: SortOrder;
}

const SORT_OPTIONS: { label: string; field: EntitySortField; order: SortOrder }[] = [
  { label: 'just changed', field: 'updated_at', order: 'desc' },
  { label: 'untouched longest', field: 'updated_at', order: 'asc' },
  { label: 'newest first', field: 'created_at', order: 'desc' },
  { label: 'oldest first', field: 'created_at', order: 'asc' },
  { label: 'a to z', field: 'name', order: 'asc' },
  { label: 'z to a', field: 'name', order: 'desc' },
  { label: 'by kind', field: 'entity_type', order: 'asc' },
];

const PAGER =
  'min-h-14 px-5.5 text-lg font-semibold bg-sc-bg-elevated transition-colors duration-100 enabled:hover:bg-sc-bg-surface disabled:text-sc-fg-subtle';

export function EntitiesContent({
  initialEntities,
  initialProjectIds,
  initialStats,
  typeFilter,
  search,
  page,
  sortBy,
  sortOrder,
}: EntitiesContentProps) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const projectIds = useProjectFilters();
  const { openCaptureMemory } = useCaptureMemory();

  const [isMoving, startMoving] = useTransition();
  const [kind, setKind] = useOptimistic(typeFilter);
  const [searchInput, setSearchInput] = useState(search);
  const debounceRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  // Follow the URL when it changes underneath the field (back, forward).
  useEffect(() => {
    setSearchInput(search);
  }, [search]);

  useEffect(
    () => () => {
      if (debounceRef.current) clearTimeout(debounceRef.current);
    },
    []
  );

  /** Every change of view goes through the URL, so it can be shared and undone. */
  const show = useCallback(
    (changes: Record<string, string | null>) => {
      const params = new URLSearchParams(searchParams);
      for (const [key, value] of Object.entries({ page: null, ...changes })) {
        if (value) params.set(key, value);
        else params.delete(key);
      }
      const query = params.toString();
      startMoving(() => {
        if ('type' in changes) setKind(changes.type ?? undefined);
        router.push(query ? `/entities?${query}` : '/entities', { scroll: 'page' in changes });
      });
    },
    [router, searchParams, setKind]
  );

  const handleSearchChange = (value: string) => {
    setSearchInput(value);
    if (debounceRef.current) clearTimeout(debounceRef.current);
    debounceRef.current = setTimeout(() => show({ search: value.trim() || null }), 300);
  };

  const showEverything = () => {
    setSearchInput('');
    show({ search: null, type: null });
  };

  const [hasRestoredSort, setHasRestoredSort] = useState(false);
  useEffect(() => {
    if (hasRestoredSort) return;
    setHasRestoredSort(true);

    if (searchParams.get('sort_by') || searchParams.get('sort_order')) return;

    const stored = readStorage<{ sortBy: EntitySortField; sortOrder: SortOrder }>('entities:sort');
    if (stored && (stored.sortBy !== 'updated_at' || stored.sortOrder !== 'desc')) {
      const params = new URLSearchParams(searchParams);
      params.set('sort_by', stored.sortBy);
      params.set('sort_order', stored.sortOrder);
      router.replace(`/entities?${params.toString()}`);
    }
  }, [hasRestoredSort, router, searchParams]);

  useEffect(() => {
    if (!hasRestoredSort) return;
    const isDefault = sortBy === 'updated_at' && sortOrder === 'desc';
    writeStorage('entities:sort', isDefault ? undefined : { sortBy, sortOrder });
  }, [hasRestoredSort, sortBy, sortOrder]);

  const { data, isLoading, error } = useEntities(
    {
      entity_type: typeFilter,
      search: search || undefined,
      project_ids: projectIds,
      page,
      page_size: BROWSE_PAGE_SIZE,
      sort_by: sortBy,
      sort_order: sortOrder,
    },
    initialProjectIds.join() === (projectIds ?? []).join() ? initialEntities : undefined
  );
  const { data: stats } = useStats(initialStats);
  const projectNames = useProjectNames();
  const people = usePeople(projectIds);

  const counts = stats?.entity_counts;
  const { memories: memoryKinds, work: workKinds } = useMemo(
    () => splitKinds(counts ?? {}),
    [counts]
  );

  // The API can repeat a row across its sources.
  const found = useMemo(
    () => [...new Map((data?.entities ?? []).map(item => [item.id, item])).values()],
    [data]
  );
  const rows = typeFilter ? found : found.filter(item => isMemoryType(item.entity_type));
  const hasMore = data?.has_more ?? false;
  const scoped = Boolean(projectIds);
  const memoryTotal = counts ? countMemories(counts) : undefined;
  const nothingSaved =
    !error && !isLoading && !typeFilter && !search && page === 1 && !hasMore && found.length === 0;

  const headline = browseHeadline({
    kind,
    search,
    found: isLoading || error ? undefined : { count: rows.length, more: hasMore || page > 1 },
    total: scoped ? undefined : kind ? counts?.[kind] : memoryTotal,
    projectCount: projectIds?.length ?? 0,
  });

  if (nothingSaved && !scoped) {
    return (
      <div className="bg-sc-bg-elevated px-6.5 py-12">
        <h1 className="text-title">nothing saved here yet.</h1>
        <p className="mt-2 max-w-[34em] text-lg text-sc-fg-muted">
          Decisions, gotchas and how-tos land here as your agents find them. You can save one
          yourself too.
        </p>
        <Button className="mt-5" onClick={() => openCaptureMemory('memory')}>
          save a memory
        </Button>
      </div>
    );
  }

  return (
    <div>
      <div className="mb-8 flex flex-wrap items-end justify-between gap-x-10 gap-y-5">
        <h1 className="text-display">{headline}</h1>
        <div className="w-full md:w-88">
          <Input
            type="search"
            value={searchInput}
            onChange={event => handleSearchChange(event.target.value)}
            placeholder="find a memory"
            aria-label="Find a memory"
            className="min-h-13 text-lg"
          />
        </div>
      </div>

      <KindFilter
        memories={memoryKinds}
        work={workKinds}
        selected={kind}
        showCounts={!scoped}
        onSelect={next => show({ type: next })}
      />

      <div className="mt-10 mb-3 flex flex-wrap items-center justify-between gap-x-8 gap-y-2">
        <h2 className="text-title">{kind ? `every ${getEntityLabel(kind)}` : 'all of them'}</h2>
        <Select
          value={`${sortBy}-${sortOrder}`}
          onValueChange={value => {
            const option = SORT_OPTIONS.find(o => `${o.field}-${o.order}` === value);
            if (option) show({ sort_by: option.field, sort_order: option.order });
          }}
        >
          <div className="w-56">
            <SelectTrigger aria-label="Sort by">
              <SelectValue />
            </SelectTrigger>
          </div>
          <SelectContent>
            {SORT_OPTIONS.map(option => (
              <SelectItem
                key={`${option.field}-${option.order}`}
                value={`${option.field}-${option.order}`}
              >
                {option.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>

      {isLoading ? (
        <RowsSkeleton />
      ) : error ? (
        <ErrorState title="Couldn't load memories" message={failureReason(error)} />
      ) : rows.length === 0 ? (
        <div className="bg-sc-bg-elevated px-6.5 py-10">
          <p className="text-2xl font-bold font-wide">
            {found.length > 0
              ? 'only tasks and projects on this page.'
              : page > 1
                ? 'nothing this far back.'
                : search
                  ? 'nothing matches that.'
                  : `no ${kind ? pluralKind(kind) : 'memories'} here yet.`}
          </p>
          {(search || typeFilter) && (
            <Button variant="secondary" className="mt-4" onClick={showEverything}>
              show every memory
            </Button>
          )}
        </div>
      ) : (
        <ul
          aria-busy={isMoving}
          className={`flex flex-col gap-1 transition-opacity duration-100 ${isMoving ? 'opacity-60' : ''}`}
        >
          {rows.map(memory => (
            <li key={memory.id}>
              <MemoryRow
                memory={memory}
                projectName={projectNames.get(String(memory.metadata?.project_id ?? ''))}
                authorName={people.get(String(memory.metadata?.created_by ?? ''))?.name}
                dated={sortBy === 'updated_at' ? 'updated_at' : 'created_at'}
              />
            </li>
          ))}
        </ul>
      )}

      {(page > 1 || hasMore) && !error && (
        <nav aria-label="Pages" className="mt-1 flex items-stretch gap-1">
          <button
            type="button"
            className={PAGER}
            disabled={page <= 1}
            onClick={() => show({ page: page > 2 ? String(page - 1) : null })}
          >
            previous
          </button>
          <p className="flex flex-1 items-center justify-center bg-sc-bg-elevated px-3 text-lg text-sc-fg-muted">
            page {page}
          </p>
          <button
            type="button"
            className={PAGER}
            disabled={!hasMore}
            onClick={() => show({ page: String(page + 1) })}
          >
            next
          </button>
        </nav>
      )}
    </div>
  );
}
