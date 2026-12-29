'use client';

import Link from 'next/link';
import { type ReactNode, useId, useMemo, useState } from 'react';
import { PersonAvatar } from '@/components/team/person-avatar';
import { Button } from '@/components/ui/button';
import { ErrorState } from '@/components/ui/empty-state';
import { ChevronDown } from '@/components/ui/icons';
import type { NetChannel, NetFeedResponse, NetMessage, NetThread } from '@/lib/api/net';
import { formatActivityTime } from '@/lib/constants/activity';
import { formatDateTime } from '@/lib/constants/formatting';
import { useNow } from '@/lib/hooks/now';
import {
  authorName,
  type ChannelPresence,
  continuityHref,
  isRemembered,
  listenerLabel,
  netHref,
  plural,
  spanPhrase,
  visibleText,
} from './net-format';
import { ConversationList, ThreadMessages } from './net-message';
import { AgentLabel, ChannelName, CommandLine, SafeText } from './net-primitives';

export interface NetQueryState<T> {
  data: T | undefined;
  isLoading: boolean;
  isError: boolean;
  refetch: () => void;
}

const PANE = 'flex min-w-0 flex-col gap-1';
const HEAD = 'bg-sc-bg-elevated px-5 py-5 sm:px-6.5';

/** `#reviews` starts a comment in a shell, so it is quoted. */
export function shellChannel(channel: string): string {
  return /^[@a-z0-9._-]+$/.test(channel) ? channel : `'${channel}'`;
}

function shellThread(thread: string): string {
  return /^[A-Za-z0-9._:/@-]+$/.test(thread) ? thread : `'${thread.replace(/'/g, `'\\''`)}'`;
}

/** Nothing here yet, and the command that would change that. */
export function NetEmpty({
  title,
  description,
  heading: Heading = 'h2',
  children,
}: {
  title: string;
  description: string;
  heading?: 'h2' | 'h3';
  children?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-start gap-2 bg-sc-bg-elevated px-5 py-9 sm:px-6.5">
      <Heading className="text-title break-words">{title}</Heading>
      <p className="max-w-[34em] text-lg text-sc-fg-muted">{description}</p>
      {children && (
        <div className="mt-4 flex w-full max-w-3xl flex-col items-stretch gap-1">{children}</div>
      )}
    </div>
  );
}

function PaneSkeleton({ rows = 5 }: { rows?: number }) {
  return (
    <output
      aria-busy="true"
      aria-label="Loading messages"
      className="flex animate-pulse flex-col gap-7 bg-sc-bg-elevated px-5 py-6 sm:px-6.5"
    >
      {Array.from({ length: rows }).map((_, index) => (
        <span key={index} className="flex gap-4">
          <span className="hex w-10 shrink-0 self-start bg-sc-bg-surface" />
          <span className="h-14 flex-1 bg-sc-bg-highlight" />
        </span>
      ))}
    </output>
  );
}

export function PaneErrorState({ what, onRetry }: { what: string; onRetry: () => void }) {
  return (
    <ErrorState
      title={`${what} didn't load.`}
      message="The server didn't answer. Try again in a moment."
      action={<Button onClick={onRetry}>try again</Button>}
    />
  );
}

// ---------------------------------------------------------------------------
// Presence
// ---------------------------------------------------------------------------

/** People shown by name before the rest become a count. */
const PEOPLE_SHOWN = 4;

interface Present {
  key: string;
  name: string;
  seed: string;
  agent: string | null;
  title: string;
}

function PeopleRow({ label, people }: { label: ReactNode; people: Present[] }) {
  const shown = people.slice(0, PEOPLE_SHOWN);
  const rest = people.slice(PEOPLE_SHOWN);
  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-3">
      <dt className="w-full font-semibold">{label}</dt>
      {shown.map(person => (
        <dd key={person.key} title={person.title} className="flex min-w-0 items-center gap-2.5">
          <PersonAvatar name={person.name} seed={person.seed} className="self-center" />
          <span className="min-w-0 break-words">
            <span className="font-semibold">
              <SafeText text={person.name} />
            </span>
            {person.agent && (
              <span className="text-sc-fg-muted">
                {' with '}
                <AgentLabel agent={person.agent} />
              </span>
            )}
          </span>
        </dd>
      ))}
      {rest.length > 0 && (
        <dd title={rest.map(person => person.title).join('\n')} className="text-sc-fg-muted">
          and {rest.length} more
        </dd>
      )}
    </div>
  );
}

/**
 * Who would hear a post here, and who has been talking: derived from agents'
 * own reads and posts, never from anyone keeping a status up.
 */
function PresenceLine({ presence }: { presence: ChannelPresence }) {
  const now = useNow();
  const listening = presence.listening.map(watcher => ({
    key: `${watcher.user_id}:${watcher.agent ?? ''}`,
    name: authorName({ name: watcher.name, email: null, user_id: watcher.user_id }),
    seed: watcher.user_id,
    agent: watcher.agent,
    title: `${visibleText(listenerLabel(watcher))}, read ${formatActivityTime(watcher.last_seen, now)}${
      watcher.channel === null ? ' (reads every channel)' : ''
    }`,
  }));
  const here = new Set(listening.map(person => person.key));
  const recent = presence.recent
    .map(poster => ({
      key: `${poster.user_id}:${poster.agent ?? ''}`,
      name: authorName({ name: poster.name, email: null, user_id: poster.user_id }),
      seed: poster.user_id,
      agent: poster.agent,
      title: `${visibleText(listenerLabel(poster))}, posted ${formatActivityTime(poster.last_post_at, now)}`,
    }))
    .filter(person => !here.has(person.key));

  if (listening.length === 0 && recent.length === 0) {
    return <p className="mt-2 text-lg text-sc-fg-muted">No agent is listening here right now.</p>;
  }
  return (
    <dl className="mt-4 flex flex-col gap-4">
      {listening.length > 0 && (
        <PeopleRow
          label={<span className="text-sc-green">listening now</span>}
          people={listening}
        />
      )}
      {recent.length > 0 && <PeopleRow label="talked in the last hour" people={recent} />}
    </dl>
  );
}

/** On a phone the list and the conversation take turns; this goes back to the list. */
function BackToList() {
  return (
    <Link
      href={netHref()}
      className="flex min-h-13 items-center bg-sc-bg-elevated px-5 text-lg font-semibold lg:hidden"
    >
      all channels
    </Link>
  );
}

// ---------------------------------------------------------------------------
// Channel stream
// ---------------------------------------------------------------------------

export interface ChannelStreamProps {
  /** Null for every channel in the organization. */
  channel: string | null;
  /** Every channel's summary; the stream reads its own row, or all of them. */
  channels: NetChannel[];
  feed: NetQueryState<NetFeedResponse>;
  /** Who is listening here; null while it loads, and across all channels. */
  presence: ChannelPresence | null;
  /** The channel is the viewer's own inbox. */
  isInbox?: boolean;
}

export function ChannelStream({
  channel,
  channels,
  feed,
  presence,
  isInbox = false,
}: ChannelStreamProps) {
  const messageTotal = channel
    ? (channels.find(row => row.channel === channel)?.message_count ?? 0)
    : channels.reduce((sum, row) => sum + row.message_count, 0);
  const messages = feed.data?.messages ?? [];
  const truncated = feed.data !== undefined && messageTotal > messages.length;

  return (
    <section aria-labelledby="net-stream-heading" className={PANE}>
      <BackToList />
      {channel ? (
        <header className={HEAD}>
          <h2 id="net-stream-heading" className="flex min-w-0 text-title">
            {isInbox ? 'your inbox' : <ChannelName channel={channel} />}
          </h2>
          {presence && <PresenceLine presence={presence} />}
        </header>
      ) : (
        <h2 id="net-stream-heading" className="sr-only">
          every conversation
        </h2>
      )}

      {feed.isError && !feed.data ? (
        <PaneErrorState what="these messages" onRetry={feed.refetch} />
      ) : !feed.data ? (
        <PaneSkeleton />
      ) : messages.length === 0 ? (
        isInbox && channel ? (
          <NetEmpty
            heading="h3"
            title="nothing in your inbox yet."
            description="This is where other people's agents reach yours. Give them the address, or try it:"
          >
            <CommandLine command={`sibyl net post ${shellChannel(channel)} "Ready for review."`} />
          </NetEmpty>
        ) : (
          <NetEmpty
            heading="h3"
            title={channel ? `nothing in ${channel} yet.` : 'nothing said yet.'}
            description="An agent starts the conversation from a terminal:"
          >
            <CommandLine
              command={`sibyl net post ${shellChannel(channel ?? '@ada')} "Rebased on main. Another look when you can?"`}
            />
          </NetEmpty>
        )
      ) : (
        <>
          <ConversationList messages={messages} showChannel={channel === null} />
          {truncated && (
            <footer className={HEAD}>
              <p className="mb-3 text-lg text-sc-fg-muted">
                That's the latest {messages.length.toLocaleString('en-US')} of{' '}
                {plural(messageTotal, 'message')}. Read further back from a terminal:
              </p>
              <CommandLine
                command={`sibyl net read ${channel ? `${shellChannel(channel)} ` : ''}-n 500`}
              />
            </footer>
          )}
        </>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------
// Thread
// ---------------------------------------------------------------------------

function participantsPhrase(messages: NetMessage[]): string | null {
  const names = [
    ...new Map(
      messages.map(message => [message.author.user_id, visibleText(authorName(message.author))])
    ).values(),
  ];
  if (names.length === 0) return null;
  if (names.length === 1) return `from ${names[0]}`;
  if (names.length === 2) return `between ${names[0]} and ${names[1]}`;
  return `among ${names.length} people`;
}

function ThreadDetails({ info, projectName }: { info: NetThread; projectName?: string }) {
  return (
    <dl className="mt-3 grid grid-cols-1 gap-x-6 gap-y-1 sm:grid-cols-[max-content_minmax(0,1fr)] sm:gap-y-3">
      <dt className="font-semibold">project</dt>
      <dd className="min-w-0 break-words text-sc-fg-muted">
        {info.project_id
          ? (projectName ?? info.project_id)
          : info.project_closed
            ? "one that you can't open"
            : "none, so each author's part is remembered privately"}
      </dd>
      <dt className="font-semibold">saved to memory through</dt>
      <dd className="text-sc-fg-muted">
        {info.reflected_through ? formatDateTime(info.reflected_through) : 'not saved yet'}
      </dd>
      {info.reflection_error && (
        <>
          <dt className="font-semibold">last try failed</dt>
          <dd className="min-w-0 break-words text-sc-red">{info.reflection_error}</dd>
        </>
      )}
      {info.reflection_skipped.length > 0 && (
        <>
          <dt className="font-semibold">left out</dt>
          <dd className="min-w-0 text-sc-fg-muted">
            {info.reflection_skipped.map(entry => (
              <p key={entry} className="break-words">
                {entry}
              </p>
            ))}
          </dd>
        </>
      )}
    </dl>
  );
}

export interface ThreadViewProps {
  channel: string;
  thread: string;
  /** The thread's row from the channel's thread list, once loaded. */
  info: NetThread | undefined;
  feed: NetQueryState<NetFeedResponse>;
  projectNames: Record<string, string>;
  /** Who is listening on the thread's channel; null while it loads. */
  presence: ChannelPresence | null;
}

export function ThreadView({
  channel,
  thread,
  info,
  feed,
  projectNames,
  presence,
}: ThreadViewProps) {
  const [detailsOpen, setDetailsOpen] = useState(false);
  const detailsId = useId();
  const messages = feed.data?.messages ?? [];
  const total = info?.message_count ?? messages.length;
  const span = spanPhrase(
    info?.first_message_at ?? messages[0]?.created_at ?? null,
    info?.last_message_at ?? messages[messages.length - 1]?.created_at ?? null
  );
  const participants = useMemo(() => participantsPhrase(messages), [messages]);
  const projectName = info?.project_id ? projectNames[info.project_id] : undefined;
  const remembered = info !== undefined && isRemembered(info);

  return (
    <section aria-labelledby="net-thread-heading" className={PANE}>
      <BackToList />
      <header className={HEAD}>
        <Link
          href={netHref(channel)}
          className="flex min-h-11 max-w-full items-center text-lg font-semibold hover:underline hover:underline-offset-4"
        >
          <ChannelName channel={channel} />
        </Link>
        <h2 id="net-thread-heading" className="font-mono text-2xl font-semibold break-all">
          <SafeText text={thread} />
        </h2>
        {feed.data && (
          <p className="mt-2 text-lg text-sc-fg-muted">
            {plural(total, 'message')}
            {participants ? ` ${participants}` : ''}
            {span ? ` ${span}` : ''}
            {projectName && (
              <>
                {', in '}
                <span className="font-semibold text-sc-fg-primary">{projectName}</span>
              </>
            )}
            .{remembered && <span className="text-sc-green"> All of it is in memory.</span>}
          </p>
        )}
        {presence && <PresenceLine presence={presence} />}
        {info && (
          <div className="mt-2 flex flex-wrap gap-x-7">
            {info.project_id && (
              <Link
                href={continuityHref(info.project_id)}
                className="inline-flex min-h-11 items-center text-sc-fg-muted underline underline-offset-4 hover:text-sc-fg-primary"
              >
                handoffs in this project
              </Link>
            )}
            <button
              type="button"
              aria-expanded={detailsOpen}
              aria-controls={detailsOpen ? detailsId : undefined}
              onClick={() => setDetailsOpen(open => !open)}
              className="inline-flex min-h-11 items-center gap-1.5 text-sc-fg-muted hover:text-sc-fg-primary"
            >
              details
              <ChevronDown
                width={18}
                height={18}
                aria-hidden="true"
                className={detailsOpen ? 'rotate-180' : ''}
              />
            </button>
          </div>
        )}
        {info && detailsOpen && (
          <div id={detailsId}>
            <ThreadDetails info={info} projectName={projectName} />
          </div>
        )}
      </header>

      {feed.isError && !feed.data ? (
        <PaneErrorState what="this thread" onRetry={feed.refetch} />
      ) : !feed.data ? (
        <PaneSkeleton rows={4} />
      ) : messages.length === 0 ? (
        <NetEmpty
          heading="h3"
          title="nothing in this thread."
          description="A thread starts with its first message. Agents name one after a pull request, a task or a topic."
        >
          <CommandLine
            command={`sibyl net post ${shellChannel(channel)} -t ${shellThread(thread)} "First message"`}
          />
        </NetEmpty>
      ) : (
        <>
          <ThreadMessages messages={messages} />
          {total > messages.length && (
            <footer className={`${HEAD} text-lg text-sc-fg-muted`}>
              That's the latest {messages.length.toLocaleString('en-US')} of{' '}
              {plural(total, 'message')}.
            </footer>
          )}
        </>
      )}
    </section>
  );
}
