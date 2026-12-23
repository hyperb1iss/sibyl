'use client';

import { useQuery } from '@tanstack/react-query';
import Link from 'next/link';
import { type ReactNode, useState } from 'react';
import { Details, Reference } from '@/components/net/continuity-brief';
import { continuityHref, visibleText } from '@/components/net/net-format';
import { NetEmpty, PaneErrorState } from '@/components/net/net-panes';
import { CommandLine, SafeText } from '@/components/net/net-primitives';
import { counted } from '@/components/team/team-format';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import { type ContinuityBrief, type ContinuityReason, continuityApi } from '@/lib/api/continuity';
import { ContinuityFrame, ContinuityLoading } from './continuity-frame';

type Reason = ContinuityReason & { created_by?: string; settled_by?: string | null };
type Evidence = Reason & { settled_revision: string; evidence_url: string };
interface OpenSubject {
  brief: ContinuityBrief;
  open: Reason[];
  evidence: Evidence[];
}
interface OpenReason {
  subject: OpenSubject;
  reason: Reason;
}

async function readOpen(projectId: string, source: string, signal: AbortSignal) {
  const subjects: OpenSubject[] = [];
  const seen = new Set<string>();
  let after = '';
  do {
    const page = await continuityApi.subjects(projectId, source, after, { signal });
    for (const brief of page.subjects) {
      const open = brief.reasons.filter(reason => !reason.settled_revision);
      if (!open.length) continue;
      const evidence = brief.reasons.filter((reason): reason is Evidence =>
        Boolean(reason.settled_revision && reason.evidence_url)
      );
      subjects.push({ brief, open, evidence });
    }
    after = page.next_after || '';
    if (seen.has(after)) throw new Error('Continuity returned a repeated page cursor.');
    seen.add(after);
  } while (after);
  return subjects;
}

function OpenRow({ row: { subject, reason }, source }: { row: OpenReason; source: string }) {
  const { brief, open, evidence } = subject;
  return (
    <li className="flex flex-wrap gap-x-10 gap-y-2 bg-sc-bg-elevated px-5 py-5 [overflow-wrap:anywhere] sm:px-6.5">
      <div className="min-w-0 flex-[2_1_22rem]">
        <h3 className="text-2xl leading-tight">
          <SafeText text={reason.why} />
        </h3>
        <p className="mt-1 text-lg text-sc-fg-muted">
          until <SafeText text={reason.until} />
        </p>
      </div>
      <div className="min-w-0 flex-[1_1_16rem]">
        <Link
          href={continuityHref(brief.project_id, source, brief.subject)}
          className="inline-flex min-h-11 max-w-full items-center text-lg font-semibold underline underline-offset-4"
        >
          <SafeText text={brief.subject} />
        </Link>
        {open.length > 1 && (
          <p className="text-sc-fg-muted">one of {counted(open.length, 'open reason')} on it</p>
        )}
        <Details
          rows={[
            ['reason', reason.reason_id],
            ['version', brief.revision],
            ['noted by', reason.created_by],
          ]}
        >
          {brief.sources.map(url => (
            <div key={url}>
              <Reference url={url} />
            </div>
          ))}
          {evidence.map(item => (
            <div key={item.reason_id} className="pb-2">
              <p>
                <SafeText text={item.reason_id} /> at{' '}
                <code>
                  <SafeText text={item.settled_revision} />
                </code>{' '}
                settled
                {item.settled_by && (
                  <>
                    {' '}
                    by <SafeText text={item.settled_by} />
                  </>
                )}
              </p>
              <Reference url={item.evidence_url} evidence />
            </div>
          ))}
        </Details>
      </div>
    </li>
  );
}

/** Everything unsettled in a project, gathered under whoever is waiting for it. */
export function ContinuityOpen({
  projectId,
  source,
  controls,
}: {
  projectId: string;
  source: string;
  controls: ReactNode;
}) {
  const [waiting, setWaiting] = useState('');
  const [multiple, setMultiple] = useState(false);
  const [search, setSearch] = useState('');
  const query = useQuery({
    queryKey: ['continuity', 'open', projectId, source],
    placeholderData: undefined,
    queryFn: ({ signal }) => readOpen(projectId, source, signal),
  });
  if (query.isPending) {
    return (
      <ContinuityFrame controls={controls}>
        <ContinuityLoading />
      </ContinuityFrame>
    );
  }
  if (query.isError) {
    return (
      <ContinuityFrame controls={controls}>
        <PaneErrorState what="open work" onRetry={() => void query.refetch()} />
      </ContinuityFrame>
    );
  }
  if (!query.data.length) {
    return (
      <ContinuityFrame headline="nothing left open." controls={controls}>
        <NetEmpty
          title={source ? 'nothing open came from that link.' : 'nobody is waiting here.'}
          description="When an agent is watching something for a reason, it leaves a note, so the next one knows what and why:"
        >
          <CommandLine command="sibyl net track 'acme/app#42' -r headA --source https://github.com/acme/app/pull/42" />
          <CommandLine command="sibyl net reason 'acme/app#42' review -r headA --beneficiary reviewer --why 'Retry duplicates a job' --until 'Verified the fix'" />
        </NetEmpty>
      </ContinuityFrame>
    );
  }

  const names = new Set<string>();
  const groups = new Map<string, OpenReason[]>();
  const needle = search.trim().toLowerCase();
  let total = 0;
  let count = 0;
  for (const subject of query.data) {
    const { brief, open } = subject;
    for (const reason of open) {
      const who = reason.beneficiary;
      names.add(who);
      total++;
      if ((waiting && waiting !== who) || (multiple && open.length < 2)) continue;
      const fields = [
        brief.subject,
        brief.revision,
        who,
        reason.reason_id,
        reason.why,
        reason.until,
      ];
      if (needle && !fields.some(field => field.toLowerCase().includes(needle))) continue;
      const group = groups.get(who) ?? [];
      group.push({ subject, reason });
      groups.set(who, group);
      count++;
    }
  }

  return (
    <ContinuityFrame headline={`${counted(total, 'thing')} still open.`} controls={controls}>
      <section aria-label="Still open">
        <div className="mb-8 flex flex-wrap items-center gap-x-6 gap-y-1">
          <div className="grid min-w-0 flex-[1_1_30rem] gap-1 sm:grid-cols-2">
            <Input
              type="search"
              aria-label="Search open work"
              placeholder="filter these"
              value={search}
              onChange={event => setSearch(event.target.value)}
            />
            <select
              aria-label="Who is waiting"
              // The clear border keeps the browser's own arrow off the edge.
              className="min-h-11 min-w-0 truncate border-r-12 border-transparent bg-sc-bg-highlight pl-3 font-medium"
              value={waiting}
              onChange={event => setWaiting(event.target.value)}
            >
              <option value="">for anyone</option>
              {[...names].sort().map(name => (
                <option key={name} value={name}>
                  for {visibleText(name)}
                </option>
              ))}
            </select>
          </div>
          <div className="flex min-h-11 items-center">
            <Checkbox
              label="open for more than one reason"
              checked={multiple}
              onCheckedChange={checked => setMultiple(checked === true)}
            />
          </div>
        </div>
        <output className="sr-only">{counted(count, 'thing')} shown</output>
        {!count && (
          <NetEmpty title="nothing matches." description="Try other words, or someone else.">
            <Button
              variant="secondary"
              className="self-start"
              onClick={() => {
                setSearch('');
                setWaiting('');
                setMultiple(false);
              }}
            >
              show all of it
            </Button>
          </NetEmpty>
        )}
        <div className="flex flex-col gap-8">
          {[...groups.keys()].sort().map(name => {
            const rows = groups.get(name) ?? [];
            return (
              <section key={name} aria-label={`For ${visibleText(name)}`}>
                <h2 className="mb-1 flex items-baseline gap-3.5 bg-fill-yellow px-5 py-4 text-2xl text-fill-ink [overflow-wrap:anywhere] sm:px-6.5">
                  <span className="text-5xl leading-none font-extrabold font-widest">
                    {rows.length}
                  </span>
                  <span className="min-w-0">
                    for <SafeText text={name} />
                  </span>
                </h2>
                <ul className="flex flex-col gap-1">
                  {rows.map(row => (
                    <OpenRow
                      key={JSON.stringify([row.subject.brief.subject, row.reason.reason_id])}
                      row={row}
                      source={source}
                    />
                  ))}
                </ul>
              </section>
            );
          })}
        </div>
      </section>
    </ContinuityFrame>
  );
}
