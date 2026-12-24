'use client';

import Link from 'next/link';
import { netHref, visibleText } from '@/components/net/net-format';
import { ChannelName, RelativeTime, SafeText } from '@/components/net/net-primitives';
import type { TeamActivityPerson } from '@/lib/api/activity';
import type { NetMessage } from '@/lib/api/net';
import { roleWords } from '@/lib/constants/activity';
import { DidMarks } from './did-marks';
import { PersonAvatar, personFill } from './person-avatar';
import { didParts, type RoomAgent, type RoomPerson } from './team-format';

/** Agents named on a card before the rest become a count. */
const AGENTS_SHOWN = 3;

interface CardProps {
  entry: RoomPerson;
  selected: boolean;
  isYou: boolean;
  onToggle: (userId: string) => void;
  /** Their address for other agents, such as `@ada`, once the directory has loaded. */
  inbox?: string;
  /** Who sponsors a bot. */
  sponsorName?: string;
}

/** "you, owner", "Alan's bot": only what sets this person apart. */
function whoWords(person: TeamActivityPerson, isYou: boolean, sponsorName?: string): string {
  return [
    isYou ? 'you' : null,
    person.kind === 'service' ? (sponsorName ? `${sponsorName}'s bot` : 'bot') : null,
    roleWords(person.role),
  ]
    .filter(Boolean)
    .join(', ');
}

/** Sits above the card-wide name button, so it opens their messages instead. */
function InboxLink({ name, inbox }: { name: string; inbox: string }) {
  return (
    <Link
      href={netHref(inbox)}
      title={`Agents reach ${name} at ${visibleText(inbox)}`}
      className="relative z-10 hover:underline"
    >
      <SafeText text={inbox} />
    </Link>
  );
}

function AgentLine({ agent, selected }: { agent: RoomAgent; selected: boolean }) {
  return (
    <li>
      with <SafeText text={agent.name} />
      {agent.listening ? (
        <>
          {', '}
          <strong className={`font-semibold ${selected ? '' : 'text-sc-green'}`}>
            listening now
          </strong>
        </>
      ) : (
        agent.lastPostAt && (
          <>
            , talked <RelativeTime iso={agent.lastPostAt} />
          </>
        )
      )}
    </li>
  );
}

function Agents({ entry, selected }: { entry: RoomPerson; selected: boolean }) {
  const { agents, listening, lastPostAt } = entry;
  const rest = agents.slice(AGENTS_SHOWN);
  // Agents do not have to name themselves.
  const unnamed = listening && !agents.some(agent => agent.listening);
  return (
    <ul
      aria-label={`${entry.person.name}'s agents`}
      className={`mt-1 text-lg leading-snug ${selected ? '' : 'text-sc-fg-muted'}`}
    >
      {agents.slice(0, AGENTS_SHOWN).map(agent => (
        <AgentLine key={agent.name} agent={agent} selected={selected} />
      ))}
      {rest.length > 0 && (
        <li title={rest.map(agent => visibleText(agent.name)).join('\n')}>
          and {rest.length} more
        </li>
      )}
      {unnamed && (
        <li className={`font-semibold ${selected ? '' : 'text-sc-green'}`}>listening now</li>
      )}
      {agents.length === 0 && !listening && lastPostAt && (
        <li>
          talked <RelativeTime iso={lastPostAt} />
        </li>
      )}
    </ul>
  );
}

function LastSaid({ message, selected }: { message: NetMessage; selected: boolean }) {
  return (
    // Above the card-wide name button, so it opens the conversation instead.
    <Link href={netHref(message.channel, message.thread)} className="group relative z-10 block">
      <span className="line-clamp-2 text-lg leading-snug break-words group-hover:underline group-hover:underline-offset-4">
        {message.kind === 'decision' && (
          <span
            className={`mr-2 px-2 font-semibold ${selected ? 'bg-fill-ink text-fill-paper' : 'bg-fill-cyan text-fill-ink'}`}
          >
            decided
          </span>
        )}
        <SafeText text={message.body} />
      </span>
      <span className={`mt-1 flex gap-1 ${selected ? '' : 'text-sc-fg-muted'}`}>
        in <ChannelName channel={message.channel} />
        <RelativeTime iso={message.created_at} className="shrink-0" />
      </span>
    </Link>
  );
}

/**
 * Someone who has been around: who their agents are, what they got done and
 * the last thing said for them. The whole card toggles the feed below; the
 * name is the button, stretched over the card, so a screen reader hears a
 * short name and the rest stays readable content.
 */
export function PersonCard({ entry, selected, isYou, onToggle, inbox, sponsorName }: CardProps) {
  const { person, said } = entry;
  const did = didParts(person.counts);
  const who = whoWords(person, isYou, sponsorName);

  return (
    <article
      className={`@container relative flex w-full min-w-0 flex-col gap-6 px-5 py-6 transition-colors duration-100 sm:px-7 sm:py-7 ${
        selected
          ? // A hidden-character mark has to stand out on the fill too.
            `${personFill(person.user_id)} text-fill-ink [&_abbr]:bg-fill-ink [&_abbr]:text-fill-yellow`
          : 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
      }`}
    >
      <div className="flex items-center gap-5 @md:gap-7">
        <PersonAvatar
          size="lg"
          name={person.name}
          seed={person.user_id}
          avatarUrl={person.avatar_url}
          onFill={selected}
          className="self-center"
        />
        <div className="min-w-0 flex-1">
          <h3 className="text-2xl leading-none font-extrabold font-widest hyphens-auto [overflow-wrap:anywhere] @md:text-3xl">
            <button
              type="button"
              aria-pressed={selected}
              onClick={() => onToggle(person.user_id)}
              title={selected ? 'Show everyone again' : `Show only ${person.name} below`}
              className={`text-left after:absolute after:inset-0 after:content-[''] ${selected ? 'outline-fill-ink' : ''}`}
            >
              {person.name}
            </button>
          </h3>
          <Agents entry={entry} selected={selected} />
          {(who || inbox) && (
            <p className={selected ? '' : 'text-sc-fg-muted'}>
              {who}
              {inbox && (
                <>
                  {who && ', '}
                  <InboxLink name={person.name} inbox={inbox} />
                </>
              )}
            </p>
          )}
        </div>
      </div>
      {did.length > 0 && (
        <DidMarks parts={did} label={`What ${person.name} did`} className="text-lg" />
      )}
      {said && <LastSaid message={said} selected={selected} />}
    </article>
  );
}

/** Someone with nothing to show for the window, small, still a way to filter the feed. */
export function QuietPerson({
  entry: { person, listening },
  selected,
  isYou,
  onToggle,
  inbox,
  sponsorName,
}: CardProps) {
  const who = whoWords(person, isYou, sponsorName);
  return (
    <li
      className={`relative flex min-h-16 max-w-full items-center gap-4 py-2 pr-6 pl-4 transition-colors duration-100 ${
        selected
          ? `${personFill(person.user_id)} text-fill-ink`
          : 'bg-sc-bg-elevated hover:bg-sc-bg-surface'
      }`}
    >
      <PersonAvatar
        name={person.name}
        seed={person.user_id}
        avatarUrl={person.avatar_url}
        muted={!selected}
        onFill={selected}
        className="self-center"
      />
      <div className="min-w-0 leading-snug">
        <button
          type="button"
          aria-pressed={selected}
          onClick={() => onToggle(person.user_id)}
          className={`block text-left font-semibold break-words after:absolute after:inset-0 after:content-[''] ${
            selected ? 'outline-fill-ink' : ''
          }`}
        >
          {person.name}
        </button>
        <p className={`text-sm ${selected ? '' : 'text-sc-fg-muted'}`}>
          {who && `${who}, `}
          {listening ? (
            <strong className={`font-semibold ${selected ? '' : 'text-sc-green'}`}>
              listening now
            </strong>
          ) : person.last_active_at ? (
            <>
              last here <RelativeTime iso={person.last_active_at} />
            </>
          ) : (
            'nothing yet'
          )}
          {inbox && (
            <>
              {', '}
              <InboxLink name={person.name} inbox={inbox} />
            </>
          )}
        </p>
      </div>
    </li>
  );
}
