import { useMemo } from 'react';
import type { TeamActivityResponse } from '@/lib/api/activity';
import { useProjects } from '@/lib/hooks';
import { useTeamActivity } from '@/lib/hooks/activity';
import { useNetFeed } from '@/lib/hooks/net';
import { HOUR, LIVE, lastAt, RESTING, type Scale, type Stream, streamsFrom, WEEK } from './streams';

/** This many of each project's newest are listed. The others are only counted. */
const PER_PROJECT = 40;
/** A stream that has been still this long steps back. */
const QUIET_MS = 3 * HOUR;
/** While nothing moves, this many of the latest stay up. */
const RESTING_LANES = 6;

/** Sorts streams into lanes and the ones named below them, and picks a scale that suits both. */
export function laneUp(
  today: Stream[],
  thisWeek: Stream[],
  now: number
): { lanes: Stream[]; earlier: Stream[]; scale: Scale } {
  const moving = today.filter(stream => now - lastAt(stream) < QUIET_MS);
  if (moving.length > 0) return { lanes: moving, earlier: today.slice(moving.length), scale: LIVE };
  const [latest, scale] = today.length > 0 ? [today, RESTING] : [thisWeek, WEEK];
  return { lanes: latest.slice(0, RESTING_LANES), earlier: latest.slice(RESTING_LANES), scale };
}

/** What went on in the projects in view: the last day, or the last week when the day was empty. */
export function useStreams(projectIds: string[] | undefined, now: number) {
  const { data: feed, isLoading: feedLoading } = useNetFeed(null, null);
  const { data: projects, isLoading: projectsLoading } = useProjects();
  const day = useTeamActivity({ window: '24h', projectIds, perProject: PER_PROJECT });

  const streamsIn = useMemo(() => {
    const names = new Map((projects?.entities ?? []).map(({ id, name }) => [id, name]));
    const inView = ({ project_id }: { project_id?: string | null }) =>
      !projectIds?.length || (!!project_id && projectIds.includes(project_id));
    return ({ recent, project_totals, window }: TeamActivityResponse) => {
      const since = Date.parse(window.since);
      // The feed is the newest messages of any age.
      const messages = (feed?.messages ?? []).filter(
        message => inView(message) && Date.parse(message.created_at) >= since
      );
      return streamsFrom(recent.filter(inView), messages, names, project_totals);
    };
  }, [feed, projects, projectIds]);

  const today = useMemo(() => (day.data ? streamsIn(day.data) : []), [day.data, streamsIn]);
  const isSettled = !!day.data && !day.isPlaceholderData && !feedLoading && !projectsLoading;
  const isDayEmpty = isSettled && today.length === 0;
  const week = useTeamActivity(
    { window: '7d', projectIds, perProject: PER_PROJECT },
    { enabled: isDayEmpty }
  );
  const thisWeek = useMemo(
    () => (isDayEmpty && week.data ? streamsIn(week.data) : []),
    [isDayEmpty, week.data, streamsIn]
  );

  return {
    ...laneUp(today, thisWeek, now),
    isLoading: !day.data || feedLoading || projectsLoading || (isDayEmpty && week.isLoading),
    isError: day.isError && !day.data,
    retry: day.refetch,
  };
}
