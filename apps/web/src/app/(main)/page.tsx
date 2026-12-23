import type { Metadata } from 'next';
import { Suspense } from 'react';

import { HomeSkeleton } from '@/components/page-skeletons';
import type { StatsResponse } from '@/lib/api';
import { fetchStats } from '@/lib/api-server';
import { DashboardContent } from './dashboard-content';

export const metadata: Metadata = {
  title: 'Home',
  description: "What your team's agents are doing, what they learned, and what needs you",
};

export default async function DashboardPage() {
  let stats: StatsResponse | undefined;
  try {
    stats = await fetchStats();
  } catch {
    // Client-side auth recovery owns stale access tokens.
  }

  return (
    <Suspense fallback={<HomeSkeleton />}>
      <DashboardContent initialStats={stats} />
    </Suspense>
  );
}
