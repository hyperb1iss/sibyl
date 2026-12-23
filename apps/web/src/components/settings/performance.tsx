'use client';

import { PerformanceTrendChart } from '@/components/metrics/charts';
import {
  SettingsEmpty,
  SettingsRowsSkeleton,
  SettingsSection,
} from '@/components/settings/primitives';
import type { TelemetryDurationSummary } from '@/lib/api';
import { useTelemetrySummary } from '@/lib/hooks';

const PARTS = [
  { key: 'api', label: 'server' },
  { key: 'surreal', label: 'database' },
  { key: 'memory', label: 'memory' },
  { key: 'llm', label: 'models' },
] as const;

// The server counts every refused request as a failure, a wrong password included, so a few are normal.
const WORRYING_RATE = 0.05;

/** "42 ms", "1.8 s". */
function formatLatency(ms: number): string {
  if (ms >= 1000) return `${(ms / 1000).toFixed(1)} s`;
  return ms > 0 && ms < 1 ? 'under 1 ms' : `${Math.round(ms)} ms`;
}

function Meter({ label, summary }: { label: string; summary?: TelemetryDurationSummary }) {
  const used = summary !== undefined && summary.count > 0;
  return (
    <div className="flex flex-col-reverse justify-end bg-sc-bg-elevated px-5.5 pt-4 pb-5">
      <dt className="text-lg font-semibold font-wide">
        {label}
        {used && summary.errors > 0 && (
          <span
            className={`block text-base font-normal font-stretch-normal ${
              summary.error_rate >= WORRYING_RATE ? 'text-sc-red' : 'text-sc-fg-muted'
            }`}
          >
            {summary.errors.toLocaleString('en-US')} failed
          </span>
        )}
      </dt>
      <dd
        className={`text-4xl leading-tight font-extrabold font-widest ${used ? '' : 'text-sc-fg-muted'}`}
      >
        {used ? formatLatency(summary.p95_ms) : 'idle'}
      </dd>
    </div>
  );
}

/** How long the server and what it leans on have been taking lately. */
export function Performance() {
  const { data, isLoading } = useTelemetrySummary({ window_seconds: 900, rollup_limit: 120 });
  return (
    <SettingsSection
      title="how fast it is"
      lead="Nearly everything in the last 15 minutes took this long or less."
    >
      {isLoading ? (
        <SettingsRowsSkeleton rows={2} />
      ) : !data ? (
        <SettingsEmpty>No timings to show right now.</SettingsEmpty>
      ) : (
        <>
          <dl className="grid grid-cols-2 gap-1 lg:grid-cols-4">
            {PARTS.map(part => (
              <Meter key={part.key} label={part.label} summary={data.summaries[part.key]} />
            ))}
          </dl>
          <PerformanceTrendChart data={data.trends} />
        </>
      )}
    </SettingsSection>
  );
}
