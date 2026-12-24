'use client';

import { memo, useCallback, useMemo, useRef, useState } from 'react';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { ArrowUpDown, STATUS_ICONS } from '@/components/ui/icons';
import type { TaskStatus, TaskSummary } from '@/lib/api/work-items';
import { TASK_STATUS_CONFIG, TASK_STATUSES, type TaskStatusType } from '@/lib/constants/tasks';
import { useProjectContext, useProjectFilter } from '@/lib/project-context';
import { sortTasks, TASK_SORTS, type TaskSort } from '@/lib/task-sort';
import { TaskCard } from './task-card';

/** Cards each column opens with. The number up top says how many there are. */
const COLUMN_WINDOW = 12;
/** Cards every "show more" adds. */
const COLUMN_STEP = 40;

const BOARD = 'flex items-stretch gap-1 overflow-x-auto pb-4';
const COLUMN = 'min-w-41 flex-1';

const DEFAULT_SORTS: Record<TaskStatusType, TaskSort> = {
  backlog: 'priority',
  todo: 'priority',
  doing: 'priority',
  blocked: 'priority',
  review: 'created',
  done: 'created',
};

function DropIndicator() {
  return <div aria-hidden="true" className="h-1.5 bg-fill-magenta" />;
}

interface KanbanColumnProps {
  status: TaskStatusType;
  tasks: TaskSummary[];
  /** Empty columns fold into a slim rail until a drag starts. */
  collapsed: boolean;
  projectMap: Map<string, string>;
  showProjectOnCards: boolean;
  sort: TaskSort;
  onSortChange: (status: TaskStatusType, sort: TaskSort) => void;
  onDrop: (taskId: string, status: TaskStatus) => void;
  onProjectClick?: (projectId: string) => void;
  /** Where a dragged card would land, or null when none is over this column. */
  dropIndex: number | null;
  onDragOver: (status: TaskStatusType, index: number) => void;
  onDragLeave: () => void;
}

const KanbanColumn = memo(function KanbanColumn({
  status,
  tasks,
  collapsed,
  projectMap,
  showProjectOnCards,
  sort,
  onSortChange,
  onDrop,
  onProjectClick,
  dropIndex,
  onDragOver,
  onDragLeave,
}: KanbanColumnProps) {
  const { label, bgClass } = TASK_STATUS_CONFIG[status];
  const Icon = STATUS_ICONS[status];
  const cardsRef = useRef<HTMLDivElement>(null);
  const sortedTasks = useMemo(() => sortTasks(tasks, sort), [tasks, sort]);
  const [visibleCount, setVisibleCount] = useState(COLUMN_WINDOW);
  const visibleTasks = sortedTasks.slice(0, visibleCount);
  const hiddenCount = sortedTasks.length - visibleTasks.length;

  const dropTarget = {
    'aria-label': `${label} column`,
    onDragLeave,
    onDragOver: (e: React.DragEvent) => {
      e.preventDefault();
      const cards = [...(cardsRef.current?.querySelectorAll('[data-task-card]') ?? [])];
      const index = cards.findIndex(card => {
        const { top, height } = card.getBoundingClientRect();
        return e.clientY < top + height / 2;
      });
      onDragOver(status, index === -1 ? cards.length : index);
    },
    onDrop: (e: React.DragEvent) => {
      e.preventDefault();
      const taskId = e.dataTransfer.getData('text/plain');
      if (taskId) onDrop(taskId, status);
      onDragLeave();
    },
  };

  if (collapsed) {
    return (
      <section {...dropTarget} data-collapsed className="w-13 shrink-0">
        <h3 className={`flex h-25 flex-col items-center gap-1 pt-3 ${bgClass}`}>
          <span className="text-xl leading-none font-extrabold font-widest">0</span>
          <span className="rotate-180 text-sm font-semibold lowercase [writing-mode:vertical-rl]">
            {label}
          </span>
        </h3>
      </section>
    );
  }

  return (
    <section {...dropTarget} className={`flex flex-col gap-1 ${COLUMN}`}>
      <div className={`relative px-3.5 pt-3 pb-3.5 ${bgClass}`}>
        <h3 className="text-xl leading-tight font-bold font-wide lowercase">
          <span className="block text-[2.875rem] leading-none font-extrabold font-widest">
            {tasks.length}
          </span>
          <span className="mt-0.5 flex items-center gap-2">
            <Icon width={20} height={20} strokeWidth={2.3} aria-hidden="true" />
            {label}
          </span>
        </h3>
        {tasks.length > 1 && (
          <DropdownMenu>
            <DropdownMenuTrigger
              aria-label={`Sort ${label}`}
              title={`Sorted ${TASK_SORTS.find(option => option.value === sort)?.label}`}
              className="absolute top-1 right-1 flex size-10 items-center justify-center hover:bg-fill-ink hover:text-fill-paper"
            >
              <ArrowUpDown width={18} height={18} aria-hidden="true" />
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuRadioGroup
                value={sort}
                onValueChange={value => onSortChange(status, value as TaskSort)}
              >
                {TASK_SORTS.map(option => (
                  <DropdownMenuRadioItem key={option.value} value={option.value}>
                    {option.label}
                  </DropdownMenuRadioItem>
                ))}
              </DropdownMenuRadioGroup>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>

      <div ref={cardsRef} className="flex flex-1 flex-col gap-1">
        {dropIndex === 0 && <DropIndicator />}
        {visibleTasks.map((task, index) => {
          const projectId = task.metadata.project_id;
          return (
            <div key={task.id} data-task-card className="flex flex-col gap-1">
              <TaskCard
                task={task}
                projectName={
                  showProjectOnCards && projectId ? projectMap.get(projectId) : undefined
                }
                onDragStart={(e, id) => {
                  e.dataTransfer.setData('text/plain', id);
                  e.dataTransfer.effectAllowed = 'move';
                }}
                onProjectClick={onProjectClick}
              />
              {dropIndex === index + 1 && <DropIndicator />}
            </div>
          );
        })}

        {hiddenCount > 0 && (
          <button
            type="button"
            onClick={() => setVisibleCount(count => count + COLUMN_STEP)}
            className="min-h-11 bg-sc-bg-elevated font-semibold transition-colors duration-100 hover:bg-sc-bg-surface"
          >
            show {Math.min(COLUMN_STEP, hiddenCount)} more
          </button>
        )}

        {tasks.length === 0 && dropIndex === null && (
          <p className="flex min-h-23 items-center justify-center bg-sc-bg-elevated text-sc-fg-muted">
            drop it here
          </p>
        )}
      </div>
    </section>
  );
});

interface KanbanBoardProps {
  tasks: TaskSummary[];
  projects?: Array<{ id: string; name: string }>;
  isLoading?: boolean;
  onStatusChange?: (taskId: string, newStatus: TaskStatus) => void;
}

export function KanbanBoard({ tasks, projects, isLoading, onStatusChange }: KanbanBoardProps) {
  const projectFilter = useProjectFilter();
  const { selectProject } = useProjectContext();
  const [dragState, setDragState] = useState<{ status: TaskStatusType; index: number } | null>(
    null
  );
  // Empty columns fold into rails; a drag in flight unfolds them so every
  // status stays a valid drop target.
  const [isDragging, setIsDragging] = useState(false);
  const [sorts, setSorts] = useState(DEFAULT_SORTS);

  const projectMap = useMemo(
    () => new Map((projects ?? []).map(project => [project.id, project.name])),
    [projects]
  );

  // Archived tasks are not on the active board; bucketing only the rendered
  // statuses keeps the data and the columns in step.
  const tasksByStatus = useMemo(() => {
    const grouped = Object.fromEntries(
      TASK_STATUSES.map(status => [status, [] as TaskSummary[]])
    ) as Record<TaskStatusType, TaskSummary[]>;
    for (const task of tasks) {
      grouped[(task.metadata.status ?? 'todo') as TaskStatusType]?.push(task);
    }
    return grouped;
  }, [tasks]);

  const handleDragOver = useCallback((status: TaskStatusType, index: number) => {
    setDragState(prev =>
      prev?.status === status && prev.index === index ? prev : { status, index }
    );
  }, []);
  const handleDragLeave = useCallback(() => setDragState(null), []);
  const handleSortChange = useCallback((status: TaskStatusType, sort: TaskSort) => {
    setSorts(prev => ({ ...prev, [status]: sort }));
  }, []);

  if (isLoading) return <BoardSkeleton />;

  return (
    <div
      className={BOARD}
      onDragStartCapture={() => setIsDragging(true)}
      onDragEndCapture={() => setIsDragging(false)}
    >
      {TASK_STATUSES.map(status => (
        <KanbanColumn
          key={status}
          status={status}
          tasks={tasksByStatus[status]}
          collapsed={tasksByStatus[status].length === 0 && !isDragging}
          projectMap={projectMap}
          // Naming the project on every card only helps while several are in view.
          showProjectOnCards={!projectFilter}
          sort={sorts[status]}
          onSortChange={handleSortChange}
          onDrop={(taskId, newStatus) => {
            setIsDragging(false);
            onStatusChange?.(taskId, newStatus);
          }}
          onProjectClick={selectProject}
          dropIndex={dragState?.status === status ? dragState.index : null}
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
        />
      ))}
    </div>
  );
}

export function BoardSkeleton() {
  return (
    <div className={BOARD} role="status" aria-label="Loading tasks">
      {TASK_STATUSES.map((status, column) => (
        <div key={status} className={`flex animate-pulse flex-col gap-1 ${COLUMN}`}>
          <div className={`h-24 ${TASK_STATUS_CONFIG[status].bgClass}`} />
          {Array.from({ length: [2, 4, 3, 1, 2, 4][column] }).map((_, index) => (
            <div key={index} className="h-23 bg-sc-bg-elevated" />
          ))}
        </div>
      ))}
    </div>
  );
}
