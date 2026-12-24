'use client';

import Link from 'next/link';
import { useEffect, useMemo, useState } from 'react';
import { WelcomeBanner } from '@/components/dashboard';
import { FirstRun } from '@/components/home/first-run';
import { headlineFor, type OpenWork, savedToday } from '@/components/home/home-format';
import { Learned } from '@/components/home/learned';
import { LiveTeam } from '@/components/home/live-team';
import { MemoryHexes, projectHexes } from '@/components/home/memory-hexes';
import { NeedsYou } from '@/components/home/needs-you';
import { ShapedHome } from '@/components/home/shaped-home';
import { WorkTiles } from '@/components/home/work-tiles';
import { useCaptureMemory } from '@/components/layout/capture-memory-context';
import type { StatsResponse } from '@/lib/api';
import { failureReason } from '@/lib/api/failure-reason';
import type { OrgMetricsResponse } from '@/lib/api/work-items';
import { countMemories, isMemoryType } from '@/lib/constants/entities';
import {
  useEntities,
  useHealth,
  useMe,
  useOrgMetrics,
  useProjects,
  useSetupStatus,
  useStats,
  useTasks,
} from '@/lib/hooks';
import { useTeamActivity } from '@/lib/hooks/activity';
import { useHome } from '@/lib/hooks/home';
import { useProjectFilters } from '@/lib/project-context';

/** Open work across the organization, or only in the projects in view. */
function openWork(
  metrics: OrgMetricsResponse | undefined,
  projectIds: string[] | undefined
): OpenWork | null {
  if (!metrics) return null;
  if (!projectIds?.length) return metrics.status_distribution;
  const inView = metrics.projects_summary.filter(project => projectIds.includes(project.id));
  const sum = (key: keyof OpenWork) => inView.reduce((total, project) => total + project[key], 0);
  return { todo: sum('todo'), doing: sum('doing'), blocked: sum('blocked'), review: sum('review') };
}

export function DashboardContent({ initialStats }: { initialStats?: StatsResponse }) {
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);

  const { openCaptureMemory } = useCaptureMemory();
  const projectIds = useProjectFilters();
  const { data: health } = useHealth();
  const { data: stats } = useStats(initialStats);
  const { data: me } = useMe();
  const { home, next, takeNext, change } = useHome();
  const { data: setupStatus } = useSetupStatus();
  const { data: metrics, error: metricsError } = useOrgMetrics();
  const { data: projectsData } = useProjects();
  const { data: activity } = useTeamActivity({ window: '24h', projectIds });
  const { data: recent } = useEntities({
    project_ids: projectIds,
    page_size: 100,
    sort_by: 'created_at',
    sort_order: 'desc',
  });

  const work = useMemo(() => openWork(metrics, projectIds), [metrics, projectIds]);
  // The weekly count covers every project, so it only speaks for all of them.
  const finished = projectIds?.length ? null : (metrics?.tasks_completed_last_7d ?? null);
  const { data: reviewTasks } = useTasks(
    { project_ids: projectIds, status: 'review' },
    { enabled: (work?.review ?? 0) > 0 }
  );
  const { data: blockedTasks } = useTasks(
    { project_ids: projectIds, status: 'blocked' },
    { enabled: (work?.blocked ?? 0) > 0 }
  );
  const { data: movingTasks } = useTasks(
    { project_ids: projectIds, status: 'doing' },
    { enabled: (work?.doing ?? 0) > 0 }
  );

  const projects = useMemo(() => {
    const all = projectsData?.entities ?? [];
    return projectIds?.length ? all.filter(project => projectIds.includes(project.id)) : all;
  }, [projectsData, projectIds]);
  const projectNames = useMemo(
    () => new Map((projectsData?.entities ?? []).map(project => [project.id, project.name])),
    [projectsData]
  );
  const people = useMemo(() => activity?.people ?? [], [activity]);
  const memories = useMemo(
    () => (recent?.entities ?? []).filter(entity => isMemoryType(entity.entity_type)),
    [recent]
  );
  const hexes = useMemo(() => projectHexes(projects, memories), [projects, memories]);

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
  // Somebody looking at chosen projects gets the standard page, for those projects.
  const shaped = home?.layout && !projectIds?.length ? { ...home, layout: home.layout } : null;
  const aside =
    hexes.length > 0 && recent ? (
      <MemoryHexes projects={hexes} caption={savedToday(people)} />
    ) : null;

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

      {next && !projectIds?.length && (
        <button
          type="button"
          onClick={takeNext}
          className="mb-8 flex min-h-13 w-full items-center justify-between gap-6 bg-fill-lilac px-6 py-3 text-left text-lg font-semibold text-fill-ink transition-colors duration-100 hover:bg-fill-paper"
        >
          {home?.layout
            ? 'Things moved. Sibyl laid this page out again.'
            : 'Sibyl laid this page out for you.'}
          <span className="shrink-0 underline underline-offset-4">show it</span>
        </button>
      )}

      {shaped && me ? (
        <ShapedHome
          home={shaped}
          me={me.user.id}
          projects={projectsData?.entities ?? []}
          fallbackLine={work ? headlineFor(work, finished) : 'all clear.'}
          aside={aside}
          change={change}
        />
      ) : (
        <>
          <div
            className={`grid items-start gap-x-12 gap-y-10 ${hexes.length > 0 ? 'xl:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]' : ''}`}
          >
            <div className="min-w-0">
              <h1 className="text-display text-balance">
                {work ? (
                  headlineFor(work, finished)
                ) : metricsError ? (
                  "couldn't count your tasks."
                ) : (
                  <span role="status" aria-label="Loading" className="block h-[1.9em]" />
                )}
              </h1>
              {work && <WorkTiles work={work} />}
              {!work && metricsError && (
                <p className="mt-6 max-w-[27em] text-xl text-sc-fg-muted">
                  {failureReason(metricsError)}
                </p>
              )}
              {work && (
                <NeedsYou
                  review={reviewTasks?.entities ?? []}
                  blocked={blockedTasks?.entities ?? []}
                  count={work.review + work.blocked}
                  projectNames={projectNames}
                />
              )}
            </div>
            {aside}
          </div>

          {stats && <WelcomeBanner totalEntities={stats.total_entities} />}

          <LiveTeam
            people={people}
            moving={movingTasks?.entities ?? []}
            projectNames={projectNames}
          />

          <Learned
            memories={memories}
            older={recent !== undefined && recent.total > recent.entities.length}
            total={projectIds?.length || !stats ? undefined : countMemories(stats.entity_counts)}
            projectNames={projectNames}
            onSave={() => openCaptureMemory('dashboard')}
          />
        </>
      )}
    </div>
  );
}
