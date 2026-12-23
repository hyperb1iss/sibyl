'use client';

import Link from 'next/link';
import { type ReactNode, useId, useMemo, useState } from 'react';
import { countWord } from '@/components/home/home-format';
import { ChevronDown } from '@/components/ui/icons';
import type { TeamActivityItem, TeamActivityPerson } from '@/lib/api/activity';
import {
  activityLook,
  formatActivityDay,
  formatActivityTime,
  TEAM_ACTIVITY_RECENT_LIMIT,
} from '@/lib/constants/activity';
import { formatDateTime } from '@/lib/constants/formatting';
import { useNow } from '@/lib/hooks/now';
import { PersonAvatar } from './person-avatar';
import { counted, type FeedEntry, feedDays, inWords } from './team-format';

interface ActivityFeedProps {
  /** Items to show, newest first, already narrowed to `person` when set. */
  items: TeamActivityItem[];
  /** Fallback names and avatars for items that arrive without them. */
  people: Map<string, TeamActivityPerson>;
  /** Fallback names for items that arrive without a project name. */
  projectNames: Record<string, string>;
  /** The page is scoped to this one project, so naming it would repeat. */
  scopedProjectId?: string;
  truncated: boolean;
  windowPhrase: string;
  person?: TeamActivityPerson;
  /**
   * The items are the server's answer for `person`, not the team feed
   * narrowed in the browser while that answer loads.
   */
  personScoped: boolean;
  onClearPerson: () => void;
  now?: number;
}

const TEXT_LINK = 'inline-flex min-h-11 items-center text-lg underline underline-offset-4';

function Time({ iso, now }: { iso: string; now: number }) {
  return (
    <time dateTime={iso} title={formatDateTime(iso)}>
      {formatActivityTime(iso, now)}
    </time>
  );
}

/** A block of the kind's color down the side, and whatever happened beside it. */
function Row({ fill, label, children }: { fill: string; label: string; children: ReactNode }) {
  return (
    <li className="flex flex-col sm:flex-row">
      <span
        className={`shrink-0 px-4.5 py-1.5 text-lg font-bold font-wide break-words sm:w-32 sm:py-4 ${fill}`}
      >
        {label}
      </span>
      {children}
    </li>
  );
}

const ROW_BODY =
  'flex min-w-0 flex-1 flex-wrap items-start gap-x-8 gap-y-2 bg-sc-bg-elevated px-5.5 py-4 text-left transition-colors duration-100 hover:bg-sc-bg-surface';

interface Actor {
  id: string;
  name: string;
  avatarUrl?: string | null;
  isBot: boolean;
}

/** Where it happened, who did it and when. */
function Facts({
  actor,
  where,
  at,
  now,
}: {
  /** Left out while the feed shows one person. */
  actor?: Actor;
  where?: string;
  at: string;
  now: number;
}) {
  return (
    <span className="flex min-w-0 flex-[1_1_12rem] items-center gap-3.5">
      {actor && (
        <PersonAvatar
          name={actor.name}
          seed={actor.id}
          avatarUrl={actor.avatarUrl}
          className="self-center"
        />
      )}
      <span className="min-w-0 text-sc-fg-muted">
        {where && <span className="block font-semibold text-sc-fg-primary">{where}</span>}
        {actor && (
          <>
            <span>{actor.name}</span>
            {actor.isBot && ' (bot)'}
            {', '}
          </>
        )}
        <Time iso={at} now={now} />
      </span>
    </span>
  );
}

/** "Orders", "Orders and Mobile", "Orders and four more". */
function projectWords(names: string[]): string | undefined {
  const unique = [...new Set(names)];
  if (unique.length === 0) return undefined;
  return unique.length > 2
    ? inWords([unique[0], `${countWord(unique.length - 1)} more`])
    : inWords(unique);
}

interface EntryProps {
  entry: FeedEntry;
  actor: Actor;
  showActor: boolean;
  projectOf: (item: TeamActivityItem) => string | undefined;
  now: number;
}

function SingleRow({ entry, actor, showActor, projectOf, now }: EntryProps) {
  const [item] = entry.items;
  const { label, fill } = activityLook(item);
  return (
    <Row label={label} fill={fill}>
      <div className={`relative ${ROW_BODY}`}>
        <Link
          href={item.href}
          className="min-w-0 flex-[3_1_20rem] text-xl leading-snug font-semibold font-wide break-words after:absolute after:inset-0 after:content-['']"
        >
          {item.title || 'Untitled'}
        </Link>
        <Facts
          actor={showActor ? actor : undefined}
          where={projectOf(item)}
          at={item.at}
          now={now}
        />
      </div>
    </Row>
  );
}

function FoldedRow({ entry, actor, showActor, projectOf, now }: EntryProps) {
  const [open, setOpen] = useState(false);
  const listId = useId();
  const { items } = entry;
  const { label, fill, verb, noun } = activityLook(items[0]);
  const names = items.map(projectOf).filter((name): name is string => name !== undefined);
  return (
    <Row label={label} fill={fill}>
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <button
          type="button"
          aria-expanded={open}
          aria-controls={open ? listId : undefined}
          onClick={() => setOpen(value => !value)}
          className={ROW_BODY}
        >
          <span className="min-w-0 flex-[3_1_20rem]">
            <span className="block text-xl leading-snug font-semibold font-wide">
              {actor.name} {verb} {counted(items.length, noun)}
            </span>
            {!open && (
              <span className="mt-0.5 line-clamp-2 text-sc-fg-muted">
                {items.map(item => item.title || 'Untitled').join(', ')}
              </span>
            )}
          </span>
          <span className="flex min-w-0 flex-[1_1_12rem] items-center justify-between gap-4">
            <Facts
              actor={showActor ? actor : undefined}
              where={projectWords(names)}
              at={items[0].at}
              now={now}
            />
            <ChevronDown
              width={22}
              height={22}
              aria-hidden="true"
              className={`shrink-0 ${open ? 'rotate-180' : ''}`}
            />
          </span>
        </button>
        {open && (
          <ul id={listId} className="flex flex-col gap-1">
            {items.map(item => (
              <li key={item.id} className={`relative ${ROW_BODY} py-3!`}>
                <Link
                  href={item.href}
                  className="min-w-0 flex-[3_1_20rem] text-lg leading-snug font-semibold break-words after:absolute after:inset-0 after:content-['']"
                >
                  {item.title || 'Untitled'}
                </Link>
                <span className="min-w-0 flex-[1_1_12rem] text-sc-fg-muted">
                  {[projectOf(item)].filter(Boolean).map(name => (
                    <span key={name}>{name}, </span>
                  ))}
                  <Time iso={item.at} now={now} />
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </Row>
  );
}

function EmptyFeed({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="flex flex-col items-start gap-3 bg-sc-bg-elevated px-6.5 py-9">
      <p className="text-2xl font-bold font-wide">{title}</p>
      <p className="max-w-2xl text-lg text-sc-fg-muted">{children}</p>
    </div>
  );
}

/** What everyone has been doing, newest first, one block per day. */
export function ActivityFeed({
  items,
  people,
  projectNames,
  scopedProjectId,
  truncated,
  windowPhrase,
  person,
  personScoped,
  onClearPerson,
  now: pinnedNow,
}: ActivityFeedProps) {
  const clock = useNow();
  const now = pinnedNow ?? clock;
  const days = useMemo(() => feedDays(items), [items]);

  // The item names its actor; the people list covers older answers.
  const actorOf = (item: TeamActivityItem): Actor => ({
    id: item.actor_id,
    name: item.actor_name ?? people.get(item.actor_id)?.name ?? 'Someone who left',
    avatarUrl: item.actor_avatar_url ?? people.get(item.actor_id)?.avatar_url,
    isBot: item.actor_kind === 'service',
  });
  // A project is not in itself.
  const projectOf = (item: TeamActivityItem) =>
    item.project_id && item.project_id !== scopedProjectId && item.entity_type !== 'project'
      ? (item.project_name ?? projectNames[item.project_id])
      : undefined;

  return (
    <section aria-labelledby="team-activity-feed-heading">
      <div className="mb-5 flex flex-wrap items-baseline justify-between gap-x-8 gap-y-1">
        <h2 id="team-activity-feed-heading" className="text-title">
          {person ? `what ${person.name} has been doing` : "what everyone's been doing"}
        </h2>
        {person ? (
          <button type="button" onClick={onClearPerson} className={TEXT_LINK}>
            show everyone
          </button>
        ) : (
          items.length > 0 && (
            <p className="text-lg text-sc-fg-muted">pick a person to see only theirs</p>
          )
        )}
      </div>

      {items.length > 0 ? (
        <div className="flex flex-col gap-8">
          {days.map(day => (
            <section key={day.key} aria-label={formatActivityDay(day.sample, now)}>
              <h3 className="mb-3 text-xl lowercase">{formatActivityDay(day.sample, now)}</h3>
              <ul className="flex flex-col gap-1">
                {day.entries.map(entry => {
                  const EntryRow = entry.items.length > 1 ? FoldedRow : SingleRow;
                  return (
                    <EntryRow
                      key={entry.key}
                      entry={entry}
                      actor={actorOf(entry.items[0])}
                      showActor={!person}
                      projectOf={projectOf}
                      now={now}
                    />
                  );
                })}
              </ul>
            </section>
          ))}
        </div>
      ) : person && !personScoped ? (
        <EmptyFeed title={`looking for what ${person.name} did.`}>
          It isn't in the team's latest {TEAM_ACTIVITY_RECENT_LIMIT}, so Sibyl is checking the rest
          of {windowPhrase}.
        </EmptyFeed>
      ) : person ? (
        <EmptyFeed title={`nothing from ${person.name} in ${windowPhrase}.`}>
          What they save and the tasks they finish land here as they happen.
        </EmptyFeed>
      ) : (
        <EmptyFeed title={`nothing in ${windowPhrase}.`}>
          Decisions, how-tos and finished tasks from everyone on the team land here as they happen.
        </EmptyFeed>
      )}

      {truncated && (!person || (personScoped && items.length > 0)) && (
        <p className="mt-6 text-lg text-sc-fg-muted">
          That's the latest {TEAM_ACTIVITY_RECENT_LIMIT}
          {person && ` from ${person.name}`}.
          {!scopedProjectId && ' Pick one project at the top to look further back.'}
        </p>
      )}
    </section>
  );
}
