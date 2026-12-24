import Link from 'next/link';
import type { TaskSummary } from '@/lib/api/work-items';
import { TaskLine } from './task-line';

const SHOWN = 4;

/** A few of each, so one long queue does not hide the other. */
export function pickForYou(review: TaskSummary[], blocked: TaskSummary[]): TaskSummary[] {
  const waiting = Math.min(blocked.length, Math.max(SHOWN / 2, SHOWN - review.length));
  return [...review.slice(0, SHOWN - waiting), ...blocked.slice(0, waiting)];
}

/** What a person can unlock: work ready for review, then work that is waiting. */
export function NeedsYou({
  review,
  blocked,
  count,
  projectNames,
}: {
  review: TaskSummary[];
  blocked: TaskSummary[];
  /** How many there are in all. */
  count: number;
  projectNames: Map<string, string>;
}) {
  const shown = pickForYou(review, blocked);
  if (shown.length === 0) return null;
  return (
    <section aria-labelledby="needs-you-heading" className="mt-9">
      <div className="mb-3 flex items-baseline justify-between gap-6">
        <h2 id="needs-you-heading" className="text-xl font-bold font-wide">
          could use you
        </h2>
        {count > shown.length && (
          <Link
            href="/tasks"
            className="text-sc-fg-muted underline underline-offset-4 hover:text-sc-fg-primary"
          >
            all {count.toLocaleString('en-US')}
          </Link>
        )}
      </div>
      <ul className="flex flex-col gap-1">
        {shown.map(task => (
          <li key={task.id}>
            <TaskLine
              task={task}
              projectName={projectNames.get(String(task.metadata.project_id ?? ''))}
            />
          </li>
        ))}
      </ul>
    </section>
  );
}
