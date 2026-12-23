'use client';

import { countMemories } from '@/lib/constants/entities';
import { useStats } from '@/lib/hooks/admin';
import { useNetPresence } from '@/lib/hooks/net';
import { useOrgMetrics, useProjects } from '@/lib/hooks/work-items';
import { useProjectContext } from '@/lib/project-context';

/**
 * Counts beside the sidebar's places, by area id. Task and memory totals cover
 * the whole organization, so they only show while every project is in view;
 * next to a filtered page they would contradict it.
 */
export function useNavCounts(): Record<string, number | undefined> {
  const { isAll } = useProjectContext();
  const { data: stats } = useStats();
  const { data: metrics } = useOrgMetrics();
  const { data: projects } = useProjects();
  const presence = useNetPresence();
  const status = metrics?.status_distribution;

  return {
    tasks:
      isAll && status
        ? status.backlog + status.todo + status.doing + status.blocked + status.review
        : undefined,
    memory: isAll && stats ? countMemories(stats.entity_counts) : undefined,
    projects: projects?.entities.length,
    // Agents reading right now, on any channel.
    team: presence
      ? new Set(presence.watching.map(w => `${w.user_id}:${w.agent}:${w.session}`)).size
      : undefined,
  };
}
