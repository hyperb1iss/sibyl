import Link from 'next/link';
import type { ReactNode } from 'react';
import { Check, Eye } from '@/components/ui/icons';
import { HexIcon } from '@/components/ui/kind-hex';
import type { ContinuityBrief, ContinuityReason } from '@/lib/api/continuity';
import { visibleText } from './net-format';
import { SafeText } from './net-primitives';

export function isContinuityUrl(value: string) {
  if (!URL.canParse(value) || /\s/.test(value)) return false;
  const { protocol, hostname, username, password } = new URL(value);
  const local = protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(hostname);
  return !username && !password && (protocol === 'https:' || local);
}

export function Reference({ url, evidence = false }: { url: string; evidence?: boolean }) {
  if (!isContinuityUrl(url)) {
    return <span className="text-sc-fg-muted">{evidence ? 'proof' : 'link'} unavailable</span>;
  }

  const { host, pathname, search, hash } = new URL(url);
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      title={visibleText(url)}
      className="inline-flex min-h-11 max-w-full items-center underline underline-offset-4 [overflow-wrap:anywhere]"
    >
      {evidence ? 'see the proof' : <SafeText text={host + pathname + search + hash} />}
    </a>
  );
}

/** What only somebody checking the record needs: names, versions, and anything passed in. */
export function Details({
  rows,
  children,
}: {
  rows: [label: string, value: string | null | undefined][];
  children?: ReactNode;
}) {
  return (
    <details className="text-sc-fg-muted">
      <summary className="inline-flex min-h-11 cursor-pointer items-center underline underline-offset-4">
        details
      </summary>
      {children}
      <dl className="grid grid-cols-[max-content_minmax(0,1fr)] gap-x-5 gap-y-1 pb-2 [overflow-wrap:anywhere]">
        {rows
          .filter((row): row is [string, string] => Boolean(row[1]))
          .map(([label, value]) => (
            <div key={label} className="contents">
              <dt className="font-semibold">{label}</dt>
              <dd className="font-mono">
                <SafeText text={value} />
              </dd>
            </div>
          ))}
      </dl>
    </details>
  );
}

function Reason({
  reason,
  revision,
  heading: Heading,
}: {
  reason: ContinuityReason;
  revision: string;
  heading: 'h2' | 'h3';
}) {
  const settled = reason.settled_revision;
  return (
    <li className="flex gap-4.5 bg-sc-bg-elevated px-4.5 py-4 [overflow-wrap:anywhere]">
      <HexIcon
        icon={settled ? Check : Eye}
        fill={`text-fill-ink ${settled ? 'bg-fill-green' : 'bg-fill-yellow'}`}
        label={settled ? 'settled' : 'open'}
        className="self-start!"
      />
      <div className="flex min-w-0 flex-1 flex-wrap items-start gap-x-8 gap-y-2">
        <div className="min-w-0 flex-[3_1_20rem]">
          <Heading className="text-lg leading-snug font-semibold font-wide whitespace-pre-wrap">
            <SafeText text={reason.why} />
          </Heading>
          <p className="whitespace-pre-wrap text-sc-fg-muted">
            until <SafeText text={reason.until} />
          </p>
        </div>
        <div className="min-w-0 flex-[1_1_12rem]">
          <p className="font-semibold">
            for <SafeText text={reason.beneficiary} />
          </p>
          {/* Proof only counts for the version it was given for. */}
          {settled && settled !== revision && (
            <p className="text-sc-fg-muted">settled on an earlier version, so check it again</p>
          )}
          {reason.evidence_url && <Reference url={reason.evidence_url} evidence />}
          <Details
            rows={[
              ['reason', reason.reason_id],
              ['settled at', settled],
            ]}
          />
        </div>
      </div>
    </li>
  );
}

/** One thing being watched: where it lives, what is still open on it, then what is settled. Without `href` the page already names it. */
export function SubjectBrief({ brief, href }: { brief: ContinuityBrief; href?: string }) {
  const open = brief.reasons.filter(reason => !reason.settled_revision);
  const settled = brief.reasons.filter(reason => reason.settled_revision);
  return (
    <article aria-label={visibleText(brief.subject)} className="flex min-w-0 flex-col gap-1">
      <header className="bg-sc-bg-elevated px-5 py-5 [overflow-wrap:anywhere] sm:px-6.5">
        {href && (
          <h2 className="text-title">
            <Link href={href} className="hover:underline hover:underline-offset-4">
              <SafeText text={brief.subject} />
            </Link>
          </h2>
        )}
        <div className="flex flex-wrap gap-x-7">
          {brief.sources.length > 0 && (
            <ul aria-label="Where it lives" className="contents">
              {brief.sources.map(url => (
                <li key={url} className="min-w-0">
                  <Reference url={url} />
                </li>
              ))}
            </ul>
          )}
          <Details rows={[['version', brief.revision]]} />
        </div>
      </header>
      {brief.reasons.length > 0 ? (
        <ul aria-label="Reasons" className="flex flex-col gap-1">
          {[...open, ...settled].map(reason => (
            <Reason
              key={reason.reason_id}
              reason={reason}
              revision={brief.revision}
              heading={href ? 'h3' : 'h2'}
            />
          ))}
        </ul>
      ) : (
        <p className="bg-sc-bg-elevated px-5 py-5 text-lg text-sc-fg-muted sm:px-6.5">
          Nobody has said why they're watching this yet.
        </p>
      )}
    </article>
  );
}
