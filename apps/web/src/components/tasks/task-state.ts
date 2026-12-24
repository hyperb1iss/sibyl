import type { TaskStatus } from '@/lib/api/work-items';
import { TASK_STATUS_CONFIG, TASK_STATUSES, type TaskStatusType } from '@/lib/constants/tasks';

export type StatusCounts = Record<TaskStatusType, number>;

export function emptyCounts(): StatusCounts {
  return { backlog: 0, todo: 0, doing: 0, blocked: 0, review: 0, done: 0 };
}

/** What to call a status and the block of color it wears. Archived work reads as slate. */
export function statusLook(status = 'todo'): { label: string; fill: string } {
  const known = TASK_STATUS_CONFIG[status as TaskStatusType];
  if (known) return { label: known.label.toLowerCase(), fill: known.bgClass };
  return { label: status, fill: TASK_STATUS_CONFIG.backlog.bgClass };
}

/** Counts tasks by status. Archived ones count as done: they are finished with. */
export function countStatuses(tasks: { metadata: Record<string, unknown> }[]): StatusCounts {
  const counts = emptyCounts();
  for (const { metadata } of tasks) {
    const status = metadata.status === 'archived' ? 'done' : (metadata.status ?? 'todo');
    if (typeof status === 'string' && status in counts) counts[status as TaskStatusType]++;
  }
  return counts;
}

export function countAll(counts: StatusCounts): number {
  return TASK_STATUSES.reduce((total, status) => total + counts[status], 0);
}

const LEADING = ['doing', 'review', 'blocked', 'todo', 'backlog', 'done'] as const;

/** The status that speaks for a group of tasks: moving, if anything in it is. */
export function leadStatus(counts: StatusCounts): TaskStatusType | null {
  return LEADING.find(status => counts[status] > 0) ?? null;
}

/** Where a task usually goes next, most likely first. */
export const NEXT_STEPS: Record<TaskStatus, { label: string; to: TaskStatusType }[]> = {
  backlog: [{ label: 'start it', to: 'doing' }],
  todo: [{ label: 'start it', to: 'doing' }],
  doing: [
    { label: 'ready for review', to: 'review' },
    { label: "it's blocked", to: 'blocked' },
  ],
  blocked: [{ label: 'unblock it', to: 'doing' }],
  review: [
    { label: "it's done", to: 'done' },
    { label: 'needs more work', to: 'doing' },
  ],
  done: [{ label: 'reopen it', to: 'doing' }],
  archived: [{ label: 'bring it back', to: 'todo' }],
};
