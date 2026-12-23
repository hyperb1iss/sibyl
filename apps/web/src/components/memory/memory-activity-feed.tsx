'use client';

import Link from 'next/link';
import { useId, useState } from 'react';
import { countWord } from '@/components/home/home-format';
import { RelativeTime, SafeText } from '@/components/net/net-primitives';
import { PersonAvatar } from '@/components/team/person-avatar';
import { NavArrowDown } from '@/components/ui/icons';
import type { TeamActivityPerson } from '@/lib/api/activity';
import { activityDayKey, formatActivityDay } from '@/lib/constants/activity';
import { getEntityLabel } from '@/lib/constants/entities';
import { formatDateTime } from '@/lib/constants/formatting';
import { useNow } from '@/lib/hooks/now';
import { Facts } from './disclosure';
import { cameFrom, readersOf } from './memory-words';
import type { TimelineEntry, TimelineLink, TimelineTone } from './timeline';

const PAGE = 30;
const LINKS = 6;

const TONES: Record<TimelineTone, { label: string; fill: string }> = {
  saved: { label: 'saved', fill: 'bg-fill-green text-fill-ink' },
  read: { label: 'read', fill: 'bg-fill-slate text-fill-paper' },
  changed: { label: 'changed', fill: 'bg-fill-yellow text-fill-ink' },
  refused: { label: 'refused', fill: 'bg-fill-red text-fill-ink' },
};

function IdLinks({ links, hidden }: { links: TimelineLink[]; hidden: number | null | undefined }) {
  if (links.length === 0) return null;
  const more = Math.max(links.length - LINKS, 0) + (hidden ?? 0);
  return (
    <span className="flex flex-col items-start gap-1">
      {links.slice(0, LINKS).map(link => (
        <Link
          key={link.id}
          href={link.href}
          className="font-mono text-sm underline underline-offset-4 [overflow-wrap:anywhere] hover:text-sc-fg-primary"
        >
          {link.id}
        </Link>
      ))}
      {more > 0 && <span>and {more.toLocaleString('en-US')} more</span>}
    </span>
  );
}

function Row({ entry, person }: { entry: TimelineEntry; person: TeamActivityPerson | undefined }) {
  const detailsId = useId();
  const [open, setOpen] = useState(false);
  const { event, subject } = entry;
  const tone = TONES[entry.tone];
  const name = entry.automatic ? 'Sibyl' : (person?.name ?? 'Someone');
  const kind =
    subject?.named && entry.tone === 'saved' && entry.kind && entry.kind !== 'raw_memory'
      ? `the ${getEntityLabel(entry.kind)} `
      : '';

  return (
    <li className="flex flex-col bg-sc-bg-elevated sm:flex-row">
      <span
        className={`shrink-0 px-5.5 py-1.5 text-lg font-bold font-wide sm:w-30 sm:px-4.5 sm:py-5 ${tone.fill}`}
      >
        {tone.label}
      </span>
      <div className="min-w-0 flex-1">
        <div className="flex items-start gap-4 py-4 pr-2 pl-5.5">
          <PersonAvatar
            name={name}
            seed={entry.userId ?? name}
            avatarUrl={entry.automatic ? null : person?.avatar_url}
            muted={entry.automatic}
            className="mt-0.5"
          />
          <p className="min-w-0 flex-1 pt-1 text-lg leading-snug text-sc-fg-muted [overflow-wrap:anywhere]">
            <span className="font-semibold text-sc-fg-primary">
              {name}
              {entry.agent && !entry.automatic && (
                <>
                  {"'s "}
                  <SafeText text={entry.agent} />
                </>
              )}
            </span>{' '}
            {entry.before}
            {subject && (
              <>
                {' '}
                {kind}
                {subject.href ? (
                  <Link
                    href={subject.href}
                    className="font-semibold text-sc-fg-primary underline decoration-sc-fg-subtle underline-offset-4 hover:decoration-current"
                  >
                    {subject.words}
                  </Link>
                ) : (
                  subject.words
                )}
              </>
            )}
            {entry.after && ` ${entry.after}`}
            {entry.times > 1 &&
              `, ${entry.times === 2 ? 'twice' : `${countWord(entry.times)} times`}`}
            {entry.at && (
              <>
                , <RelativeTime iso={entry.at} />
              </>
            )}
          </p>
          <button
            type="button"
            aria-expanded={open}
            aria-controls={detailsId}
            aria-label={`Details: ${name} ${entry.before} ${subject?.words ?? ''}`.trim()}
            onClick={() => setOpen(value => !value)}
            className="flex size-11 shrink-0 items-center justify-center text-sc-fg-muted transition-colors duration-100 hover:bg-sc-bg-surface hover:text-sc-fg-primary"
          >
            <NavArrowDown aria-hidden="true" className={`size-5 ${open ? 'rotate-180' : ''}`} />
          </button>
        </div>
        {open && (
          <div id={detailsId} className="px-5.5 pt-1 pb-6">
            <Facts
              rows={[
                { label: 'when', value: entry.at && formatDateTime(entry.at) },
                { label: 'who can read it', value: readersOf(entry.scope) },
                { label: 'scope key', value: event?.scope_key, mono: true },
                { label: 'recorded as', value: event?.action, mono: true },
                {
                  label: event?.policy_allowed === false ? 'refused because' : 'allowed because',
                  value: event?.policy_reason?.replace(/_/g, ' ').replace(/,\s*/g, ', '),
                },
                {
                  label: 'came through',
                  value: event?.source_surface && cameFrom(event.source_surface),
                },
                { label: 'user ID', value: entry.userId, mono: true },
                {
                  label: 'from',
                  value: entry.from.length > 0 && (
                    <IdLinks links={entry.from} hidden={event?.source_ids_truncated} />
                  ),
                },
                {
                  label: 'made',
                  value: entry.made.length > 0 && (
                    <IdLinks links={entry.made} hidden={event?.derived_ids_truncated} />
                  ),
                },
              ]}
            />
          </div>
        )}
      </div>
    </li>
  );
}

function byDay(
  entries: TimelineEntry[]
): { key: string; iso: string | null; entries: TimelineEntry[] }[] {
  const days: { key: string; iso: string | null; entries: TimelineEntry[] }[] = [];
  for (const entry of entries) {
    const key = entry.at ? activityDayKey(entry.at) : '';
    const last = days.at(-1);
    if (last?.key === key) last.entries.push(entry);
    else days.push({ key, iso: entry.at, entries: [entry] });
  }
  return days;
}

/** What happened to memory, newest first, one plain sentence each. */
export function MemoryActivityFeed({
  entries,
  people,
  emptyLabel = 'Nothing has happened here yet.',
}: {
  entries: TimelineEntry[];
  people: Map<string, TeamActivityPerson>;
  emptyLabel?: string;
}) {
  const now = useNow();
  const [shown, setShown] = useState(PAGE);

  if (entries.length === 0) {
    return <p className="bg-sc-bg-elevated px-5.5 py-8 text-lg text-sc-fg-muted">{emptyLabel}</p>;
  }

  return (
    <div className="flex flex-col gap-8">
      {byDay(entries.slice(0, shown)).map(day => (
        <section key={day.key} aria-label={day.iso ? formatActivityDay(day.iso, now) : 'Undated'}>
          <h3 className="mb-3 text-xl font-bold font-wide lowercase">
            {day.iso ? formatActivityDay(day.iso, now) : 'no date'}
          </h3>
          <ul className="flex flex-col gap-1">
            {day.entries.map(entry => (
              <Row
                key={entry.id}
                entry={entry}
                person={entry.userId ? people.get(entry.userId) : undefined}
              />
            ))}
          </ul>
        </section>
      ))}
      {entries.length > shown && (
        <button
          type="button"
          onClick={() => setShown(count => count + PAGE)}
          className="-mt-7 min-h-14 bg-sc-bg-elevated px-5.5 text-left text-lg font-semibold transition-colors duration-100 hover:bg-sc-bg-surface"
        >
          show older
        </button>
      )}
    </div>
  );
}
