import { useMemo } from 'react';
import type { TeamActivityResponse } from '@/lib/api/activity';
import { NET_DAY_LIMIT, NET_STREAM_LIMIT } from '@/lib/api/net';
import { useProjects } from '@/lib/hooks';
import { useTeamActivity } from '@/lib/hooks/activity';
import { useNetFeed, useNetThreadStarts } from '@/lib/hooks/net';
import {
  DAY,
  HOUR,
  isReference,
  LIVE,
  lastAt,
  MINUTE,
  messagesInView,
  RESTING,
  type Scale,
  type Stream,
  streamsFrom,
  threadKey,
  WEEK,
} from './streams';

/** This many of each project's newest are listed. The others are only counted. */
const PER_PROJECT = 40;
/** What nobody announces is picked up this often. */
const REFRESH_MS = 5 * MINUTE;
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

/** Every message since then, on a day with more of them than one page holds too. */
function useMessages(since: number) {
  const { data, isFetched, refetch } = useNetFeed(null, null);
  const newest = data?.messages;
  const goesOn =
    !!newest && newest.length >= NET_STREAM_LIMIT && Date.parse(newest[0].created_at) > since;
  const { data: whole } = useNetFeed(null, null, { enabled: goesOn, limit: NET_DAY_LIMIT });
  const messages = useMemo(() => {
    if (!newest) return [];
    const known = new Set(newest.map(({ id }) => id));
    const before = goesOn ? (whole?.messages ?? []).filter(({ id }) => !known.has(id)) : [];
    return [...before, ...newest];
  }, [newest, whole, goesOn]);
  // Nobody can say what a thread is about from a reply in it.
  const channels = [
    ...new Set(
      messages
        .filter(({ channel, thread }) => channel.startsWith('#') && thread && isReference(thread))
        .map(({ channel }) => channel)
    ),
  ].sort();
  const threads = useNetThreadStarts(channels);
  const begun = useMemo(
    () =>
      new Map(
        threads.flatMap(({ channel, thread, first_message_at }) =>
          thread && first_message_at
            ? [[threadKey(channel, thread), Date.parse(first_message_at)] as const]
            : []
        )
      ),
    [threads]
  );
  return { messages, begun, isLoading: !isFetched, isError: isFetched && !data, retry: refetch };
}

/** What went on in the projects in view: the last day, or the last week when the day was empty. */
export function useStreams(projectIds: string[] | undefined, now: number) {
  // The day moves along by itself, also in a tab nobody has looked at since Friday.
  const minute = Math.floor(now / MINUTE) * MINUTE;
  const talk = useMessages(minute - DAY);
  const { messages, begun, isLoading: feedLoading } = talk;
  const { data: projects, isLoading: projectsLoading } = useProjects();
  const day = useTeamActivity(
    { window: '24h', projectIds, perProject: PER_PROJECT },
    { refreshMs: REFRESH_MS }
  );

  const streamsIn = useMemo(() => {
    const names = new Map((projects?.entities ?? []).map(({ id, name }) => [id, name]));
    const said = messagesInView(messages, projectIds);
    const inView = ({ project_id }: { project_id: string | null }) =>
      !projectIds?.length || (!!project_id && projectIds.includes(project_id));
    return ({ recent, project_totals }: TeamActivityResponse, since: number) =>
      streamsFrom(recent.filter(inView), said, names, {
        totals: project_totals.filter(inView),
        since,
        begun,
      });
  }, [messages, begun, projects, projectIds]);

  const today = useMemo(
    () => (day.data ? streamsIn(day.data, minute - DAY) : []),
    [day.data, streamsIn, minute]
  );
  const isDayEmpty =
    !!day.data && !day.isPlaceholderData && !feedLoading && !projectsLoading && today.length === 0;
  const week = useTeamActivity(
    { window: '7d', projectIds, perProject: PER_PROJECT },
    { enabled: isDayEmpty, refreshMs: REFRESH_MS }
  );
  const thisWeek = useMemo(
    () => (isDayEmpty && week.data ? streamsIn(week.data, minute - 7 * DAY) : []),
    [isDayEmpty, week.data, streamsIn, minute]
  );

  const sorted = laneUp(today, thisWeek, now);
  // Until its own answer is in, an empty page says nothing about the projects just picked.
  const asked = isDayEmpty ? week : day;
  const isEmpty = sorted.lanes.length === 0;
  const isError = (asked.isError && !asked.data) || (isEmpty && talk.isError);
  const isWaiting = isEmpty && (!asked.data || asked.isPlaceholderData);
  return {
    ...sorted,
    isLoading: !isError && (!day.data || feedLoading || projectsLoading || isWaiting),
    isError,
    /** The rest is there, the conversations are not. */
    lacksTalk: talk.isError && !isError,
    retry: () => {
      if (asked.isError) asked.refetch();
      if (talk.isError) void talk.retry();
    },
  };
}
