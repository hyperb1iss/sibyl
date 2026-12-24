'use client';

import { memo, useMemo, useState } from 'react';
import { STATUS_ICONS } from '@/components/ui/icons';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import type { TaskSummary } from '@/lib/api/work-items';
import { TASK_STATUS_CONFIG, TASK_STATUSES, type TaskStatusType } from '@/lib/constants/tasks';
import { useProjectContext, useProjectFilter } from '@/lib/project-context';
import { sortTasks, TASK_SORTS, type TaskSort } from '@/lib/task-sort';
import { TaskCard } from './task-card';

/** 1087 reads as 1.1k inside a 390px tab row. */
function formatCompactCount(count: number): string {
  return count >= 1000 ? `${(count / 1000).toFixed(1).replace(/\.0$/, '')}k` : String(count);
}

interface TaskListMobileProps {
  tasks: TaskSummary[];
  projects?: Array<{ id: string; name: string }>;
}

/** The board on a phone: its six columns as tiles, one column open at a time. */
export const TaskListMobile = memo(function TaskListMobile({
  tasks,
  projects,
}: TaskListMobileProps) {
  const projectFilter = useProjectFilter();
  const { selectProject } = useProjectContext();
  const [picked, setPicked] = useState<TaskStatusType | null>(null);
  const [sort, setSort] = useState<TaskSort>('priority');

  const projectMap = useMemo(
    () => new Map((projects ?? []).map(project => [project.id, project.name])),
    [projects]
  );
  const counts = useMemo(() => {
    const total = Object.fromEntries(TASK_STATUSES.map(status => [status, 0])) as Record<
      TaskStatusType,
      number
    >;
    for (const task of tasks) {
      const status = (task.metadata.status ?? 'todo') as TaskStatusType;
      if (status in total) total[status]++;
    }
    return total;
  }, [tasks]);

  // Opens on what is moving, else on whatever comes next, until you pick.
  const active =
    picked ??
    (['doing', 'review', 'blocked', 'todo'] as const).find(status => counts[status] > 0) ??
    'todo';
  const shown = useMemo(
    () =>
      sortTasks(
        tasks.filter(task => (task.metadata.status ?? 'todo') === active),
        sort
      ),
    [tasks, active, sort]
  );

  return (
    <div>
      <div role="tablist" aria-label="Status" className="grid grid-cols-3 gap-1">
        {TASK_STATUSES.map(status => {
          const { label, bgClass } = TASK_STATUS_CONFIG[status];
          const selected = status === active;
          const Icon = STATUS_ICONS[status];
          return (
            <button
              key={status}
              type="button"
              role="tab"
              aria-selected={selected}
              onClick={() => setPicked(status)}
              className={`px-3.5 pt-2.5 pb-3 text-left leading-tight font-bold font-wide lowercase -outline-offset-3 transition-colors duration-100 ${
                selected ? bgClass : 'bg-sc-bg-elevated text-sc-fg-muted'
              }`}
            >
              <span className="block text-3xl leading-none font-extrabold font-widest">
                {formatCompactCount(counts[status])}
              </span>
              <span className="mt-1 flex items-center gap-1.5">
                <Icon width={18} height={18} strokeWidth={2.3} aria-hidden="true" />
                {label}
              </span>
            </button>
          );
        })}
      </div>

      {shown.length > 1 && (
        <Select value={sort} onValueChange={value => setSort(value as TaskSort)}>
          <SelectTrigger aria-label="Sort tasks" className="mt-1">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {TASK_SORTS.map(option => (
              <SelectItem key={option.value} value={option.value}>
                {option.label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      )}

      <div role="tabpanel" className="mt-1 flex flex-col gap-1">
        {shown.length === 0 ? (
          <p className="bg-sc-bg-elevated px-4 py-10 text-center text-lg text-sc-fg-muted">
            nothing {active === 'todo' ? 'to do' : active === 'review' ? 'in review' : active}.
          </p>
        ) : (
          shown.map(task => (
            <TaskCard
              key={task.id}
              task={task}
              projectName={
                projectFilter ? undefined : projectMap.get(task.metadata.project_id ?? '')
              }
              draggable={false}
              onProjectClick={selectProject}
            />
          ))
        )}
      </div>
    </div>
  );
});
