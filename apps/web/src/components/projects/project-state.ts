import { countOf, countWord } from '@/components/home/home-format';
import {
  countAll,
  emptyCounts,
  leadStatus,
  type StatusCounts,
} from '@/components/tasks/task-state';
import type { ProjectSummary, TaskSummary } from '@/lib/api/work-items';
import type { TaskStatusType } from '@/lib/constants/tasks';

interface ProjectStats {
  counts: StatusCounts;
  total: number;
  /** Critical, high or late. */
  urgent: number;
}

export interface ProjectItem {
  project: TaskSummary;
  stats: ProjectStats;
  archived: boolean;
}

export type ProjectSort = 'active' | 'urgent' | 'tasks' | 'completion' | 'name';

export const PROJECT_SORTS: { value: ProjectSort; label: string }[] = [
  { value: 'active', label: 'busiest first' },
  { value: 'urgent', label: 'most urgent first' },
  { value: 'tasks', label: 'biggest first' },
  { value: 'completion', label: 'nearly done first' },
  { value: 'name', label: 'by name' },
];

function statsFor(summary: ProjectSummary | undefined): ProjectStats {
  if (!summary) return { counts: emptyCounts(), total: 0, urgent: 0 };
  const { backlog, todo, doing, blocked, review, completed } = summary;
  const counts = { backlog, todo, doing, blocked, review, done: completed };
  return {
    counts,
    total: Math.max(summary.total, countAll(counts)),
    urgent: summary.critical + summary.high + summary.overdue,
  };
}

/** Every project with its numbers beside it. */
export function projectItems(
  projects: TaskSummary[],
  summaries: ProjectSummary[] | undefined
): ProjectItem[] {
  const byId = new Map(summaries?.map(summary => [summary.id, summary]));
  return projects.map(project => ({
    project,
    stats: statsFor(byId.get(project.id)),
    archived: project.metadata.status === 'archived',
  }));
}

function inPlay({ counts }: ProjectStats): number {
  return counts.doing + counts.blocked + counts.review;
}

function doneShare({ counts, total }: ProjectStats): number {
  return total > 0 ? counts.done / total : 0;
}

const COMPARE: Record<ProjectSort, (a: ProjectStats, b: ProjectStats) => number> = {
  active: (a, b) => inPlay(b) - inPlay(a),
  urgent: (a, b) => b.urgent - a.urgent,
  tasks: () => 0,
  completion: (a, b) => doneShare(b) - doneShare(a),
  name: () => 0,
};

/** Archived projects sink to the end; ties go to the bigger project, then the name. */
export function sortProjects(items: ProjectItem[], sort: ProjectSort): ProjectItem[] {
  return [...items].sort(
    (a, b) =>
      Number(a.archived) - Number(b.archived) ||
      COMPARE[sort](a.stats, b.stats) ||
      (sort === 'name' ? 0 : b.stats.total - a.stats.total) ||
      a.project.name.localeCompare(b.project.name)
  );
}

const STATE_WORDS: Record<TaskStatusType, string> = {
  doing: 'moving',
  review: 'ready for review',
  blocked: 'waiting',
  todo: 'up next',
  backlog: 'not started',
  done: 'all done',
};

/** A project's state in a word or two, and the status whose color it wears. */
export function projectState({ stats, archived }: ProjectItem): {
  status: TaskStatusType;
  label: string;
} {
  if (archived) return { status: 'backlog', label: 'archived' };
  const status = leadStatus(stats.counts);
  return status
    ? { status, label: STATE_WORDS[status] }
    : { status: 'backlog', label: 'no tasks yet' };
}

/** How much is left, and what is waiting on somebody: "four to go, one waiting". */
export function projectLine(item: ProjectItem): string {
  const { label } = projectState(item);
  const { counts, total } = item.stats;
  if (total === 0 || item.archived) return label;
  const left = total - counts.done;
  if (left === 0) return `all ${countWord(total)} done`;
  const waiting = counts.blocked > 0 ? `, ${countWord(counts.blocked)} waiting` : '';
  return `${countWord(left)} to go${waiting}`;
}

/** The one thing the page says first. */
export function projectsHeadline(items: ProjectItem[]): string {
  const live = items.filter(item => !item.archived);
  const moving = live.filter(({ stats }) => inPlay(stats) > 0).length;
  if (moving === 0) return 'all quiet.';
  return `${countOf(moving, 'project')} moving.`;
}
