'use client';

import Link from 'next/link';
import { memo } from 'react';
import { dayLabel, daysUntil } from '@/components/editable/day';
import { PriorityMark } from '@/components/tasks/priority-mark';
import type { TaskSummary } from '@/lib/api/work-items';

interface TaskCardProps {
  task: TaskSummary;
  projectName?: string;
  draggable?: boolean;
  onDragStart?: (e: React.DragEvent, taskId: string) => void;
  onProjectClick?: (projectId: string) => void;
}

/** A task on the board: its name, where it belongs, and anything pressing. */
export const TaskCard = memo(function TaskCard({
  task,
  projectName,
  draggable = true,
  onDragStart,
  onProjectClick,
}: TaskCardProps) {
  const { status, priority, project_id: projectId } = task.metadata;
  const assignees = task.metadata.assignees ?? [];
  const dueDate = task.metadata.due_date as string | undefined;
  const open = status !== 'done';
  const late = dueDate !== undefined && daysUntil(dueDate) < 0;

  return (
    <article
      draggable={draggable}
      onDragStart={draggable ? e => onDragStart?.(e, task.id) : undefined}
      className={`relative flex min-h-21 flex-col justify-between gap-1.5 bg-sc-bg-elevated px-3.5 py-3 transition-colors duration-100 hover:bg-sc-bg-surface ${
        draggable ? 'cursor-grab active:cursor-grabbing' : ''
      }`}
    >
      <h4 className="leading-tight font-semibold break-words" title={task.name}>
        {/* The whole card is the link; the project filter sits above it. */}
        <Link
          href={`/tasks/${task.id}`}
          draggable={false}
          className="line-clamp-2 after:absolute after:inset-0"
        >
          {task.name}
        </Link>
      </h4>
      <div className="flex items-center gap-x-3 text-[0.9375rem] text-sc-fg-muted">
        {projectName && projectId && (
          <button
            type="button"
            onClick={() => onProjectClick?.(projectId)}
            title={`Show only ${projectName}`}
            className="relative z-10 min-w-0 truncate hover:text-sc-fg-primary hover:underline"
          >
            {projectName}
          </button>
        )}
        {/* The project name gives way first: a short name cut to one letter says nothing. */}
        {assignees.length > 0 && (
          <span className="max-w-1/2 shrink-0 truncate">{assignees.join(', ')}</span>
        )}
        {open && dueDate && (
          <span className={`shrink-0 ${late ? 'font-bold text-sc-red' : ''}`}>
            {late ? dayLabel(dueDate) : `due ${dayLabel(dueDate)}`}
          </span>
        )}
        {open && <PriorityMark priority={priority} className="ml-auto" />}
      </div>
    </article>
  );
});
