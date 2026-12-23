// =============================================================================
// Task Status & Priority Styling
// =============================================================================

export const TASK_STATUSES = ['backlog', 'todo', 'doing', 'blocked', 'review', 'done'] as const;
export type TaskStatusType = (typeof TASK_STATUSES)[number];

/**
 * `bgClass` is a solid block with its own text color. `color` and `textClass`
 * are for text, icons and thin marks on the page.
 */
export const TASK_STATUS_CONFIG: Record<
  TaskStatusType,
  { label: string; color: string; bgClass: string; textClass: string; icon: string }
> = {
  backlog: {
    label: 'Backlog',
    color: 'var(--sc-fg-subtle)',
    bgClass: 'bg-fill-slate text-fill-paper',
    textClass: 'text-sc-fg-muted',
    icon: '◇',
  },
  todo: {
    label: 'Todo',
    color: 'var(--sc-sky)',
    bgClass: 'bg-fill-sky text-fill-ink',
    textClass: 'text-sc-sky',
    icon: '○',
  },
  doing: {
    label: 'Doing',
    color: 'var(--sc-cyan)',
    bgClass: 'bg-fill-cyan text-fill-ink',
    textClass: 'text-sc-cyan',
    icon: '◉',
  },
  blocked: {
    label: 'Blocked',
    color: 'var(--sc-coral)',
    bgClass: 'bg-fill-coral text-fill-ink',
    textClass: 'text-sc-coral',
    icon: '⊘',
  },
  review: {
    label: 'Review',
    color: 'var(--sc-yellow)',
    bgClass: 'bg-fill-yellow text-fill-ink',
    textClass: 'text-sc-yellow',
    icon: '◈',
  },
  done: {
    label: 'Done',
    color: 'var(--sc-violet)',
    bgClass: 'bg-fill-violet text-fill-ink',
    textClass: 'text-sc-violet',
    icon: '◆',
  },
};

export const TASK_PRIORITIES = ['critical', 'high', 'medium', 'low', 'someday'] as const;
export type TaskPriorityType = (typeof TASK_PRIORITIES)[number];

// Priority is weight, not another set of hues: only critical takes a color, so
// it cannot be mistaken for a status.
export const TASK_PRIORITY_CONFIG: Record<
  TaskPriorityType,
  { label: string; color: string; bgClass: string; textClass: string; borderClass: string }
> = {
  critical: {
    label: 'Critical',
    color: 'var(--sc-red)',
    bgClass: 'bg-fill-red text-fill-ink',
    textClass: 'text-sc-red',
    borderClass: 'border-sc-red',
  },
  high: {
    label: 'High',
    color: 'var(--sc-fg-primary)',
    bgClass: 'bg-sc-bg-surface text-sc-fg-primary',
    textClass: 'text-sc-fg-primary',
    borderClass: 'border-sc-fg-primary',
  },
  medium: {
    label: 'Medium',
    color: 'var(--sc-fg-muted)',
    bgClass: 'bg-sc-bg-highlight text-sc-fg-secondary',
    textClass: 'text-sc-fg-muted',
    borderClass: 'border-sc-fg-muted',
  },
  low: {
    label: 'Low',
    color: 'var(--sc-fg-subtle)',
    bgClass: 'bg-sc-bg-highlight text-sc-fg-muted',
    textClass: 'text-sc-fg-subtle',
    borderClass: 'border-sc-fg-subtle',
  },
  someday: {
    label: 'Someday',
    color: 'var(--sc-fg-subtle)',
    bgClass: 'bg-sc-bg-highlight text-sc-fg-subtle',
    textClass: 'text-sc-fg-subtle',
    borderClass: 'border-sc-bg-surface',
  },
};
