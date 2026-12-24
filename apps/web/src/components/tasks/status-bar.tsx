import { STATUS_ICONS } from '@/components/ui/icons';
import { TASK_STATUS_CONFIG, TASK_STATUSES } from '@/lib/constants/tasks';
import type { StatusCounts } from './task-state';

/** How much of a project is in each status, as one flat bar. The words sit beside it. */
export function StatusStrip({
  counts,
  className = '',
}: {
  counts: StatusCounts;
  className?: string;
}) {
  return (
    <span aria-hidden="true" className={`flex h-3 ${className}`}>
      {TASK_STATUSES.map(
        status =>
          counts[status] > 0 && (
            <span
              key={status}
              className={`min-w-1.5 ${TASK_STATUS_CONFIG[status].bgClass}`}
              style={{ flexGrow: counts[status] }}
            />
          )
      )}
    </span>
  );
}

/**
 * The same bar set large, every part with its number: the board in one line.
 * With one status there is nothing to compare, and the head already names it.
 */
export function StatusTiles({ counts }: { counts: StatusCounts }) {
  if (TASK_STATUSES.filter(status => counts[status] > 0).length < 2) return null;
  return (
    <ul aria-label="Tasks by status" className="flex flex-wrap gap-1">
      {TASK_STATUSES.map(status => {
        if (counts[status] === 0) return null;
        const { label, bgClass } = TASK_STATUS_CONFIG[status];
        const Icon = STATUS_ICONS[status];
        return (
          <li
            key={status}
            className={`px-4 pt-3 pb-3.5 leading-tight font-bold font-wide lowercase ${bgClass}`}
            style={{ flex: `${counts[status]} 1 6.25rem` }}
          >
            <span className="block text-4xl leading-none font-extrabold font-widest">
              {counts[status].toLocaleString('en-US')}
            </span>
            <span className="mt-1 flex items-center gap-1.5">
              <Icon width={18} height={18} strokeWidth={2.3} aria-hidden="true" />
              {label}
            </span>
          </li>
        );
      })}
    </ul>
  );
}
