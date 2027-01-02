import type { Metadata } from 'next';
import { Suspense } from 'react';

import { BrowseSkeleton } from '@/components/entities/browse-skeleton';
import type { EntitySortField, SortOrder } from '@/lib/api';
import { fetchEntities, fetchStats } from '@/lib/api-server';
import { WORK_TYPES } from '@/lib/constants/entities';
import { projectIdsFrom } from '@/lib/projects-param';
import { BROWSE_PAGE_SIZE } from './browse-page-size';
import { EntitiesContent } from './entities-content';

export const metadata: Metadata = {
  title: 'Browse memories',
  description: 'Find what your team and its agents have saved',
};

interface PageProps {
  searchParams: Promise<{
    type?: string;
    search?: string;
    projects?: string; // Comma-separated project IDs from project context
    page?: string;
    sort_by?: EntitySortField;
    sort_order?: SortOrder;
  }>;
}

const VALID_SORT_FIELDS: EntitySortField[] = ['name', 'created_at', 'updated_at', 'entity_type'];
const VALID_SORT_ORDERS: SortOrder[] = ['asc', 'desc'];

export default async function EntitiesPage({ searchParams }: PageProps) {
  const params = await searchParams;
  const typeFilter = params.type;
  const search = params.search || '';
  const projectIds = projectIdsFrom(params.projects);
  const page = Math.max(1, Number.parseInt(params.page || '1', 10) || 1);

  // Validate and default sort params
  const sortBy: EntitySortField = VALID_SORT_FIELDS.includes(params.sort_by as EntitySortField)
    ? (params.sort_by as EntitySortField)
    : 'updated_at';
  const sortOrder: SortOrder = VALID_SORT_ORDERS.includes(params.sort_order as SortOrder)
    ? (params.sort_order as SortOrder)
    : 'desc';
  // Server-side parallel fetch
  const [entities, stats] = await Promise.all([
    fetchEntities({
      entity_type: typeFilter,
      exclude_types: typeFilter ? undefined : WORK_TYPES,
      search: search || undefined,
      project_ids: projectIds,
      page,
      page_size: BROWSE_PAGE_SIZE,
      sort_by: sortBy,
      sort_order: sortOrder,
    }).catch(() => undefined),
    fetchStats().catch(() => undefined),
  ]);

  return (
    <Suspense fallback={<BrowseSkeleton />}>
      <EntitiesContent
        initialEntities={entities}
        initialProjectIds={projectIds}
        initialStats={stats}
        typeFilter={typeFilter}
        search={search}
        page={page}
        sortBy={sortBy}
        sortOrder={sortOrder}
      />
    </Suspense>
  );
}
