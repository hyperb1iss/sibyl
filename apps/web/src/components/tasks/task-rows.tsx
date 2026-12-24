import Link from 'next/link';
import { dayLabel, daysUntil } from '@/components/editable/day';
import { countWord } from '@/components/home/home-format';
import { StatusHex } from '@/components/ui/kind-hex';
import type { TaskSummary } from '@/lib/api/work-items';
import { sortTasks } from '@/lib/task-sort';
import { NamedAvatar } from './named-avatar';
import { PriorityMark } from './priority-mark';

function TaskRow({ task }: { task: TaskSummary }) {
  const { status, priority, assignees = [] } = task.metadata;
  const open = status !== 'done' && status !== 'archived';
  const due = open ? (task.metadata.due_date as string | undefined) : undefined;
  const reason = status === 'blocked' ? (task.metadata.blocker_reason as string | undefined) : '';
  const late = due !== undefined && daysUntil(due) < 0;
  const urgent = open && (priority === 'critical' || priority === 'high');

  return (
    <Link
      href={`/tasks/${task.id}`}
      className="flex min-h-15 items-center gap-4 bg-sc-bg-elevated px-4.5 py-2.5 -outline-offset-3 transition-colors duration-100 hover:bg-sc-bg-surface"
    >
      <StatusHex status={status ?? 'todo'} />
      <span className="flex min-w-0 flex-1 flex-wrap items-center gap-x-8 gap-y-1">
        <span className="min-w-0 flex-[1_1_16rem]">
          <span
            title={task.name}
            className="line-clamp-2 text-lg leading-snug font-semibold font-wide break-words sm:line-clamp-1"
          >
            {task.name}
          </span>
          {reason && (
            <span className="line-clamp-1 text-sc-fg-muted break-words">waiting on {reason}</span>
          )}
        </span>
        {(assignees.length > 0 || due || urgent) && (
          <span className="flex flex-wrap items-center gap-x-5">
            {urgent && <PriorityMark priority={priority} />}
            {due && (
              <span className={late ? 'font-bold text-sc-red' : 'text-sc-fg-muted'}>
                {late ? dayLabel(due) : `due ${dayLabel(due)}`}
              </span>
            )}
            {assignees.length > 0 && (
              <span className="flex min-w-0 items-center gap-2">
                {assignees.slice(0, 3).map(person => (
                  <NamedAvatar key={person} name={person} />
                ))}
                <span className="min-w-0 break-words">{assignees.join(', ')}</span>
              </span>
            )}
          </span>
        )}
      </span>
    </Link>
  );
}

/** Tasks one under the other, each led by the state it is in. */
function TaskRows({ tasks }: { tasks: TaskSummary[] }) {
  return (
    <ul className="flex flex-col gap-1">
      {tasks.map(task => (
        <li key={task.id}>
          <TaskRow task={task} />
        </li>
      ))}
    </ul>
  );
}

const GROUPS = [
  { title: 'in play', statuses: ['blocked', 'review', 'doing'] },
  { title: 'up next', statuses: ['todo', 'backlog'] },
  { title: 'done', statuses: ['done', 'archived'] },
];

/**
 * Tasks in the order they want attention: what is in play with the blocked ones
 * first, then what comes next, then what is done. With `cut`, long groups stop
 * at its limit and point to its board.
 */
export function TaskGroups({
  tasks,
  cut,
  withDone = false,
}: {
  tasks: TaskSummary[];
  cut?: { limit: number; board: string };
  withDone?: boolean;
}) {
  return GROUPS.slice(0, withDone ? 3 : 2).map(({ title, statuses }) => {
    const group = statuses.flatMap(status =>
      sortTasks(
        tasks.filter(task => (task.metadata.status ?? 'todo') === status),
        'priority'
      )
    );
    if (group.length === 0) return null;
    return (
      <section key={title} className="pt-9">
        <h2 className="mb-4 text-title">{title}</h2>
        <TaskRows tasks={group.slice(0, cut?.limit)} />
        {cut && group.length > cut.limit && (
          <Link
            href={cut.board}
            className="mt-1 flex min-h-13 items-center bg-sc-bg-elevated px-5 text-lg font-semibold transition-colors duration-100 hover:bg-sc-bg-surface"
          >
            all {countWord(group.length)} on the board
          </Link>
        )}
      </section>
    );
  });
}

export function TaskRowsSkeleton({ rows = 3 }: { rows?: number }) {
  return (
    <div role="status" aria-label="Loading tasks" className="flex animate-pulse flex-col gap-1">
      {Array.from({ length: rows }).map((_, index) => (
        <div key={index} className="h-16 bg-sc-bg-elevated" />
      ))}
    </div>
  );
}
