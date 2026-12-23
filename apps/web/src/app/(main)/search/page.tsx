import type { Metadata } from 'next';
import { Suspense } from 'react';
import { SearchSkeleton } from '@/components/search/search-skeleton';
import { fetchStats } from '@/lib/api-server';
import { SearchContent } from './search-content';

export const metadata: Metadata = {
  title: 'Search',
  description: 'Search everything your team and its agents have written down',
};

// Project selection hydrates on the client; prefetching results here would widen it.
export default async function SearchPage() {
  const stats = await fetchStats().catch(() => undefined);

  return (
    <Suspense fallback={<SearchSkeleton />}>
      <SearchContent {...(stats ? { initialStats: stats } : {})} />
    </Suspense>
  );
}
