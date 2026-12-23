'use client';

import type { ReactNode } from 'react';
import { kindCounts } from '@/components/settings/kind-counts';
import { Performance } from '@/components/settings/performance';
import { SettingsPageSkeleton, SettingsSection } from '@/components/settings/primitives';
import { Upkeep } from '@/components/settings/upkeep';
import { Button } from '@/components/ui/button';
import type { HealthResponse } from '@/lib/api';
import { getEntityFill } from '@/lib/constants/entities';
import { useHealth, useStats } from '@/lib/hooks';

function uptime(seconds: number): string {
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const parts = [days && `${days}d`, hours && `${hours}h`, minutes && `${minutes}m`];
  return parts.filter(Boolean).join(' ') || 'less than a minute';
}

function headline(health: HealthResponse): string {
  if (!health.graph_connected) return "Sibyl can't reach its memory.";
  if (health.status === 'healthy' && health.errors.length === 0) return "everything's working.";
  return health.status === 'unknown' ? 'still checking.' : "something's wrong.";
}

const FILLS = { good: 'bg-fill-green', unsure: 'bg-fill-yellow', bad: 'bg-fill-red' };

/** The whole answer as one block of color. */
function Verdict({
  tone,
  title,
  children,
}: {
  tone: keyof typeof FILLS;
  title: string;
  children?: ReactNode;
}) {
  return (
    <header className={`px-7 py-8 text-fill-ink sm:px-9 sm:py-10 ${FILLS[tone]}`}>
      <h1 className="text-display">{title}</h1>
      {children && <div className="mt-5 text-xl font-medium wrap-anywhere">{children}</div>}
    </header>
  );
}

export default function SystemPage() {
  const { data: health, isLoading, error, refetch } = useHealth();
  const { data: stats } = useStats();

  if (isLoading) return <SettingsPageSkeleton rows={4} />;

  if (error || !health) {
    return (
      <Verdict tone="bad" title="no answer from the server.">
        <Button variant="secondary" onClick={() => refetch()}>
          try again
        </Button>
      </Verdict>
    );
  }

  const title = headline(health);
  const good = health.status === 'healthy' && health.graph_connected && health.errors.length === 0;
  const kinds = kindCounts(stats?.entity_counts ?? {});

  return (
    <>
      <Verdict tone={good ? 'good' : health.status === 'unknown' ? 'unsure' : 'bad'} title={title}>
        {health.errors.length > 0 ? (
          <ul className="flex flex-col gap-2">
            {health.errors.map(message => (
              <li key={message}>{message}</li>
            ))}
          </ul>
        ) : (
          `Up for ${uptime(health.uptime_seconds)}.`
        )}
      </Verdict>

      <div className="mt-14">
        <Performance />
        {kinds.length > 0 && (
          <SettingsSection title="what it remembers">
            <ul className="grid grid-cols-[repeat(auto-fill,minmax(8.5rem,1fr))] gap-1">
              {kinds.map(kind => (
                <li key={kind.label} className={`px-4 pt-3 pb-3.5 ${getEntityFill(kind.type)}`}>
                  <span className="block text-4xl leading-tight font-extrabold font-widest">
                    {kind.count.toLocaleString('en-US')}
                  </span>
                  <span className="text-lg leading-tight font-bold font-wide">{kind.label}</span>
                </li>
              ))}
            </ul>
          </SettingsSection>
        )}
        <Upkeep />
      </div>
    </>
  );
}
