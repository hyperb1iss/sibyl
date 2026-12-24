'use client';

import Link from 'next/link';
import { useMemo, useState } from 'react';
import { FileText, Upload } from '@/components/ui/icons';
import { agentName } from '@/lib/agent-name';
import type { TeamActivityPerson } from '@/lib/api/activity';
import type { MemoryScope, MemorySpace, MemorySpaceMember } from '@/lib/api/memory';
import { useMemoryAudit, useMemorySpaces, useRawCaptures } from '@/lib/hooks/memory';
import { useNow } from '@/lib/hooks/now';
import { useProjectContext } from '@/lib/project-context';
import { ActivitySkeleton } from './activity-skeleton';
import { MemoryActivityFeed } from './memory-activity-feed';
import { type MemoryScopeFilter, MemoryScopeSwitcher } from './memory-scope-switcher';
import { readersOf } from './memory-words';
import { activityHeadline, buildTimeline, foldRepeats, type TimelineEntry } from './timeline';
import { usePeople } from './use-people';

const EVENTS = 100;

const WAYS_IN = [
  {
    href: '/memory/synthesize',
    fill: 'bg-fill-violet',
    icon: FileText,
    title: 'write a document',
    text: 'From what your team knows, with its sources.',
  },
  {
    href: '/memory/imports',
    fill: 'bg-fill-amber',
    icon: Upload,
    title: 'import a mailbox or archive',
    text: 'So agents can recall it.',
  },
];

function countByScope(entries: TimelineEntry[]): Partial<Record<MemoryScopeFilter, number>> {
  const counts: Partial<Record<MemoryScopeFilter, number>> = { all: entries.length };
  for (const { scope } of entries) {
    if (scope) counts[scope] = (counts[scope] ?? 0) + 1;
  }
  return counts;
}

function memberName(member: MemorySpaceMember, people: Map<string, TeamActivityPerson>): string {
  if (member.principal_type === 'agent') return agentName(member.principal_id);
  return people.get(member.principal_id)?.name ?? `a ${member.principal_type}`;
}

/** Areas someone opened to named people and agents, and who those are. */
function SharedAreas({
  spaces,
  people,
}: {
  spaces: MemorySpace[];
  people: Map<string, TeamActivityPerson>;
}) {
  if (spaces.length === 0) return null;
  return (
    <section aria-labelledby="shared-areas-heading" className="mt-16">
      <h2 id="shared-areas-heading" className="mb-5 text-title">
        who is let in
      </h2>
      <ul className="flex flex-col gap-1">
        {spaces.map(space => (
          <li
            key={space.id}
            className="flex flex-wrap gap-x-8 gap-y-1.5 bg-sc-bg-elevated px-5.5 py-4"
          >
            <div className="min-w-0 flex-[1_1_14rem]">
              <h3 className="text-xl leading-snug font-semibold font-wide break-words">
                {space.name}
              </h3>
              <p className="text-sc-fg-muted">
                {space.state === 'disabled' ? 'switched off' : readersOf(space.memory_scope)}
              </p>
            </div>
            <ul className="flex min-w-0 flex-[2_1_18rem] flex-wrap gap-x-6 gap-y-1 text-lg">
              {space.members.length === 0 ? (
                <li className="text-sc-fg-muted">nobody added by name</li>
              ) : (
                space.members.map(member => (
                  <li key={member.id}>
                    <span className="font-semibold">{memberName(member, people)}</span>{' '}
                    <span className="text-sc-fg-muted">{member.role}</span>
                  </li>
                ))
              )}
            </ul>
          </li>
        ))}
      </ul>
    </section>
  );
}

/** What came in, who read it and what changed, across everything memory holds. */
export function MemoryHome() {
  const now = useNow();
  const [scope, setScope] = useState<MemoryScopeFilter>('all');
  const { selectedProjects, isAll, scopeReady } = useProjectContext();
  const projectIds = isAll ? undefined : selectedProjects;
  const people = usePeople(projectIds);

  const captureOptions = { enabled: scopeReady, keepPreviousResults: false };
  const notes = useRawCaptures({ project_ids: projectIds, limit: 50 }, captureOptions);
  // Asked for on their own, so a busy day does not push them off the page.
  const imports = useRawCaptures(
    { project_ids: projectIds, capture_surface: 'source_import', limit: 8 },
    captureOptions
  );
  const noticed = useRawCaptures(
    {
      project_ids: projectIds,
      capture_surface: 'reflection_candidate',
      review_state: 'pending',
      limit: 8,
    },
    captureOptions
  );
  const audit = useMemoryAudit({ limit: EVENTS });
  const spacesQuery = useMemorySpaces();

  const entries = useMemo(
    () =>
      buildTimeline({
        events: (audit.data?.events ?? []).filter(
          event => isAll || !event.project_id || selectedProjects.includes(event.project_id)
        ),
        captures: [notes.data, imports.data, noticed.data].flatMap(data => data?.captures ?? []),
      }),
    [audit.data, notes.data, imports.data, noticed.data, isAll, selectedProjects]
  );
  const inScope = (value: MemoryScope | null) => scope === 'all' || value === scope;
  const spaces = (spacesQuery.data?.spaces ?? []).filter(
    space =>
      inScope(space.memory_scope) &&
      (isAll ||
        space.memory_scope !== 'project' ||
        (space.scope_key !== null && selectedProjects.includes(space.scope_key)))
  );

  if (notes.isLoading && audit.isLoading) return <ActivitySkeleton />;

  const notesFailed = [notes, imports, noticed].some(query => query.error);

  return (
    <div>
      <h1 className="text-display">{activityHeadline(entries, now)}</h1>
      <p className="mt-4 mb-8 text-lg text-sc-fg-muted">
        What came in, who read it and what changed, in{' '}
        <span className="font-semibold text-sc-fg-primary">
          {isAll
            ? 'All Projects'
            : `${selectedProjects.length} selected project${selectedProjects.length === 1 ? '' : 's'}`}
        </span>
      </p>

      <div className="grid gap-1 sm:grid-cols-2">
        {WAYS_IN.map(way => (
          <Link
            key={way.href}
            href={way.href}
            className={`px-6 pt-5 pb-6 text-fill-ink transition-colors duration-100 hover:bg-fill-paper ${way.fill}`}
          >
            <span className="flex items-center justify-between gap-4 text-2xl leading-tight font-extrabold font-widest">
              {way.title}
              <way.icon
                width={26}
                height={26}
                strokeWidth={2}
                aria-hidden="true"
                className="shrink-0"
              />
            </span>
            <span className="mt-1.5 block max-w-[28em] font-medium">{way.text}</span>
          </Link>
        ))}
      </div>

      <section aria-labelledby="timeline-heading" className="mt-16">
        <div className="mb-6 flex flex-wrap items-end justify-between gap-x-10 gap-y-5">
          <h2 id="timeline-heading" className="text-title">
            lately
          </h2>
          <MemoryScopeSwitcher value={scope} onChange={setScope} counts={countByScope(entries)} />
        </div>
        {notesFailed && (
          <p
            role="alert"
            className="mb-1 bg-fill-yellow px-5.5 py-4 text-lg font-semibold text-fill-ink"
          >
            Some notes didn't load. Reload the page to try again.
          </p>
        )}
        {audit.error && (
          <p className="mb-1 bg-sc-bg-elevated px-5.5 py-4 text-lg text-sc-fg-muted">
            This shows what came in. Who read it is only shown to owners and admins.
          </p>
        )}
        <MemoryActivityFeed
          key={scope}
          entries={foldRepeats(entries.filter(entry => inScope(entry.scope)))}
          people={people}
        />
        <p className="mt-5 text-lg text-sc-fg-muted">
          <Link
            href="/memory/captures"
            className="underline underline-offset-4 hover:text-sc-fg-primary"
          >
            every raw note
          </Link>
        </p>
      </section>

      <SharedAreas spaces={spaces} people={people} />
    </div>
  );
}
