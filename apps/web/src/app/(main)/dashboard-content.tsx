'use client';

import Link from 'next/link';
import { useEffect, useState } from 'react';
import { FirstRun } from '@/components/home/first-run';
import { useCaptureMemory } from '@/components/layout/capture-memory-context';
import { StreamsView } from '@/components/streams/streams-view';
import type { StatsResponse } from '@/lib/api';
import { useHealth, useMe, useOrgMetrics, useSetupStatus, useStats } from '@/lib/hooks';
import { useProjectFilters } from '@/lib/project-context';

export function DashboardContent({ initialStats }: { initialStats?: StatsResponse }) {
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);

  const { openCaptureMemory } = useCaptureMemory();
  const projectIds = useProjectFilters();
  const { data: health } = useHealth();
  const { data: stats } = useStats(initialStats);
  const { data: me } = useMe();
  const { data: setupStatus } = useSetupStatus();
  const { data: metrics } = useOrgMetrics();

  // An organization with nothing in it gets the steps that fill it.
  if (mounted && stats?.total_entities === 0 && metrics?.total_tasks === 0) {
    return (
      <FirstRun
        onCapture={() => openCaptureMemory('dashboard')}
        needsProviders={
          me?.user.is_admin === true &&
          setupStatus !== undefined &&
          !setupStatus.providers_configured
        }
      />
    );
  }

  const unhealthy = health && health.status !== 'healthy';

  return (
    <div>
      {unhealthy && (
        <div role="alert" className="mb-8 bg-fill-red px-6.5 py-5 text-fill-ink">
          <p className="text-2xl font-bold font-wide">
            {health.graph_connected
              ? 'the server is having trouble.'
              : "Sibyl can't reach its database."}
          </p>
          <ul className="mt-1 font-medium">
            {health.errors.map(error => (
              <li key={error}>{error}</li>
            ))}
          </ul>
          <Link
            href="/settings/admin/system"
            className="mt-2 inline-block font-semibold underline underline-offset-4"
          >
            see what's wrong
          </Link>
        </div>
      )}

      <StreamsView projectIds={projectIds} />
    </div>
  );
}
