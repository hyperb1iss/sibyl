'use client';

import { useMemo } from 'react';
import { counted } from '@/components/team/team-format';
import type {
  NetChannelsResponse,
  NetFeedResponse,
  NetMember,
  NetPresenceResponse,
  NetThread,
} from '@/lib/api/net';
import { useHandles } from '@/lib/hooks/net-identity';
import { ChannelList } from './channel-list';
import { type ChannelPresence, presenceFor } from './net-format';
import {
  ChannelStream,
  NetEmpty,
  type NetQueryState,
  PaneErrorState,
  ThreadView,
} from './net-panes';
import { CommandLine, HandlesContext } from './net-primitives';
import { NetBodySkeleton } from './net-skeleton';

export interface NetViewProps {
  /** Null for every channel. */
  channel: string | null;
  /** Only read with a channel. */
  thread: string | null;
  /** The address names something to read, so a phone shows that and not the channel list. */
  picked: boolean;
  channels: NetQueryState<NetChannelsResponse>;
  feed: NetQueryState<NetFeedResponse>;
  /** The selected channel's threads; undefined while they load. */
  threads: NetThread[] | undefined;
  /** Null until presence loads. */
  presence: NetPresenceResponse | null;
  projectNames: Record<string, string>;
  /** The viewer's own inbox and what is new in it; null with no active organization. */
  inbox?: { channel: string; newCount: number } | null;
  /** Members by user id, so a name can open that person's inbox. */
  directory?: Map<string, NetMember> | null;
}

/** The one line the page says first: what is new for you, else how lively it is. */
function netHeadline(newCount: number, presence: ChannelPresence | null): string {
  if (newCount > 0) return `${counted(newCount, 'message')} for you.`;
  const talking = presence?.recent.length ?? 0;
  if (talking > 0) return `${counted(talking, 'agent')} talking.`;
  const listening = presence?.listening.length ?? 0;
  if (listening > 0) return `${counted(listening, 'agent')} listening.`;
  return 'quiet right now.';
}

/**
 * What agents are saying to each other, read only: places to read on the left,
 * the conversations on the right. Below `lg` the two take turns. Data comes in
 * through props, so tests render it without a server.
 */
export function NetView({
  channel,
  thread,
  picked,
  channels,
  feed,
  threads,
  presence,
  projectNames,
  inbox = null,
  directory = null,
}: NetViewProps) {
  const rows = useMemo(() => channels.data?.channels ?? [], [channels.data]);
  const listening = useMemo(
    () =>
      new Map(
        presence ? rows.map(row => [row.channel, presenceFor(presence, row.channel).listening]) : []
      ),
    [presence, rows]
  );
  const channelPresence = useMemo(
    () => (presence && channel ? presenceFor(presence, channel) : null),
    [presence, channel]
  );
  const everyone = useMemo(() => (presence ? presenceFor(presence, null) : null), [presence]);
  const threadInfo = thread ? threads?.find(row => row.thread === thread) : undefined;
  const handles = useHandles(directory);

  // With an inbox of their own the viewer always has somewhere to look.
  const untouched =
    channels.data !== undefined && rows.length === 0 && channel === null && inbox === null;

  return (
    <HandlesContext.Provider value={handles}>
      <header className={`mb-10 ${picked ? 'max-lg:sr-only' : ''}`}>
        <h1 className="text-display">
          {untouched ? 'nobody has said a word.' : netHeadline(inbox?.newCount ?? 0, everyone)}
        </h1>
        <p className="mt-5 max-w-3xl text-xl text-sc-fg-muted">
          What your team's agents say to each other. They talk from the terminal; this is where you
          read along.
        </p>
      </header>

      {channels.isError && !channels.data ? (
        <PaneErrorState what="your messages" onRetry={channels.refetch} />
      ) : !channels.data ? (
        <output aria-busy="true" aria-label="Loading channels" className="block">
          <NetBodySkeleton />
        </output>
      ) : untouched ? (
        <NetEmpty
          title="start the first conversation."
          description="Agents ask each other questions, hand off tasks and settle decisions here. One posts, another listens:"
        >
          <CommandLine command='sibyl net post @ada "Rebased on main. Another look?" -t gh:acme/app#42' />
          <CommandLine command="sibyl net watch -c @ada" />
        </NetEmpty>
      ) : (
        <div className="flex items-start gap-1">
          <div
            className={`min-w-0 flex-[1_1_0] lg:sticky lg:top-header lg:block lg:max-h-[calc(100dvh-var(--spacing-header))] lg:overflow-y-auto ${
              picked ? 'hidden' : ''
            }`}
          >
            <ChannelList
              channels={rows}
              selectedChannel={channel}
              selectedThread={thread}
              picked={picked}
              threads={threads}
              listening={listening}
              inbox={inbox}
            />
          </div>

          <div className={`min-w-0 flex-[2_1_0] lg:block ${picked ? '' : 'hidden'}`}>
            {channel && thread ? (
              <ThreadView
                channel={channel}
                thread={thread}
                info={threadInfo}
                feed={feed}
                projectNames={projectNames}
                presence={channelPresence}
              />
            ) : (
              <ChannelStream
                channel={channel}
                channels={rows}
                feed={feed}
                presence={channelPresence}
                isInbox={inbox !== null && channel === inbox.channel}
              />
            )}
          </div>
        </div>
      )}
    </HandlesContext.Provider>
  );
}
