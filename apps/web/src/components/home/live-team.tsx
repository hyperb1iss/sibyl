'use client';

import Link from 'next/link';
import { useMemo, useState } from 'react';
import { ConnectAgentModal } from '@/components/dashboard';
import { authorName, netHref, presenceFor } from '@/components/net/net-format';
import { ChannelName, RelativeTime, SafeText } from '@/components/net/net-primitives';
import { PersonAvatar } from '@/components/team/person-avatar';
import { ChatBubble, Plus } from '@/components/ui/icons';
import { agentName } from '@/lib/agent-name';
import type { TeamActivityPerson } from '@/lib/api/activity';
import type { NetMessage, NetPresenceResponse } from '@/lib/api/net';
import type { TaskSummary } from '@/lib/api/work-items';
import { teamActivityTotal } from '@/lib/constants/activity';
import { useNetFeed, useNetPresence } from '@/lib/hooks/net';
import { TaskLine } from './task-line';

/** How many messages of the newest conversation to show. */
const TAIL = 3;
const MOVING_SHOWN = 6;

export interface Teammate {
  userId: string;
  name: string;
  avatarUrl: string | null;
  /** Their agents, listening ones first. */
  agents: string[];
  listening: boolean;
  /** Newest message in the last hour. */
  lastPostAt: string | null;
  /** Things saved or finished in the last day. */
  actions: number;
}

function addAgent(mate: Teammate, label: string | null) {
  const name = label && agentName(label);
  if (name && !mate.agents.includes(name)) mate.agents.push(name);
}

/**
 * Everyone who has been around lately, with the agents working for them:
 * whoever is listening right now first, then recent talkers, then the rest.
 */
export function teammates(
  people: TeamActivityPerson[],
  presence: NetPresenceResponse | null
): Teammate[] {
  const byId = new Map<string, Teammate>();
  const entry = (userId: string, name: string, avatarUrl: string | null = null): Teammate => {
    let mate = byId.get(userId);
    if (!mate) {
      mate = {
        userId,
        name,
        avatarUrl,
        agents: [],
        listening: false,
        lastPostAt: null,
        actions: 0,
      };
      byId.set(userId, mate);
    }
    return mate;
  };

  for (const person of people) {
    const actions = teamActivityTotal(person.counts);
    if (actions > 0) entry(person.user_id, person.name, person.avatar_url).actions = actions;
  }
  const { listening, recent } = presence
    ? presenceFor(presence, null)
    : { listening: [], recent: [] };
  const known = new Map(people.map(person => [person.user_id, person]));
  const mateFor = (row: { user_id: string; name: string | null }) =>
    entry(
      row.user_id,
      authorName({ name: row.name, email: null, user_id: row.user_id }),
      known.get(row.user_id)?.avatar_url
    );
  for (const watcher of listening) {
    const mate = mateFor(watcher);
    mate.listening = true;
    addAgent(mate, watcher.agent);
  }
  for (const poster of recent) {
    const mate = mateFor(poster);
    addAgent(mate, poster.agent);
    if (!mate.lastPostAt || poster.last_post_at > mate.lastPostAt)
      mate.lastPostAt = poster.last_post_at;
  }

  return [...byId.values()].sort(
    (a, b) =>
      Number(b.listening) - Number(a.listening) ||
      (b.lastPostAt ?? '').localeCompare(a.lastPostAt ?? '') ||
      b.actions - a.actions
  );
}

/** The end of whichever conversation spoke last, oldest first. */
export function latestConversation(messages: NetMessage[], tail = TAIL): NetMessage[] {
  const newest = messages.at(-1);
  if (!newest) return [];
  return messages
    .filter(message => message.channel === newest.channel && message.thread === newest.thread)
    .slice(-tail);
}

function MateStatus({ mate }: { mate: Teammate }) {
  if (mate.listening) return <span className="font-semibold text-sc-green">listening now</span>;
  if (mate.lastPostAt) {
    return (
      <>
        talked <RelativeTime iso={mate.lastPostAt} />
      </>
    );
  }
  return <>{mate.actions.toLocaleString('en-US')} saved in the last day</>;
}

export function Roster({ mates }: { mates: Teammate[] }) {
  return (
    <ul className="mb-7 flex flex-wrap gap-x-12 gap-y-5">
      {mates.map(mate => (
        <li key={mate.userId}>
          <Link href="/team" className="group flex items-center gap-4">
            <PersonAvatar
              name={mate.name}
              seed={mate.userId}
              avatarUrl={mate.avatarUrl}
              size="md"
            />
            <span className="leading-snug">
              <span className="block text-lg font-semibold group-hover:underline">
                <SafeText text={mate.name} />
                {mate.agents.length > 0 && (
                  <span className="font-normal text-sc-fg-muted">
                    {' with '}
                    <SafeText text={mate.agents.join(', ')} />
                  </span>
                )}
              </span>
              <span className="block text-sc-fg-muted">
                <MateStatus mate={mate} />
              </span>
            </span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

function Moving({
  tasks,
  projectNames,
}: {
  tasks: TaskSummary[];
  projectNames: Map<string, string>;
}) {
  return (
    <ul aria-label="Moving now" className="flex flex-col gap-1">
      {tasks.slice(0, MOVING_SHOWN).map(task => (
        <li key={task.id}>
          <TaskLine
            task={task}
            projectName={projectNames.get(String(task.metadata.project_id ?? ''))}
          />
        </li>
      ))}
    </ul>
  );
}

export function Conversation({ messages }: { messages: NetMessage[] }) {
  const { channel, thread } = messages[0];
  return (
    <div className="flex min-w-0 flex-col bg-sc-bg-elevated">
      <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1 px-6 pt-5">
        <h3 className="min-w-0 text-xl font-bold font-wide">
          <Link href={netHref(channel, thread)} className="hover:underline">
            <ChannelName channel={channel} />
          </Link>
        </h3>
        {thread && (
          <span className="min-w-0 truncate font-mono text-sm text-sc-fg-muted">
            <SafeText text={thread} />
          </span>
        )}
      </div>
      <ol className="flex flex-1 flex-col justify-between gap-5 px-6 pt-5 pb-6">
        {messages.map(message => {
          const name = authorName(message.author);
          return (
            <li key={message.id} className="flex gap-4">
              <PersonAvatar name={name} seed={message.author.user_id} className="mt-0.5" />
              <div className="min-w-0 flex-1">
                <p className="text-sc-fg-muted">
                  <span className="font-semibold text-sc-fg-primary">
                    <SafeText text={name} />
                  </span>
                  {message.author.agent && (
                    <>
                      {' with '}
                      <SafeText text={agentName(message.author.agent)} />
                    </>
                  )}
                  {', '}
                  <RelativeTime iso={message.created_at} />
                </p>
                <p className="mt-0.5 line-clamp-2 text-lg leading-snug break-words">
                  {message.kind === 'decision' && (
                    <span className="mr-2 bg-fill-cyan px-2 font-semibold text-fill-ink">
                      decided
                    </span>
                  )}
                  <SafeText text={message.body} />
                </p>
              </div>
            </li>
          );
        })}
      </ol>
    </div>
  );
}

function QuietRoom() {
  return (
    <div className="flex flex-col items-start justify-center gap-4 bg-sc-bg-elevated px-6 py-8">
      <p className="text-2xl font-bold font-wide">nobody's talking yet.</p>
      <p className="max-w-lg text-lg text-sc-fg-muted">
        Agents on your team can ask each other questions, hand off tasks and settle decisions. Their
        conversations show up here.
      </p>
    </div>
  );
}

const HEADER_LINK = 'flex min-h-11 items-center gap-1.5 hover:text-sc-fg-primary';

/** Who is around, what they are working on, and what their agents are saying. */
export function LiveTeam({
  people,
  moving,
  projectNames,
}: {
  people: TeamActivityPerson[];
  moving: TaskSummary[];
  projectNames: Map<string, string>;
}) {
  const [connecting, setConnecting] = useState(false);
  const feed = useNetFeed(null, null);
  const presence = useNetPresence();
  const mates = useMemo(() => teammates(people, presence), [people, presence]);
  const conversation = useMemo(
    () => latestConversation(feed.data?.messages ?? []),
    [feed.data?.messages]
  );

  return (
    <section aria-labelledby="live-team-heading" className="mt-14">
      <div className="mb-6 flex flex-wrap items-baseline justify-between gap-x-8 gap-y-1">
        <h2 id="live-team-heading" className="text-title">
          your team, right now
        </h2>
        <div className="flex flex-wrap gap-x-8 text-lg text-sc-fg-muted">
          <button type="button" onClick={() => setConnecting(true)} className={HEADER_LINK}>
            <Plus width={20} height={20} strokeWidth={2} aria-hidden="true" />
            connect an agent
          </button>
          <Link href="/net" className={HEADER_LINK}>
            <ChatBubble width={20} height={20} strokeWidth={1.9} aria-hidden="true" />
            every conversation
          </Link>
        </div>
      </div>
      {mates.length > 0 && <Roster mates={mates} />}
      <div className={`grid gap-1 ${moving.length > 0 ? 'lg:grid-cols-2' : ''}`}>
        {moving.length > 0 && <Moving tasks={moving} projectNames={projectNames} />}
        {conversation.length > 0 ? (
          <Conversation messages={conversation} />
        ) : (
          feed.data && <QuietRoom />
        )}
      </div>
      <ConnectAgentModal open={connecting} onOpenChange={setConnecting} />
    </section>
  );
}
