'use client';

import Link from 'next/link';
import { memo, type ReactNode, useId, useMemo, useState } from 'react';
import { PersonAvatar } from '@/components/team/person-avatar';
import type { NetMessage } from '@/lib/api/net';
import { activityDayKey, formatActivityDay } from '@/lib/constants/activity';
import { formatDateTime } from '@/lib/constants/formatting';
import { useNow } from '@/lib/hooks/now';
import {
  authorName,
  type Conversation,
  decisionMemoryHref,
  foldRuns,
  groupConversations,
  type NetListItem,
  netHref,
  runSpanPhrase,
  visibleText,
} from './net-format';
import {
  AgentLabel,
  AuthorName,
  ChannelName,
  MessageBody,
  RelativeTime,
  SafeText,
} from './net-primitives';

/** How much of a threaded conversation shows before its own page takes over. */
const TAIL = 5;

const PAD = 'px-5 sm:px-6.5';

function clockTime(iso: string, seconds = false): string {
  return new Date(iso).toLocaleTimeString('en-US', {
    hour: 'numeric',
    minute: '2-digit',
    second: seconds ? '2-digit' : undefined,
  });
}

/** A list says how long ago; an open thread, under its day, gives the clock. */
function MessageTime({ iso, clock }: { iso: string; clock: boolean }) {
  if (!clock) return <RelativeTime iso={iso} />;
  return (
    <time dateTime={iso} title={formatDateTime(iso)}>
      {clockTime(iso)}
    </time>
  );
}

/** "Ada with Claude Code, 1h ago" */
function Byline({
  message,
  clock,
  onFill = false,
}: {
  message: NetMessage;
  clock: boolean;
  onFill?: boolean;
}) {
  const { author } = message;
  return (
    <p className={`break-words ${onFill ? '' : 'text-sc-fg-muted'}`}>
      <span className={`font-semibold ${onFill ? '' : 'text-sc-fg-primary'}`}>
        <AuthorName userId={author.user_id} name={authorName(author)} />
      </span>
      {author.agent && (
        <>
          {' with '}
          <AgentLabel agent={author.agent} session={author.session} />
        </>
      )}
      {', '}
      <MessageTime iso={message.created_at} clock={clock} />
    </p>
  );
}

/**
 * One message; a decision is a solid block of its own. Memoized: rows only
 * re-render when their message changes, and React Query keeps unchanged
 * messages the same objects across refetches.
 */
export const NetMessageRow = memo(function NetMessageRow({
  message,
  clock = false,
}: {
  message: NetMessage;
  clock?: boolean;
}) {
  const name = authorName(message.author);
  const decision = message.kind === 'decision';

  return (
    <article
      aria-label={`${decision ? 'Decision' : 'Message'} from ${visibleText(name)}`}
      className={`flex gap-4 ${PAD} ${
        decision
          ? // A hidden-character mark has to stand out on cyan too.
            'bg-fill-cyan py-5 text-fill-ink [&_abbr]:bg-fill-ink [&_abbr]:text-fill-yellow'
          : 'py-2.5'
      }`}
    >
      <PersonAvatar
        name={name}
        seed={message.author.user_id}
        onFill={decision}
        className="mt-0.5 w-10!"
      />
      <div className="min-w-0 flex-1">
        <Byline message={message} clock={clock} onFill={decision} />
        <div className={decision ? 'mt-0.5 font-semibold' : 'mt-0.5'}>
          {decision && <p className="text-2xl leading-tight font-extrabold font-widest">decided</p>}
          <MessageBody body={message.body} />
        </div>
        {decision && message.decision_memory_id && (
          <Link
            href={decisionMemoryHref(message.decision_memory_id)}
            className="mt-1 inline-flex min-h-11 items-center underline underline-offset-4 outline-fill-ink"
          >
            saved to memory
          </Link>
        )}
      </div>
    </article>
  );
});

/**
 * One author's agent saying the same thing again and again, folded into a row
 * with a count: the shape a loop takes. Yellow, because it asks for a look.
 */
function NetRunRowView({ messages, clock = false }: { messages: NetMessage[]; clock?: boolean }) {
  const [expanded, setExpanded] = useState(false);
  const listId = useId();
  const latest = messages.reduce((newest, message) =>
    message.created_at > newest.created_at ? message : newest
  );
  const name = authorName(latest.author);
  const count = messages.length;

  return (
    <article
      aria-label={`${visibleText(name)} repeated a message ${count} times`}
      className={`flex gap-4 py-2.5 ${PAD}`}
    >
      <PersonAvatar name={name} seed={latest.author.user_id} className="mt-0.5 w-10!" />
      <div className="min-w-0 flex-1">
        <Byline message={latest} clock={clock} />
        {expanded ? (
          <ol
            id={listId}
            aria-label={`${count} messages from ${visibleText(name)}`}
            className="mt-1 flex flex-col gap-2"
          >
            {messages.map(message => (
              <li key={message.id}>
                <time
                  dateTime={message.created_at}
                  title={formatDateTime(message.created_at)}
                  className="text-sc-fg-muted"
                >
                  {clockTime(message.created_at, true)}
                </time>
                <MessageBody body={message.body} />
              </li>
            ))}
          </ol>
        ) : (
          <div className="mt-0.5">
            <MessageBody body={latest.body} />
          </div>
        )}
        <p className="mt-2 flex flex-wrap items-center gap-x-4">
          <span className="bg-fill-yellow px-2 font-semibold text-fill-ink">
            said {count} times {runSpanPhrase(messages)}
          </span>
          <button
            type="button"
            aria-expanded={expanded}
            aria-controls={expanded ? listId : undefined}
            onClick={() => setExpanded(open => !open)}
            className="min-h-11 font-semibold underline underline-offset-4"
          >
            {expanded ? 'fold them' : 'show each one'}
          </button>
        </p>
      </div>
    </article>
  );
}

/**
 * Memoized on the run's message objects, not the array holding them: the
 * fold builds a new array on every pass, but the messages inside are the
 * same objects until one of them changes.
 */
export const NetRunRow = memo(
  NetRunRowView,
  (previous, next) =>
    previous.clock === next.clock &&
    previous.messages.length === next.messages.length &&
    previous.messages.every((message, index) => message === next.messages[index])
);

// A run is keyed by its oldest message, which stays put while newer repeats
// join it, so an expanded run stays expanded as the loop goes on.
function itemKey(item: NetListItem): string {
  return item.kind === 'message' ? item.message.id : `run:${item.messages[0].id}`;
}

function isDecision(item: NetListItem): boolean {
  return item.kind === 'message' && item.message.kind === 'decision';
}

function Rows({ items, clock }: { items: NetListItem[]; clock?: boolean }) {
  return (
    <ol>
      {items.map(item => (
        <li key={itemKey(item)} className={isDecision(item) ? 'my-1 last:mb-0' : 'last:pb-4'}>
          {item.kind === 'message' ? (
            <NetMessageRow message={item.message} clock={clock} />
          ) : (
            <NetRunRow messages={item.messages} clock={clock} />
          )}
        </li>
      ))}
    </ol>
  );
}

const HEADING_LINK =
  'inline-flex min-h-11 min-w-0 items-center hover:underline hover:underline-offset-4';

/** One conversation in a list of them: where it is, and how it stands now. */
function ConversationBlock({
  conversation: { channel, thread, messages },
  showChannel,
}: {
  conversation: Conversation;
  showChannel: boolean;
}) {
  const headingId = useId();
  const items = useMemo(() => foldRuns(messages), [messages]);
  // Outside a thread, a channel's own page is the only place to read it whole.
  const whole = !showChannel && thread === null;
  const tail = whole ? items : items.slice(-TAIL);
  const threadLink = thread !== null && (
    <Link
      href={netHref(channel, thread)}
      title={`Open thread ${visibleText(thread)}`}
      className={`${HEADING_LINK} font-mono break-all ${showChannel ? 'text-sc-fg-muted' : ''}`}
    >
      <SafeText text={thread} />
    </Link>
  );

  return (
    <section aria-labelledby={headingId} className="bg-sc-bg-elevated pt-3">
      <div className={`flex flex-wrap items-center justify-between gap-x-6 ${PAD}`}>
        {showChannel ? (
          <>
            <h3 id={headingId} className="flex min-w-0 text-2xl">
              <Link href={netHref(channel)} className={HEADING_LINK}>
                <ChannelName channel={channel} />
              </Link>
            </h3>
            {threadLink}
          </>
        ) : (
          <h3 id={headingId} className={thread === null ? 'sr-only' : 'min-w-0 font-semibold'}>
            {threadLink || 'outside a thread'}
          </h3>
        )}
      </div>
      {tail.length < items.length && (
        <Link
          href={netHref(channel, thread)}
          className={`flex min-h-11 items-center underline underline-offset-4 ${PAD}`}
        >
          read it from the start
        </Link>
      )}
      <Rows items={tail} />
    </section>
  );
}

/** Every conversation in the messages, latest to speak first, each oldest message first. */
export function ConversationList({
  messages,
  showChannel,
}: {
  messages: NetMessage[];
  /** The messages come from several channels, so each conversation names its own. */
  showChannel: boolean;
}) {
  const conversations = useMemo(() => groupConversations(messages), [messages]);
  return (
    <div className="flex flex-col gap-1">
      {conversations.map(conversation => (
        <ConversationBlock
          key={conversation.key}
          conversation={conversation}
          showChannel={showChannel}
        />
      ))}
    </div>
  );
}

/**
 * One day's heading and rows. The heading reads the shared clock itself, so
 * "Today" turning into "Yesterday" re-renders the heading, not the rows.
 */
function DaySection({ sample, children }: { sample: string; children: ReactNode }) {
  const label = formatActivityDay(sample, useNow());
  return (
    <section aria-label={label} className="bg-sc-bg-elevated pt-5">
      <h3 className={`pb-2 text-xl lowercase ${PAD}`}>{label}</h3>
      {children}
    </section>
  );
}

/** One thread from its first message to its last, under a heading for each day. */
export function ThreadMessages({ messages }: { messages: NetMessage[] }) {
  const days = useMemo(() => {
    const byDay: { key: string; messages: NetMessage[] }[] = [];
    for (const message of messages) {
      const key = activityDayKey(message.created_at);
      const last = byDay.at(-1);
      if (last?.key === key) last.messages.push(message);
      else byDay.push({ key, messages: [message] });
    }
    return byDay.map(day => ({
      key: day.key,
      sample: day.messages[0].created_at,
      items: foldRuns(day.messages),
    }));
  }, [messages]);

  return (
    <div className="flex flex-col gap-1">
      {days.map(day => (
        <DaySection key={day.key} sample={day.sample}>
          <Rows items={day.items} clock />
        </DaySection>
      ))}
    </div>
  );
}
