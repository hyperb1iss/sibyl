import type { TaskSummary } from '@/lib/api/work-items';

export type TaskSort = 'priority' | 'due_date' | 'created' | 'name' | 'manual';

export const TASK_SORTS: { value: TaskSort; label: string }[] = [
  { value: 'priority', label: 'most urgent first' },
  { value: 'due_date', label: 'due soonest first' },
  { value: 'created', label: 'newest first' },
  { value: 'name', label: 'by name' },
  { value: 'manual', label: 'the order you set' },
];

const PRIORITY_RANK: Record<string, number> = {
  critical: 0,
  high: 1,
  medium: 2,
  low: 3,
  someday: 4,
};

function text(task: TaskSummary, key: string): string | undefined {
  const value = task.metadata[key];
  return typeof value === 'string' ? value : undefined;
}

function rank(task: TaskSummary): number {
  return PRIORITY_RANK[task.metadata.priority ?? ''] ?? PRIORITY_RANK.medium;
}

/** Sooner first; anything with a date before anything without one. */
function byDue(a: TaskSummary, b: TaskSummary): number {
  const dueA = text(a, 'due_date');
  const dueB = text(b, 'due_date');
  if (dueA && dueB) return new Date(dueA).getTime() - new Date(dueB).getTime();
  return Number(Boolean(dueB)) - Number(Boolean(dueA));
}

const COMPARE: Record<TaskSort, (a: TaskSummary, b: TaskSummary) => number> = {
  priority: (a, b) => rank(a) - rank(b) || byDue(a, b),
  due_date: (a, b) => byDue(a, b) || rank(a) - rank(b),
  created: (a, b) => (text(b, 'created_at') ?? b.id).localeCompare(text(a, 'created_at') ?? a.id),
  name: (a, b) => a.name.localeCompare(b.name),
  manual: (a, b) =>
    ((b.metadata.task_order as number) ?? 0) - ((a.metadata.task_order as number) ?? 0),
};

export function sortTasks(tasks: TaskSummary[], sort: TaskSort): TaskSummary[] {
  return [...tasks].sort(COMPARE[sort]);
}
