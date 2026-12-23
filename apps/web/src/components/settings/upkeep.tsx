'use client';

import { toast } from 'sonner';
import { RelativeTime } from '@/components/net/net-primitives';
import { Disclosure, SettingsRow, SettingsSection } from '@/components/settings/primitives';
import { Button } from '@/components/ui/button';
import type { BackgroundJobStatus, BackgroundJobSummary } from '@/lib/api';
import { useJobs, useRunMaintenanceJob } from '@/lib/hooks';

const RUNS_SHOWN = 6;

const JOBS = [
  {
    action: 'forget',
    function: 'priority_decay',
    label: 'forget stale memories',
    hint: 'Old memories nobody uses leave search. They stay saved.',
    button: 'run now',
  },
  {
    action: 'reflect',
    function: 'run_reflection_dream_cycle',
    label: 'rehearse a dream',
    hint: 'Sibyl looks for lessons in recent work without saving any.',
    button: 'rehearse',
  },
] as const;

const STATUS_WORDS: Record<BackgroundJobStatus, string> = {
  queued: 'waiting to start',
  in_progress: 'running now',
  complete: 'done',
  deferred: 'put off until later',
  not_found: 'gone',
};

function RunStatus({ job }: { job: BackgroundJobSummary }) {
  const at = job.finish_time ?? job.start_time ?? job.enqueue_time;
  return (
    <>
      {job.error ? (
        <span className="font-semibold text-sc-red">failed</span>
      ) : (
        STATUS_WORDS[job.status]
      )}
      {at && (
        <>
          , <RelativeTime iso={at} />
        </>
      )}
      {job.error && <span className="block text-sc-red">{job.error}</span>}
    </>
  );
}

/** The chores that keep memory tidy, and when each last ran. */
export function Upkeep() {
  const { data } = useJobs({ limit: 25 });
  const run = useRunMaintenanceJob();
  const labels = new Map<string, string>(JOBS.map(job => [job.function, job.label]));
  const runs = (data?.jobs ?? []).filter(job => labels.has(job.function));

  const start = async (action: 'forget' | 'reflect') => {
    try {
      const response = await run.mutateAsync({ action });
      toast.success(response.message);
    } catch {
      toast.error("Couldn't start it");
    }
  };

  return (
    <SettingsSection title="upkeep">
      {JOBS.map(job => {
        const latest = runs.find(entry => entry.function === job.function);
        return (
          <SettingsRow
            key={job.action}
            label={job.label}
            hint={
              <>
                {job.hint}
                {latest && (
                  <span className="mt-1 block">
                    last run: <RunStatus job={latest} />
                  </span>
                )}
              </>
            }
          >
            <Button
              variant="secondary"
              loading={run.isPending && run.variables?.action === job.action}
              disabled={run.isPending}
              onClick={() => start(job.action)}
              aria-label={job.label}
            >
              {job.button}
            </Button>
          </SettingsRow>
        );
      })}
      {runs.length > JOBS.length && (
        <Disclosure label="recent runs">
          {runs.slice(0, RUNS_SHOWN).map(job => (
            <SettingsRow
              key={job.job_id}
              label={labels.get(job.function)}
              hint={<RunStatus job={job} />}
            />
          ))}
        </Disclosure>
      )}
    </SettingsSection>
  );
}
