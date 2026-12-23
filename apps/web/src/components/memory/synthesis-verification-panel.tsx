'use client';

import type { SynthesisSourcePack, SynthesisVerification } from '@/lib/api/memory';

const STATUS_STYLES: Record<SynthesisVerification['status'], string> = {
  pending: 'bg-sc-fg-subtle/10 text-sc-fg-muted',
  gaps: 'bg-fill-yellow text-fill-ink',
  pass: 'bg-fill-green text-fill-ink',
};

function titleCase(value: string): string {
  return value
    .split(/[_\-\s]+/)
    .filter(Boolean)
    .map(part => part.charAt(0).toUpperCase() + part.slice(1))
    .join(' ');
}

export function SynthesisVerificationPanel({
  verification,
  sourcePacks = [],
}: {
  verification: SynthesisVerification;
  sourcePacks?: SynthesisSourcePack[];
}) {
  const hiddenCount = sourcePacks.reduce((total, pack) => total + pack.hidden_count, 0);
  const redactionCount = sourcePacks.reduce((total, pack) => total + pack.redaction_count, 0);
  const correctionCount = sourcePacks.reduce((total, pack) => total + pack.correction_count, 0);
  const freshnessCount = sourcePacks.reduce(
    (total, pack) => total + Object.keys(pack.freshness).length,
    0
  );
  const correctionReasons = sourcePacks.reduce<Record<string, number>>((reasons, pack) => {
    for (const [reason, count] of Object.entries(pack.correction_reasons)) {
      reasons[reason] = (reasons[reason] ?? 0) + count;
    }
    return reasons;
  }, {});
  const correctionReasonEntries = Object.entries(correctionReasons).sort(([a], [b]) =>
    a.localeCompare(b)
  );
  const hasImpact =
    hiddenCount > 0 || redactionCount > 0 || correctionCount > 0 || freshnessCount > 0;

  return (
    <section className="rounded-lg bg-sc-bg-base p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 className="text-sm font-semibold text-sc-fg-primary">Verification</h2>
        <span
          className={`inline-flex items-center rounded px-2 py-0.5 text-xs font-medium ${STATUS_STYLES[verification.status]}`}
        >
          {titleCase(verification.status)}
        </span>
      </div>

      <div className="mt-4 grid gap-3 sm:grid-cols-2">
        <div className="rounded-lg bg-sc-bg-highlight p-3">
          <p className="text-xs text-sc-fg-subtle">Sources</p>
          <p className="mt-2 text-xl font-semibold text-sc-fg-primary">
            {verification.source_count}
          </p>
        </div>
        <div className="rounded-lg bg-sc-bg-highlight p-3">
          <p className="text-xs text-sc-fg-subtle">Gaps</p>
          <p className="mt-2 text-xl font-semibold text-sc-fg-primary">{verification.gap_count}</p>
        </div>
      </div>

      {verification.gaps.length > 0 ? (
        <div className="mt-4 space-y-2">
          {verification.gaps.map(gap => (
            <article
              key={`${gap.section_id}-${gap.reason}-${gap.query}`}
              className="rounded-lg bg-sc-bg-highlight p-3"
            >
              <p className="text-sm font-medium text-sc-yellow">{gap.title}</p>
              <p className="mt-1 text-sm text-sc-fg-muted">{gap.reason}</p>
              <p className="mt-2 truncate font-mono text-xs text-sc-fg-subtle">{gap.query}</p>
            </article>
          ))}
        </div>
      ) : (
        <p className="mt-4 text-sm text-sc-fg-muted">
          No verification gaps reported for this synthesis run.
        </p>
      )}

      {hasImpact && (
        <div className="mt-4 rounded-lg bg-sc-bg-highlight p-3">
          <h3 className="text-sm font-medium text-sc-yellow">Correction Impact</h3>
          <dl className="mt-3 grid gap-2 text-xs sm:grid-cols-4">
            <div>
              <dt className="text-sc-fg-muted">Hidden</dt>
              <dd className="mt-1 font-semibold text-sc-fg-primary">{hiddenCount}</dd>
            </div>
            <div>
              <dt className="text-sc-fg-muted">Redacted</dt>
              <dd className="mt-1 font-semibold text-sc-fg-primary">{redactionCount}</dd>
            </div>
            <div>
              <dt className="text-sc-fg-muted">Corrected</dt>
              <dd className="mt-1 font-semibold text-sc-fg-primary">{correctionCount}</dd>
            </div>
            <div>
              <dt className="text-sc-fg-muted">Freshness</dt>
              <dd className="mt-1 font-semibold text-sc-fg-primary">{freshnessCount}</dd>
            </div>
          </dl>
          {correctionReasonEntries.length > 0 && (
            <div className="mt-3 flex flex-wrap gap-1.5">
              {correctionReasonEntries.slice(0, 5).map(([reason, count]) => (
                <span
                  key={reason}
                  className="rounded bg-sc-bg-base/70 px-1.5 py-0.5 text-xs text-sc-yellow"
                >
                  {reason.replace(/_/g, ' ')}
                  {count > 1 ? ` (${count})` : ''}
                </span>
              ))}
            </div>
          )}
        </div>
      )}
    </section>
  );
}
