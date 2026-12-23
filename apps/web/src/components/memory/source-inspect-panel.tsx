'use client';

import Link from 'next/link';
import { useMemo } from 'react';
import { MemoryPageSkeleton } from '@/components/entities/memory-page-skeleton';
import { MetadataFields } from '@/components/entities/metadata-fields';
import { useSetBreadcrumb } from '@/components/layout/breadcrumb';
import { RelativeTime } from '@/components/net/net-primitives';
import { ErrorState } from '@/components/ui/empty-state';
import type { MemorySourceInspectResponse } from '@/lib/api/memory';
import { getEntityFill } from '@/lib/constants/entities';
import { formatDateTime } from '@/lib/constants/formatting';
import { useMemorySourceInspect } from '@/lib/hooks/memory';
import { wasCorrected } from './correction-actions';
import { ARTICLE_INSET, Disclosure, Facts } from './disclosure';
import { MemoryActivityFeed } from './memory-activity-feed';
import {
  cameFrom,
  captureKind,
  captureLabel,
  captureTitle,
  readersOf,
  textAfterTitle,
  utcTime,
} from './memory-words';
import { noteFindings, noteStanding } from './note-standing';
import { SourceCorrectionDialog } from './source-correction-dialog';
import { buildTimeline, captureHref, foldRepeats, noteHistory } from './timeline';
import { usePeople, useProjectNames } from './use-people';

const ACTION =
  'inline-flex min-h-12 items-center bg-fill-ink px-5.5 font-semibold text-fill-paper transition-colors duration-100 hover:bg-fill-slate';

const LINK = 'underline underline-offset-4 hover:text-sc-fg-primary';

function readable(value: unknown): string {
  return typeof value === 'string' ? value.replace(/_/g, ' ') : String(value);
}

function PlumbingDetails({ source }: { source: MemorySourceInspectResponse }) {
  const allowed = source.available_actions
    .filter(action => action.available)
    .map(action => readable(action.action));
  return (
    <Disclosure label="details" inset={ARTICLE_INSET}>
      <Facts
        rows={[
          { label: 'ID', value: source.id, mono: true },
          { label: 'source ID', value: source.source_id, mono: true },
          { label: 'scope', value: source.memory_scope, mono: true },
          { label: 'scope key', value: source.scope_key, mono: true },
          { label: 'project ID', value: source.project_id, mono: true },
          { label: 'saved by', value: source.principal_id, mono: true },
          { label: 'agent', value: source.agent_id, mono: true },
          {
            label: 'saved',
            value: source.created_at && formatDateTime(utcTime(source.created_at)),
          },
          { label: 'review', value: readable(source.review_state) },
          {
            label: source.policy_allowed ? 'you can read it because' : 'you cannot read it because',
            value: readable(source.policy_reason),
          },
          { label: 'you can', value: allowed.join(', ') },
          {
            label: 'length',
            value: `${source.raw_content_length.toLocaleString('en-US')} characters`,
          },
          {
            label: 'made by',
            value: Object.entries(source.transform_versions)
              .map(([key, value]) => `${readable(key)} ${readable(value)}`)
              .join(', '),
          },
          { label: 'tags', value: source.tags.join(', ') },
        ]}
      />
      {Object.keys(source.metadata).length > 0 && (
        <div className="mt-8">
          <h3 className="mb-3 text-xl font-bold font-wide">metadata</h3>
          <MetadataFields metadata={source.metadata} />
        </div>
      )}
    </Disclosure>
  );
}

/** Uses that make a memory. The rest of a note's record is of being read next to other things. */
const MAKES_A_MEMORY = /\.(promote|share\.apply|task_learning\.\w+)$/;

function memoriesMadeFrom(source: MemorySourceInspectResponse): string[] {
  const made = source.derived_records
    .filter(record => MAKES_A_MEMORY.test(record.source_action))
    .map(record => record.id);
  const became = source.promotion_state.promoted_id;
  if (typeof became === 'string' && became) made.unshift(became);
  return [...new Set(made)].filter(id => id !== source.id && id !== source.source_id);
}

function CameOfIt({ source }: { source: MemorySourceInspectResponse }) {
  const findings = noteFindings(source);
  const memories = memoriesMadeFrom(source);
  if (findings.length === 0 && memories.length === 0) return null;
  return (
    <section aria-labelledby="came-of-it-heading">
      <h2 id="came-of-it-heading" className="mb-5 text-title">
        what came of it
      </h2>
      <ul className="flex flex-col gap-1">
        {memories.map(id => (
          <li key={id}>
            <Link
              href={`/entities/${encodeURIComponent(id)}`}
              className="flex min-h-14 flex-wrap items-baseline gap-x-5 bg-sc-bg-elevated px-5.5 py-4 text-lg transition-colors duration-100 -outline-offset-3 hover:bg-sc-bg-surface"
            >
              <span className="font-semibold">
                {memories.length === 1 ? 'the memory it became' : 'a memory it became'}
              </span>
              <span className="min-w-0 font-mono text-sm break-all text-sc-fg-muted">{id}</span>
            </Link>
          </li>
        ))}
        {findings.map(finding => (
          <li key={finding.id} className="bg-sc-bg-elevated px-5.5 py-4 text-lg">
            <p className="font-semibold">{finding.text}</p>
            {finding.reason && (
              <p className="text-sc-fg-muted [overflow-wrap:anywhere]">{finding.reason}</p>
            )}
            {finding.relatedIds.map((id, index) => (
              <Link
                key={id}
                href={`/memory/sources/${encodeURIComponent(id)}`}
                className={`mr-6 inline-flex min-h-11 items-center text-sc-fg-muted ${LINK}`}
              >
                {finding.relatedIds.length === 1 ? 'open the other note' : `open note ${index + 1}`}
              </Link>
            ))}
          </li>
        ))}
      </ul>
    </section>
  );
}

/** One raw note in full: its words, who can read it, what came of it and every use since. */
export function SourceInspectPanel({
  sourceId,
  initialData,
}: {
  sourceId: string;
  initialData?: MemorySourceInspectResponse;
}) {
  const {
    data: source,
    isLoading,
    error,
    refetch,
  } = useMemorySourceInspect(sourceId, {
    initialData,
  });
  const people = usePeople();
  const projectNames = useProjectNames();
  const history = useMemo(
    () =>
      source
        ? foldRepeats(buildTimeline({ events: noteHistory(source), captures: [], here: source.id }))
        : [],
    [source]
  );
  const title = source && captureTitle(source);

  useSetBreadcrumb([
    { label: 'Home', href: '/' },
    { label: 'Memory', href: '/memory' },
    {
      label: 'Captures',
      href: source ? captureHref(source.id) : '/memory/captures',
    },
    { label: title || 'A note', isName: Boolean(title) },
  ]);

  if (isLoading) {
    return (
      <div>
        <h1 className="sr-only">Loading a note</h1>
        <MemoryPageSkeleton />
      </div>
    );
  }

  if (error || !source) {
    return (
      <ErrorState
        title="this note didn't open"
        message="It may be gone, or you may not be allowed to read it."
        action={
          <Link href="/memory/captures" className={LINK}>
            every note
          </Link>
        }
      />
    );
  }

  const hidden = source.content_redacted || !source.raw_content;
  const text = hidden ? null : textAfterTitle(source.title, source.raw_content ?? '');
  const standing = noteStanding(source);
  const projectName = projectNames.get(source.project_id ?? '');
  const authorName = people.get(source.principal_id)?.name;

  return (
    <div className="flex flex-col gap-16">
      <article className="flex flex-col gap-1">
        {standing && (
          <p
            role="status"
            className={`bg-fill-yellow py-4 text-lg font-semibold text-fill-ink ${ARTICLE_INSET}`}
          >
            {standing}
          </p>
        )}
        <div
          className={`flex flex-col gap-7 pt-8 pb-9 ${ARTICLE_INSET} ${hidden ? 'bg-fill-slate text-fill-paper' : getEntityFill(captureKind(source))}`}
        >
          <p className="text-lg font-semibold">
            {captureLabel(source)}, as it was saved
            {projectName && ` in ${projectName}`}
          </p>
          <h1 className="max-w-[20em] text-[clamp(1.75rem,4vw,3.5rem)] leading-[1.02] font-extrabold font-wide break-words">
            {title || source.source_id}
          </h1>
          <dl className="flex flex-wrap gap-x-14 gap-y-5">
            <div>
              <dt className="font-bold">saved by</dt>
              <dd>
                {authorName ?? 'someone'}
                {source.created_at && (
                  <>
                    , <RelativeTime iso={utcTime(source.created_at)} />
                  </>
                )}
              </dd>
            </div>
            {source.capture_surface && (
              <div>
                <dt className="font-bold">came from</dt>
                <dd>{cameFrom(source.capture_surface)}</dd>
              </div>
            )}
            <div>
              <dt className="font-bold">who can read it</dt>
              <dd>{readersOf(source.memory_scope)}</dd>
            </div>
          </dl>
          <div>
            <SourceCorrectionDialog
              sourceId={source.id}
              corrected={
                wasCorrected(source.lifecycle.state, source.lifecycle.flags) ||
                wasCorrected(source.metadata.lifecycle_state, source.metadata.lifecycle_flags)
              }
              copied={Boolean(source.metadata.projected_capture_id)}
              label={title || source.source_id}
              onApplied={() => void refetch()}
              className={ACTION}
            />
          </div>
        </div>
        {text && (
          <p
            className={`bg-sc-bg-elevated py-8 text-lg whitespace-pre-wrap [overflow-wrap:anywhere] ${ARTICLE_INSET}`}
          >
            {text}
          </p>
        )}
        <PlumbingDetails source={source} />
      </article>

      <CameOfIt source={source} />

      <section aria-labelledby="history-heading">
        <h2 id="history-heading" className="mb-6 text-title">
          its history
        </h2>
        <MemoryActivityFeed
          entries={history}
          people={people}
          emptyLabel="Nobody has read or changed it since it was saved."
        />
      </section>
    </div>
  );
}
