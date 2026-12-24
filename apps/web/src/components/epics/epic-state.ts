import { countWord } from '@/components/home/home-format';
import {
  countAll,
  countStatuses,
  emptyCounts,
  type StatusCounts,
} from '@/components/tasks/task-state';
import type { EpicStatus, EpicSummary } from '@/lib/api/work-items';
import { TASK_STATUS_CONFIG, type TaskStatusType } from '@/lib/constants/tasks';

/** An epic wears the look of the task status it amounts to. Listed liveliest first. */
const EPIC_TASK_STATUS: Record<EpicStatus, { label: string; status: TaskStatusType }> = {
  in_progress: { label: 'moving', status: 'doing' },
  blocked: { label: 'waiting', status: 'blocked' },
  planning: { label: 'planned', status: 'todo' },
  completed: { label: 'done', status: 'done' },
  archived: { label: 'archived', status: 'backlog' },
};

export const EPIC_LOOK = Object.fromEntries(
  Object.entries(EPIC_TASK_STATUS).map(([epic, { label, status }]) => [
    epic,
    { label, status, fill: TASK_STATUS_CONFIG[status].bgClass },
  ])
) as Record<EpicStatus, { label: string; status: TaskStatusType; fill: string }>;

export const EPIC_STATUSES = Object.keys(EPIC_LOOK) as EpicStatus[];

export interface EpicItem {
  epic: EpicSummary;
  counts: StatusCounts;
  total: number;
  status: EpicStatus;
}

/**
 * Where an epic really is. Its tasks say more than the status someone set, so
 * the stored one only counts while there are no tasks, or once it is archived.
 */
function epicStatus(stored: string | undefined, counts: StatusCounts): EpicStatus {
  if (stored === 'archived') return 'archived';
  const total = countAll(counts);
  if (total === 0) {
    return EPIC_STATUSES.includes(stored as EpicStatus) ? (stored as EpicStatus) : 'planning';
  }
  if (counts.done === total) return 'completed';
  if (counts.doing + counts.review > 0) return 'in_progress';
  if (counts.blocked > 0) return 'blocked';
  if (counts.done > 0) return 'in_progress';
  return 'planning';
}

/** An epic from the list, whose task counts come with it. */
export function epicItem(epic: EpicSummary): EpicItem {
  const {
    total_tasks: total = 0,
    completed_tasks: done = 0,
    in_progress_tasks: doing = 0,
    blocked_tasks: blocked = 0,
    in_review_tasks: review = 0,
    status,
  } = epic.metadata;
  const todo = Math.max(total - done - doing - blocked - review, 0);
  const counts = { ...emptyCounts(), done, doing, blocked, review, todo };
  return { epic, counts, total: countAll(counts), status: epicStatus(status, counts) };
}

/** The same, from the tasks themselves. */
export function countsFromTasks(
  stored: string | undefined,
  tasks: { metadata: Record<string, unknown> }[]
): Omit<EpicItem, 'epic'> {
  const counts = countStatuses(tasks);
  return { counts, total: countAll(counts), status: epicStatus(stored, counts) };
}

/** "three of eight done", or that nothing is in it yet. */
export function progressWords({ counts, total }: Pick<EpicItem, 'counts' | 'total'>): string {
  if (total === 0) return 'no tasks yet';
  if (counts.done === total)
    return total === 1 ? 'its one task is done' : `all ${countWord(total)} done`;
  const done = counts.done === 0 ? 'none' : countWord(counts.done);
  return `${done} of ${countWord(total)} done`;
}

export type EpicSort =
  'pressing' | 'updated_desc' | 'name_asc' | 'name_desc' | 'priority' | 'progress';

export const EPIC_SORTS: { value: EpicSort; label: string }[] = [
  { value: 'pressing', label: 'moving first' },
  { value: 'updated_desc', label: 'newest changes first' },
  { value: 'priority', label: 'most urgent first' },
  { value: 'progress', label: 'nearly done first' },
  { value: 'name_asc', label: 'by name, a to z' },
  { value: 'name_desc', label: 'by name, z to a' },
];

const PRIORITIES = ['critical', 'high', 'medium', 'low', 'someday'];

function rank({ epic }: EpicItem): number {
  const index = PRIORITIES.indexOf(epic.metadata.priority ?? '');
  return index === -1 ? PRIORITIES.length : index;
}

function updatedAt({ epic }: EpicItem): number {
  return Date.parse(String(epic.metadata.updated_at ?? '')) || 0;
}

const doneShare = ({ counts, total }: EpicItem) => (total > 0 ? counts.done / total : 0);

const COMPARE: Record<EpicSort, (a: EpicItem, b: EpicItem) => number> = {
  pressing: (a, b) =>
    EPIC_STATUSES.indexOf(a.status) - EPIC_STATUSES.indexOf(b.status) ||
    updatedAt(b) - updatedAt(a),
  updated_desc: (a, b) => updatedAt(b) - updatedAt(a),
  priority: (a, b) => rank(a) - rank(b),
  progress: (a, b) => doneShare(b) - doneShare(a),
  name_asc: (a, b) => a.epic.name.localeCompare(b.epic.name),
  name_desc: (a, b) => b.epic.name.localeCompare(a.epic.name),
};

export function sortEpics(items: EpicItem[], sort: EpicSort): EpicItem[] {
  return [...items].sort((a, b) => COMPARE[sort](a, b) || a.epic.name.localeCompare(b.epic.name));
}

/** The one thing the page says first. */
export function epicsHeadline(items: EpicItem[]): string {
  const count = (status: EpicStatus) => items.filter(item => item.status === status).length;
  const say = (amount: number, state: string) =>
    `${countWord(amount)} ${amount === 1 ? 'epic is' : 'epics are'} ${state}.`;
  if (count('in_progress') > 0) return say(count('in_progress'), 'moving');
  if (count('blocked') > 0) return say(count('blocked'), 'waiting');
  if (count('planning') > 0) return say(count('planning'), 'planned');
  return 'every epic is done.';
}
