import Link from 'next/link';
import {
  CheckCircle,
  Circle,
  ExternalLink,
  GitBranch,
  Link as LinkIcon,
} from '@/components/ui/icons';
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
    return <span className="text-sc-fg-muted">{evidence ? 'Evidence' : 'Source'} unavailable</span>;
  }

  const { host, pathname, search, hash } = new URL(url);
  return (
    <a
      href={url}
      target="_blank"
      rel="noopener noreferrer"
      title={visibleText(url)}
      className="inline-flex min-h-11 max-w-full items-center gap-1.5 rounded text-sm font-medium text-sc-cyan hover:underline focus-visible:ring-2 focus-visible:ring-sc-cyan sm:min-h-7"
    >
      <span className="min-w-0">
        {evidence ? 'View evidence' : <SafeText text={host + pathname + search + hash} />}
      </span>
      <ExternalLink className="size-3.5 shrink-0" aria-hidden="true" />
    </a>
  );
}

function Reason({ reason }: { reason: ContinuityReason }) {
  const settled = reason.settled_revision;
  const Icon = settled ? CheckCircle : Circle;
  return (
    <li className="flex gap-3 py-4 first:pt-0 last:pb-0">
      <Icon
        className={`mt-0.5 size-5 shrink-0 ${settled ? 'text-sc-green' : 'text-sc-yellow'}`}
        aria-hidden="true"
      />
      <div className="min-w-0 flex-1">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <h3 className="font-mono text-sm font-semibold text-sc-fg-primary">
            <SafeText text={reason.reason_id} />
          </h3>
          {settled ? (
            <span className="text-xs font-medium text-sc-green">
              Settled at{' '}
              <code>
                <SafeText text={settled} />
              </code>
            </span>
          ) : (
            <span className="text-xs font-medium text-sc-yellow">Open</span>
          )}
          <span className="text-xs text-sc-fg-muted sm:ml-auto">
            For <SafeText text={reason.beneficiary} />
          </span>
        </div>
        <p className="mt-2 text-sm whitespace-pre-wrap text-sc-fg-primary">
          <SafeText text={reason.why} />
        </p>
        <p className="mt-1 text-sm whitespace-pre-wrap text-sc-fg-secondary">
          <span className="text-sc-fg-muted">Until </span>
          <SafeText text={reason.until} />
        </p>
        {reason.evidence_url && (
          <div className="mt-1">
            <Reference url={reason.evidence_url} evidence />
          </div>
        )}
      </div>
    </li>
  );
}

export function SubjectBrief({ brief, href }: { brief: ContinuityBrief; href?: string }) {
  const open = brief.reasons.filter(reason => !reason.settled_revision);
  const settled = brief.reasons.filter(reason => reason.settled_revision);
  return (
    <article
      aria-label={visibleText(brief.subject)}
      className="grid min-w-0 rounded-xl border border-sc-fg-subtle/20 bg-sc-bg-elevated [overflow-wrap:anywhere] lg:grid-cols-[minmax(16rem,32%)_minmax(0,1fr)]"
    >
      <header className="min-w-0 border-b border-sc-fg-subtle/15 p-4 sm:p-5 lg:border-r lg:border-b-0">
        <h2 className="font-mono text-base font-semibold text-sc-fg-primary">
          {href ? (
            <Link
              href={href}
              className="-my-2 inline-flex min-h-11 max-w-full items-center gap-2 rounded hover:text-sc-cyan hover:underline focus-visible:ring-2 focus-visible:ring-sc-cyan sm:my-0 sm:min-h-6"
            >
              <SafeText text={brief.subject} />
              <LinkIcon className="size-4 shrink-0 text-sc-cyan" aria-hidden="true" />
            </Link>
          ) : (
            <SafeText text={brief.subject} />
          )}
        </h2>
        <p className="mt-1.5 text-sm text-sc-fg-muted">
          <GitBranch aria-hidden="true" className="mr-1.5 inline size-4" />
          Current revision{' '}
          <code className="text-sc-fg-primary">
            <SafeText text={brief.revision} />
          </code>
        </p>
        <h3 className="mt-4 text-xs font-medium text-sc-fg-muted">Sources</h3>
        {brief.sources.map(url => (
          <div key={url}>
            <Reference url={url} />
          </div>
        ))}
      </header>
      {brief.reasons.length > 0 ? (
        <ul aria-label="Reasons" className="min-w-0 divide-y divide-sc-fg-subtle/15 p-4 sm:p-5">
          {[...open, ...settled].map(reason => (
            <Reason key={reason.reason_id} reason={reason} />
          ))}
        </ul>
      ) : (
        <p className="p-5 text-sm text-sc-fg-muted">No reasons recorded yet.</p>
      )}
    </article>
  );
}
