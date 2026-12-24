'use client';

import Link from 'next/link';
import { type ReactNode, useId, useState } from 'react';
import { ChatLines } from '@/components/ui/icons';
import type { NetChannel, NetThread, NetWatcher } from '@/lib/api/net';
import { channelParts, everythingHref, listenerLabel, netHref, visibleText } from './net-format';
import { RelativeTime, SafeText } from './net-primitives';

/** Threads listed under the open channel before "show more". */
export const THREADS_SHOWN = 8;

const SELECTED = 'bg-fill-magenta text-fill-ink';
const SELECTED_BESIDE = 'bg-sc-bg-elevated lg:bg-fill-magenta lg:text-fill-ink';
const RESTING = 'bg-sc-bg-elevated hover:bg-sc-bg-surface';

/** One place to read: its sign, its name and what is going on there. */
function Place({
  href,
  current,
  beside = false,
  sign,
  name,
  count,
  children,
}: {
  href: string;
  /** This row is the page being shown. */
  current: boolean;
  /** What it opens is on screen only where it fits next to this list. */
  beside?: boolean;
  /** `#`, `@` or an icon, set in its own column so the names line up. */
  sign?: ReactNode;
  name: ReactNode;
  /** Messages, or what is new. */
  count?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <Link
      href={href}
      aria-current={current ? 'page' : undefined}
      className={`flex min-h-20 items-center gap-3 px-5 py-3 -outline-offset-3 transition-colors duration-100 ${
        current ? (beside ? SELECTED_BESIDE : SELECTED) : RESTING
      }`}
    >
      <span className={`w-5 shrink-0 text-xl ${current ? '' : 'text-sc-fg-muted'}`}>{sign}</span>
      <span className="min-w-0 flex-1">
        <span className="block text-lg leading-tight font-semibold font-wide break-words">
          {name}
        </span>
        {children && (
          <span className={`mt-0.5 block text-sm ${current ? '' : 'text-sc-fg-muted'}`}>
            {children}
          </span>
        )}
      </span>
      {count !== undefined && <span className="shrink-0 text-lg">{count}</span>}
    </Link>
  );
}

function ThreadTree({
  channel,
  threads,
  selectedThread,
}: {
  channel: string;
  threads: NetThread[] | undefined;
  selectedThread: string | null;
}) {
  const [showAll, setShowAll] = useState(false);
  const listId = useId();
  if (threads === undefined) {
    return <div className="mt-1 ml-8 h-12 animate-pulse bg-sc-bg-elevated" />;
  }
  // The threadless row counts messages that have no thread to open.
  const named = threads.filter(
    (thread): thread is NetThread & { thread: string } => thread.thread !== null
  );
  if (named.length === 0) return null;
  // The open thread stays listed even when it is past the cut.
  const visible = showAll
    ? named
    : named.filter((thread, index) => index < THREADS_SHOWN || thread.thread === selectedThread);
  const hidden = named.length - visible.length;

  return (
    <ul id={listId} aria-label={`Threads in ${channel}`} className="mt-1 ml-8 flex flex-col gap-1">
      {visible.map(thread => {
        const current = thread.thread === selectedThread;
        return (
          <li key={thread.thread}>
            <Link
              href={netHref(channel, thread.thread)}
              aria-current={current ? 'page' : undefined}
              title={visibleText(thread.thread)}
              className={`flex min-h-12 items-center justify-between gap-4 px-5 py-2 -outline-offset-3 transition-colors duration-100 ${
                current ? SELECTED : RESTING
              }`}
            >
              <span className="min-w-0 truncate font-mono text-sm">
                <SafeText text={thread.thread} />
              </span>
              <span className="shrink-0">{thread.message_count.toLocaleString('en-US')}</span>
            </Link>
          </li>
        );
      })}
      {(hidden > 0 || showAll) && named.length > THREADS_SHOWN && (
        <li>
          <button
            type="button"
            aria-expanded={showAll}
            aria-controls={listId}
            onClick={() => setShowAll(value => !value)}
            className={`min-h-12 w-full px-5 text-left font-semibold -outline-offset-3 transition-colors duration-100 ${RESTING}`}
          >
            {showAll ? 'show fewer threads' : `show ${hidden.toLocaleString('en-US')} more`}
          </button>
        </li>
      )}
    </ul>
  );
}

/** "1h ago, 2 listening" */
function Facts({
  channel,
  listeners,
  current,
}: {
  channel: NetChannel | undefined;
  listeners: NetWatcher[];
  current: boolean;
}) {
  if (!channel?.last_message_at && listeners.length === 0) return 'nothing yet';
  return (
    <>
      {channel?.last_message_at && <RelativeTime iso={channel.last_message_at} />}
      {listeners.length > 0 && (
        <>
          {channel?.last_message_at && ', '}
          <span
            title={listeners.map(listener => visibleText(listenerLabel(listener))).join('\n')}
            className={`font-semibold ${current ? '' : 'text-sc-green'}`}
          >
            {listeners.length} listening
          </span>
        </>
      )}
    </>
  );
}

export interface ChannelListProps {
  channels: NetChannel[];
  selectedChannel: string | null;
  selectedThread: string | null;
  /** The address asks for a conversation, rather than for the page itself. */
  picked: boolean;
  /** Threads of the selected channel; undefined while they load. */
  threads: NetThread[] | undefined;
  /** Who is listening on each channel; empty until presence loads. */
  listening: Map<string, NetWatcher[]>;
  /** The viewer's own inbox, pinned first even before anyone writes to it. */
  inbox?: { channel: string; newCount: number } | null;
  className?: string;
}

/**
 * The viewer's inbox first, then every channel, most recently active first,
 * with the open one's threads beneath it.
 */
export function ChannelList({
  channels,
  selectedChannel,
  selectedThread,
  picked,
  threads,
  listening,
  inbox = null,
  className = '',
}: ChannelListProps) {
  const total = channels.reduce((sum, channel) => sum + channel.message_count, 0);
  const inboxRow = inbox ? channels.find(channel => channel.channel === inbox.channel) : undefined;
  const others = inbox ? channels.filter(channel => channel.channel !== inbox.channel) : channels;
  const isCurrent = (channel: string) => channel === selectedChannel && selectedThread === null;

  const tree = (channel: string) =>
    channel === selectedChannel && (
      <ThreadTree channel={channel} threads={threads} selectedThread={selectedThread} />
    );

  return (
    <nav aria-label="Channels" className={className}>
      <ul className="flex flex-col gap-1">
        {inbox && (
          <li>
            <Place
              href={netHref(inbox.channel)}
              current={isCurrent(inbox.channel)}
              sign="@"
              name="your inbox"
              count={
                inbox.newCount > 0 ? (
                  <span
                    className={`px-2 font-semibold ${isCurrent(inbox.channel) ? '' : 'bg-fill-yellow text-fill-ink'}`}
                  >
                    {inbox.newCount > 99 ? '99+' : inbox.newCount} new
                  </span>
                ) : inboxRow ? (
                  inboxRow.message_count.toLocaleString('en-US')
                ) : undefined
              }
            >
              <SafeText text={inbox.channel} />
              {', '}
              <Facts
                channel={inboxRow}
                listeners={listening.get(inbox.channel) ?? []}
                current={isCurrent(inbox.channel)}
              />
            </Place>
            {tree(inbox.channel)}
          </li>
        )}
        <li>
          <Place
            href={everythingHref()}
            current={selectedChannel === null}
            beside={!picked}
            sign={<ChatLines width={20} height={20} strokeWidth={1.9} aria-hidden="true" />}
            name="every conversation"
            count={total.toLocaleString('en-US')}
          />
        </li>
        {others.map(channel => {
          const { sigil, name } = channelParts(channel.channel);
          return (
            <li key={channel.channel}>
              <Place
                href={netHref(channel.channel)}
                current={isCurrent(channel.channel)}
                sign={sigil}
                name={<SafeText text={name} />}
                count={channel.message_count.toLocaleString('en-US')}
              >
                <Facts
                  channel={channel}
                  listeners={listening.get(channel.channel) ?? []}
                  current={isCurrent(channel.channel)}
                />
              </Place>
              {tree(channel.channel)}
            </li>
          );
        })}
      </ul>
    </nav>
  );
}
