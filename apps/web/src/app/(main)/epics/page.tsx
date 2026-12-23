'use client';

import { useRouter, useSearchParams } from 'next/navigation';
import { Suspense, useEffect, useState } from 'react';
import { EpicFilter, EpicList, EpicsSkeleton, NoEpics } from '@/components/epics';
import {
  EPIC_SORTS,
  EPIC_STATUSES,
  type EpicSort,
  epicItem,
  epicsHeadline,
  sortEpics,
} from '@/components/epics/epic-state';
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
import type { EpicStatus } from '@/lib/api';
import { failureReason } from '@/lib/api/failure-reason';
import { useEpics, useProjects } from '@/lib/hooks';
import { useProjectFilters } from '@/lib/project-context';
import { readStorage, writeStorage } from '@/lib/storage';

const DEFAULT_SORT: EpicSort = 'pressing';

function EpicsPageContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const projectIds = useProjectFilters();

  const statusParam = searchParams.get('status');
  const picked = new Set(
    (statusParam?.split(',') ?? []).filter((status): status is EpicStatus =>
      EPIC_STATUSES.includes(status as EpicStatus)
    )
  );
  const sortParam = searchParams.get('sort');
  const sort = EPIC_SORTS.find(option => option.value === sortParam)?.value ?? DEFAULT_SORT;

  const [query, setQuery] = useState('');
  const [restored, setRestored] = useState(false);

  // Bring back the last filters, unless the link came with its own.
  useEffect(() => {
    if (restored) return;
    setRestored(true);
    if (searchParams.get('status') || searchParams.get('sort')) return;

    const stored = readStorage<{ status?: string; sort?: string }>('epics:filters');
    if (!stored) return;
    // Build on the current URL so the project scope a link arrived with survives
    const params = new URLSearchParams(searchParams);
    if (stored.status) params.set('status', stored.status);
    if (stored.sort && stored.sort !== DEFAULT_SORT) params.set('sort', stored.sort);
    if (params.has('status') || params.has('sort')) router.replace(`/epics?${params.toString()}`);
  }, [restored, router, searchParams]);

  useEffect(() => {
    if (!restored) return;
    writeStorage(
      'epics:filters',
      statusParam || sort !== DEFAULT_SORT
        ? { status: statusParam || undefined, sort: sort === DEFAULT_SORT ? undefined : sort }
        : undefined
    );
  }, [restored, statusParam, sort]);

  const { data, isLoading, error } = useEpics({ project_ids: projectIds });
  const { data: projectsData } = useProjects();
  const projectNames = new Map(
    (projectsData?.entities ?? []).map(project => [project.id, project.name])
  );

  if (error) return <ErrorState title="Couldn't load your epics" message={failureReason(error)} />;
  if (isLoading) return <EpicsSkeleton />;

  const all = (data?.entities ?? []).map(epicItem);
  if (all.length === 0) {
    const only = projectIds?.length === 1 ? projectNames.get(projectIds[0]) : undefined;
    return <NoEpics project={only} />;
  }

  const words = query.trim().toLowerCase();
  const matching = all.filter(({ epic }) =>
    `${epic.name}\n${epic.description ?? ''}`.toLowerCase().includes(words)
  );
  const shown = sortEpics(
    matching.filter(item => picked.size === 0 || picked.has(item.status)),
    sort
  );

  const go = (key: 'status' | 'sort', value: string | null) => {
    const params = new URLSearchParams(searchParams);
    if (value) params.set(key, value);
    else params.delete(key);
    const next = params.toString();
    router.push(next ? `/epics?${next}` : '/epics');
  };
  const toggle = (status: EpicStatus) => {
    const next = new Set(picked);
    if (!next.delete(status)) next.add(status);
    go('status', [...next].join(',') || null);
  };

  return (
    <div>
      <header className="mb-8 flex flex-wrap items-end justify-between gap-x-8 gap-y-5">
        <h1 className="min-w-0 text-display text-balance">{epicsHeadline(all)}</h1>
        <div className="flex flex-wrap gap-1 max-sm:w-full">
          <div className="max-sm:w-full sm:w-60">
            <Input
              type="search"
              aria-label="Search epics"
              placeholder="search epics"
              icon={<Search width={18} height={18} />}
              value={query}
              onChange={event => setQuery(event.target.value)}
              className="bg-sc-bg-elevated!"
            />
          </div>
          <Select
            value={sort}
            onValueChange={value => go('sort', value === DEFAULT_SORT ? null : value)}
          >
            <SelectTrigger aria-label="Sort epics" className="w-auto! bg-sc-bg-elevated!">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {EPIC_SORTS.map(({ value, label }) => (
                <SelectItem key={value} value={value}>
                  {label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </header>

      <EpicFilter items={matching} picked={picked} onToggle={toggle} />
      {shown.length > 0 ? (
        <EpicList items={shown} projectNames={projectNames} />
      ) : (
        <div className="bg-sc-bg-elevated px-6.5 py-10">
          <h2 className="text-title">nothing matches.</h2>
          <Button
            variant="secondary"
            className="mt-5"
            onClick={() => {
              setQuery('');
              if (picked.size > 0) go('status', null);
            }}
          >
            show every epic
          </Button>
        </div>
      )}
    </div>
  );
}

export default function EpicsPage() {
  return (
    <Suspense fallback={<EpicsSkeleton />}>
      <EpicsPageContent />
    </Suspense>
  );
}
