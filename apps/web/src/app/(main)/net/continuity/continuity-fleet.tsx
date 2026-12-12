'use client';

import { useQuery } from '@tanstack/react-query';
import Link from 'next/link';
import { useState } from 'react';
import { Reference } from '@/components/net/continuity-brief';
import { continuityHref, plural, visibleText } from '@/components/net/net-format';
import { NetEmpty, PaneErrorState } from '@/components/net/net-panes';
import { SafeText } from '@/components/net/net-primitives';
import { Button } from '@/components/ui/button';
import { Search } from '@/components/ui/icons';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/spinner';
import { type ContinuityBrief, type ContinuityReason, continuityApi } from '@/lib/api/continuity';

type Reason = ContinuityReason & { created_by?: string; settled_by?: string | null };
type Evidence = Reason & { settled_revision: string; evidence_url: string };
type FleetSubject = {
  brief: ContinuityBrief;
  open: Reason[];
  evidence: Evidence[];
};
type Obligation = { subject: FleetSubject; reason: Reason; showReferences: boolean };

export function fleetHref(projectId: string, source = '', subject = '') {
  return `${continuityHref(projectId, source, subject)}&view=fleet`;
}

async function readFleet(projectId: string, source: string, signal: AbortSignal) {
  const subjects: FleetSubject[] = [];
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

function FleetRow({ row, source }: { row: Obligation; source: string }) {
  const { subject, reason, showReferences } = row;
  const { brief, open } = subject;
  return (
    <li className="grid min-w-0 gap-x-4 py-3 text-sm [overflow-wrap:anywhere] lg:grid-cols-[1fr_2fr_1fr]">
      <div className="min-w-0">
        <Link
          href={fleetHref(brief.project_id, source, brief.subject)}
          className="inline-flex min-h-11 max-w-full items-center rounded font-mono font-medium text-sc-cyan hover:underline focus-visible:ring-2 focus-visible:ring-sc-cyan sm:min-h-6"
        >
          <SafeText text={brief.subject} />
        </Link>
        <p className="mb-1 text-xs text-sc-fg-secondary">
          <code>
            <SafeText text={brief.revision} />
          </code>
          {open.length > 1 && <span className="ml-2 text-sc-yellow">{open.length} open</span>}
        </p>
      </div>
      <div className="min-w-0">
        <p className="text-sc-fg-primary">
          <strong className="mr-2 font-mono">
            <SafeText text={reason.reason_id} />
          </strong>
          <SafeText text={reason.why} />
        </p>
        <p className="mt-1 text-sc-fg-secondary">
          Until <SafeText text={reason.until} />
        </p>
        {reason.created_by && (
          <p className="my-1 text-xs text-sc-fg-secondary">
            Recorded by <SafeText text={reason.created_by} />
          </p>
        )}
      </div>
      {showReferences && <SubjectReferences {...subject} />}
    </li>
  );
}

function SubjectReferences({ brief, evidence }: FleetSubject) {
  return (
    <details className="min-w-0 text-sc-fg-secondary">
      <summary className="min-h-11 cursor-pointer rounded py-3 text-sc-cyan hover:underline focus-visible:ring-2 focus-visible:ring-sc-cyan sm:min-h-6 sm:py-0.5">
        Sources{evidence.length > 0 && ' and evidence'}
      </summary>
      {brief.sources.map(url => (
        <div key={url}>
          <Reference url={url} />
        </div>
      ))}
      {evidence.map(item => (
        <div key={item.reason_id} className="mt-2 text-xs">
          <p>
            <SafeText text={item.reason_id} /> at <SafeText text={item.settled_revision} />
            {item.settled_by && (
              <>
                {' '}
                settled by <SafeText text={item.settled_by} />
              </>
            )}
          </p>
          <Reference url={item.evidence_url} evidence />
        </div>
      ))}
    </details>
  );
}

export function ContinuityFleet({ projectId, source }: { projectId: string; source: string }) {
  const [beneficiary, setBeneficiary] = useState('');
  const [multiple, setMultiple] = useState(false);
  const [search, setSearch] = useState('');
  const query = useQuery({
    queryKey: ['continuity', 'fleet', projectId, source],
    placeholderData: undefined,
    queryFn: ({ signal }) => readFleet(projectId, source, signal),
  });
  if (query.isPending) {
    return (
      <output aria-label="Loading fleet" aria-busy="true" className="block">
        <Skeleton className="h-48 w-full rounded-lg" />
      </output>
    );
  }
  if (query.isError) {
    return <PaneErrorState what="the fleet" onRetry={() => void query.refetch()} />;
  }
  if (!query.data.length) {
    return <NetEmpty title="No open reasons" description="No open work in this selection." />;
  }

  const names = new Set<string>();
  const groups = new Map<string, Obligation[]>();
  let subjects = 0;
  let multi = 0;
  const needle = search.trim().toLowerCase();
  let count = 0;
  for (const subject of query.data) {
    const { brief, open } = subject;
    let matched = false;
    for (const reason of open) {
      const who = reason.beneficiary;
      names.add(who);
      if ((beneficiary && beneficiary !== who) || (multiple && open.length < 2)) continue;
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
      group.push({ subject, reason, showReferences: !matched });
      groups.set(who, group);
      matched = true;
      count++;
    }
    if (matched) {
      subjects++;
      if (open.length > 1) multi++;
    }
  }

  return (
    <section aria-label="Fleet" className="space-y-4">
      <div className="grid items-center gap-3 sm:grid-cols-[1fr_1fr_auto]">
        <Input
          type="search"
          aria-label="Search open work"
          placeholder="Search subjects or reasons"
          icon={<Search className="size-4" aria-hidden="true" />}
          value={search}
          onChange={event => setSearch(event.target.value)}
          className="h-11 text-sm sm:h-10"
        />
        <select
          aria-label="Beneficiary"
          className="h-11 min-w-0 truncate rounded-lg border border-sc-fg-subtle/30 bg-sc-bg-elevated px-3 text-sm text-sc-fg-primary focus-visible:ring-2 focus-visible:ring-sc-cyan sm:h-10"
          value={beneficiary}
          onChange={event => setBeneficiary(event.target.value)}
        >
          <option value="">All beneficiaries</option>
          {[...names].sort().map(name => (
            <option key={name} value={name}>
              {visibleText(name)}
            </option>
          ))}
        </select>
        <label className="flex min-h-11 cursor-pointer items-center gap-2 text-sm text-sc-fg-primary">
          <input
            type="checkbox"
            checked={multiple}
            onChange={event => setMultiple(event.target.checked)}
            className="size-4 accent-sc-cyan"
          />
          Multiple open reasons
        </label>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-sc-fg-secondary">
        <output className="flex flex-wrap gap-x-4 tabular-nums">
          <span className="text-sc-yellow">{count} open</span>
          <span>{plural(subjects, 'subject')}</span>
          <span>{multi} with multiple open</span>
        </output>
        <span>Worker assignments unknown</span>
      </div>
      {!count && (
        <NetEmpty
          title="No matching obligations"
          description="Try a different search or beneficiary."
        >
          <Button
            variant="secondary"
            onClick={() => {
              setSearch('');
              setBeneficiary('');
              setMultiple(false);
            }}
          >
            Reset filters
          </Button>
        </NetEmpty>
      )}
      {[...groups.keys()].sort().map(name => {
        const rows = groups.get(name) ?? [];
        return (
          <section key={name} aria-label={`For ${visibleText(name)}`}>
            <h2 className="flex items-baseline gap-3 border-b border-sc-fg-subtle/30 py-2 text-base font-semibold text-sc-fg-primary">
              <span className="min-w-0 [overflow-wrap:anywhere]">
                For <SafeText text={name} />
              </span>
              <span className="shrink-0 text-sm font-normal text-sc-yellow">
                {rows.length} open
              </span>
            </h2>
            <ul className="divide-y divide-sc-fg-subtle/15">
              {rows.map(row => (
                <FleetRow
                  key={JSON.stringify([row.subject.brief.subject, row.reason.reason_id])}
                  row={row}
                  source={source}
                />
              ))}
            </ul>
          </section>
        );
      })}
    </section>
  );
}
